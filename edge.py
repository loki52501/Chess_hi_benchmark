"""Two facts about pressing an edge, engine-free (python-chess only): a knight can jump to a hole in the enemy camp,
and a move attacks the enemy queen with gain of time. Code supplies only the facts; what to do with them is for
Claude's own lessons (trigger_code over these names). With ENABLED off, triggers.py does not know the names.
(The other edge facts that were measured and dropped are in edge_all_measured.py of the offline copy.)"""
import chess
import features

ENABLED = False            # the two names are part of the trigger vocabulary and of every position's facts
V = features.VALUES
OUTPOST_RANKS = (5, 6)     # a hole counts on my 5th and 6th rank (the enemy's 4th and 3rd)

def to_move(board, color):
    if board.turn == color:
        return board
    b = board.copy(stack=False)
    b.turn = color
    b.ep_square = None
    return b

def see(board, move):
    """Plain static exchange: the material the mover ends up with from this move if both sides keep capturing on the
    destination square with their least valuable piece, and either may stop. Pawns 1, minors 3, rook 5, queen 9."""
    gain = V[chess.PAWN] if board.is_en_passant(move) else V.get(board.piece_type_at(move.to_square), 0) if board.piece_at(move.to_square) else 0
    b = board.copy(stack=False)
    b.push(move)
    return gain - best_recapture(b, move.to_square)

def best_recapture(b, square):   # what the side to move gains by taking back on the square (0 if it does better not to)
    takes = sorted((m for m in b.legal_moves if m.to_square == square and b.is_capture(m)), key=lambda m: V[b.piece_type_at(m.from_square)] or 100)
    if not takes:
        return 0
    m = takes[0]
    won = V[b.piece_type_at(square)]
    n = b.copy(stack=False)
    n.push(m)
    return max(0, won - best_recapture(n, square))

def holes(board, me):
    """Squares on my 5th/6th rank that no enemy pawn can attack now or after any pawn advance (no enemy pawn on a
    neighbouring file that is still behind the square), and that hold no enemy pawn."""
    them, out = not me, []
    pawns = board.pieces(chess.PAWN, them)
    for sq in chess.SQUARES:
        r = features.rel_rank(sq, me)
        if r not in OUTPOST_RANKS or sq in pawns:
            continue
        f = chess.square_file(sq)
        if not any(abs(chess.square_file(p) - f) == 1 and features.rel_rank(p, me) > r for p in pawns):
            out.append(sq)
    return out

def piece_moves(board, me):
    b = to_move(board, me)
    return b, ([m for m in b.legal_moves if b.piece_type_at(m.from_square) not in (chess.PAWN, chess.KING)] if b.is_valid() else [])

def knight_to_hole_moves(board, me):   # a knight move to an empty hole that does not lose material by plain exchange
    b, moves = piece_moves(board, me)
    hs = set(holes(board, me))
    return [m for m in moves if b.piece_type_at(m.from_square) == chess.KNIGHT and m.to_square in hs and not b.piece_at(m.to_square) and see(b, m) >= 0]

def newly_attacked(b, m, me):   # enemy squares the moved piece attacks after the move and did not attack before
    before = set(b.attacks(m.from_square))
    n = b.copy(stack=False)
    n.push(m)
    return n, [sq for sq in n.attacks(m.to_square) if n.color_at(sq) == (not me) and sq not in before]

def queen_tempo_moves(board, me):   # a move of a lower piece that newly attacks the enemy queen and does not lose material
    b, moves = piece_moves(board, me)
    out = []
    for m in moves + ([x for x in b.legal_moves if b.piece_type_at(x.from_square) == chess.PAWN] if b.is_valid() else []):
        if b.piece_type_at(m.from_square) == chess.QUEEN:
            continue
        n, hit = newly_attacked(b, m, me)
        if any(n.piece_type_at(sq) == chess.QUEEN for sq in hit) and see(b, m) >= 0:
            out.append(m)
    return out

PRIMITIVES = {
    "can_knight_to_hole": ("I have a legal knight move to a square no enemy pawn can attack now or after any pawn advance, and the knight is not lost there by plain exchange",
                           lambda b, me: bool(knight_to_hole_moves(b, me))),
    "can_attack_queen_with_tempo": ("I have a move that newly attacks the enemy queen with a lower piece and does not lose material by plain exchange",
                                    lambda b, me: bool(queen_tempo_moves(b, me))),
}
MOVE_FACTS = {"can_knight_to_hole": knight_to_hole_moves, "can_attack_queen_with_tempo": queen_tempo_moves}

def primitives():   # what triggers.py adds to its own primitives
    return PRIMITIVES if ENABLED else {}
