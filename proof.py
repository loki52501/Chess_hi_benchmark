"""A move should hold against every reply. For a move Claude wants to play, code tries every opponent reply and
searches what the opponent wins by force: captures and checks only, material only, plus mate. A reply is a PROVEN
threat when, even after Claude's best defence in that search, the opponent ends 2 or more points up on where Claude
stood before the move, or mates. Only proven threats are shown to Claude (the old safety check listed every forcing
reply and let Claude judge them; it over-reacted to non-threats). Pure python-chess: no engine, no evaluation beyond
material and mate, and a time cap per move."""
import re, time
import chess
import match

ENABLED = True
VALUES = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0}
THREAT = 2            # points the opponent must win, net, for a reply to count
MATE = 1000
TIME_CAP = 1.0        # seconds per checked move
SHADOW = True         # with ENABLED off: the same search runs after the move is chosen and only LOGS what it would have flagged
                      # (threat, points, time); Claude is shown nothing and the move is never touched
PHASES = ("opening", "middlegame")   # with ENABLED on: the game phases the check is live in (None = every phase); a move in another phase gets the shadow run, if SHADOW is on
ROUNDS = 1            # how often Claude may be asked about one move (2 = once more when its new move has a proven threat too)
DEEP = False          # also follow ONE quiet opponent move after my defence (a quiet move that traps or nets), not only captures and checks
DEEP_CAP = 3.0        # seconds per checked move with DEEP
CAPTURE_PLIES = 8     # the capture search stops this deep (an exchange is over long before)
CHECK_PLIES = 2       # quiet checks are followed only this deep
AVOID_CAP = 3.0       # seconds to look for a move without a proven threat, once the chosen move has one
CANDIDATES = 2        # of Claude's listed candidates checked besides the chosen move

class OutOfTime(Exception):
    pass

def balance(board, color):   # material in points, color minus the other side
    total = 0
    for piece_type, value in VALUES.items():
        total += value * (len(board.pieces(piece_type, color)) - len(board.pieces(piece_type, not color)))
    return total

def gain(board, move):   # what a capture or promotion takes at once (for ordering)
    taken = board.piece_type_at(move.to_square)
    return (VALUES.get(taken, 1 if board.is_en_passant(move) else 0) + (VALUES[move.promotion] - 1 if move.promotion else 0))

def quiesce(board, alpha, beta, depth, deadline):
    """Material for the side to move after the forced play both sides want: captures, promotions and (near the top)
    checks; a side in check must answer it, a side not in check may also stop. Mate counts as MATE."""
    if time.time() > deadline:
        raise OutOfTime()
    in_check = board.is_check()
    if in_check:
        moves = list(board.legal_moves)
        if not moves:
            return -MATE - depth
        best = -MATE * 2
    else:
        best = balance(board, board.turn)   # standing pat: no forced loss from here
        if best >= beta or depth <= 0:
            return best
        alpha = max(alpha, best)
        moves = [m for m in board.legal_moves if board.is_capture(m) or m.promotion
                 or (depth > CAPTURE_PLIES - CHECK_PLIES and board.gives_check(m))]
        moves.sort(key=lambda m: -gain(board, m))
    if in_check and depth <= -4:   # a long run of checks: stop with the material as it is
        return balance(board, board.turn)
    for m in moves:
        board.push(m)
        score = -quiesce(board, -beta, -alpha, depth - 1, deadline)
        board.pop()
        if score > best:
            best = score
        if best > alpha:
            alpha = best
        if alpha >= beta:
            break
    return best

