"""The pre-move safety check. Most lost games turned on a move that allowed a forcing reply. After Claude has chosen
a move, CODE (python-chess, no engine) lists the opponent's forcing replies to it - every check and every capture,
with what each one hits - and works out whether one of them wins material, mates, or checks with a second target.
Only then one short follow-up call asks Claude to answer the replies and keep or change the move, and a change is
accepted only if the new move is safer by the same count. A move code finds nothing against is played as chosen: in
phase 2 the check changed sound moves as often as bad ones (11 better, 13 worse by the review)."""
import re
import chess
import match, tuning

MAX_LISTED = 12              # forcing replies listed at most (checks and captures of loose pieces first)
VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0}

def piece_at(board, sq):
    return f"{chess.piece_name(board.piece_type_at(sq))} on {chess.square_name(sq)}"

def forcing_replies(board, move):
    """The opponent's checks and captures after `move`: [{san, check, capture, loose, text}], most dangerous first.
    loose = the captured piece has no defender. text says what the reply hits."""
    after = board.copy()
    after.push(move)
    me = board.turn
    found = []
    for reply in after.legal_moves:
        check, capture = after.gives_check(reply), after.is_capture(reply)
        if not (check or capture):
            continue
        parts, loose, gain = [], False, 0
        if capture:
            sq = reply.to_square if not after.is_en_passant(reply) else chess.square(chess.square_file(reply.to_square), chess.square_rank(reply.from_square))
            defended = bool(after.attackers(me, sq))
            loose = not defended
            gain = VALUE[after.piece_type_at(sq)]
            parts.append(f"captures the {'UNDEFENDED ' if loose else ''}{piece_at(after, sq)}")
        then = after.copy()
        then.push(reply)
        if then.is_checkmate():
            parts.append("CHECKMATE")
        elif check:
            parts.append("check")
        hit = [sq for sq in then.attacks(reply.to_square) if then.color_at(sq) == me and then.piece_type_at(sq) != chess.KING
               and (not then.attackers(me, sq) or VALUE[then.piece_type_at(sq)] > VALUE[then.piece_type_at(reply.to_square)])]
        if hit and (check or capture):
            parts.append("also attacks the " + ", the ".join(piece_at(then, sq) for sq in hit[:3]))
        found.append(dict(san=after.san(reply), check=check, capture=capture, loose=loose, mate=then.is_checkmate(), gain=gain,
                          text=f"{after.san(reply)} ({'; '.join(parts)})"))
    found.sort(key=lambda r: (not r["mate"], not (r["capture"] and r["loose"]), not r["check"], -r["gain"], r["san"]))
    return found

def see(board, capture):
    """Static exchange: what the side making `capture` wins on that square (pawn = 1) if both sides keep capturing there
    with their cheapest piece and may stop when it costs them. Legal moves only, so pinned pieces do not count."""
    if board.is_en_passant(capture):
        won = 1
    else:
        won = VALUE[board.piece_type_at(capture.to_square)]
    after = board.copy()
    after.push(capture)
    back = [m for m in after.legal_moves if m.to_square == capture.to_square and after.is_capture(m)]
    if not back:
        return won
    cheapest = min(back, key=lambda m: (VALUE[after.piece_type_at(m.from_square)] or 100, m.uci()))
    return won - max(0, see(after, cheapest))

