"""Lessons at the moment of the move. Two checks that make a stored lesson hard to pass over:
(1) the LESSON CHECK: for every entry that holds a reserved place in the prompt (retrieval's match slot - an entry
learned from this position or one like it), Claude writes one line before its move: is the trigger present, what does
the lesson suggest here, and does it follow it. It may overrule the lesson, but only with a concrete line; code reads
that line (legal? and, where an engine is at hand, does it really leave me worse than the move chosen?) and records
one outcome per entry. A missing or unreadable check never blocks the move.
(2) the REFUTED-MOVE VETO: if the move Claude chose is one that was already refuted in this very position, or in a
stored example's position that is at least VETO_SIMILARITY similar where the move is legal here too, it is sent back
ONCE with the refutation and the move that worked there. The safety check may never switch to such a move."""
import glob, json, os, re
import chess
import examples, match, memory, neighbours

LESSON_CHECK = False         # the mandatory LESSON CHECK section of the move prompt; off: nothing is asked and no outcome is recorded
MAX_CHECKS = 2               # lesson checks asked for in one prompt (the reserved places)
MIN_LINE = 2                 # plies a line must have to count as a concrete line (a move and the reply)
VETO_SIMILARITY = 0.8        # a stored example's position this similar carries its refuted moves over
REFUTED_LOSS = 5             # win% a recorded move must have lost against the best to count as refuted
ARCHIVES = ("games_skill10",)
OUTCOMES = ("followed", "rejected_with_line", "rejected_line_refuted", "rejected_no_line", "trigger_denied", "missing")
CHECK = re.compile(r"<lesson_check\s+id\s*=\s*[\"']?([A-Z]{1,2}\d{2,3})[\"']?\s*>(.*?)</lesson_check>", re.S | re.I)
SPLIT = {"followed": "followed_wrong", "rejected_with_line": "rejected", "rejected_line_refuted": "rejected",
         "rejected_no_line": "rejected", "trigger_denied": "trigger_misread", "missing": "ignored"}   # for a failed test position

# --- the lesson check ---------------------------------------------------------------------------------------------------

def request(ids):
    """The prompt section asking for one <lesson_check> line per reserved entry ('' when there is none)."""
    ids = list(ids or [])[:MAX_CHECKS]
    if not ids or not LESSON_CHECK:
        return ""
    return ("\n\nLESSON CHECK - required, BEFORE <move>. " + ", ".join(ids) + (" was" if len(ids) == 1 else " were")
            + " learned from this position or one like it. One line for each:\n"
            + "\n".join(f'<lesson_check id="{x}">trigger present: yes/no | what it suggests here: SAN or idea | '
                        "follow: yes, or no because CONCRETE LINE</lesson_check>" for x in ids)
            + "\nOverrule a lesson only with a concrete line: SAN moves from this position, starting with the lesson's move, "
              "that show why it fails here.")

def parse(reply):
    """{id: {trigger, suggests, follow, because}} for every <lesson_check> in the reply; a field code cannot read is None."""
    found = {}
    for entry_id, body in CHECK.findall(reply or ""):
        yes_no = lambda m: None if not m else m.group(1).lower() == "yes"
        follow = re.search(r"follow\s*:\s*(yes|no)\b(.*)", body, re.S | re.I)
        suggests = re.search(r"suggests[^:|]*:\s*([^|]*)", body, re.I)
        found[entry_id.upper()] = dict(trigger=yes_no(re.search(r"trigger[^:|]*:\s*(yes|no)\b", body, re.I)),
                                       suggests=suggests.group(1).strip() if suggests else "", follow=yes_no(follow),
                                       because=re.sub(r"^\W*because\b\W*", "", follow.group(2).strip(), flags=re.I) if follow else "")
    return found

def read_line(board, text):
    """The first run of legal moves in a text ('Bd1 Qxa2 and the pawn is gone' -> [Bd1, Qxa2]): (board after it, moves)."""
    import puzzle
    tokens = re.sub(r"\d+\s*\.+", " ", (text or "").replace("…", "...")).replace("...", " ").split()
    b, moves = board.copy(), []
    for token in tokens:
        move = puzzle.read_move(b, token.strip(".:")) if re.search(r"[a-h1-8O0]", token) else None
        if move is None:
            if moves:
                break
            continue
        b.push(move)
        moves.append(move)
    return b, moves

def outcome(board, check, chosen, analyst=None):
    """One of OUTCOMES for a parsed check, with the line read and why. A 'no' needs a concrete line; with an engine the
    line must leave me worse than the move chosen, otherwise the rejection is refuted."""
    out = lambda name, why="", line="": dict(outcome=name, line=line, verified=None, why=why)
    if check is None:
        return out("missing", "no lesson_check line for this entry")
    if check["trigger"] is False:
        return out("trigger_denied")
    if check["follow"] is True:
        return out("followed")
    if check["follow"] is None:
        return out("missing", "the line does not say follow: yes or no")
    after, moves = read_line(board, check["because"])
    line = board.variation_san(moves) if moves else ""
    if len(moves) < MIN_LINE:
        return out("rejected_no_line", "no concrete line of legal moves given", line)
    if analyst is None or board.san(moves[0]) == chosen:   # nothing to compare the line with: taken as given
        return out("rejected_with_line", "legal line; not checked with the engine", line)
    import puzzle
    me = board.turn
    played = board.copy()
    played.push_san(chosen)
    line_win, chosen_win = puzzle.my_win(analyst, after, me), puzzle.my_win(analyst, played, me)
    holds = line_win < chosen_win
    return dict(outcome="rejected_with_line" if holds else "rejected_line_refuted", line=line, verified=holds,
                why=f"after {line} the engine gives me win% {line_win}; after {chosen} win% {chosen_win}")

