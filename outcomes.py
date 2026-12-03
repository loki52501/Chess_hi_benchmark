"""Retrieval that looks one move ahead. (1) Every logged position gets an outcome label from the post-game review,
the puzzle and the test files: what Claude's win% was there and what happened next. (2) Before a move, code pushes
every legal move, finds the labelled stored positions nearest to the resulting position (neighbours.py, no engine) and
scores the move from them. (3) The prompt gets a short hint: moves toward positions Claude went on to convert, and moves
toward positions that went badly. Claude decides; nothing is vetoed.

The labelled positions are an index built by code from the run's files (like guard.recorded_failures), not memory
entries. All of them are stored from the learner's side as White (a position where Claude was Black is colour-mirrored),
so a game with either colour can teach either colour. The opponent's conversions are stored twice: as they happened
(opponent_converted: it went badly for Claude's side) and mirrored with Claude in the converting side's seat
(technique_from_opponent)."""
import collections, glob, json, os
import chess
import examples, features, match, memory, neighbours, phase as phases

ENABLED = False        # the lookahead section in the move prompt
LEARN = True           # the postmortem additions: the opponent's top conversion segment as an item, and positive examples from wins
ERR_PLIES = 4          # "Claude erred within 4 plies": a Mistake or Blunder among its next moves this soon
HORIZON = 8            # plies ahead at which a position counts as kept (win% not more than KEPT_DROP lower)
KEPT_DROP = 5.0
WON_AT = 70.0          # a kept position that reached this win% counts as converted even if the game was not won
TEST_LOSS = 5.0        # a puzzle or test move this many win% below the best led to a position that went badly
VALUE = dict(converted=1.0, held=0.0, lost=-1.0, erred=-1.0, opponent_converted=-1.0, technique_from_opponent=1.0)
OPPONENT = ("opponent_converted", "technique_from_opponent")
# the opponent's conversion segments
SEGMENT_MOVES = 3      # consecutive Stockfish moves, at least
SEGMENT_GAIN = 15.0    # win% gained over the segment, at least
SEGMENT_START = 1.0    # the segment's first move gains at least this (flat moves before the rise are not part of it)
SEGMENT_DIP = 2.0      # "rose steadily": no move of the segment gives back more than this
DECISIVE = 75.0        # the segment ends with Stockfish at this win% or more, or Stockfish won the game
# the lookahead
LOOK_OLD = 0.7         # a neighbour counts from this similarity (in examples.similarity units, mapped by neighbours.threshold)
K = 8
MIN_NEIGHBOURS = 2     # one neighbour is not evidence
GOOD, BAD = 0.5, -0.5  # the similarity-weighted label a move needs to be shown as toward / away
STAND_OUT = 0.25       # ... and it must differ this much from the average of the position's scored moves
TOWARD, AWAY = 3, 2    # moves shown per part
ARCHIVES = ("games_skill10",)

# --- labels from the files -----------------------------------------------------------------------------------------------------

def canonical(board, learner):   # the position with the learner as White
    return board if learner == chess.WHITE else board.mirror()

def claude_color(rows):
    for r in rows:
        if r.get("player") == "Claude":
            return chess.WHITE if r["side"] == "white" else chess.BLACK
    return None

def after(row):   # the position after the row's move, or None
    try:
        board = chess.Board(row["fen_before"])
        board.push_san(row["san"])
        return board
    except (ValueError, KeyError):
        return None

def game_label(rows, k, result_for_claude):
    """The label of the position after Claude's move rows[k] (the opponent to move): erred if one of Claude's moves within
    the next ERR_PLIES plies is a Mistake or Blunder; else converted / held if its win% HORIZON plies on is not more
    than KEPT_DROP lower (converted: the game was won, or it reached WON_AT); else lost."""
    w = rows[k]["win_after"]
    mine = [r for r in rows[k + 1:] if r["player"] == "Claude"]
    if any(r["cls"] in ("Mistake", "Blunder") and r["ply"] - rows[k]["ply"] <= ERR_PLIES for r in mine):
        return "erred"
    later = [r for r in mine if r["ply"] - rows[k]["ply"] <= HORIZON]
    w_later = later[-1]["win_after"] if later else (100.0 if result_for_claude == "won" else 0.0 if result_for_claude == "lost" else 50.0)
    if w_later < w - KEPT_DROP:
        return "lost"
    return "converted" if result_for_claude == "won" or w_later >= WON_AT else "held"

