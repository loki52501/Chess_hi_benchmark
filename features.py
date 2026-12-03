"""The position signature retrieval works from, computed with python-chess only (never the engine):
phase, material signature, castling sides, yes/no tags, and hints for some of the 8 imbalance dimensions."""
import chess
import phase as phases

VALUES = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0}
CENTER_FILES = (2, 3, 4, 5)   # c to f

def rel_rank(square, color):   # 1..8 from color's side
    r = chess.square_rank(square) + 1
    return r if color == chess.WHITE else 9 - r

def material_value(board, color):
    return sum(VALUES[p.piece_type] for p in board.piece_map().values() if p.color == color)

def letters(board, color):   # "KRP": king, then Q R B N in that order, then P if any pawns
    found = "K" + "".join(l for pt, l in ((chess.QUEEN, "Q"), (chess.ROOK, "R"), (chess.BISHOP, "B"), (chess.KNIGHT, "N"))
                          for _ in board.pieces(pt, color))
    return found + ("P" if board.pieces(chess.PAWN, color) else "")

def material_signature(board, me):   # "KRP-KR": my pieces - their pieces (pawn counts ignored)
    return f"{letters(board, me)}-{letters(board, not me)}"

def signature_matches(sig, wanted):   # an endgame reference matches either way round
    a, b = sig.split("-")
    return sig in wanted or f"{b}-{a}" in wanted

def hanging(board, color):   # color's pieces/pawns (not the king) attacked by the enemy and not defended
    return [sq for sq, p in board.piece_map().items() if p.color == color and p.piece_type != chess.KING
            and board.is_attacked_by(not color, sq) and not board.is_attacked_by(color, sq)]

def undefended(board, color):   # color's pieces (not pawns or king) with no defender at all
    return {sq for sq, p in board.piece_map().items() if p.color == color and p.piece_type not in (chess.KING, chess.PAWN)
            and not board.is_attacked_by(color, sq)}

def castled_side(board, color):   # "kingside" / "queenside" / "center"
    k = board.king(color)
    if k is None:
        return "center"
    f = chess.square_file(k)
    return "kingside" if f >= 6 else "queenside" if f <= 2 else "center"

def shield(board, color):   # my pawns on the two ranks in front of my king, on its file and the files next to it
    k = board.king(color)
    if k is None or rel_rank(k, color) > 2:
        return 0
    kf, kr = chess.square_file(k), rel_rank(k, color)
    return sum(1 for sq in board.pieces(chess.PAWN, color)
               if abs(chess.square_file(sq) - kf) <= 1 and 1 <= rel_rank(sq, color) - kr <= 2)

def king_exposed(board, color):   # a castled-area king with fewer than 2 shield pawns, or 2+ enemy pieces near it
    k = board.king(color)
    if k is None:
        return False
    return (rel_rank(k, color) <= 2 and shield(board, color) < 2) or king_attackers(board, color) >= 2

def king_attackers(board, color):   # enemy knights/bishops/rooks/queens hitting the squares around color's king
    k = board.king(color)
    if k is None:
        return 0
    zone = chess.SquareSet(chess.BB_KING_ATTACKS[k]) | chess.SquareSet([k])
    return len({a for sq in zone for a in board.attackers(not color, sq) if board.piece_type_at(a) not in (chess.PAWN, chess.KING)})

def pawn_files(board, color):
    return {chess.square_file(sq) for sq in board.pieces(chess.PAWN, color)}

def open_files(board):
    return [f for f in range(8) if f not in pawn_files(board, chess.WHITE) | pawn_files(board, chess.BLACK)]

def file_near_king_without_enemy_pawn(board, color):   # an enemy rook could use it against color's king
    k = board.king(color)
    if k is None:
        return False
    theirs = pawn_files(board, not color)
    return any(0 <= f < 8 and f not in theirs for f in range(chess.square_file(k) - 1, chess.square_file(k) + 2))

