"""The puzzle behind a drill: one continuous game from the turning point, played move by move. On each of its moves
Claude must find a good move AND say why, with claims that code can check. The engine ranks the move, code verifies
the claims (python-chess + Stockfish), and a judge (a separate Claude call that sees only the engine data) checks the
reasoning. A move is played only once it is accepted; otherwise Claude sees the refutation and a graded hint and tries
the SAME position again, and after MAX_TRIES failures the answer is revealed. Nothing here writes to memory.yaml:
drills.py turns the verified lessons into knowledge afterwards."""
import json, os, re
import chess, chess.engine
import examples, features, gameboard, guard, match, memory, phase as phases, retrieval, review, safety

TOP = 5                      # MultiPV for the move check
MOVE_MARGIN = 5              # middlegame / endgame: a move passes if it is in the top 5 and at most this many win% below the best
OPENING_BLUNDER = 15         # opening: no ranking; a move fails only if it is more than this many win% below the best
SHOWN = 3                    # engine moves shown at hint 3, at the reveal and after a finished step
PV_PLIES = 8                 # plies of every line shown
MAX_TRIES = 3                # failed tries on one position before the reveal
MAX_CORRECT_MOVES = 20       # the drill ends (unsolved unless won) once Claude has found this many correct moves
MAX_STEPS = 60               # safety limit: puzzle steps in total, reveals included
THREAT_GAIN = 10             # stops_threat: win% the threat must gain before my move and lose after it
MATE_IN = 3                  # threat_mate: a forced mate within this many moves
NEAR_BEST = 2                # opponent_best_reply: a top-3 reply within this many win% of the best also counts
SETTLE_PLIES = 6             # material_gain: engine captures played out after the claimed line
JUDGE_EFFORT, JUDGE_TIMEOUT = "medium", 300
OK_VERDICTS = ("good", "partly")   # judge verdicts that accept a move which passes the move check: the reason check catches
                                   # a wrong idea, not imperfect wording ("partly" = right idea, small errors, noted for Claude)
VALUES = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0}
PIECES = {"king": chess.KING, "queen": chess.QUEEN, "rook": chess.ROOK, "bishop": chess.BISHOP, "knight": chess.KNIGHT,
          "pawn": chess.PAWN}
CLAIM_TYPES = ("material_gain", "piece_attacked", "queen_attacked", "piece_undefended", "check", "mate", "threat_mate",
               "win_at_least", "opponent_best_reply", "stops_threat")
ALIASES = {"wins_material": "material_gain", "material": "material_gain", "attacked": "piece_attacked", "attacks": "piece_attacked",
           "undefended": "piece_undefended", "piece_hanging": "piece_undefended", "gives_check": "check", "checkmate": "mate",
           "mate_threat": "threat_mate", "threatens_mate": "threat_mate", "win_pct_at_least": "win_at_least",
           "best_reply": "opponent_best_reply", "opponent_best": "opponent_best_reply", "stops": "stops_threat",
           "prevents_threat": "stops_threat"}

# --- the engine ---------------------------------------------------------------------------------------------------

class Analyst:
    """Full-strength Stockfish for checking (review.py's depth) and the normal skill-level Stockfish as the opponent.
    Everything else in this module only calls lines() and reply(), so tests pass a scripted stand-in."""
    def __init__(self):
        self.full = chess.engine.SimpleEngine.popen_uci(match.STOCKFISH)
        self.full.configure({"Threads": review.REVIEW_THREADS, "Hash": 64})
        self.weak = chess.engine.SimpleEngine.popen_uci(match.STOCKFISH)
        match.configure_opponent(self.weak)   # the level of the game being drilled
        self.cache = {}

    def lines(self, board, n=1):
        """[(cp from the side to move, [moves]), ...]: the best n lines. A finished game is scored directly."""
        if board.is_checkmate():
            return [(-review.MATE_CP, [])]
        if board.is_game_over():
            return [(0, [])]
        if chess.Move.null() in board.move_stack:   # a "what if I pass" position: the engine gets it as a plain position
            board = chess.Board(board.fen())
        key = board.fen()
        if key not in self.cache or len(self.cache[key][1]) < min(n, self.cache[key][0]):
            infos = self.full.analyse(board, chess.engine.Limit(depth=review.REVIEW_DEPTH), multipv=n)
            found = [(i["score"].pov(board.turn).score(mate_score=review.MATE_CP), list(i.get("pv", []))) for i in infos]
            self.cache[key] = (board.legal_moves.count(), found)
            if len(self.cache) > 400:
                self.cache = {key: self.cache[key]}
        return self.cache[key][1][:n]

    def reply(self, board):   # the opponent's move, as in a normal game
        return self.weak.play(board, match.opponent_limit()).move

    def close(self):
        for engine in (self.full, self.weak):
            try:
                engine.quit()
            except Exception:
                pass

def win(cp):
    return round(review.win_pct(cp), 1)

def my_win(analyst, board, me):   # the engine's win% for me in this position
    cp = analyst.lines(board, 1)[0][0]
    return win(cp if board.turn == me else -cp)

def san_line(board, moves, plies=PV_PLIES):   # "15. Nf5 Bc5+ 16. Kh1 ..." from board
    return board.variation_san(moves[:plies]) if moves else ""

def top_moves(analyst, board, n=TOP):   # [{san, uci, win, line}] best first, win% for the side to move
    found = []
    for cp, pv in analyst.lines(board, n):
        if pv:
            found.append(dict(san=board.san(pv[0]), uci=pv[0].uci(), win=win(cp), line=san_line(board, pv)))
    return found

def show_top(top, n=SHOWN):
    return "\n".join(f"{k}. {t['san']} (win% {t['win']}): {t['line']}" for k, t in enumerate(top[:n], 1)) or "(none)"

# --- the move check ----------------------------------------------------------------------------------------------