def line(board, depth, deadline, limit=6):   # the forced line the search prefers from here, as SAN (for the message)
    out, b = [], board.copy(stack=False)
    for _ in range(limit):
        if b.is_game_over():
            break
        best, choice = None, None
        stand = None if b.is_check() else balance(b, b.turn)
        for m in [m for m in b.legal_moves if b.is_check() or b.is_capture(m) or m.promotion or b.gives_check(m)]:
            b.push(m)
            try:
                score = -quiesce(b, -MATE * 2, MATE * 2, depth - 1, deadline)
            except OutOfTime:
                b.pop()
                return out
            b.pop()
            if best is None or score > best:
                best, choice = score, m
        if choice is None or (stand is not None and best <= stand):
            break
        out.append(b.san(choice))
        b.push(choice)
        depth -= 1
    return out

def quiet_follow_up(b, me, before, held, deadline):
    """The opponent to move after my defence, which holds against captures and checks (I keep `held`). One quiet move
    more: a move that would win THREAT+ if I then passed is a real threat when no answer of mine (any move) stops it.
    Returns (what I keep after the worst such move, the line found: the quiet move, my best answer, the captures)."""
    worst, shown = held, []
    for r2 in list(b.legal_moves):
        if b.is_capture(r2) or b.gives_check(r2) or r2.promotion:
            continue   # captures and checks were searched already
        b.push(r2)
        if b.is_check() or b.is_game_over():
            b.pop()
            continue
        b.push(chess.Move.null())
        idle = quiesce(b, -MATE * 2, MATE * 2, CAPTURE_PLIES, deadline)   # for the opponent, if I pass
        b.pop()
        if before + idle < THREAT and idle < MATE:
            b.pop()
            continue
        best, answer = -MATE * 3, None
        for d2 in list(b.legal_moves):
            b.push(d2)
            score = -quiesce(b, -MATE * 2, MATE * 2, CAPTURE_PLIES, deadline)
            b.pop()
            if score > best:
                best, answer = score, d2
            if before - best < THREAT:
                break
        if best < worst and answer is not None:
            b.pop()
            first = b.san(r2)
            b.push(r2)
            second = b.san(answer)
            b.push(answer)
            worst, shown = best, [first, second] + line(b, CAPTURE_PLIES, deadline)
            b.pop()
        b.pop()
        if before - worst >= THREAT and worst <= -MATE:
            break
    return worst, shown

def threats(board, move, cap=None):
    """The proven threats against playing `move`: [{reply, wins (points, or 'mate'), line}], the worst first, and whether the
    search finished in time. A reply counts when, after my best defence (any move), the opponent's forced captures and
    checks leave me THREAT or more points below where I stood before the move, or mated."""
    global DEEP
    if DEEP and cap is None:   # the plain search first, in its own time: the deeper one can only add to it, never lose a threat to the clock
        DEEP = False
        try:
            found, finished = threats(board, move)
        finally:
            DEEP = True
        if found:
            return found, finished
    me = board.turn
    before = balance(board, me)
    deadline = time.time() + ((DEEP_CAP if DEEP else TIME_CAP) if cap is None else cap)
    b = board.copy(stack=False)
    b.push(move)
    found, finished = [], True
    if b.is_game_over():
        return found, finished
    replies = sorted(b.legal_moves, key=lambda r: -(gain(b, r) + (5 if b.gives_check(r) else 0)))
    try:
        for reply in replies:
            said = b.san(reply)
            b.push(reply)
            if b.is_checkmate():
                found.append(dict(reply=said, wins="mate", line=[said]))
                b.pop()
                continue
            if not b.is_check() and not b.is_game_over():   # if I could pass and still lose nothing, the reply threatens nothing
                b.push(chess.Move.null())
                idle = quiesce(b, -MATE * 2, MATE * 2, CAPTURE_PLIES, deadline)   # for the opponent
                b.pop()
                if before + idle < THREAT and idle < MATE:
                    b.pop()
                    continue
            best, defence, follow = -MATE * 3, None, []   # my best answer, any move
            answers = []
            for d in list(b.legal_moves):
                b.push(d)
                score = -quiesce(b, -MATE * 2, MATE * 2, CAPTURE_PLIES, deadline)   # for me
                b.pop()
                answers.append((score, d))
                if not DEEP and before - score < THREAT:
                    break   # this defence holds: not a threat
            answers.sort(key=lambda x: -x[0])
            for score, d in answers:
                quiet = []
                if DEEP and before - score < THREAT:   # the defence holds against captures and checks: does it hold against one quiet move too?
                    b.push(d)
                    score, quiet = quiet_follow_up(b, me, before, score, deadline)
                    b.pop()
                if score > best:
                    best, defence, follow = score, d, quiet
                if before - best < THREAT:
                    break
            if defence is None:
                best = 0 if not b.is_check() else -MATE
            if before - best >= THREAT:
                shown = [said]
                if defence is not None:
                    shown.append(b.san(defence))
                    b.push(defence)
                    shown += follow or line(b, CAPTURE_PLIES, deadline)
                    b.pop()
                found.append(dict(reply=said, wins="mate" if best <= -MATE else before - best, line=shown))
            b.pop()
    except OutOfTime:
        finished = False
    found.sort(key=lambda t: -(MATE if t["wins"] == "mate" else t["wins"]))
    return found, finished