def dangers(board, move):
    """What code finds against `move`: (loss, [text]). loss is in pawns (100 = mate): a reply that mates, a capture
    that wins more than the move itself won, or a check that also attacks a loose or more valuable piece while the
    checking piece cannot be taken. (0, []) = nothing found."""
    won = 0   # what the move itself captured: a recapture of the same value is a trade, not a loss
    if board.is_capture(move):
        won = 1 if board.is_en_passant(move) else VALUE[board.piece_type_at(move.to_square)]
    after = board.copy()
    after.push(move)
    me = board.turn
    found = []   # (loss, text)
    for reply in after.legal_moves:
        san = after.san(reply)
        then = after.copy()
        then.push(reply)
        if then.is_checkmate():
            found.append((100, f"{san} is checkmate"))
            continue
        if after.is_capture(reply):
            net = see(after, reply) - won
            if net > 0:
                found.append((net, f"{san} wins material (about {net}, pawn = 1)"))
                continue
        if after.gives_check(reply) and not any(m.to_square == reply.to_square for m in then.legal_moves if then.is_capture(m)):
            hit = [sq for sq in then.attacks(reply.to_square) if then.color_at(sq) == me and then.piece_type_at(sq) != chess.KING
                   and (not then.attackers(me, sq) or VALUE[then.piece_type_at(sq)] > VALUE[then.piece_type_at(reply.to_square)])]
            if hit:
                worth = max(VALUE[then.piece_type_at(sq)] for sq in hit)
                found.append((worth, f"{san} is check and also attacks the {piece_at(then, hit[0])}"))
    found.sort(key=lambda x: (-x[0], x[1]))
    return (found[0][0] if found else 0), [text for _, text in found]

def prompt(board, san, replies, extra=""):
    legal = ", ".join(board.san(m) for m in board.legal_moves)
    listed = "\n".join(f"- {r['text']}" for r in replies[:MAX_LISTED]) + (f"\n- ... and {len(replies) - MAX_LISTED} more captures" if len(replies) > MAX_LISTED else "")
    text = tuning.value("prompts", "safety_check").format(move=san, forcing=listed)
    return (f"{text}\n\nBoard (uppercase = White, lowercase = Black):\n{board}\nFEN: {board.fen()}\n"
            f"You are {'White' if board.turn == chess.WHITE else 'Black'}, to move.\nLegal moves: {legal}{extra}")

def check(board, san, effort="low", extra="", avoid=()):
    """Run the safety check on Claude's chosen move. Returns {first, final, changed, forcing, danger, asked, check,
    reply}: final is the move to play. The follow-up call is made only when code finds something against the move
    (danger), and its new move is accepted only if code finds LESS against it; otherwise the first move stands.
    avoid: moves already refuted in this or a similar position (guard.refuted) - the check never switches to one:
    code counts only material, so a refuted move that happens to guard a pawn looked safer than the right one."""
    move = board.parse_san(san)
    replies = forcing_replies(board, move)
    loss, found = dangers(board, move)
    out = dict(first=san, final=san, changed=False, forcing=len(replies), danger=found[:3], asked=False, check="", reply="")
    if not found:
        return out
    out["asked"] = True
    match.log_file(f"[safety] {san}: {len(replies)} forcing replies; code finds: {'; '.join(found[:3])}")
    extra = f"\n\nCODE FOUND AGAINST {san}: " + "; ".join(found[:3]) + ". Keep it only if you can show this is wrong." + extra
    banned = [m for m in avoid if m != san]
    if banned:
        extra += "\nDo NOT switch to " + ", ".join(banned) + ": already refuted in your own games in this or a similar position."
    reply = match.ask_claude(prompt(board, san, replies, extra), effort=effort)
    match.log_file(reply)
    legal = [board.san(m) for m in board.legal_moves]
    moves = re.findall(r"<move>\s*([^\s<*`]+)", reply or "", re.I)
    final = moves[-1].strip(".") if moves else san
    m = re.search(r"<check>(.*?)</check>", reply or "", re.S | re.I)
    out.update(check=m.group(1).strip() if m else "", reply=reply or "")
    if final in legal and final != san:
        new_loss, new_found = dangers(board, board.parse_san(final))
        if final in avoid:
            out["rejected"] = final
            match.log(f"[safety] change {san} -> {final} not accepted: {final} is a move already refuted in a stored example")
        elif new_loss < loss:
            out.update(final=final, changed=True)
            match.log(f"[safety] the check changed the move: {san} -> {final} (code found: {'; '.join(found[:2])})")
        else:
            out["rejected"] = final
            match.log(f"[safety] change {san} -> {final} not accepted: code finds as much against it ({'; '.join(new_found[:2]) or '-'})")
    return out