def check_move(analyst, board, move):
    """How the move compares with the engine's choice, and whether it passes for this phase."""
    ph = phases.phase(board)
    top = top_moves(analyst, board)
    san = board.san(move)
    after = board.copy()
    after.push(move)
    reply_cp, reply_pv = analyst.lines(after, 1)[0]
    rank = next((k for k, t in enumerate(top, 1) if t["uci"] == move.uci()), None)
    move_win = top[rank - 1]["win"] if rank else win(-reply_cp)
    best_win = top[0]["win"] if top else move_win
    gap = round(best_win - move_win, 1)
    if ph == "opening":
        passed = gap <= OPENING_BLUNDER
    else:   # in the top 5 (or scoring at least as well as the 5th line when searched on its own) and close to the best
        in_top = rank is not None or (len(top) < TOP or move_win >= top[-1]["win"])
        passed = in_top and gap <= MOVE_MARGIN
    line = board.variation_san([move] + reply_pv[:PV_PLIES - 1])
    return dict(phase=ph, san=san, rank=rank, win=move_win, best_san=top[0]["san"] if top else san, best_win=best_win, gap=gap,
                passed=passed, top=top, line_after=line,
                punishment=f"after {line}: win% {best_win} -> {move_win}")

def compared(chk, name_best=False):   # how the move compared; the engine's move is named only when allowed
    where = f"rank {chk['rank']} of the engine's top {TOP}" if chk["rank"] else f"not in the engine's top {TOP}"
    best = f"the best move ({chk['best_san']})" if name_best else "the best move"
    rule = (f"in the opening a move fails only if it is more than {OPENING_BLUNDER} win% below the best" if chk["phase"] == "opening"
            else f"a move passes if it is in the top {TOP} and at most {MOVE_MARGIN} win% below the best")
    return (f"{chk['san']}: {where}; win% {chk['win']} against {chk['best_win']} for {best} "
            f"({'passes' if chk['passed'] else 'does NOT pass'}: {rule})")

# --- claims: parsing --------------------------------------------------------------------------------------------

def tag(reply, name):
    m = re.search(rf"<{name}>(.*?)</{name}>", reply or "", re.S | re.I)
    return m.group(1).strip() if m else ""

def parse_claims(text, limit=3):
    """[{line, expect, arg}] from a <claims> block: a list of 'key: value' items. Forgiving about quotes and layout."""
    claims = []
    for item in re.split(r"(?m)^\s*-\s+", text or ""):
        fields = {}
        for line in item.splitlines():
            m = re.match(r"\s*([A-Za-z_]+)\s*:\s*(.*)$", line)
            if m:
                value = re.sub(r"\s+#\s.*$", "", m.group(2)).strip().strip("\"'").strip()
                fields[m.group(1).lower()] = value
        if not fields.get("expect"):
            continue
        words = fields["expect"].replace(":", " ").split()
        kind = ALIASES.get(words[0].lower(), words[0].lower())
        arg = " ".join(words[1:]) or next((fields[k] for k in ("target", "value", "n", "p", "san", "move", "piece", "arg", "amount",
                                                               "percent", "reply", "threat") if fields.get(k)), "")
        claims.append(dict(line=fields.get("line", ""), expect=kind, arg=arg))
    return claims[:limit]

def show_claim(c):
    return f"{c['line'] or '(my move)'} -> {c['expect']}{' ' + c['arg'] if c.get('arg') else ''}"

def read_move(board, token):   # a move written as SAN (also long form like Nd4xc6, 0-0) or UCI, or None
    t = token.strip(",;()").rstrip("!?").replace("0-0-0", "O-O-O").replace("0-0", "O-O")
    for parse in (board.parse_san, lambda x: board.parse_uci(x.lower())):
        try:
            return parse(t)
        except ValueError:
            pass
    return None

def play_line(board, text, first=None):
    """(board after the line, moves) or (None, why). Move numbers and '...' are ignored; an empty line means just my
    move (first); a line that leaves my move out is read as starting after it."""
    tokens = re.sub(r"\d+\s*\.+", " ", (text or "").replace("…", "...")).replace("...", " ").split()
    b, moves = board.copy(), []
    if not tokens and first is not None:
        tokens = [board.san(first)]
    for k, token in enumerate(tokens):
        move = read_move(b, token)
        if move is None and k == 0 and first is not None:   # the line starts with the opponent's reply
            b.push(first)
            moves.append(first)
            move = read_move(b, token)
        if move is None:
            so_far = board.variation_san(moves) if moves else "the current position"
            return None, f"illegal line: {token} is not a legal move after {so_far}"
        b.push(move)
        moves.append(move)
    return b, moves

def find_pieces(board, text, me, default_enemy=True, default_type=None):
    """The squares a target like 'black queen', 'knight on f6', 'my rook' or 'e5' names (the enemy's piece unless said)."""
    words = (text or "").lower()
    color = (chess.WHITE if re.search(r"\bwhite\b", words) else chess.BLACK if re.search(r"\bblack\b", words)
             else me if re.search(r"\b(my|mine|own)\b", words) else (not me) if re.search(r"\b(their|enemy|opponent|opponent's|his|its)\b", words)
             else None)
    kind = next((t for name, t in PIECES.items() if re.search(rf"\b{name}s?\b", words)), default_type)
    squares = [chess.parse_square(s) for s in memory.SQUARE.findall(words)]
    if squares:
        return [sq for sq in squares if board.piece_at(sq) and (kind is None or board.piece_type_at(sq) == kind)
                and (color is None or board.color_at(sq) == color)]
    if kind is None:
        return []
    if color is None:
        color = (not me) if default_enemy else me
    return list(board.pieces(kind, color))

# --- claims: checking (code, never Claude) ---------------------------------------------------------------------------

def balance(board, me):
    return sum(VALUES[p.piece_type] * (1 if p.color == me else -1) for p in board.piece_map().values())