def worst(found):   # the points the worst proven threat wins (MATE for a mate)
    return max((MATE if t["wins"] == "mate" else t["wins"] for t in found), default=0)

def clean_moves(board, san, found, first=(), cap=None):
    """The legal moves that do clearly better than the chosen one in the same search: nothing proven against them, or
    THREAT fewer points lost. A loss every move suffers (a piece already lost, a recapture already due) is not caused
    by the move, so without such a move the threat is not shown. first: moves to try first (Claude's candidates).
    Returns the moves found before the time ran out, the candidates first."""
    deadline = time.time() + (AVOID_CAP if cap is None else cap)
    lost, out = worst(found), []
    order = [m for m in first if m != san] + [board.san(m) for m in board.legal_moves if board.san(m) != san and board.san(m) not in first]
    for other in order:
        left = deadline - time.time()
        if left <= 0:
            break
        t, finished = threats(board, board.parse_san(other), cap=min(TIME_CAP, left))
        if (finished or lost >= MATE) and lost - worst(t) >= THREAT:   # against a proven mate, a move with no mate found in the time counts as better
            out.append(other)
            if len(out) >= 3 and other not in first:
                break
    return out

def listed(board, reply, chosen):   # Claude's listed candidates that are legal moves, without the chosen one
    m = re.search(r"<candidates>(.*?)</candidates>", reply or "", re.S | re.I)
    legal, out = {board.san(x) for x in board.legal_moves}, []
    for part in re.split(r"[;\n]", m.group(1) if m else ""):
        first = re.match(r"\s*(?:\d+\.+\s*)?([^\s(,:]+)", part)
        san = first.group(1).strip(".") if first else None
        if san in legal and san != chosen and san not in out:
            out.append(san)
    return out[:CANDIDATES]

def describe(t):
    return f"{t['reply']} " + ("forces mate" if t["wins"] == "mate" else f"wins {t['wins']} points") + f" (line by code: {' '.join(t['line'])})"

def prompt(board, san, found, clean, flagged):
    legal = ", ".join(board.san(m) for m in board.legal_moves)
    return (f"MOVE PROOF. You chose {san}. Code searched every reply (captures, checks and mate, material only) and proved this against it:\n"
            + "\n".join(f"- {describe(t)}" for t in found[:2]) + "\n"
            + (f"Of your own candidates, these hold in the same search: {', '.join(clean)}.\n" if clean else "")
            + (f"Of your own candidates, these do not hold either: {', '.join(flagged)}.\n" if flagged else "")
            + "A move that holds exists; code does not name it. Find it yourself.\n"
            + "Code counts material and mate only; a sacrifice you have calculated can still be right. Keep the move or change it.\n"
            "<move>your final move, from the legal moves list</move>\n\n"
            f"Board (uppercase = White, lowercase = Black):\n{board}\nFEN: {board.fen()}\n"
            f"You are {'White' if board.turn == chess.WHITE else 'Black'}, to move.\nLegal moves: {legal}")