def pawn_storm(board, color):   # enemy pawns on color's king wing advanced to their 4th rank or further
    k = board.king(color)
    if k is None:
        return 0
    kf = chess.square_file(k)
    wing = range(0, 3) if kf <= 2 else range(5, 8) if kf >= 5 else range(2, 6)
    return sum(1 for sq in board.pieces(chess.PAWN, not color) if chess.square_file(sq) in wing and rel_rank(sq, not color) >= 4)

def passed_pawns(board, color):
    enemy = board.pieces(chess.PAWN, not color)
    found = []
    for sq in board.pieces(chess.PAWN, color):
        f, r = chess.square_file(sq), chess.square_rank(sq)
        ahead = range(r + 1, 8) if color == chess.WHITE else range(0, r)
        if not any(chess.square(ff, rr) in enemy for ff in (f - 1, f, f + 1) if 0 <= ff < 8 for rr in ahead):
            found.append(sq)
    return found

def isolated_pawns(board, color):
    files = pawn_files(board, color)
    return [sq for sq in board.pieces(chess.PAWN, color) if not ({chess.square_file(sq) - 1, chess.square_file(sq) + 1} & files)]

def knight_fork(board, attacker):   # can a knight of attacker jump to a square hitting 2+ of the king/queen/rooks?
    targets = board.pieces(chess.KING, not attacker) | board.pieces(chess.QUEEN, not attacker) | board.pieces(chess.ROOK, not attacker)
    for n in board.pieces(chess.KNIGHT, attacker):
        for to in board.attacks(n):
            if board.color_at(to) != attacker and len(chess.SquareSet(chess.BB_KNIGHT_ATTACKS[to]) & targets) >= 2:
                return True
    return False

def pinned(board, color):   # a piece pinned to the king, or a piece that shields its own queen from an enemy line piece
    return (any(board.is_pinned(color, sq) for sq, p in board.piece_map().items() if p.color == color and p.piece_type != chess.KING)
            or bool(shields_queen(board, color)))

def shields_queen(board, color):
    """color's pieces (not pawns) that stand alone on a line between an enemy bishop, rook or queen and color's own queen:
    a relative pin. An enemy queen only counts when color's queen has no defender (otherwise it is just a trade offer)."""
    found = set()
    for q in board.pieces(chess.QUEEN, color):
        for kind in (chess.BISHOP, chess.ROOK, chess.QUEEN):
            if kind == chess.QUEEN and board.is_attacked_by(color, q):
                continue
            for a in board.pieces(kind, not color):
                straight = chess.square_file(a) == chess.square_file(q) or chess.square_rank(a) == chess.square_rank(q)
                if not chess.ray(a, q) or (kind == chess.BISHOP and straight) or (kind == chess.ROOK and not straight):
                    continue
                between = [sq for sq in chess.SquareSet(chess.between(a, q)) if board.piece_at(sq)]
                if len(between) == 1 and board.color_at(between[0]) == color and board.piece_type_at(between[0]) not in (chess.PAWN, chess.KING):
                    found.add(between[0])
    return found

def pawn_can_hit(board, color):
    """color's pieces with no defender that an enemy pawn can attack with one pawn step: loose pieces, a tempo away from
    being hit by the cheapest attacker."""
    them, step = not color, (-8 if color == chess.WHITE else 8)   # enemy pawns move toward color's side
    start = 6 if them == chess.BLACK else 1
    found = set()
    for pawn in board.pieces(chess.PAWN, them):
        stops = []
        one = pawn + step
        if 0 <= one < 64 and board.piece_at(one) is None:
            stops.append(one)
            two = one + step
            if chess.square_rank(pawn) == start and 0 <= two < 64 and board.piece_at(two) is None:
                stops.append(two)
        for to in stops:
            for d in (-1, 1):
                f = chess.square_file(to) + d
                target = to + step + d
                if 0 <= f < 8 and 0 <= target < 64 and target in undefended(board, color):
                    found.add(target)
    return found