def settle(analyst, board, me):
    """Play the engine's best reply if the line ended on my move, then the engine's captures, so a recapture counts."""
    b, played = board.copy(), []
    for k in range(SETTLE_PLIES):
        if b.is_game_over():
            break
        pv = analyst.lines(b, 1)[0][1]
        if not pv or not (b.is_capture(pv[0]) or (k == 0 and b.turn != me)):
            break
        played.append(pv[0])
        b.push(pv[0])
    return b, (board.variation_san(played) if played else "")

def number(text):
    m = re.search(r"-?\d+(?:\.\d+)?", text or "")
    return float(m.group(0)) if m else None

def describe(board, sq):
    return f"the {chess.piece_name(board.piece_type_at(sq))} on {chess.square_name(sq)}"

def check_claim(analyst, board, me, claim, my_move=None):
    """One claim -> the claim plus ok (verified or refuted), why, and technical (True when it could not be tested as
    written: an unknown type, an unreadable line or target, rather than a chess error)."""
    out = lambda ok, why, technical=False: dict(claim, ok=bool(ok), why=why, technical=technical)
    kind, arg = claim["expect"], claim.get("arg", "")
    if kind not in CLAIM_TYPES:
        return out(False, f"unknown claim type {kind!r}; use one of: {', '.join(CLAIM_TYPES)}", True)
    final, moves = play_line(board, claim.get("line"), my_move)
    if final is None:
        return out(False, moves, True)
    shown = board.variation_san(moves) if moves else "(no moves)"
    if kind == "material_gain":
        need = number(arg)
        if need is None:
            return out(False, "material_gain needs a number of pawns, e.g. material_gain 3", True)
        end, more = settle(analyst, final, me)
        gain = balance(end, me) - balance(board, me)
        tail = f", then {more}" if more else ""
        return out(gain >= need, f"after {shown}{tail} my material is {gain:+d} (claimed at least +{need:g})")
    if kind in ("piece_attacked", "queen_attacked", "piece_undefended"):
        targets = find_pieces(final, arg, me, default_type=chess.QUEEN if kind == "queen_attacked" else None)
        if not targets:
            return out(False, f"no piece matching {arg or 'the target'!r} stands on the board after {shown}", True)
        if kind == "piece_undefended":
            loose = [sq for sq in targets if not final.attackers(final.color_at(sq), sq)]
            return out(loose, f"after {shown} {describe(final, (loose or targets)[0])} "
                              + ("has no defender" if loose else f"is defended {len(final.attackers(final.color_at(targets[0]), targets[0]))} time(s)"))
        hit = [sq for sq in targets if final.attackers(not final.color_at(sq), sq)]
        if hit:
            by = ", ".join(describe(final, a) for a in final.attackers(not final.color_at(hit[0]), hit[0]))
            return out(True, f"after {shown} {describe(final, hit[0])} is attacked by {by}")
        return out(False, f"after {shown} {describe(final, targets[0])} is not attacked by anything")
    if kind in ("check", "mate"):
        if final.turn == me:
            return out(False, f"after {shown} it is my move, so I am not giving {kind}")
        ok = final.is_checkmate() if kind == "mate" else final.is_check()
        return out(ok, f"after {shown} the enemy king is {'' if ok else 'not '}{'checkmated' if kind == 'mate' else 'in check'}")
    if kind == "threat_mate":
        b = final.copy()
        if b.is_checkmate() and b.turn != me:
            return out(True, f"after {shown} it is already mate")
        if b.turn != me and not b.is_check():
            b.push(chess.Move.null())   # the threat: what I do if the opponent does nothing about it
        cp = analyst.lines(b, 1)[0][0]
        mine = cp if b.turn == me else -cp
        ok = mine >= review.MATE_CP - (MATE_IN if b.turn == me else MATE_IN + 1)
        return out(ok, f"after {shown} the engine {'finds' if ok else 'finds no'} forced mate in {MATE_IN} or fewer for me")
    if kind == "win_at_least":
        need = number(arg)
        if need is None:
            return out(False, "win_at_least needs a win%, e.g. win_at_least 60", True)
        got = my_win(analyst, final, me)
        return out(got >= need, f"after {shown} the engine gives me win% {got} (claimed at least {need:g})")
    if kind == "opponent_best_reply":
        if final.turn == me:
            return out(False, f"after {shown} it is my move, not the opponent's; end the line on my move", True)
        want = read_move(final, arg.split()[0]) if arg.split() else None
        if want is None:
            return out(False, f"{arg or '(nothing)'} is not a legal reply after {shown}", not arg)
        top = top_moves(analyst, final, 3)
        if not top:
            return out(False, f"after {shown} the game is over")
        k = next((n for n, t in enumerate(top) if t["uci"] == want.uci()), None)
        if k == 0:
            return out(True, f"after {shown} the engine's best reply is {top[0]['san']}")
        if k is not None and top[k]["win"] >= top[0]["win"] - NEAR_BEST:
            return out(True, f"after {shown} {top[k]['san']} is one of the engine's equally good replies (best {top[0]['san']})")
        return out(False, f"after {shown} the engine's best reply is {top[0]['san']} ({top[0]['line']}), not {final.san(want)}")
    if kind == "stops_threat":
        if final.turn == me:
            return out(False, f"after {shown} it is my move; a stops_threat line is my move only", True)
        if board.is_check():
            return out(False, "I am in check, so the threat cannot be tested by passing", True)
        word = arg.split()[0] if arg.split() else ""
        passed = board.copy()
        passed.push(chess.Move.null())
        threat = read_move(passed, word)
        if threat is None:
            return out(False, f"{word or '(nothing)'} is not a legal move for the opponent now, so it is not a threat", not word)
        base = 100 - my_win(analyst, board, me)   # the opponent's win% with me to move
        name = passed.san(threat)
        passed.push(threat)
        before = round(100 - my_win(analyst, passed, me) - base, 1)
        again = read_move(final, word)
        if again is None:
            ok = before >= THREAT_GAIN
            return out(ok, f"if I pass, {name} gains the opponent {before:+} win%; after {shown} it is no longer possible"
                           + ("" if ok else f" (but it was not a threat: under {THREAT_GAIN})"))
        after_board = final.copy()
        after_board.push(again)
        after = round(100 - my_win(analyst, after_board, me) - base, 1)
        ok = before >= THREAT_GAIN and before - after >= THREAT_GAIN
        return out(ok, f"if I pass, {name} gains the opponent {before:+} win%; after {shown} it gains {after:+}"
                       + ("" if ok else f" (a stopped threat needs {THREAT_GAIN}+ before and {THREAT_GAIN}+ less after)"))
    return out(False, "not checked", True)