def checks(board, reply, ids, chosen, analyst=None, code=None):
    """[{id, outcome, trigger, suggests, follow, line, verified, why}] for the reserved entries of a move, logged.
    code: {id: the value of the entry's trigger_code here} - stored next to Claude's own trigger answer."""
    found, rows = parse(reply), []
    if not LESSON_CHECK:   # nothing was asked: no outcome, not even "missing"
        return rows
    for x in list(ids or [])[:MAX_CHECKS]:
        c = found.get(x)
        row = dict(id=x, trigger=c and c["trigger"], suggests=(c or {}).get("suggests", ""), follow=c and c["follow"],
                   **outcome(board, c, chosen, analyst))
        if code and x in code:
            row["code"] = code[x]
        rows.append(row)
        match.log_file(f"[lesson] {x}: {row['outcome']}" + (f" [trigger_code {row['code']}]" if "code" in row else "") + (f" - {row['line']}" if row["line"] else "") + (f" ({row['why']})" if row["why"] else ""))
    return rows

def not_applied_kind(row):
    """How a 'not_applied' test failure happened, from the lesson check of the covering entry: ignored (no check, or
    the entry had no reserved place), rejected (overruled with or without a line), trigger_misread (said the trigger
    was absent), followed_wrong (said it followed the lesson and still failed)."""
    c = next((c for c in row.get("lesson_checks") or [] if c["id"] == row.get("covering_entry")), None)
    return SPLIT[c["outcome"]] if c else "ignored"

# --- the refuted-move veto ------------------------------------------------------------------------------------------------

_recorded = {}

def fen_key(fen):
    return " ".join(fen.split()[:4])

def recorded_failures(games_dir=None):
    """{position: {san: {win, best, best_win, line}}}: every move the run's files show failing in a position - a
    reviewed game move, a puzzle try or a test answer at least REFUTED_LOSS win% below the best - unless the same
    move also passed there. This run and the archived ones; read again only when a file grows or is added."""
    games_dir = os.path.abspath(games_dir or match.GAMES_DIR)
    if os.path.basename(games_dir) == "drills":   # the drills play with GAMES_DIR set to their own folder
        games_dir = os.path.dirname(games_dir)
    folders = [games_dir] + [os.path.join(os.path.dirname(games_dir), a) for a in ARCHIVES]
    files = sorted(f for d in folders for pattern in ("review_*.jsonl", os.path.join("drills", "review_*.jsonl"),
                   os.path.join("drills", "puzzle_*.jsonl"), os.path.join("drills", "transfer_*.jsonl")) for f in glob.glob(os.path.join(d, pattern)))
    key = (games_dir, len(files), sum(os.path.getsize(f) for f in files))
    if key not in _recorded:
        failed, fine = {}, set()
        def note(fen, san, win, best, best_win, line):
            if not (fen and san) or win is None or best_win is None:
                return
            if best_win - win >= REFUTED_LOSS and san != best:
                failed.setdefault(fen_key(fen), {}).setdefault(san, dict(win=win, best=best, best_win=best_win, line=line or ""))
            else:
                fine.add((fen_key(fen), san))
        for f in files:
            try:
                rows = [json.loads(l) for l in open(f, encoding="utf-8") if l.strip()]
            except (OSError, ValueError):
                continue
            for r in rows:
                if os.path.basename(f).startswith("review_"):
                    if r.get("player") == "Claude":
                        note(r.get("fen_before"), r.get("san"), r.get("win_after"), r.get("best_san"), r.get("win_before"), r.get("line_after"))
                elif r.get("kind") != "reveal":
                    note(r.get("fen"), r.get("move"), r.get("win"), r.get("best_move"), r.get("best_win"),
                         (r.get("punishment") or "").split(": win%")[0].removeprefix("after "))
        _recorded.clear()
        _recorded[key] = {pos: {san: v for san, v in moves.items() if (pos, san) not in fine} for pos, moves in failed.items()}
    return _recorded[key]