def back_rank_weak(board, color):   # king on its first rank, boxed in by its own pawns, enemy heavy pieces on board
    k = board.king(color)
    if k is None or rel_rank(k, color) != 1 or not (board.pieces(chess.ROOK, not color) | board.pieces(chess.QUEEN, not color)):
        return False
    step = 8 if color == chess.WHITE else -8
    front = [k + step + d for d in (-1, 0, 1) if 0 <= chess.square_file(k) + d < 8]
    return all(board.piece_at(sq) == chess.Piece(chess.PAWN, color) for sq in front)

def overloaded(board, color):   # one of color's pieces is the only defender of 2+ of color's attacked pieces
    count = {}
    for sq in hanging_or_attacked(board, color):
        defenders = list(board.attackers(color, sq))
        if len(defenders) == 1:
            count[defenders[0]] = count.get(defenders[0], 0) + 1
    return any(n >= 2 for n in count.values())

def hanging_or_attacked(board, color):
    return [sq for sq, p in board.piece_map().items() if p.color == color and p.piece_type != chess.KING and board.is_attacked_by(not color, sq)]

def center_tension(board):   # a pawn on the c-f files can capture an enemy pawn
    for color in (chess.WHITE, chess.BLACK):
        for sq in board.pieces(chess.PAWN, color):
            if chess.square_file(sq) in CENTER_FILES and board.attacks(sq) & board.pieces(chess.PAWN, not color):
                return True
    return False

def locked_center(board):   # a d- or e-pawn blocked head-on by an enemy pawn
    for sq in board.pieces(chess.PAWN, chess.WHITE):
        if chess.square_file(sq) in (3, 4) and sq + 8 < 64 and board.piece_at(sq + 8) == chess.Piece(chess.PAWN, chess.BLACK):
            return True
    return False

def undeveloped(board, color):   # minor pieces still on their starting squares
    home = [chess.B1, chess.G1, chess.C1, chess.F1] if color == chess.WHITE else [chess.B8, chess.G8, chess.C8, chess.F8]
    return sum(1 for sq in home if board.piece_type_at(sq) in (chess.KNIGHT, chess.BISHOP) and board.color_at(sq) == color)

def previous(board):   # the board before the last move, or None
    if not board.move_stack:
        return None
    before = board.copy()
    before.pop()
    return before

def queen_moves(board, color, first_plies=20):   # how many of color's first moves were queen moves
    b, count = board.root(), 0
    for move in board.move_stack[:first_plies]:
        if b.turn == color and b.piece_type_at(move.from_square) == chess.QUEEN:
            count += 1
        b.push(move)
    return count

def history_tags(board, me):   # what the opponent's last move changed (needs the move history)
    before, found = previous(board), set()
    if before is None or before.turn == me:   # the last move must be the opponent's
        return found
    them, last = not me, board.peek()
    if last.to_square in undefended(board, them):   # the piece that just moved stands undefended
        found.add("last_move_loosened")
    if (undefended(board, them) - {last.to_square}) - undefended(before, them):
        found.add("defender_removed")
    if shield(board, them) < shield(before, them) or (file_near_king_without_enemy_pawn(board, them)
                                                       and not file_near_king_without_enemy_pawn(before, them)):
        found.add("enemy_king_newly_exposed")
    return found