def check_claims(analyst, board, me, claims, my_move=None):
    return [check_claim(analyst, board, me, c, my_move) for c in claims]

def show_results(results):
    return "\n".join(f"- {show_claim(r)}: {'VERIFIED' if r['ok'] else 'REFUTED'} - {r['why']}" for r in results) or "- (no claims given)"

def verified(results):
    return [r for r in results if r["ok"]]

def counting(results):
    """The verified claims that can carry a reason: win_at_least alone does not count (a low bar is always true and
    tests nothing about the idea)."""
    return [r for r in results if r["ok"] and r["expect"] != "win_at_least"]

# --- the judge ---------------------------------------------------------------------------------------------------

HINT_LEVELS = {
    1: "the theme, or what is at stake in the position (for example a file, a weak square, a king short of defenders). "
       "Do NOT name any move, and do not name the piece that should move",
    2: "the key piece, or the opponent's threat, if possible as a question (for example 'what does Black threaten after "
       "your move?'). Do NOT name the move",
    3: "the reason the best move works, in plain words (the best moves are shown to the student with this hint)",
}
FALLBACK_HINTS = {1: "Look again at what is at stake: which side's king, which file or which loose piece decides this position?",
                  2: "Before choosing, ask what the opponent threatens after your move, and which of your pieces can do "
                     "something about it."}

def judge_prompt(board, me, san, reason, results, chk, level, best_claims=False, memory_list=None):
    color = "White" if me == chess.WHITE else "Black"
    return (
        "You are a chess coach judging a student's explanation of a move. Judge ONLY from the engine data and the claim "
        "checks below: explain from those lines and do not invent variations. If the engine lines do not show why a move "
        "works, say so.\n\n"
        f"Position (FEN): {board.fen()}\nBoard (uppercase = White, lowercase = Black):\n{board}\n"
        f"The student plays {color} and is to move. This is try {level} of {MAX_TRIES} on this position.\n\n"
        f"STUDENT'S MOVE: {san}\nSTUDENT'S REASON: {reason or '(none given)'}\n"
        f"STUDENT'S CLAIMS, checked by code (python-chess and the engine):\n{show_results(results)}\n\n"
        f"MOVE CHECK: {compared(chk, name_best=True)}\n\n"
        f"ENGINE'S TOP {TOP} MOVES (win% for the student, line):\n{show_top(chk['top'], TOP)}\n\n"
        f"ENGINE LINE AFTER THE STUDENT'S MOVE: {chk['line_after']} (win% {chk['win']})\n\n"
        "Answer in exactly this format:\n"
        "<verdict>good | partly | wrong</verdict>\n"
        "<correct_idea>the real reason the best move(s) work, based on the engine lines</correct_idea>\n"
        "<what_was_wrong>what in the student's reason is wrong or missing, including refuted claims (empty if good)"
        + ("" if level >= MAX_TRIES else "; it is shown to the student, so do not name the engine's better moves here")
        + "</what_was_wrong>\n"
        f"<hint>{HINT_LEVELS[level]}</hint>\n"
        + ("<best_claims>\n1-3 claims for the engine's best move " + chk["best_san"] + ", in the same form as the student's, each on "
           "its own item:\n- line: \"moves from this position in SAN, the best move first\"\n  expect: one of "
           + ", ".join(CLAIM_TYPES) + "\n  target: the piece, number, win% or move the claim needs\n</best_claims>\n" if best_claims else "")
        + ("<covering_entry>the id of the ONE memory entry below whose idea covers why the engine's best move works, or none"
           "</covering_entry>\n" if memory_list is not None else "")
        + "Rules for the verdict. You judge the IDEA, not the wording. Give 'wrong' ONLY when the main idea is wrong - the reason "
          "given for the move does not hold, or a claim the reason depends on is REFUTED - or when the move works for a reason "
          "the student did not see at all. Small errors are 'partly', with a short note in what_was_wrong: an inexact material "
          "count, a side line that differs from the engine's, an overstated evaluation, a refuted secondary claim, a claim "
          "that was malformed or could not be tested. Never reject a move for wording. 'good' = the idea matches what the "
          "engine lines show and nothing needs correcting. A 'good' or 'partly' verdict lets a sound move be played."
        + ("\n\nTHE STUDENT'S MEMORY ENTRIES (for covering_entry):\n" + (memory_list or "(none)") if memory_list is not None else ""))

def scrub(text, sans, keep=()):   # take the engine's move names out of text shown to Claude before hint 3
    for san in sorted(set(sans) - set(keep), key=len, reverse=True):
        core = re.escape(san.rstrip("+#"))
        text = re.sub(rf"(?<![A-Za-z0-9])(?:\d+\.+\s?)?{core}[+#]?(?![A-Za-z0-9])", "[a better move]", text)
    return text