def refuted(mem, board, games_dir=None):
    """{san: hit} for every legal move that a stored example refutes here: the example's own failed move and the other
    moves the files show failing in the example's position, when that position is this one or VETO_SIMILARITY similar
    (same phase and side to move). hit = {entry, game, move, score, exact, right, line, win, right_win, reason}; an
    exact position wins over a similar one."""
    here, recorded, found = examples.describe(board.fen()), recorded_failures(games_dir), {}
    for e in memory.entries(mem):
        for ex in e.get("examples") or []:
            if not examples.usable(ex) or not ex.get("fen") or ex.get("phase") != here["phase"] or ex.get("mover") != here["mover"]:
                continue
            exact = examples.same_position(ex["fen"], board.fen())
            score = 1.0 if exact else examples.likeness(here, ex)
            if score < neighbours.threshold(VETO_SIMILARITY):
                continue
            bad = {}
            if ex.get("played") and ex.get("right") and ex["played"] != ex["right"]:
                bad[ex["played"]] = dict(win=ex.get("played_win"), best=ex["right"], best_win=ex.get("right_win"),
                                         line=(ex.get("punishment") or "").removeprefix("after "))
            for san, v in (recorded.get(fen_key(ex["fen"])) or {}).items():
                bad.setdefault(san, v)
            for san, v in bad.items():
                if san == ex.get("right") or (san in found and found[san]["score"] >= score):
                    continue
                try:
                    board.parse_san(san)
                except ValueError:
                    continue
                found[san] = dict(entry=e["id"], game=ex.get("game"), move=ex.get("move"), score=score, exact=exact,
                                  right=ex.get("right") or v.get("best"), line=v.get("line") or "", win=v.get("win"),
                                  right_win=v.get("best_win"), reason=(ex.get("reason") or ex.get("note") or "").strip())
    return found

def veto_prompt(board, san, hit, name_right=True, extra="", others=None):
    """others: {san: hit} for the other moves recorded as refuted here - all are listed, so the answer cannot be one of them unnoticed."""
    where = "In this very position" if hit["exact"] else f"In a similar position from your own games (similarity {hit['score']})"
    line = f": {hit['line']}" if hit["line"] else ""
    drop = f" (win% fell to {hit['win']})" if hit.get("win") is not None else ""
    worked = ""
    if name_right and hit.get("right"):
        try:
            board.parse_san(hit["right"])
            legal_too = " - it is legal here too"
        except ValueError:
            legal_too = ""
        worked = (f"\nThe move that worked there: {hit['right']}{legal_too}" + (f" (win% {hit['right_win']})" if hit.get("right_win") is not None else "")
                  + (f" - {hit['reason'][:examples.TEXT]}" if hit.get("reason") else ""))
    legal = ", ".join(board.san(m) for m in board.legal_moves)
    also = ""
    if others:
        also = ("\nAlso already refuted " + ("here" if all(o["exact"] for o in others.values()) else "here or in a similar position") + ": "
                + "; ".join(m + (f" ({o['line']})" if o.get("line") else "") for m, o in others.items()) + ". Switching to one of these needs a concrete line too.")
    return (f"MOVE CHECK. You chose {san}. {where} {san} was already played and refuted{line}{drop}.{also}{worked}\n"
            f"Play {san} only if you can show, with a concrete line, why it works in this position. Answer with:\n"
            f"<differs>one line: the concrete line that makes {san} work here, or none</differs>\n"
            f"<move>your final move, from the legal moves list</move>\n\n"
            f"Board (uppercase = White, lowercase = Black):\n{board}\nFEN: {board.fen()}\n"
            f"You are {'White' if board.turn == chess.WHITE else 'Black'}, to move.\nLegal moves: {legal}{extra}")

def veto(board, san, bad, effort="low", name_right=True, extra=""):
    """Send a refuted move back once. bad: refuted(mem, board). Returns {fired, first, final, changed, entry, exact,
    score, reply}; whatever legal move comes back is final (the same move again = Claude keeps it)."""
    out = dict(fired=False, first=san, final=san, changed=False, entry=None, exact=None, score=None, reply="", listed=0, to_refuted=False)
    hit = (bad or {}).get(san)
    if not hit:
        return out
    others = {m: o for m, o in bad.items() if m != san}
    reply = match.ask_claude(veto_prompt(board, san, hit, name_right, extra, others), effort=effort)
    match.log_file(reply)
    legal = [board.san(m) for m in board.legal_moves]
    found = [m.strip(".") for m in re.findall(r"<move>\s*([^\s<*`]+)", reply or "", re.I)]
    final = found[-1] if found and found[-1] in legal else san
    out.update(fired=True, final=final, changed=final != san, entry=hit["entry"], exact=hit["exact"], score=hit["score"], reply=reply or "",
               listed=len(others), to_refuted=final != san and final in bad)
    match.log(f"[veto] {san} was refuted {'in this position' if hit['exact'] else 'in a similar position (' + str(hit['score']) + ')'} "
              f"({hit['entry']}): " + (f"changed to {final}" if final != san else "kept")
              + (f"; {len(others)} other refuted move(s) listed" if others else "") + ("; the new move is a refuted one too" if out["to_refuted"] else ""))
    return out

def veto_fields(v):   # what a move row records about the veto
    return dict(veto_fired=v["fired"], veto_first=v["first"] if v["fired"] else None, veto_changed=v["changed"],
                veto_entry=v["entry"], veto_exact=v["exact"], veto_listed=v.get("listed", 0), veto_to_refuted=v.get("to_refuted", False))