TAGS = {   # tag -> what it means; every tag in memory.yaml's index must be one of these
    "opposite_castling": "the kings are on opposite wings", "same_side_castling": "the kings are on the same wing",
    "my_king_uncastled": "my king is still in the centre", "king_exposed": "my king's pawn cover is thin or it is attacked",
    "enemy_king_exposed": "the enemy king's pawn cover is thin or it is attacked",
    "open_file_to_my_king": "a file at my king has no enemy pawn", "open_file_to_enemy_king": "a file at the enemy king has no pawn of mine",
    "pawn_storm_toward_my_king": "2+ enemy pawns advanced on my king's wing",
    "pawn_storm_toward_enemy_king": "2+ of my pawns advanced on the enemy king's wing",
    "piece_undefended": "one of my pieces is attacked and undefended, or undefended with an enemy pawn able to attack it in one step", "enemy_piece_undefended": "an enemy piece is attacked and undefended",
    "knight_forkable_majors": "an enemy knight can fork two of my king, queen and rooks",
    "my_knight_fork_chance": "my knight can fork two of the enemy king, queen and rooks",
    "my_piece_pinned": "one of my pieces is pinned to my king or queen", "enemy_piece_pinned": "an enemy piece is pinned to its king or queen",
    "back_rank_weak": "my king is boxed in on its first rank", "enemy_back_rank_weak": "the enemy king is boxed in on its first rank",
    "my_overloaded_defender": "one of my pieces defends two attacked pieces alone",
    "enemy_overloaded_defender": "an enemy piece defends two attacked pieces alone",
    "my_passed_pawn": "I have a passed pawn", "enemy_passed_pawn": "the enemy has a passed pawn",
    "my_passer_6th": "my passed pawn is on the 6th or 7th", "enemy_passer_6th": "an enemy passed pawn is on its 6th or 7th",
    "isolated_pawn_mine": "I have an isolated pawn", "isolated_pawn_enemy": "the enemy has an isolated pawn",
    "open_file": "a file has no pawns", "half_open_file_mine": "a file has enemy pawns but none of mine",
    "center_tension": "central pawns can capture each other", "locked_center": "central pawns block each other",
    "material_up": "I am 2+ points up", "material_down": "I am 2+ points down", "queens_off": "no queens on the board",
    "rook_endgame": "only rooks and pawns", "pawn_endgame": "only kings and pawns", "minor_piece_endgame": "only minor pieces and pawns",
    "queen_endgame": "queens and pawns only",
    "undeveloped_minors": "2+ of my minor pieces are on their starting squares", "early_queen_moves": "my queen moved 2+ times early",
    "last_move_loosened": "the opponent's last move left the moved piece undefended",
    "defender_removed": "the opponent's last move left another enemy piece undefended",
    "enemy_king_newly_exposed": "the opponent's last move weakened its king's cover",
}

def only(board, types):   # every piece besides kings is one of these types, and at least one of the first type exists
    rest = [p.piece_type for p in board.piece_map().values() if p.piece_type != chess.KING]
    return bool(rest) and all(t in types for t in rest) and types[0] in rest

