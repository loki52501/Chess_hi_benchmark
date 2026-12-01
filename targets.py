"""Planning toward a position type Claude knows how to win. A target is not a position but a TYPE described by a few
features code can read off the board: the material signature, the passed pawn (how far, protected or not), the pawn
islands, where the kings stand relative to that pawn, where the rooks stand, queens on or off. The library of targets
is built by code from the labelled positions of outcomes.py (what Claude converted, what the opponent converted,
mirrored) plus the endgame entries that name a material signature. For the position on the board, code finds the
nearest targets that can be reached without adding material, lists the differences as steps from a fixed set, and
searches a few plies (my moves, the opponent's checks and captures only) for the move that brings the type closer.
No engine: the only yardstick is the number of steps left. Claude decides."""
import collections
import chess
import features, match, outcomes

ENABLED = False        # the target lines in the lookahead section, and the target kept in the game state
MIN_CASES = 3          # games a type must have been seen in
MIN_SHARE = 0.6        # ... and the share of them that were converted
SHOWN = 2              # nearest targets worked out for a position (the best one is shown)
MAX_STEPS = 4          # a target further away than this is not a plan
PLIES = 4              # the search: my move, the reply, my move, the reply
BEAM = 6               # my moves kept per level
STALL = 4              # moves without progress after which a kept target is dropped
PIECES = "QRBN"
NAMES = dict(Q="queens", R="rooks", B="bishops", N="knights")

# --- the features of a position, from one side ----------------------------------------------------------------------------------

def leading_passer(board, me):   # my most advanced passed pawn, or None
    mine = features.passed_pawns(board, me)
    return max(mine, key=lambda sq: (features.rel_rank(sq, me), -chess.square_file(sq))) if mine else None

def islands(board, color):
    files = sorted(features.pawn_files(board, color))
    return sum(1 for k, f in enumerate(files) if k == 0 or f - files[k - 1] > 1)

def kind(board, me):
    """The position's type from me's side: {material, queens, passer (none | far | near: on the 5th or beyond | home: 6th or
    7th), protected, islands (1, 2, 3 = three or more), king_near, enemy_king_ahead, rook_behind, rook_7th}."""
    them, p = not me, leading_passer(board, me)
    rank = features.rel_rank(p, me) if p is not None else 0
    king, enemy = board.king(me), board.king(them)
    ahead = lambda sq: features.rel_rank(sq, me) > rank
    rooks = board.pieces(chess.ROOK, me)
    return dict(
        material=features.material_signature(board, me),
        queens=bool(board.pieces(chess.QUEEN, chess.WHITE) or board.pieces(chess.QUEEN, chess.BLACK)),
        passer="none" if p is None else "home" if rank >= 6 else "near" if rank == 5 else "far",
        protected=p is not None and any(board.piece_type_at(a) == chess.PAWN for a in board.attackers(me, p)),
        islands=min(3, islands(board, me)),
        king_near=p is not None and king is not None and chess.square_distance(king, p) <= 2,
        enemy_king_ahead=p is not None and enemy is not None and ahead(enemy) and abs(chess.square_file(enemy) - chess.square_file(p)) <= 1,
        rook_behind=p is not None and any(chess.square_file(r) == chess.square_file(p) and features.rel_rank(r, me) < rank for r in rooks),
        rook_7th=any(features.rel_rank(r, me) == 7 for r in rooks))

ORDER = ("material", "queens", "passer", "protected", "islands", "king_near", "enemy_king_ahead", "rook_behind", "rook_7th")

# A type may name all the features or only the first few: with few games the full description is rarely seen three
# times, so the same position also counts toward its coarser types (the material and the passed pawn; the material alone).
LEVELS = (ORDER, ("material", "queens", "passer", "protected", "king_near"), ("material", "queens", "passer"), ("material", "queens"))

def key(k):
    return tuple((name, k[name]) for name in ORDER if name in k)

def words(k):   # a type in a few words
    parts = [k["material"]] + (["queens on" if k["queens"] else "queens off"] if "queens" in k else [])
    if k.get("passer", "none") != "none":
        parts.append({"far": "a passed pawn", "near": "a passed pawn on the 5th", "home": "a passed pawn on the 6th or 7th"}[k["passer"]]
                     + (", protected by a pawn" if k.get("protected") else ""))
        if k.get("king_near"): parts.append("my king next to it")
        if k.get("enemy_king_ahead"): parts.append("the enemy king in front of it")
        if k.get("rook_behind"): parts.append("my rook behind it")
    elif "passer" in k:
        parts.append("no passed pawn")
    if k.get("rook_7th"): parts.append("my rook on the 7th")
    return ", ".join(parts)

# --- the library ---------------------------------------------------------------------------------------------------------------------

WON = ("converted", "technique_from_opponent")