def ask_judge(board, me, san, reason, results, chk, level, best_claims=False, memory_list=None):
    """{verdict, correct_idea, what_was_wrong, hint, best_claims, covering}. Code enforces that no engine move is named
    in what Claude is shown before hint 3. A verified claim is not needed for the verdict (it is needed for a lesson to
    be saved: see lessons()). memory_list (the transfer test): the judge also names the entry that covers the best
    move's idea."""
    prompt = judge_prompt(board, me, san, reason, results, chk, level, best_claims, memory_list)
    reply, verdict = "", ""
    for _ in (1, 2):   # asked again once if the answer has no verdict (or timed out)
        match.log_file(f"[judge] try {level}")
        reply = match.ask_claude(prompt, timeout=JUDGE_TIMEOUT, effort=JUDGE_EFFORT)
        match.log_file(reply)
        verdict = tag(reply, "verdict").lower().strip(" .")
        if verdict in ("good", "partly", "wrong"):
            break
    found = dict(verdict=verdict if verdict in ("good", "partly", "wrong") else "partly", correct_idea=tag(reply, "correct_idea"),
                 what_was_wrong=tag(reply, "what_was_wrong") if verdict else "the judge gave no verdict",
                 hint=tag(reply, "hint"), best_claims=parse_claims(tag(reply, "best_claims")) if best_claims else [],
                 covering=tag(reply, "covering_entry"))
    if level < MAX_TRIES:
        names = [t["san"] for t in chk["top"]]
        for key in ("what_was_wrong", "hint"):
            found[key] = scrub(found[key], names, keep=[san])
        if not found["hint"] or "[a better move]" in found["hint"]:
            found["hint"] = FALLBACK_HINTS[level]
    return found

# --- what Claude is asked -------------------------------------------------------------------------------------------

INSTRUCTIONS = """PUZZLE DRILL (training, from the turning point of your lost game {game}). Find a good move here AND explain why it
is good. The engine checks the move, code checks your claims, and a judge checks the idea of your reasoning against the
engine's lines; the move is played when it is good and your main idea holds (small slips are noted, not punished). In
addition to the format above, add:
<reason>why this move is best: the concrete idea, the threat it makes or stops, and the opponent's best reply and what
happens then</reason>
<claims>
- line: "exd6 Nxc6"            # moves in SAN from the CURRENT position, your move first
  expect: queen_attacked       # one claim type from the list below
  target: black queen          # what the claim needs: a piece, a number, a win% or a move
</claims>
Give 1-3 claims that make your reason testable. A lesson is only kept in memory when at least one claim OTHER than
win_at_least turns out true (a win% bar alone shows nothing about the idea). Claim types:
- material_gain N              after the line (and the recaptures) my material is up by at least N pawns
- piece_attacked <piece>       after the line that piece is attacked ("black knight", "rook on d8"); also queen_attacked
- piece_undefended <piece>     after the line that piece has no defender
- check | mate                 the line ends with my check / my mate
- threat_mate                  after the line I threaten a forced mate in 3 or fewer
- win_at_least P               after the line the engine gives me at least P win%
- opponent_best_reply SAN      after the line (ending on my move) the engine's best reply is SAN
- stops_threat SAN             the opponent's move SAN would be strong if I passed, and is not after my move (line: my move only)
The reason and the claims may take 200 extra tokens."""

def feedback(k, san, reason, results, chk, judged):
    """What Claude sees before its next try on the same position (no engine move is named for its own choice)."""
    return (f"\n\nTRY {k} WAS NOT ACCEPTED. Same position, try again (try {k + 1} of {MAX_TRIES}).\n"
            f"Your move: {san}\nYour reason: {reason or '(none)'}\n"
            f"{'THE PUNISHMENT' if not chk['passed'] else 'THE ENGINE LINE AFTER YOUR MOVE'}: {chk['punishment']}\n"
            f"HOW IT COMPARED: {compared(chk)}\n"
            f"YOUR CLAIMS, checked by code:\n{show_results(results)}\n"
            f"WHAT WAS WRONG (judge, verdict {judged['verdict']}): {judged['what_was_wrong'] or '-'}\n"
            f"HINT {k}: {judged['hint']}\n"
            + ("The move itself was good enough: the idea behind it was wrong. You may keep the move if you can now give the "
               "reason it really works.\n" if chk["passed"] else "Choose a different move.\n"))

def reveal_text(chk, judged, best_results):
    return ("\n\nTHREE TRIES WERE NOT ACCEPTED. THE ANSWER (hint 3):\n"
            f"The engine's top {SHOWN} moves here (win% for you, line):\n{show_top(chk['top'])}\n"
            f"The best move is {chk['best_san']}.\nWhy (judge, from the engine lines): {judged['correct_idea'] or '-'}\n"
            "Claims for it that the code verified:\n" + (show_results(verified(best_results)) if verified(best_results) else "- (none verified)")
            + f"\n\nNow write, in your own words, why {chk['best_san']} is best: answer with <move>{chk['best_san']}</move>, "
              "<reason>...</reason> and <claims>...</claims> as before. It will be played.")

# --- the puzzle file ---------------------------------------------------------------------------------------------

def label(drill):
    return f"drill_{drill['game']}_{drill['move']}_puzzle"

def rows_path(drill):
    return match.games_file(f"puzzle_{drill['game']}_{drill['move']}.jsonl")

def load_rows(drill):   # this round's rows
    p = rows_path(drill)
    rows = [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()] if os.path.exists(p) else []
    return [r for r in rows if r.get("round", 1) == drill.get("round", 1)]

def write_row(drill, row):
    with open(rows_path(drill), "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")

def tally(rows):
    """The drill's counters from its puzzle rows (so a resumed drill counts exactly what is on file)."""
    rows = [r for r in rows if not r.get("mini")]   # the re-drill's mini puzzles are counted with their transfer cycle
    tries = [r for r in rows if r["kind"] == "try"]
    done = [r for r in rows if r["kind"] in ("try", "reveal") and (r.get("accepted") or r.get("revealed"))]
    hints = {level: sum(1 for r in tries if not r["accepted"] and r["try"] == level) for level in (1, 2, 3)}
    checked = [c for r in rows if r["kind"] in ("try", "reveal") for c in r.get("claim_results") or []]
    return dict(steps=len(done), correct_moves=sum(1 for r in done if r.get("accepted")),
                revealed_moves=sum(1 for r in done if r.get("revealed")),
                first_try_correct=sum(1 for r in done if r.get("accepted") and r["try"] == 1), hints_used=hints,
                claims_verified=sum(1 for c in checked if c["ok"]), claims_refuted=sum(1 for c in checked if not c["ok"]))