def tags(board, me):
    them, found = not me, set()
    sides = (castled_side(board, me), castled_side(board, them))
    if "center" not in sides:
        found.add("opposite_castling" if sides[0] != sides[1] else "same_side_castling")
    if sides[0] == "center" and board.king(me) is not None and rel_rank(board.king(me), me) == 1:
        found.add("my_king_uncastled")
    for color, tag in ((me, "king_exposed"), (them, "enemy_king_exposed")):
        if king_exposed(board, color):
            found.add(tag)
    if file_near_king_without_enemy_pawn(board, me): found.add("open_file_to_my_king")
    if file_near_king_without_enemy_pawn(board, them): found.add("open_file_to_enemy_king")
    if pawn_storm(board, me) >= 2: found.add("pawn_storm_toward_my_king")
    if pawn_storm(board, them) >= 2: found.add("pawn_storm_toward_enemy_king")
    if hanging(board, me) or pawn_can_hit(board, me): found.add("piece_undefended")
    if hanging(board, them): found.add("enemy_piece_undefended")
    if knight_fork(board, them): found.add("knight_forkable_majors")
    if knight_fork(board, me): found.add("my_knight_fork_chance")
    if pinned(board, me): found.add("my_piece_pinned")
    if pinned(board, them): found.add("enemy_piece_pinned")
    if back_rank_weak(board, me): found.add("back_rank_weak")
    if back_rank_weak(board, them): found.add("enemy_back_rank_weak")
    if overloaded(board, me): found.add("my_overloaded_defender")
    if overloaded(board, them): found.add("enemy_overloaded_defender")
    mine, theirs = passed_pawns(board, me), passed_pawns(board, them)
    if mine: found.add("my_passed_pawn")
    if theirs: found.add("enemy_passed_pawn")
    if any(rel_rank(sq, me) >= 6 for sq in mine): found.add("my_passer_6th")
    if any(rel_rank(sq, them) >= 6 for sq in theirs): found.add("enemy_passer_6th")
    if isolated_pawns(board, me): found.add("isolated_pawn_mine")
    if isolated_pawns(board, them): found.add("isolated_pawn_enemy")
    if open_files(board): found.add("open_file")
    if pawn_files(board, them) - pawn_files(board, me): found.add("half_open_file_mine")
    if center_tension(board): found.add("center_tension")
    if locked_center(board): found.add("locked_center")
    diff = material_value(board, me) - material_value(board, them)
    if diff >= 2: found.add("material_up")
    if diff <= -2: found.add("material_down")
    if not board.pieces(chess.QUEEN, chess.WHITE) and not board.pieces(chess.QUEEN, chess.BLACK): found.add("queens_off")
    if only(board, [chess.ROOK, chess.PAWN]): found.add("rook_endgame")
    if all(p.piece_type in (chess.KING, chess.PAWN) for p in board.piece_map().values()): found.add("pawn_endgame")
    if only(board, [chess.KNIGHT, chess.BISHOP, chess.PAWN]) or only(board, [chess.BISHOP, chess.KNIGHT, chess.PAWN]):
        found.add("minor_piece_endgame")
    if only(board, [chess.QUEEN, chess.PAWN]): found.add("queen_endgame")
    if undeveloped(board, me) >= 2: found.add("undeveloped_minors")
    if queen_moves(board, me) >= 2: found.add("early_queen_moves")
    return sorted(found | history_tags(board, me))

def clip(x, lo=-2, hi=2):
    return max(lo, min(hi, x))

def imbalance_hints(board, me):   # what code can say about the 8 dimensions, me minus them, each -2..+2
    them = not me
    diff = material_value(board, me) - material_value(board, them)
    rook_files = lambda c: sum(1 for sq in board.pieces(chess.ROOK, c) | board.pieces(chess.QUEEN, c) if chess.square_file(sq) in open_files(board))
    passer = lambda c: sum(rel_rank(sq, c) - 1 for sq in passed_pawns(board, c))
    mobility = lambda c: sum(len(board.attacks(sq)) for sq, p in board.piece_map().items() if p.color == c and p.piece_type != chess.PAWN)
    return dict(material=clip(round(diff / 2)), passed_pawns=clip(round((passer(me) - passer(them)) / 3)),
                open_lines=clip(rook_files(me) - rook_files(them)),
                king_safety=clip(king_attackers(board, them) - king_attackers(board, me)),
                piece_activity=clip(round((mobility(me) - mobility(them)) / 8)))

def signature(board, me=None):
    """Everything retrieval needs about the position, from the side to move (or me)."""
    me = board.turn if me is None else me
    ph, reason = phases.phase_and_reason(board)
    return dict(phase=ph, phase_reason=reason, material_signature=material_signature(board, me),
                castling=dict(mine=castled_side(board, me), theirs=castled_side(board, not me)),
                tags=(found := tags(board, me)), imbalance_hints=imbalance_hints(board, me), fen=board.fen(),
                move_prefix=san_moves(board), predicates=sorted(triggers().facts(board, me, found)))

def triggers():   # triggers.py imports this module: fetched when first needed
    import triggers
    return triggers

def san_moves(board):   # the game so far in SAN, both sides: ["e4", "e5", "Nf3", ...]
    b, sans = board.root(), []
    for move in board.move_stack:
        sans.append(b.san(move))
        b.push(move)
    return sans
