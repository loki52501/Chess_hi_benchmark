"""Which phase a position is in, decided with python-chess only. Play (match/gameboard) and review share it."""
import chess

OPENING_LAST_MOVE = 12       # the opening lasts at most this many full moves
OPENING_MAX_MINORS_TRADED = 1  # ... and ends once either side has traded 2 or more minor pieces
ENDGAME_MATERIAL = 13        # endgame once both sides have this much non-pawn material or less (or no queens)
VALUES = {chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9}
PHASES = ["opening", "middlegame", "endgame"]

def material(board, color):   # knights, bishops, rooks, queens (not pawns)
    return sum(len(board.pieces(p, color)) * v for p, v in VALUES.items())

def minors_traded(board, color):   # knights + bishops missing compared to the start
    return 4 - len(board.pieces(chess.KNIGHT, color)) - len(board.pieces(chess.BISHOP, color))

def king_under_attack(board):   # either king in check, or attacked by 2+ enemy pieces on the squares around it
    if board.is_check():
        return True
    for color in (chess.WHITE, chess.BLACK):
        k = board.king(color)
        if k is None:
            continue
        zone = chess.SquareSet(chess.BB_KING_ATTACKS[k])
        attackers = {a for sq in zone for a in board.attackers(not color, sq) if board.piece_type_at(a) not in (chess.PAWN, chess.KING)}
        if len(attackers) >= 2:
            return True
    return False

def phase_and_reason(board):
    """(phase, reason). Opening while the game is young, few minors are traded and no king is attacked;
    endgame once the queens are gone or both sides have little material; middlegame otherwise."""
    no_queens = not board.pieces(chess.QUEEN, chess.WHITE) and not board.pieces(chess.QUEEN, chess.BLACK)
    if (board.fullmove_number <= OPENING_LAST_MOVE
            and max(minors_traded(board, c) for c in (chess.WHITE, chess.BLACK)) <= OPENING_MAX_MINORS_TRADED
            and not king_under_attack(board)):
        return "opening", f"move {board.fullmove_number}, few minor pieces traded, no king under attack"
    if no_queens:
        return "endgame", "the queens are off"
    if material(board, chess.WHITE) <= ENDGAME_MATERIAL and material(board, chess.BLACK) <= ENDGAME_MATERIAL:
        return "endgame", f"non-pawn material {material(board, chess.WHITE)} vs {material(board, chess.BLACK)}"
    if board.fullmove_number > OPENING_LAST_MOVE:
        return "middlegame", f"past move {OPENING_LAST_MOVE}"
    if king_under_attack(board):
        return "middlegame", "a king is under attack"
    return "middlegame", "2+ minor pieces traded"

def phase(board):
    return phase_and_reason(board)[0]

def transitions(game_or_board):
    """Every phase change in a game: [{ply, move_number, from, to, reason}] (ply = the move that caused it)."""
    board = game_or_board.board() if hasattr(game_or_board, "mainline_moves") else chess.Board()
    moves = list(game_or_board.mainline_moves()) if hasattr(game_or_board, "mainline_moves") else list(game_or_board.move_stack)
    current, found = phase(board), []
    for ply, move in enumerate(moves, 1):
        number = board.fullmove_number
        board.push(move)
        new, reason = phase_and_reason(board)
        if new != current:
            found.append(dict(ply=ply, move_number=number, **{"from": current, "to": new}, reason=reason))
            current = new
    return found

def would_change_phase(board, move):   # a decision point: does this move (e.g. a trade) change the phase?
    after = board.copy()
    after.push(move)
    return phase(after) != phase(board)