def progress_line(drill):   # "puzzle: step 7, correct 5/20, revealed 1"; a set drill: "puzzle: position 3/4, correct 2, revealed 1"
    if drill.get("format") == "set":
        return (f"puzzle: position {drill.get('steps', 0)}/{len(drill.get('positions') or [])}, correct {drill.get('correct_moves', 0)}, "
                f"revealed {drill.get('revealed_moves', 0)}")
    return (f"puzzle: step {drill.get('steps', 0)}, correct {drill.get('correct_moves', 0)}/{MAX_CORRECT_MOVES}, "
            f"revealed {drill.get('revealed_moves', 0)}")

# --- one puzzle step ------------------------------------------------------------------------------------------------

def ask_move(prompt, board, effort, tries=3):
    """Claude's reply with a legal <move> (asked again like in a game), or (None, reply)."""
    legal = [board.san(m) for m in board.legal_moves]
    reply = ""
    for _ in range(tries):
        reply = match.ask_claude(prompt, effort=effort)
        match.log(reply)
        san = gameboard.reply_move(reply, legal)
        if san:
            return san, reply
        prompt += ("\n\nYour previous answer took too long. Think briefly and answer quickly." if reply == match.TIMED_OUT
                   else "\n\nYour answer had no legal move in <move></move>. Pick one from the legal moves list.")
    return None, reply

def with_priority(retriever, packed, priority, sig):
    """The packed entries with the given ids first (the entries a failed test just reworded), inside the same budget."""
    first = [l for x in priority for l in retriever.leaves if l["id"] == x and sig["phase"] in l["phase"]]
    budget, used, out = retriever.policy["budgets"][sig["phase"]], 0, []
    for leaf in first + [l for l in packed if l["id"] not in set(priority)]:
        if used + leaf["cost_tokens"] <= budget or leaf in first:
            out.append(leaf)
            used += leaf["cost_tokens"]
    return out

def veto_checked(board, san, reply, mem, analyst=None, name_right=True):
    """The refuted-move veto on a puzzle or test answer. Returns (move, reply to read the reason and claims from, log
    fields, the refuted moves here). With an engine at hand a changed move is rated: veto_better = it scores higher."""
    bad = guard.refuted(mem, board)
    v = guard.veto(board, san, bad, name_right=name_right, extra="\nIf you change the move, also give <reason> and <claims> for the new move.")
    fields = guard.veto_fields(v)
    if v["changed"]:
        if analyst is not None:
            fields["veto_better"] = check_move(analyst, board, board.parse_san(v["final"]))["win"] > check_move(analyst, board, board.parse_san(san))["win"]
        return v["final"], (v["reply"] if tag(v["reply"], "reason") else reply), fields, bad
    return san, reply, fields, bad

def safety_checked(board, san, reply, avoid=()):
    """The safety check on a puzzle or test answer. Returns (move, reply to read the reason and claims from, log fields).
    If the check changes the move, the reason and claims come from the follow-up (which is asked for them)."""
    if not match.SAFETY_CHECK:
        return san, reply, {}
    checked = safety.check(board, san, extra="\nIf you change the move, also give <reason> and <claims> for the new move.", avoid=tuple(avoid))
    fields = dict(first_move=checked["first"], safety_changed=checked["changed"], safety_forcing=checked["forcing"],
                  safety_asked=checked["asked"], safety_danger=checked["danger"])
    if checked["changed"]:
        return checked["final"], (checked["reply"] if tag(checked["reply"], "reason") else reply), fields
    return san, reply, fields

