"""Nearest-neighbour lookup over the stored example positions. A position is a set of bits in four blocks: the 768
piece-square bits, pawn-structure bits, the tags and the material. Two positions are compared block by block (shared
bits over all bits) and the blocks are added with fixed weights - nothing is trained, no engine, no network - so every
match can say what is shared. Positions are compared only within the same phase and side to move."""
import bisect, functools
import chess
import features

ENABLED = False     # the lookup replaces examples.similarity for source matches, the veto and the examples shown, and
                    # the k nearest stored positions put their entries forward for the reserved places
VARIANT = "full"    # how the neighbours enter the reserved places: "full" = ahead of every plain tag match; "fill" = only ahead of
                    # the tag matches of entries Claude never cited; "bonus" = not at all (only the score bonus)
K = 8               # the nearest stored example positions looked at
BONUS = 2.0         # added to an entry's retrieval score, times the similarity of its nearest stored position
WEIGHTS = dict(squares=0.3, pawns=0.2, tags=0.35, material=0.15)
# Old threshold -> new threshold with the same share of logged positions above it (calibrate() makes this table;
# between two rows the value is interpolated). Used for the source match (0.8), the veto (0.8), the examples shown
# (tuning's example_min_similarity) and the floor for a neighbour to count (FLOOR, in old units).
MAPPING = [(0.0, 0.0), (1.0, 1.0)]
FLOOR = 0.6         # in old units: a neighbour below this puts no entry forward

FILES = "abcdefgh"

@functools.lru_cache(maxsize=4096)
def board_bits(fen_key):
    """(piece-square bits, pawn-structure bits) of a position: 'Pe4' = a white pawn on e4; 'w:file:e' = White has a pawn
    on the e-file, and the same for doubled, isolated and passed pawns per file and side."""
    board = chess.Board(fen_key + " 0 1")
    squares = frozenset(f"{p.symbol()}{chess.square_name(sq)}" for sq, p in board.piece_map().items())
    pawns = set()
    for color, side in ((chess.WHITE, "w"), (chess.BLACK, "b")):
        on = [chess.square_file(sq) for sq in board.pieces(chess.PAWN, color)]
        for f in set(on):
            pawns.add(f"{side}:file:{FILES[f]}")
            if on.count(f) > 1:
                pawns.add(f"{side}:doubled:{FILES[f]}")
        pawns |= {f"{side}:isolated:{FILES[chess.square_file(sq)]}" for sq in features.isolated_pawns(board, color)}
        pawns |= {f"{side}:passed:{FILES[chess.square_file(sq)]}" for sq in features.passed_pawns(board, color)}
    return squares, frozenset(pawns)

def material_bits(material):   # "KQRRBP-KQRBNP" -> numbered pieces per side, so two rooks differ from one
    out = set()
    for side, part in enumerate((material or "").split("-")):
        seen = {}
        for letter in part:
            seen[letter] = seen.get(letter, 0) + 1
            out.add(f"{side}{letter}{seen[letter]}")
    return frozenset(out)

def blocks(pos):
    """The four bit sets of a described position ({fen, tags, material}), or None if its FEN does not parse."""
    try:
        squares, pawns = board_bits(" ".join(pos["fen"].split()[:4]))
    except (ValueError, KeyError, AttributeError, IndexError):
        return None
    return dict(squares=squares, pawns=pawns, tags=frozenset(pos.get("tags") or ()), material=material_bits(pos.get("material")))

def overlap(a, b):
    return len(a & b) / len(a | b) if a | b else 1.0

def similarity(a, b):
    """0..1 between two described positions (each with fen, tags, material); 0.0 if one cannot be read."""
    x, y = blocks(a), blocks(b)
    if x is None or y is None:
        return 0.0
    return round(sum(w * overlap(x[name], y[name]) for name, w in WEIGHTS.items()), 3)

def shared(a, b):
    """What two positions share, for the log: 'tags open_file, queens_off; 14 of 22 pieces on the same squares; ...'."""
    x, y = blocks(a), blocks(b)
    if x is None or y is None:
        return ""
    tags = sorted(x["tags"] & y["tags"])
    structure = sorted(x["pawns"] & y["pawns"])
    return (f"tags {', '.join(tags) or '-'}; {len(x['squares'] & y['squares'])} of {max(len(x['squares']), len(y['squares']))} pieces on the same squares; "
            f"pawn structure {len(structure)} of {len(x['pawns'] | y['pawns'])} features; "
            f"material {'the same' if x['material'] == y['material'] else 'differs'}")

def threshold(old):
    """The new threshold that keeps the share of positions an old examples.similarity threshold kept (MAPPING)."""
    if not ENABLED:
        return old
    xs = [m[0] for m in MAPPING]
    i = bisect.bisect_left(xs, old)
    if i < len(xs) and xs[i] == old:
        return MAPPING[i][1]
    if i == 0 or i == len(xs):
        return MAPPING[min(i, len(xs) - 1)][1]
    (x0, y0), (x1, y1) = MAPPING[i - 1], MAPPING[i]
    return round(y0 + (y1 - y0) * (old - x0) / (x1 - x0), 3)

def stored(entries):   # [(entry, example)] for every stored example that has a position description
    return [(e, ex) for e in entries for ex in e.get("examples") or []
            if isinstance(ex, dict) and ex.get("fen") and ex.get("tags") is not None and ex.get("phase") and ex.get("mover")]

def nearest(entries, here, k=None):
    """The k stored example positions most like this one (same phase and side to move), nearest first:
    [{id, game, move, fen, score, shares}]. here: examples.describe(fen)."""
    found = []
    for e, ex in stored(entries):
        if ex["phase"] != here["phase"] or ex["mover"] != here["mover"]:
            continue
        found.append((similarity(here, ex), e["id"], str(ex.get("game")), str(ex.get("move")), ex))
    found.sort(key=lambda x: (-x[0], x[1], x[2], x[3]))
    return [dict(id=i, game=ex.get("game"), move=ex.get("move"), fen=ex["fen"], score=s, shares=shared(here, ex))
            for s, i, _, _, ex in found[:K if k is None else k]]

def put_forward(near):
    """{entry id: the similarity of its nearest stored position} for the neighbours at or above the floor."""
    floor, out = threshold(FLOOR), {}
    for n in near:
        if n["score"] >= floor:
            out[n["id"]] = max(out.get(n["id"], 0.0), n["score"])
    return out

def calibrate(pairs, olds=(0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9)):
    """pairs: [(old best similarity, new best similarity)] per logged position (its best stored example under each
    measure). Returns the mapping rows [(old threshold, new threshold, share kept old, share kept new)]: the new
    threshold is the value that keeps the same number of positions at or above it."""
    n = len(pairs)
    new_sorted = sorted((p[1] for p in pairs), reverse=True)
    rows = []
    for t in olds:
        kept = sum(1 for o, _ in pairs if o >= t)
        new_t = 1.0 if kept == 0 else new_sorted[kept - 1]
        rows.append((t, round(new_t, 3), round(kept / n, 3) if n else 0.0, round(sum(1 for x in new_sorted if x >= new_t) / n, 3) if n else 0.0))
    return rows