def library(games_dir=None, leaves=(), skip=None):
    """The targets: {key: {kind, games, won, share, sources}} for the types seen in MIN_CASES+ games of which MIN_SHARE+
    were converted (a game counts as converted for a type when most of its positions of that type were), plus the types
    an endgame entry names by material signature ({kind: {material}, entry}). skip(position) leaves a labelled position
    out (the offline check)."""
    seen = collections.defaultdict(lambda: collections.defaultdict(lambda: [0, 0, set()]))
    for p in outcomes.labelled(games_dir):
        if skip and skip(p):
            continue
        try:
            board = chess.Board(p["key"] + " 0 1")
        except ValueError:
            continue
        full = kind(board, chess.WHITE)   # the labelled positions are stored with the learner as White
        for level in LEVELS:
            k = {name: full[name] for name in level}
            cell = seen[key(k)][(p.get("run"), p.get("game"), p["source"])]
            cell[0] += 1
            cell[1] += p["label"] in WON
            cell[2].add(p["source"])
            seen[key(k)]["kind"] = k
    out = {}
    for name, games in seen.items():
        k = games.pop("kind")
        won = sum(1 for n, w, _ in games.values() if w * 2 > n)
        if len(games) >= MIN_CASES and won / len(games) >= MIN_SHARE:
            out[name] = dict(kind=k, games=len(games), won=won, share=round(won / len(games), 2),
                             sources=sorted({s for _, _, src in games.values() for s in src}))
    refs = [dict(kind=dict(material=sig), entry=l["id"]) for l in leaves for sig in (l.get("index") or {}).get("material_signature") or []]
    return dict(types=out, refs=refs)

# --- the distance: the steps left ---------------------------------------------------------------------------------------------------

def counts(material):   # "KRRP-KR" -> ({Q: 0, R: 2, B: 0, N: 0, P: True}, {...})
    sides = []
    for part in material.split("-"):
        sides.append({**{x: part.count(x) for x in PIECES}, "P": "P" in part})
    return sides

def trades(now, goal):
    """The trades that turn one material signature into the other without adding material: both sides give up the same
    pieces (a bishop and a knight count as a pair of minor pieces). [steps], or None if the goal cannot be reached so."""
    (mine, theirs), (g_mine, g_theirs) = counts(now), counts(goal)
    if (g_mine["P"] and not mine["P"]) or (g_theirs["P"] and not theirs["P"]):
        return None
    steps, minor = [], [0, 0]
    for x in PIECES:
        a, b = mine[x] - g_mine[x], theirs[x] - g_theirs[x]
        if a < 0 or b < 0:
            return None
        if x in "BN":
            minor[0] += a; minor[1] += b
        elif a != b:
            return None
        elif a:
            steps += [f"trade {'the' if x == 'Q' else 'a pair of'} {NAMES[x]}"] * a
    if minor[0] != minor[1]:
        return None
    return steps + ["trade a pair of minor pieces"] * minor[0]

STEP_TEXT = dict(passer_make="create a passed pawn", passer_push="advance the passed pawn", protected="protect the passed pawn with a pawn",
                 king_near="bring the king next to the passed pawn", enemy_king_ahead="get the enemy king out of the pawn's path",
                 rook_behind="put a rook behind the passed pawn", rook_7th="put a rook on the 7th rank")
RANK = dict(none=0, far=1, near=2, home=3)

def steps(now, goal):
    """The steps from a position's type to a target type, from the fixed set above ([texts]); None if the target cannot
    be reached without adding material. A target given by material alone (an endgame entry) only asks for the trades."""
    out = trades(now["material"], goal["material"])
    if out is None:
        return None
    if "passer" not in goal:   # a type given by its material alone (an endgame entry, or the coarsest level)
        return out
    if RANK[goal["passer"]] and not RANK[now["passer"]]:
        out.append(STEP_TEXT["passer_make"])
    if RANK[goal["passer"]] > max(1, RANK[now["passer"]]):
        out += [STEP_TEXT["passer_push"]] * (RANK[goal["passer"]] - max(1, RANK[now["passer"]]))
    if RANK[goal["passer"]] < RANK[now["passer"]]:
        return None   # a pawn does not go back
    for name in ("protected", "king_near", "rook_behind", "rook_7th"):
        if goal.get(name) and not now[name]:
            out.append(STEP_TEXT[name])
    if now["enemy_king_ahead"] and goal.get("enemy_king_ahead") is False and goal["passer"] != "none":
        out.append(STEP_TEXT["enemy_king_ahead"])
    return out