def step(drill, board, gb, analyst, rows, last_note="", should_stop=lambda: False, extra=None, priority=()):
    """One puzzle step on the position in board: up to MAX_TRIES tries, then the reveal. Returns (move, row) for the
    move to play; every try is written to the puzzle file as it happens. extra: fields added to every row (the mini
    puzzles of a re-drill); priority: entry ids shown first in the knowledge."""
    me, ply = board.turn, len(board.move_stack) + 1
    sig = features.signature(board, me)
    gb.note_phase(board, sig)
    packed, similar = gb.knowledge(board, sig)
    shown = with_priority(gb.retriever, packed["packed"], priority, sig) if priority else packed["packed"]
    slot = packed.get("slot") or []
    base = gb.prompt(board, sig, shown, similar, slot) + "\n\n" + INSTRUCTIONS.format(game=drill["game"]) + last_note
    effort = gameboard.EFFORT[sig["phase"]]
    common = dict(round=drill.get("round", 1), ply=ply, move_number=board.fullmove_number, fen=board.fen(), phase=sig["phase"],
                  retrieved=[l["id"] for l in shown], examples=examples.label(similar), **(extra or {}))
    earlier = [r for r in rows if r["kind"] == "try" and r["ply"] == ply and r["fen"] == board.fen()
               and r.get("mini") == (extra or {}).get("mini")]
    note = earlier[-1]["feedback"] if earlier else ""
    last = earlier[-1] if earlier else None
    for k in range(len(earlier) + 1, MAX_TRIES + 1):
        if should_stop():
            raise match.StopRequested(f"games/STOP found at puzzle move {board.fullmove_number}")
        match.log(f"\n--- Puzzle move {board.fullmove_number}, try {k} ({sig['phase']}, effort {effort}) ---")
        san, reply = ask_move(base + note, board, effort)
        if san is None:   # no legal move in three answers: a failed try with nothing to check
            row = dict(common, kind="try", **{"try": k}, move=None, reason="", claims=[], claim_results=[], move_pass=False, rank=None,
                       win=None, best_move=None, best_win=None, punishment="", verdict="wrong", correct_idea="", what_was_wrong="no legal move",
                       hint=FALLBACK_HINTS.get(k, ""), hint_level=k, accepted=False, revealed=False, top3=None,
                       feedback=f"\n\nTRY {k} WAS NOT ACCEPTED: your answer had no legal move in <move></move>.")
            rows.append(row); write_row(drill, row)
            note = row["feedback"]
            continue
        lesson = guard.checks(board, reply, [x for x in slot if x in common["retrieved"]], san, analyst, packed.get("trigger_code"))
        # the veto names the refutation only: the move that worked stays with the hints and the reveal
        san, reply, vetoed, bad = veto_checked(board, san, reply, gb.retriever.memory, analyst, name_right=False) if gb.memory_on else (san, reply, {}, {})
        san, reply, checked = safety_checked(board, san, reply, avoid=bad)
        checked = dict(checked, lesson_checks=lesson, **vetoed)
        move = board.parse_san(san)
        reason, claims = tag(reply, "reason"), parse_claims(tag(reply, "claims"))
        chk = check_move(analyst, board, move)
        results = check_claims(analyst, board, me, claims, move)
        judged = ask_judge(board, me, san, reason, results, chk, k, best_claims=(k == MAX_TRIES))
        accepted = chk["passed"] and judged["verdict"] in OK_VERDICTS   # only a wrong idea rejects a move that passes
        row = dict(common, kind="try", **{"try": k}, move=san, reason=reason, claims=claims, claim_results=results,
                   move_pass=chk["passed"], rank=chk["rank"], win=chk["win"], best_move=chk["best_san"], best_win=chk["best_win"],
                   punishment=chk["punishment"], verdict=judged["verdict"], correct_idea=judged["correct_idea"],
                   what_was_wrong=judged["what_was_wrong"], hint=None if accepted else judged["hint"], hint_level=None if accepted else k,
                   accepted=accepted, revealed=False, top3=chk["top"][:SHOWN] if accepted or k == MAX_TRIES else None,
                   best_claims=judged["best_claims"], feedback="" if accepted else feedback(k, san, reason, results, chk, judged),
                   **checked)
        rows.append(row); write_row(drill, row)
        match.log(f">> puzzle try {k}: {san} - {'ACCEPTED' if accepted else 'not accepted'} "
                  f"(move {'passes' if chk['passed'] else 'fails'}: {'rank ' + str(chk['rank']) if chk['rank'] else 'not in top ' + str(TOP)}, "
                  f"win% {chk['win']} vs {chk['best_win']}; claims {len(verified(results))}/{len(results)} verified; judge: {judged['verdict']})")
        if accepted:
            gb.update(board, gameboard.parse_reply(reply))
            gb.save_state()
            return move, row
        note, last = row["feedback"], row
    return reveal(drill, board, gb, analyst, rows, base, common, last, effort)

def reveal(drill, board, gb, analyst, rows, base, common, last, effort):
    """After MAX_TRIES failures: show the top 3, the best move and the engine-backed reason; Claude restates it in its
    own words (checked once); the best move is played and the step is recorded as revealed."""
    me = board.turn
    top = top_moves(analyst, board)
    best = board.parse_uci(top[0]["uci"]) if top else next(iter(board.legal_moves))
    chk = check_move(analyst, board, best)
    judged = dict(correct_idea=(last or {}).get("correct_idea", ""))
    best_results = check_claims(analyst, board, me, (last or {}).get("best_claims") or [], best)
    text = reveal_text(chk, judged, best_results)
    match.log(f"\n--- Puzzle move {board.fullmove_number}: REVEAL, best {chk['san']} ---")
    san, reply = ask_move(base + text, board, effort, tries=1)
    reason, claims = tag(reply, "reason"), parse_claims(tag(reply, "claims"))
    results = check_claims(analyst, board, me, claims, best)
    restated = ask_judge(board, me, chk["san"], reason, results, chk, MAX_TRIES)
    row = dict(common, kind="reveal", **{"try": MAX_TRIES + 1}, move=chk["san"], restated_move=san, reason=reason, claims=claims,
               claim_results=results, best_claim_results=best_results, move_pass=True, rank=1, win=chk["win"], best_move=chk["san"],
               best_win=chk["best_win"], punishment="", verdict=restated["verdict"], correct_idea=judged["correct_idea"] or restated["correct_idea"],
               what_was_wrong=restated["what_was_wrong"], hint=text, hint_level=3, accepted=False, revealed=True, top3=chk["top"][:SHOWN],
               feedback="")
    rows.append(row); write_row(drill, row)
    match.log(f">> puzzle reveal: {chk['san']} is played (restated reason: {restated['verdict']}, "
              f"claims {len(verified(results))}/{len(results)} verified)")
    gb.update(board, gameboard.parse_reply(reply))
    gb.save_state()
    return best, row

def after_note(row):
    """Shown with the next position: how close the alternatives were on the move just played and, when the move was
    accepted with a 'partly', the judge's correction - Claude is not asked again, but it still sees what was off."""
    how = "was accepted" if row.get("accepted") else "was revealed after three tries"
    note = (f"\nNOTE ON YOUR LAST REASON (the move was right; this detail was not): {row['what_was_wrong']}"
            if row.get("accepted") and row.get("verdict") == "partly" and row.get("what_was_wrong") else "")
    return (f"\n\nYOUR LAST PUZZLE MOVE {row['move']} {how}. The engine's top {SHOWN} moves there (win%, line):\n"
            + show_top(row.get("top3") or []) + note)

# --- the whole puzzle -------------------------------------------------------------------------------------------------