def segments(rows):
    """The opponent's conversion segments in a reviewed game: SEGMENT_MOVES+ consecutive Stockfish moves over which its
    win% rose steadily by SEGMENT_GAIN or more with no Claude blunder in between, ending decisive (DECISIVE) or in a
    won game. [{first, last (row indexes of its first and last Stockfish move), gain, start_win, end_win, transition
    (row index), kind}], the biggest gain first."""
    them = [k for k, r in enumerate(rows) if r["player"] == "Stockfish"]
    lost_game = bool(rows) and rows[-1].get("result_for_claude") == "lost"
    found, run = [], []
    def close():
        while len(run) > 1 and rows[run[0]]["win_after"] - rows[run[0]]["win_before"] < SEGMENT_START:   # the segment starts where the rise does
            run.pop(0)
        if len(run) >= SEGMENT_MOVES:
            start, end = rows[run[0]]["win_before"], rows[run[-1]]["win_after"]
            if end - start >= SEGMENT_GAIN and (end >= DECISIVE or lost_game):
                found.append(dict(first=run[0], last=run[-1], gain=round(end - start, 1), start_win=start, end_win=end, **transition(rows, run)))
    for k in them:
        r = rows[k]
        blundered = run and any(x["player"] == "Claude" and x["cls"] == "Blunder" for x in rows[run[-1] + 1:k])
        if run and (blundered or r["win_after"] < rows[run[-1]]["win_after"] - SEGMENT_DIP):
            close()
            run = []
        run.append(k)
    close()   # (close() trims the run in place, so it is the last use of it)
    return sorted(found, key=lambda s: -s["gain"])

def transition(rows, run):
    """The move of the segment that changed the kind of position: the first trade (a capture), pawn break (a pawn move)
    or king walk in it; without one, the move that gained most."""
    for k in run:
        try:
            board = chess.Board(rows[k]["fen_before"])
            move = board.parse_san(rows[k]["san"])
        except (ValueError, KeyError):
            continue
        kind = ("a trade" if board.is_capture(move) and board.piece_type_at(move.from_square) != chess.PAWN else
                "a pawn break" if board.piece_type_at(move.from_square) == chess.PAWN else
                "a king walk" if board.piece_type_at(move.from_square) == chess.KING and not board.is_castling(move) else None)
        if kind:
            return dict(transition=k, kind=kind)
    return dict(transition=max(run, key=lambda k: rows[k]["win_after"] - rows[k]["win_before"]), kind="a quiet build-up")

def described(board):   # a canonical position ready for the neighbour search, or None
    d = examples.describe(board.fen())
    return d and dict(d, key=" ".join(board.fen().split()[:4]))

def from_game(rows, moves, game, source):
    """The labelled positions of one reviewed game. rows: review_<g>.jsonl; moves: ply -> moves_<g>.jsonl line."""
    me = claude_color(rows)
    if me is None or not rows:
        return []
    last = after(rows[-1])
    result = "drawn"
    if rows[-1].get("result"):   # as the review recorded it (labelled() puts it there)
        result = rows[-1]["result"]
    elif last is not None and last.is_checkmate():
        result = "lost" if last.turn == me else "won"
    rows = [dict(r) for r in rows]
    rows[-1]["result_for_claude"] = result
    out, taken = [], {}
    for k, r in enumerate(rows):
        if r["player"] != "Claude" or r.get("cls") == "Book":
            continue
        board = after(r)
        d = described(canonical(board, me)) if board is not None else None
        if d is None:
            continue
        cited = (moves.get(r["ply"] + 2) or {}).get("cited") or (moves.get(r["ply"]) or {}).get("cited") or []
        taken[k] = len(out)
        out.append(dict(d, label=game_label(rows, k, result), win=r["win_after"], source="own", game=game, ply=r["ply"] + 1, run=source,
                        entries=[i for i in cited if i not in ("I01", "I08")][:2], reason=""))
    for s in segments(rows):
        t = rows[s["transition"]]
        how = f"{s['kind']} (win% {round(100 - s['end_win'], 1)} for you at the end)"
        for k in range(s["first"], s["last"] + 1):
            r = rows[k]
            if r["player"] == "Claude" and k in taken:   # as it happened: Claude's side of the conversion
                out[taken[k]].update(label="opponent_converted", source="opponent", reason=f"Stockfish converted from here by {s['kind']}")
            elif r["player"] == "Stockfish":             # mirrored: Claude in the converting side's seat, after its move
                board = after(r)
                d = described(canonical(board, not me)) if board is not None else None
                if d is not None:
                    out.append(dict(d, label="technique_from_opponent", win=r["win_after"], source="opponent", game=game, ply=r["ply"] + 1, run=source,
                                    entries=[], reason=f"Stockfish won from a position like this by {s['kind']}", segment_fen=t["fen_before"]))
    return out