def check(board, san, reply="", effort="low"):
    """The proof check on Claude's chosen move. Nothing is asked when nothing is proven, or when no legal move does
    better (the loss is not this move's doing). Claude is shown the threatening reply, the line, and which of its OWN
    listed candidates hold - never a move code found. If its new move has a proven threat too, it goes back once more
    with that line; whatever comes then is final. Returns {fired, first, final, changed, threat, held (the final move
    holds), to_threat (a change landed on a move with a proven threat), rounds, seconds, finished}."""
    start = time.time()
    out = dict(fired=False, first=san, final=san, changed=False, threat=None, held=None, to_threat=False, rounds=0, seconds=0.0, finished=True)
    found, out["finished"] = threats(board, board.parse_san(san))
    cands = listed(board, reply, san)
    better = clean_moves(board, san, found, first=cands) if found else []
    out["seconds"] = round(time.time() - start, 2)
    if not found or not better:   # nothing proven, or every move loses as much
        return out
    legal = [board.san(m) for m in board.legal_moves]
    out.update(fired=True, threat=describe(found[0]))
    current, against = san, found
    for round_ in range(1, ROUNDS + 1):
        hold = [c for c in cands if c in better and c != current]
        fail = [c for c in cands if c not in better and c != current]
        answer = match.ask_move(prompt(board, current, against, hold, fail), effort=effort)
        match.log_file(answer)
        out["rounds"] = round_
        moves = [m.strip(".") for m in re.findall(r"<move>\s*([^\s<*`]+)", answer or "", re.I)]
        final = moves[-1] if moves and moves[-1] in legal else current
        if final == current:
            break
        new = [] if final in better else threats(board, board.parse_san(final))[0]
        if new and worst(found) - worst(new) < THREAT:   # the new move loses about as much
            out["to_threat"] = True
            match.log(f"[proof] {current} -> {final}: code proves a threat against {final} too ({describe(new[0])})")
            current, against = final, new
            continue
        current = final
        break
    out.update(final=current, changed=current != san, total_seconds=round(time.time() - start, 2))   # the search and the calls together
    last = [] if current in better else threats(board, board.parse_san(current))[0]
    out["held"] = not last or worst(found) - worst(last) >= THREAT
    match.log(f"[proof] {san}: {out['threat']}; " + (f"changed to {current}" if current != san else "kept") + ("" if out["held"] else " - a proven threat remains"))
    return out

def shadow(board, san, reply=""):
    """What the proof check would have done, without asking anything: the fields a move row records. fired = a threat
    is proven against the move and another move does clearly better (the same condition as check)."""
    start = time.time()
    found, finished = threats(board, board.parse_san(san))
    better = clean_moves(board, san, found, first=listed(board, reply, san)) if found else []
    fired = bool(found and better)
    return dict(proof_shadow_fired=fired, proof_shadow_threat=describe(found[0]) if found else None, proof_shadow_points=worst(found) if found else 0,
                proof_shadow_avoidable=bool(better), proof_shadow_seconds=round(time.time() - start, 2), proof_shadow_finished=finished)

def live(phase):   # is the check live for a move in this phase?
    return ENABLED and (PHASES is None or phase in PHASES)

def fields(c):   # what a move row records
    return dict(proof_fired=c["fired"], proof_first=c["first"] if c["fired"] else None, proof_final=c["final"] if c["fired"] else None, proof_changed=c["changed"],
                proof_threat=c["threat"], proof_to_threat=c["to_threat"], proof_held=c["held"], proof_rounds=c["rounds"], proof_seconds=c["seconds"],
                proof_total_seconds=c.get("total_seconds", c["seconds"]), proof_finished=c["finished"])