def play(drill, analyst, should_stop=lambda: False, on_step=lambda drill: None):
    """Play the puzzle from where its files stand (a new one starts at the drill position). Returns (result, why):
    the game result ('1-0', '0-1', '1/2-1/2') or '*' with why = 'cap' / 'steps' when a limit ended it.
    The caller has pointed match.GAMES_DIR at the drills folder and match.CLAUDE_COLOR at the drill's colour."""
    name, me = label(drill), match.CLAUDE_COLOR
    board = chess.Board(drill["fen"])
    earlier = match.unfinished_moves(name)
    for move in earlier:
        board.push(move)
    rows = [r for r in load_rows(drill) if not r.get("mini")]
    gb = gameboard.GameBoard(name, me, resume=bool(earlier))
    match.log(f"===== Puzzle {name} - {match.players()}" + (f" - resumed after {len(earlier)} half-moves" if earlier else "") + " =====")
    if not earlier:
        match.save_pgn(name, board)
    done = [r for r in rows if r.get("accepted") or r.get("revealed")]
    note = after_note(done[-1]) if done else ""
    result, why = None, None
    while True:
        drill.update(tally(rows))
        on_step(drill)
        if board.is_game_over():
            result, why = board.result(), "game over"
            break
        if should_stop():
            raise match.StopRequested(f"games/STOP found at puzzle move {board.fullmove_number}")
        if board.turn != me:
            move = analyst.reply(board)
            match.log(f">> Stockfish plays {board.san(move)}")
            board.push(move)
            match.save_pgn(name, board)
            continue
        if drill["correct_moves"] >= MAX_CORRECT_MOVES:
            result, why = "*", "cap"
            break
        if drill["steps"] >= MAX_STEPS:
            result, why = "*", "steps"
            break
        move, row = step(drill, board, gb, analyst, rows, note, should_stop)
        match.log(f">> Claude plays {board.san(move)}" + (" (revealed)" if row.get("revealed") else ""))
        board.push(move)
        match.save_pgn(name, board)
        note = after_note(row)
    reasons = {"cap": f"stopped after {MAX_CORRECT_MOVES} correct moves", "steps": f"stopped after {MAX_STEPS} puzzle steps"}
    match.save_pgn(name, board, result, reasons.get(why))
    match.log(f"\nPuzzle result: {result}" + (f" ({reasons[why]})" if why in reasons else "") + f" - {progress_line(drill)}")
    return result, why

def play_set(drill, analyst, should_stop=lambda: False, on_step=lambda drill: None):
    """A narrow drill: drill['positions'] (the turning point and a few positions with the same idea), each worked as
    ONE puzzle step - hints and reveal as always, no continuation. Positions already finished in the puzzle file are
    skipped, so a stopped drill continues. The caller has pointed match.GAMES_DIR at the drills folder."""
    color = match.CLAUDE_COLOR
    match.log(f"===== Puzzle set {label(drill)}: {len(drill['positions'])} positions =====")
    try:
        for pos in drill["positions"]:
            rows = [r for r in load_rows(drill) if not r.get("mini")]
            drill.update(tally(rows))
            on_step(drill)
            mine = [r for r in rows if r.get("set") == pos["n"]]
            if any(r.get("accepted") or r.get("revealed") for r in mine):
                continue
            board = chess.Board(pos["fen"])
            match.CLAUDE_COLOR = board.turn
            gb = gameboard.GameBoard(label(drill), board.turn)
            match.log(f"\n--- Set position {pos['n']} of {len(drill['positions'])} ({pos['source']}: {pos['how']}) ---")
            step(drill, board, gb, analyst, mine, "", should_stop, extra=dict(set=pos["n"], source=pos["source"]))
    finally:
        match.CLAUDE_COLOR = color
    drill.update(tally([r for r in load_rows(drill) if not r.get("mini")]))
    on_step(drill)
    match.log(f"\nPuzzle set done - {progress_line(drill)}")
    return "*", "set"

# --- lessons ---------------------------------------------------------------------------------------------------------

def lessons(rows):
    """One lesson per position where Claude was wrong or needed a hint: what it tried, the refutations, the idea that
    was right. verified = the reason finally given has at least one claim the code verified (only those may be saved)."""
    found = []
    rows = [r for r in rows if not r.get("mini")]
    for ply, fen in sorted({(r["ply"], r["fen"]) for r in rows if r["kind"] in ("try", "reveal")}):   # a set drill: every position is ply 1
        here = [r for r in rows if r["ply"] == ply and r["fen"] == fen]
        tries = [r for r in here if r["kind"] == "try"]
        end = next((r for r in here if r.get("accepted") or r.get("revealed")), None)
        failed = [r for r in tries if not r["accepted"]]
        if not failed or end is None:
            continue
        proof = counting(end.get("claim_results") or []) + (counting(end.get("best_claim_results") or []) if end.get("revealed") else [])
        found.append(dict(
            ply=ply, move_number=end["move_number"], fen=end["fen"], phase=end["phase"], set=end.get("set"),
            tried=[dict(move=r["move"], verdict=r["verdict"], what_was_wrong=r["what_was_wrong"], punishment=r["punishment"],
                        compared=("rank %s" % r["rank"] if r["rank"] else f"not in top {TOP}") + f", win% {r['win']} vs best {r['best_win']}",
                        claims=[f"{show_claim(c)}: {'verified' if c['ok'] else 'refuted'} - {c['why']}" for c in r.get("claim_results") or []])
                   for r in failed],
            answer=end["move"], how="revealed" if end.get("revealed") else f"found on try {end['try']}",
            correct_idea=end.get("correct_idea") or (failed[-1].get("correct_idea") if failed else ""),
            top3=[f"{t['san']} (win% {t['win']}): {t['line']}" for t in end.get("top3") or []],
            verified_claims=[f"{show_claim(c)} - {c['why']}" for c in proof], verified=bool(proof)))
    return found