def from_tests(path, source):
    """The labelled positions of a puzzle or transfer file: the position each answer led to. A move that lost TEST_LOSS
    or more against the best went badly (lost); another one was held."""
    out = []
    try:
        rows = [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]
    except (OSError, ValueError):
        return out
    for r in rows:
        if r.get("kind") == "reveal" or not r.get("fen") or not r.get("move") or r.get("win") is None or r.get("best_win") is None:
            continue
        try:
            board = chess.Board(r["fen"])
            me = board.turn
            board.push_san(r["move"])
        except ValueError:
            continue
        d = described(canonical(board, me))
        if d is None:
            continue
        name = os.path.basename(path)
        game = str(r.get("source") or "")
        out.append(dict(d, label="lost" if r["best_win"] - r["win"] >= TEST_LOSS else "held", win=r["win"], source="own",
                        game=int(game.split()[-1]) if game.startswith("game ") and game.split()[-1].isdigit() else None,
                        ply=r.get("ply"), run=source, file=name, entries=[i for i in (r.get("cited") or []) if i not in ("I01", "I08")][:2], reason=""))
    return out

_index = {}

def labelled(games_dir=None):
    """Every labelled position of this run and the archived ones (see the module text), read again only when a file
    grows or is added. Each: {fen, key, mover, phase, tags, material, pawns, label, win, source, game, ply, run, entries, reason}."""
    games_dir = os.path.abspath(games_dir or match.GAMES_DIR)
    if os.path.basename(games_dir) == "drills":
        games_dir = os.path.dirname(games_dir)
    folders = [games_dir] + [os.path.join(os.path.dirname(games_dir), a) for a in ARCHIVES]
    files = sorted(f for d in folders for pattern in ("review_*.jsonl", os.path.join("drills", "puzzle_*.jsonl"), os.path.join("drills", "transfer_*.jsonl"))
                   for f in glob.glob(os.path.join(d, pattern)))
    key = (games_dir, len(files), sum(os.path.getsize(f) for f in files))
    if key not in _index:
        out = []
        for f in files:
            run = os.path.basename(os.path.dirname(f) if os.path.basename(os.path.dirname(f)) != "drills" else os.path.dirname(os.path.dirname(f)))
            name = os.path.basename(f)
            if name.startswith("review_"):
                try:
                    rows = [json.loads(l) for l in open(f, encoding="utf-8") if l.strip()]
                    g = int(name[len("review_"):-len(".jsonl")])
                except (OSError, ValueError):
                    continue
                moves = {}
                mpath = os.path.join(os.path.dirname(f), f"moves_{g}.jsonl")
                if os.path.exists(mpath):
                    moves = {m["ply"]: m for m in (json.loads(l) for l in open(mpath, encoding="utf-8") if l.strip())}
                summary = os.path.join(os.path.dirname(f), f"review_{g}.json")
                if rows and os.path.exists(summary):   # the result as the review recorded it (a game can end without mate)
                    try:
                        res, me = json.load(open(summary, encoding="utf-8")).get("result"), claude_color(rows)
                        rows[-1] = dict(rows[-1], result="drawn" if res == "1/2-1/2" else
                                        "won" if (res == "1-0") == (me == chess.WHITE) and res in ("1-0", "0-1") else "lost" if res in ("1-0", "0-1") else None)
                    except (OSError, ValueError):
                        pass
                out += from_game(rows, moves, g, run)
            else:
                out += from_tests(f, run)
        _index.clear()
        _index[key] = out
    return _index[key]

# --- the lookahead ---------------------------------------------------------------------------------------------------------------

def techniques(leaves, before, board, me):
    """Endgame entries whose material signature matches the position the move reaches, when the move changed the
    material (a trade into a known endgame type): [ids]."""
    sig = features.material_signature(board, me)
    if sig == features.material_signature(before, me) or phases.phase(board) != "endgame":
        return []
    return [l["id"] for l in leaves if any(features.signature_matches(sig, w) for w in (l.get("index") or {}).get("material_signature") or [])][:2]