def nearest(board, me, lib):
    """The targets nearest to this position: [{kind, steps, games, won, share, sources, entry}] with 1..MAX_STEPS steps
    left (a position already of a target's type has nothing left to plan), the fewest steps and the best record first."""
    now, found = kind(board, me), []
    for t in lib["types"].values():
        s = steps(now, t["kind"])
        if s is not None and 0 < len(s) <= MAX_STEPS:
            found.append(dict(t, steps=s, entry=None))
    for r in lib["refs"]:
        s = steps(now, r["kind"])
        if s is not None and 0 < len(s) <= MAX_STEPS:
            found.append(dict(kind=r["kind"], steps=s, games=0, won=0, share=None, sources=["entry"], entry=r["entry"]))
    found.sort(key=lambda t: (len(t["steps"]), -len(t["kind"]), -(t["share"] or 0), -t["games"], str(t["kind"])))   # the fewest steps, then the fuller description
    return found[:SHOWN]

# --- the search -----------------------------------------------------------------------------------------------------------------------

def left(board, me, goal):   # steps left from this position; a large number when the target can no longer be reached
    s = steps(kind(board, me), goal)
    return 99 if s is None else len(s)

def forcing(board):   # the side to move's checks and captures
    return [m for m in board.legal_moves if board.is_capture(m) or board.gives_check(m)]

def reply_for(board, me, goal):
    """The opponent's forcing reply (a check or a capture) that leaves me furthest from the target, and the steps left
    after it: (move or None when no forcing reply makes things worse, steps left)."""
    worst, reply = left(board, me, goal), None
    for r in forcing(board):
        board.push(r)
        d = left(board, me, goal)
        board.pop()
        if d > worst:
            worst, reply = d, r
    return reply, worst

def search(board, me, goal, plies=None):
    """The first move of the path that brings the target closest: my moves, each answered by the opponent's worst
    forcing reply for me (if none hurts, the opponent is taken to pass), BEAM moves kept per level, PLIES deep.
    Returns (san or None when no move brings it closer, steps left at the end of the path, steps left now)."""
    start = left(board, me, goal)
    if board.turn != me or board.is_game_over():
        return None, start, start
    def level(b, depth):   # (the fewest steps left that can be reached, the first move toward it)
        ranked = []
        for move in list(b.legal_moves):
            b.push(move)
            reply, worst = reply_for(b, me, goal)
            b.pop()
            ranked.append((worst, move.uci(), move, reply))
        ranked.sort(key=lambda x: x[:2])
        if not ranked:
            return left(b, me, goal), None
        best = (ranked[0][0], ranked[0][2])
        if depth <= 1:
            return best
        for worst, _, move, reply in ranked[:BEAM]:
            if worst >= 99:
                continue
            b.push(move)
            answer = reply if reply is not None else (chess.Move.null() if not b.is_check() and not b.is_game_over() else None)
            if answer is not None:
                b.push(answer)
                deeper = level(b, depth - 1)[0] if not b.is_game_over() else worst
                b.pop()
                if deeper < best[0]:
                    best = (deeper, move)
            b.pop()
        return best
    final, move = level(board.copy(stack=False), max(1, (PLIES if plies is None else plies) // 2))
    if move is None or final >= start:
        return None, start, start
    return board.san(move), final, start

# --- what the prompt and the game state get -----------------------------------------------------------------------------------------

def plan(board, me, leaves=(), games_dir=None, lib=None):
    """The target to show for this position, or None: {type (words), kind, record, steps, move, entry}."""
    lib = lib if lib is not None else library(games_dir, leaves)
    for t in nearest(board, me, lib):
        move, final, start = search(board, me, t["kind"])
        record = (f"covered by your endgame entry {t['entry']}" if t["entry"] else
                  f"won {t['won']}/{t['games']} times " + ("in your games or by the opponent" if "opponent" in t["sources"] else "in your games"))
        return dict(type=words(t["kind"]), kind=t["kind"], record=record, steps=t["steps"], move=move, entry=t["entry"])
    return None

def block(found):   # the lines added inside the lookahead section
    if not found:
        return ""
    return (f"Target: {found['type']} - {found['record']}.\nSteps left: {'; '.join(found['steps'])}."
            + (f" A first move that brings it closer: {found['move']}." if found["move"] else "") + "\n")

def follow(state, board, me):
    """Check a kept target against the board (called every move): its steps left now. The target is dropped when it can no
    longer be reached (material lost, the pawn gone), when it is reached, or after STALL moves without progress.
    state: the game state's 'target' ({kind, type, left, best, stalled}); returns (the state or None, a log line)."""
    if not state:
        return None, ""
    now = left(board, me, state["kind"])
    if now >= 99:
        return None, f"target dropped: {state['type']} can no longer be reached"
    if now == 0:
        return None, f"target reached: {state['type']}"
    fell = now < state.get("best", now + 1)
    stalled = 0 if fell else state.get("stalled", 0) + 1
    if stalled >= STALL:
        return None, f"target dropped: {state['type']} - no progress in {STALL} moves"
    return dict(state, left=now, best=min(now, state.get("best", now)), stalled=stalled), f"target {state['type']}: {now} steps left ({'closer' if fell else 'no progress'})"