def score_move(here, pool, floor):
    """The move's evidence: the K nearest labelled positions at or above the floor. Returns None with fewer than
    MIN_NEIGHBOURS, else {score (the similarity-weighted label), n, near (the neighbours, nearest first)}."""
    near = sorted(((neighbours.similarity(here, p), n) for n, p in enumerate(pool)), key=lambda x: (-x[0], x[1]))
    near = [(s, pool[n]) for s, n in near[:K] if s >= floor]
    if len(near) < MIN_NEIGHBOURS:
        return None
    weight = sum(s for s, _ in near)
    return dict(score=round(sum(s * VALUE[p["label"]] for s, p in near) / weight, 3), n=len(near), near=near)

def lookahead(board, me=None, leaves=(), games_dir=None, skip=None):
    """{toward: [...], away: [...], scored, legal}: the moves whose resulting positions resemble labelled ones. Each shown
    move: {san, score, n, label, source (own | opponent), like (game and ply), shares, entries, technique, reason}.
    skip(position, key of the position the move reaches) -> True leaves a labelled position out (the offline check: the
    position's own game, and the very same position)."""
    me = board.turn if me is None else me
    index = labelled(games_dir)
    floor = neighbours.threshold(LOOK_OLD)
    by_phase = collections.defaultdict(list)
    for p in index:
        by_phase[(p["phase"], p["mover"])].append(p)
    scored = []
    for move in board.legal_moves:
        nxt = board.copy(stack=False)
        nxt.push(move)
        here = described(canonical(nxt, me))
        if here is None:
            continue
        pool = [p for p in by_phase.get((here["phase"], here["mover"]), ()) if not (skip and skip(p, here["key"]))]
        found = score_move(here, pool, floor)
        if found:
            s, best = found["near"][0]
            sources = collections.Counter()
            for sim, p in found["near"]:
                sources[p["source"]] += sim
            scored.append(dict(san=board.san(move), score=found["score"], n=found["n"], label=best["label"], source=sources.most_common(1)[0][0],
                               like=f"game {best['game']}" if best.get("game") is not None else "a test position", similarity=s,
                               shares=neighbours.shared(here, best), entries=best.get("entries") or [], reason=best.get("reason") or "",
                               technique=techniques(leaves, board, nxt, me)))
    mean = sum(m["score"] for m in scored) / len(scored) if scored else 0.0
    toward = sorted((m for m in scored if m["score"] >= GOOD and m["score"] - mean >= STAND_OUT), key=lambda m: (-m["score"], -m["n"], m["san"]))[:TOWARD]
    away = sorted((m for m in scored if m["score"] <= BAD and m["score"] - mean <= -STAND_OUT), key=lambda m: (m["score"], -m["n"], m["san"]))[:AWAY]
    return dict(toward=toward, away=away, scored=len(scored), legal=board.legal_moves.count())

WORDS = dict(converted="you went on to convert", held="you held", lost="went downhill for you", erred="you erred within two moves",
             opponent_converted="Stockfish converted against you", technique_from_opponent="Stockfish won with your side of it")

def line(m):
    share = m["shares"].split(";")[0]
    what = m["reason"] or WORDS[m["label"]]
    origin = "the opponent's technique" if m["source"] == "opponent" else "your own games"
    return (f"- {m['san']}: like {m['like']} ({m['n']} similar positions, from {origin}; "
            f"shares {share}) - {what}" + (f"; entry {', '.join(m['entries'])} applied there" if m["entries"] else "")
            + (f"; reaches an endgame covered by {', '.join(m['technique'])}" if m["technique"] else ""))

def block(found, target=""):
    """The prompt section ("" when there is nothing to show). target: the lines of targets.block, shown first."""
    if not found or not (found["toward"] or found["away"] or target):
        return ""
    text = "WHERE YOUR MOVES LEAD (stored positions like the ones these moves reach; a hint from code, you decide):\n" + target
    if found["toward"]:
        text += "Moves toward positions you know:\n" + "\n".join(line(m) for m in found["toward"]) + "\n"
    if found["away"]:
        text += "Moves toward positions that went badly:\n" + "\n".join(line(m) for m in found["away"]) + "\n"
    return text + "\n"

def fields(found, played=None):   # what a move row records: what was shown, and whether a shown move was played
    if not found:
        return dict(lookahead=None, lookahead_played=None)
    shown = dict(toward=[m["san"] for m in found["toward"]], away=[m["san"] for m in found["away"]],
                 sources={m["san"]: m["source"] for m in found["toward"] + found["away"]})
    return dict(lookahead=shown, lookahead_played="toward" if played in shown["toward"] else "away" if played in shown["away"] else None)
