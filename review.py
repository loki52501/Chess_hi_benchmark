import chess, chess.engine, chess.pgn, json, math, os, sys
import match, phase as phases   # Stockfish path and games folder; the phase of a position

REVIEW_DEPTH = 18     # how deep full-strength Stockfish checks every position
REVIEW_THREADS = 2    # CPU threads for the review engine
TEACH_PLIES = 8       # plies of the line shown after a move (the punishment) and of each top-3 line
TEACH_TOP = 3         # engine moves kept for Claude's Mistakes and Blunders (what it should have considered)
MATE_CP = 10000       # a forced mate counts as +-10000 centipawns
CLASSES = ["Book", "Great", "Best", "Excellent", "Good", "Inaccuracy", "Mistake", "Miss", "Blunder"]
GOOD_OR_BETTER = {"Book", "Great", "Best", "Excellent", "Good"}
WORSE_THAN_GOOD = {"Inaccuracy", "Mistake", "Miss", "Blunder"}
PHASES = phases.PHASES
SEGMENT = 10          # accuracy and class counts are also given per this many full moves
TURNING_WIN = 45      # the turning point: Claude's last move with at least this win% before it never came back
NAGS = {"Great": chess.pgn.NAG_BRILLIANT_MOVE, "Best": chess.pgn.NAG_GOOD_MOVE, "Inaccuracy": chess.pgn.NAG_DUBIOUS_MOVE,
        "Mistake": chess.pgn.NAG_MISTAKE, "Miss": chess.pgn.NAG_MISTAKE, "Blunder": chess.pgn.NAG_BLUNDER}   # !! ! ?! ? ? ??
MARKS = {"Great": "!!", "Mistake": "?", "Miss": "MISS", "Blunder": "??"}   # flagged in the printed move list
SLIDE_MOVES = 5       # a "missed slide": over this many Claude moves ...
SLIDE_DROP = 8        # ... the engine win% fell this much while Claude's own TREND kept saying same/better

# a few main lines; a move in the first 8 plies is "Book" if the game so far is the start of one of these
BOOK_LINES = [line.split() for line in [
    "e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6", "e4 e5 Nf3 Nc6 Bb5 Nf6 O-O Nxe4", "e4 e5 Nf3 Nc6 Bc4 Bc5 c3 Nf6",
    "e4 e5 Nf3 Nc6 Bc4 Nf6 d3 Be7", "e4 e5 Nf3 Nc6 d4 exd4 Nxd4 Nf6", "e4 e5 Nf3 Nf6 Nxe5 d6 Nf3 Nxe4",
    "e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6", "e4 c5 Nf3 Nc6 d4 cxd4 Nxd4 Nf6", "e4 c5 Nf3 e6 d4 cxd4 Nxd4 Nf6",
    "e4 e6 d4 d5 Nc3 Nf6 Bg5 Be7", "e4 c6 d4 d5 Nc3 dxe4 Nxe4 Bf5", "e4 d5 exd5 Qxd5 Nc3 Qa5 d4 Nf6",
    "d4 d5 c4 e6 Nc3 Nf6 Bg5 Be7", "d4 d5 c4 c6 Nf3 Nf6 Nc3 dxc4", "d4 d5 c4 dxc4 Nf3 Nf6 e3 e6",
    "d4 Nf6 c4 g6 Nc3 Bg7 e4 d6", "d4 Nf6 c4 e6 Nc3 Bb4 e3 O-O", "d4 Nf6 c4 e6 Nf3 b6 g3 Ba6",
    "c4 e5 Nc3 Nf6 Nf3 Nc6 g3 d5", "Nf3 d5 g3 Nf6 Bg2 e6 O-O Be7"]]

def win_pct(cp):   # chance of winning (0-100) for the side whose eval this is
    return 50 + 50 * (2 / (1 + math.exp(-0.00368208 * cp)) - 1)

def move_accuracy(loss):   # 100 = perfect move, 0 = threw the game away
    return max(0.0, min(100.0, 103.1668 * math.exp(-0.04354 * loss) - 3.1669))

def experiment_phase(headers):
    """The experiment phase of a game from its PGN headers: "ladder" for every rating-ladder game (it has a StockfishElo),
    else the phase number (older games without one: 2 if the safety check was on, else 1)."""
    if headers.get("StockfishElo") or headers.get("Phase") == "ladder":
        return "ladder"
    return int(headers.get("Phase") or (2 if headers.get("SafetyCheck") == "on" else 1))

phase = phases.phase   # shared with play

def is_book(sans):   # sans = every move of the game up to and including this one
    return len(sans) <= 8 and any(line[:len(sans)] == sans for line in BOOK_LINES)

def classify(loss, played_best, cp_best, cp_after, win_best, win_second=None, book=False, recapture=False):
    """chess.com-style class. All numbers are from the mover's side; win_second = engine's 2nd-best line (None if only one move).
    A recapture on the square the previous move captured on, or an only legal move, is never Great (still Best)."""
    if book:
        return "Book"
    if played_best:
        return "Great" if win_second is not None and win_best - win_second >= 15 and not recapture else "Best"
    if cp_best >= 200 and cp_after < 100:   # was winning (or had a mate) and let it slip
        return "Miss"
    for limit, name in ((2, "Excellent"), (5, "Good"), (10, "Inaccuracy"), (20, "Mistake")):
        if loss < limit:
            return name
    return "Blunder"

def evaluate(engine, board):
    """[(cp, pv), ...] for the top 2 lines, cp from the side to move. A finished game is scored directly."""
    if board.is_checkmate():
        return [(-MATE_CP, [])]
    if board.is_game_over():   # stalemate, insufficient material, 75-move rule, repetition
        return [(0, [])]
    infos = engine.analyse(board, chess.engine.Limit(depth=REVIEW_DEPTH), multipv=2)
    return [(info["score"].pov(board.turn).score(mate_score=MATE_CP), info.get("pv", [])) for info in infos]

def move_number(row):   # "23." for White, "23..." for Black
    return f"{(row['ply'] + 1) // 2}{'.' if row['side'] == 'white' else '...'}"

def label(row):   # "Best", or "Mistake, -12.4%, best was Kd5" for anything worse than Good
    if row["cls"] in WORSE_THAN_GOOD:
        return f"{row['cls']}, -{row['loss']:.1f}%, best was {row['best_san']}"
    return row["cls"]

def pv_san(board, pv, plies=5):
    return board.copy().variation_san(pv[:plies]) if pv else ""

def top_lines(engine, board, n=TEACH_TOP):
    """[{san, win, line}]: the engine's best n moves with win% for the side to move and their lines."""
    if board.is_game_over():
        return []
    infos = engine.analyse(board, chess.engine.Limit(depth=REVIEW_DEPTH), multipv=n)
    return [dict(san=board.san(i["pv"][0]), win=round(win_pct(i["score"].pov(board.turn).score(mate_score=MATE_CP)), 2),
                 line=board.variation_san(i["pv"][:TEACH_PLIES])) for i in infos if i.get("pv")]

def players(game):   # {chess.WHITE: "Claude", chess.BLACK: "Stockfish"} from the PGN headers
    return {color: "Claude" if game.headers.get(side, "").startswith("Claude") else "Stockfish"
            for color, side in ((chess.WHITE, "White"), (chess.BLACK, "Black"))}

CLAUDE_FIELDS = ("self_eval", "trend", "why", "retrieved", "cited")   # copied from moves_<i>.jsonl onto Claude's moves

def review_pgn(game, engine, claude_moves=None):
    """One dict per move (both sides). Each position is analysed once: the position after move n is the one before n+1.
    claude_moves: ply -> what match.py recorded for Claude's move (its own EVAL/TREND/WHY, lesson ids)."""
    claude_moves = claude_moves or {}
    who = players(game)
    board, moves, sans = game.board(), list(game.mainline_moves()), []
    lines = evaluate(engine, board)
    rows, captured_on = [], None   # captured_on: the square the previous move captured on
    for ply, move in enumerate(moves, 1):
        mover, fen, ph = board.turn, board.fen(), phase(board)
        (cp_best, best_pv), second = lines[0], (lines[1] if len(lines) > 1 else None)
        san = board.san(move)
        best_san = board.san(best_pv[0]) if best_pv else san
        best_line = pv_san(board, best_pv)
        capture = board.is_capture(move)
        recapture = capture and move.to_square == captured_on
        captured_on = move.to_square if capture else None
        sans.append(san)
        before = board.copy(stack=False)
        board.push(move)
        lines = evaluate(engine, board)
        cp_after = -lines[0][0]                      # back to the mover's side
        played_best = bool(best_pv) and move == best_pv[0]
        win_before, win_after = win_pct(cp_best), win_pct(cp_after)
        loss = 0.0 if played_best else max(0.0, win_before - win_after)
        win_second = win_pct(second[0]) if second else None
        cls = classify(loss, played_best, cp_best, cp_after, win_before, win_second, is_book(sans), recapture)
        row = dict(ply=ply, side="white" if mover == chess.WHITE else "black", player=who[mover],
                   fen_before=fen, san=san, best_san=best_san, best_pv_san=best_line, recapture=recapture,
                   cp_before=cp_best, cp_after=cp_after, win_before=round(win_before, 2),
                   win_after=round(win_after, 2), loss=round(loss, 2), cls=cls, phase=ph,
                   multipv_gap=round(win_before - win_second, 2) if second else None)   # how much worse the 2nd-best move was
        row["line_after"] = before.variation_san([move] + list(lines[0][1])[:TEACH_PLIES - 1])   # what followed: the punishment
        if row["player"] == "Claude" and cls in ("Mistake", "Blunder"):
            row["top3"] = top_lines(engine, before)
        if row["player"] == "Claude":
            recorded = claude_moves.get(ply, {})
            first = recorded.get("first_move")
            if recorded.get("safety_changed") and first and first != san:   # the safety check changed the move: was that better?
                try:
                    alt = before.copy()
                    alt.push_san(first)
                    row.update(first_move=first, first_move_win=round(win_pct(-evaluate(engine, alt)[0][0]), 2))
                    row["safety_better"] = row["win_after"] > row["first_move_win"]
                except ValueError:
                    pass
            before_veto = recorded.get("veto_first")
            if recorded.get("veto_changed") and before_veto and before_veto != san:   # the veto changed the move: was that better?
                try:
                    alt = before.copy()
                    alt.push_san(before_veto)
                    row.update(veto_first=before_veto, veto_first_win=round(win_pct(-evaluate(engine, alt)[0][0]), 2))
                    row["veto_better"] = row["win_after"] > row["veto_first_win"]
                except ValueError:
                    pass
            before_proof = recorded.get("proof_first")
            if recorded.get("proof_changed") and before_proof and before_proof != san:   # the move proof changed the move: was that better, and by how much?
                try:
                    alt = before.copy()
                    alt.push_san(before_proof)
                    row.update(proof_first=before_proof, proof_first_win=round(win_pct(-evaluate(engine, alt)[0][0]), 2))
                    row["proof_better"] = row["win_after"] > row["proof_first_win"]
                    row["proof_gain"] = round(row["win_after"] - row["proof_first_win"], 2)
                except ValueError:
                    pass
            if recorded.get("twice_how"):   # asked twice: the first answer (what Claude would have played) and the second, rated when they are not the move played
                row.update(twice_first=recorded.get("twice_first"), twice_second=recorded.get("twice_second"), twice_how=recorded.get("twice_how"), twice_final=recorded.get("twice_final"))
                for name in ("first", "second"):
                    other = recorded.get("twice_" + name)
                    if not other or other == san:
                        continue
                    try:
                        alt = before.copy()
                        alt.push_san(other)
                        cp_other = -evaluate(engine, alt)[0][0]
                    except ValueError:
                        continue
                    win_other = win_pct(cp_other)
                    row[f"twice_{name}_win"] = round(win_other, 2)
                    if name == "first":
                        loss_first = 0.0 if other == best_san else max(0.0, win_before - win_other)
                        row["twice_first_loss"] = round(loss_first, 2)
                        row["twice_first_cls"] = classify(loss_first, other == best_san, cp_best, cp_other, win_before, win_second, False, False)
                        row["twice_gain"] = round(row["win_after"] - win_other, 2)   # the move played against the first answer
            row.update({k: recorded.get(k, [] if k in ("retrieved", "cited") else None) for k in CLAUDE_FIELDS})
        rows.append(row)
    return rows

def load_review(i, games_dir=None):   # (rows, summary) from the files review_game wrote, or (None, None)
    games_dir = games_dir or match.GAMES_DIR
    rows_path, summary_path = f"{games_dir}/review_{i}.jsonl", f"{games_dir}/review_{i}.json"
    if not (os.path.exists(rows_path) and os.path.exists(summary_path)):
        return None, None
    rows = [json.loads(l) for l in open(rows_path, encoding="utf-8") if l.strip()]
    return rows, json.load(open(summary_path, encoding="utf-8"))

def load_claude_moves(games_dir, i):   # ply -> the line match.py wrote for that Claude move
    p = f"{games_dir}/moves_{i}.jsonl"
    return {m["ply"]: m for m in (json.loads(l) for l in open(p, encoding="utf-8") if l.strip())} if os.path.exists(p) else {}

def write_annotated(game, rows, summary, path):
    """game_<i>_annotated.pgn: every move gets its class as a comment and a NAG (!!, !, ?!, ?, ??)."""
    node = game
    for row in rows:
        node = node.variations[0]
        if row["cls"] in NAGS:
            node.nags.add(NAGS[row["cls"]])
        node.comment = label(row)
    w, b = summary["sides"]["white"], summary["sides"]["black"]
    game.headers["Annotator"] = f"review.py, Stockfish depth {REVIEW_DEPTH}"
    game.comment = f"Accuracy: White {w['accuracy']}, Black {b['accuracy']}"
    with open(path, "w", encoding="utf-8") as f:
        f.write(str(game) + "\n\n")

def print_moves(rows):
    print("\nClaude's moves:")
    for r in rows:
        if r["player"] == "Claude":
            detail = f"(-{r['loss']:.1f}%, best {r['best_san']})" if r["cls"] in WORSE_THAN_GOOD else ""
            print(f"{MARKS.get(r['cls'], ''):>5}  {move_number(r) + ' ' + r['san']:14}{r['cls']:12}{detail}")

def print_pairs(rows):
    before = lambda k: rows[k - 1] if k else None
    print("\nStockfish's Great moves - what Claude didn't see coming:")
    greats = [(k, r) for k, r in enumerate(rows) if r["player"] == "Stockfish" and r["cls"] == "Great"]
    for k, r in greats:
        prev = before(k)
        after = f"after Claude's {move_number(prev)} {prev['san']} ({prev['cls']}), " if prev else ""
        print(f"  {after}Stockfish found {move_number(r)} {r['san']}!! (the next best move was {r['multipv_gap']:.1f}% worse)")
    if not greats:
        print("  (none)")
    print("\nClaude's misses - what Claude could have won:")
    misses = [(k, r) for k, r in enumerate(rows) if r["player"] == "Claude" and r["cls"] == "Miss"]
    for k, r in misses:
        prev = before(k)
        after = f"after Stockfish's {move_number(prev)} {prev['san']} ({prev['cls']}), " if prev else ""
        print(f"  {after}Claude played {move_number(r)} {r['san']} instead of {r['best_san']} "
              f"({r['cp_before'] / 100:+.1f} -> {r['cp_after'] / 100:+.1f}); line: {r['best_pv_san']}")
    if not misses:
        print("  (none)")

def summarize(rows, game):
    sides = {}
    for side in ("white", "black"):
        mine = [r for r in rows if r["side"] == side]
        acc = lambda rs: round(sum(move_accuracy(r["loss"]) for r in rs) / len(rs), 1) if rs else None
        sides[side] = dict(player=next((r["player"] for r in mine), None), moves=len(mine), accuracy=acc(mine),
                           accuracy_by_phase={p: acc([r for r in mine if r["phase"] == p]) for p in PHASES},
                           moves_by_phase={p: sum(r["phase"] == p for r in mine) for p in PHASES},
                           counts={c: sum(r["cls"] == c for r in mine) for c in CLASSES})
        sides[side]["segments"] = segments(mine, acc)
    return dict(white=game.headers.get("White"), black=game.headers.get("Black"), result=game.headers.get("Result"),
                memory=game.headers.get("Memory", "on"), safety_check=game.headers.get("SafetyCheck", "off"),
                phase=experiment_phase(game.headers),
                stockfish_elo=int(game.headers["StockfishElo"]) if game.headers.get("StockfishElo") else None, depth=REVIEW_DEPTH, sides=sides, calibration=calibration(rows), turning_point=turning_point(rows),
                opponent_mistakes=opponent_mistakes(rows), transitions=phases.transitions(game))

def segment_name(row):   # "1-10", "11-20", ... by full move number
    start = ((row["ply"] + 1) // 2 - 1) // SEGMENT * SEGMENT + 1
    return f"{start}-{start + SEGMENT - 1}"

def segments(rows, acc):   # {"1-10": {moves, accuracy, counts}, ...} for one side
    found = {}
    for r in rows:
        found.setdefault(segment_name(r), []).append(r)
    return {name: dict(moves=len(rs), accuracy=acc(rs), counts={c: n for c in CLASSES if (n := sum(r["cls"] == c for r in rs))})
            for name, rs in found.items()}

def turning_point(rows):
    """Claude's last move with win% >= TURNING_WIN, after which its win% stayed below that to the end. None if it recovered."""
    mine = [r for r in rows if r["player"] == "Claude"]
    if not mine or mine[-1]["win_after"] >= TURNING_WIN:
        return None
    last = next((r for r in reversed(mine) if r["win_before"] >= TURNING_WIN), None)
    if last is None:
        return None
    return dict(ply=last["ply"], move_number=(last["ply"] + 1) // 2, san=last["san"], best_san=last["best_san"],
                fen=last["fen_before"], win_before=last["win_before"], win_after=last["win_after"], phase=last["phase"],
                cls=last["cls"])

def worst_mistake(rows):
    """Claude's worst Mistake or Blunder of the game (most win% lost), in the turning point's form - what is drilled
    after a game that was not lost, or that has no turning point. None if the game has neither."""
    bad = [r for r in rows if r["player"] == "Claude" and r["cls"] in ("Mistake", "Blunder")]
    if not bad:
        return None
    worst = max(bad, key=lambda r: (r["loss"], -r["ply"]))
    return dict(ply=worst["ply"], move_number=(worst["ply"] + 1) // 2, san=worst["san"], best_san=worst["best_san"],
                fen=worst["fen_before"], win_before=worst["win_before"], win_after=worst["win_after"], phase=worst["phase"],
                cls=worst["cls"])

def opponent_mistakes(rows):
    """Every Stockfish Inaccuracy/Mistake/Blunder/Miss and whether Claude's next move punished it (Best or Great) or missed it."""
    found = []
    for k, r in enumerate(rows):
        if r["player"] == "Stockfish" and r["cls"] in WORSE_THAN_GOOD:
            reply = rows[k + 1] if k + 1 < len(rows) else None
            found.append(dict(ply=r["ply"], move_number=(r["ply"] + 1) // 2, san=r["san"], cls=r["cls"], loss=r["loss"],
                              phase=r["phase"], reply=reply["san"] if reply else None, reply_cls=reply["cls"] if reply else None,
                              best_reply=reply["best_san"] if reply else None,
                              punished=bool(reply) and reply["cls"] in ("Best", "Great")))
    return found

def correlation(xs, ys):   # Pearson; None if too few points or no variation
    if len(xs) < 3:
        return None
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sx, sy = math.sqrt(sum((x - mx) ** 2 for x in xs)), math.sqrt(sum((y - my) ** 2 for y in ys))
    return round(sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy), 3) if sx and sy else None

def missed_slides(mine):
    """Stretches where the engine win% fell SLIDE_DROP+ over SLIDE_MOVES Claude moves while every TREND said same/better."""
    windows = [(k, k + SLIDE_MOVES - 1) for k in range(len(mine) - SLIDE_MOVES + 1)
               if mine[k]["win_before"] - mine[k + SLIDE_MOVES - 1]["win_after"] >= SLIDE_DROP
               and all(r.get("trend") in ("same", "better") for r in mine[k:k + SLIDE_MOVES])]
    merged = []
    for start, end in windows:   # overlapping windows become one stretch
        if merged and start <= merged[-1][1]:
            merged[-1][1] = end
        else:
            merged.append([start, end])
    slides = []
    for start, end in merged:
        part = mine[start:end + 1]
        slides.append(dict(from_move=(part[0]["ply"] + 1) // 2, to_move=(part[-1]["ply"] + 1) // 2,
                           win_drop=round(part[0]["win_before"] - part[-1]["win_after"], 1),
                           trends=[r["trend"] for r in part], whys=[r.get("why") for r in part],
                           fen_start=part[0]["fen_before"], fen_end=part[-1]["fen_before"],
                           best_pv_start=part[0]["best_pv_san"]))
    return slides

SIGN_SHARE, SIGN_PAIRS = 0.75, 4   # eval_sign: the share of the clear pairs that must agree, and the fewest clear pairs to judge

def eval_sign(pairs, black):
    """Whose side Claude's own evaluations in a game are from. The answer format did not say (games before the format
    named the side), and in some games as Black Claude gave them from White's side. pairs: [(own eval, the review's
    value from Claude's side)]. Judged only for a game as Black, on the clear pairs (review at 1.0 or more either way,
    own eval at 0.5 or more either way): +1 = Claude's side (also with fewer than SIGN_PAIRS clear pairs), -1 = the
    other side (the caller turns the sign), 0 = mixed (the game's evaluations are left out)."""
    clear = [(a, b) for a, b in pairs if abs(b) >= 1.0 and abs(a) >= 0.5]
    if not black or len(clear) < SIGN_PAIRS:
        return 1
    same = sum((a > 0) == (b > 0) for a, b in clear)
    return 1 if same >= SIGN_SHARE * len(clear) else -1 if len(clear) - same >= SIGN_SHARE * len(clear) else 0

SIGN_NAMES = {1: "own side", -1: "flipped", 0: "mixed"}

def calibration(rows):
    """How well Claude's own EVAL matched the engine (after its move, in pawns, both clipped to +-5). eval_sign says
    how the evaluations were read: 'own side', 'flipped' (given from the other side: the sign is turned before the
    comparison) or 'mixed' (no numbers for this game)."""
    mine = [r for r in rows if r["player"] == "Claude"]
    pairs = [(r["self_eval"], max(-5.0, min(5.0, r["cp_after"] / 100))) for r in mine if r.get("self_eval") is not None]
    if not pairs:
        return dict(moves_with_eval=0, mae=None, correlation=None, missed_slides=missed_slides(mine))
    sign = eval_sign(pairs, black=mine[0]["ply"] % 2 == 0)
    if sign == 0:
        return dict(moves_with_eval=len(pairs), mae=None, correlation=None, eval_sign=SIGN_NAMES[sign], missed_slides=missed_slides(mine))
    pairs = [(sign * a, b) for a, b in pairs]
    own, engine = zip(*pairs)
    return dict(moves_with_eval=len(pairs), mae=round(sum(abs(a - b) for a, b in pairs) / len(pairs), 2),
                correlation=correlation(own, engine), eval_sign=SIGN_NAMES[sign], missed_slides=missed_slides(mine))

def print_table(summary):
    w, b = summary["sides"]["white"], summary["sides"]["black"]
    print(f"{'':16}{w['player'] + ' (White)':>20}{b['player'] + ' (Black)':>20}")
    print(f"{'Accuracy':16}{w['accuracy'] or 0:>20.1f}{b['accuracy'] or 0:>20.1f}")
    for c in CLASSES:
        print(f"{c:16}{w['counts'][c]:>20}{b['counts'][c]:>20}")
    for p in PHASES:
        fmt = lambda s: f"{s['accuracy_by_phase'][p]:.1f} ({s['moves_by_phase'][p]})" if s['accuracy_by_phase'][p] is not None else "-"
        print(f"{'acc ' + p:16}{fmt(w):>20}{fmt(b):>20}")

def review_game(i, games_dir=None, engine=None, quiet=False):
    """Review game i, write review_<i>.jsonl + review_<i>.json, return (rows, summary)."""
    games_dir = games_dir or match.GAMES_DIR
    own_engine = engine is None
    if own_engine:
        engine = chess.engine.SimpleEngine.popen_uci(match.STOCKFISH)   # no Skill Level = full strength
        engine.configure({"Threads": REVIEW_THREADS, "Hash": 64})
    game = chess.pgn.read_game(open(f"{games_dir}/game_{i}.pgn", encoding="utf-8"))
    try:
        rows = review_pgn(game, engine, load_claude_moves(games_dir, i))
    finally:
        if own_engine:
            engine.quit()
    summary = dict(game=i, **summarize(rows, game))
    with open(f"{games_dir}/review_{i}.jsonl", "w", encoding="utf-8") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)
    with open(f"{games_dir}/review_{i}.json", "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)
    write_annotated(game, rows, summary, f"{games_dir}/game_{i}_annotated.pgn")
    if not quiet:
        print(f"\nReview of game {i} ({summary['result']}), depth {REVIEW_DEPTH}")
        print_table(summary)
        print_moves(rows)
        print_pairs(rows)
        print_calibration(summary["calibration"])
        print_extra(summary)
    return rows, summary

def print_extra(summary):   # segments, turning point, the opponent's mistakes, phase changes
    me = next((s for s in summary["sides"].values() if s["player"] == "Claude"), None)
    if me:
        print("\nClaude per 10 moves: " + "  ".join(f"{name} {seg['accuracy']}" for name, seg in me["segments"].items()))
    tp = summary["turning_point"]
    print("\nTurning point: " + (f"{tp['move_number']}. {tp['san']} ({tp['cls']}, win% {tp['win_before']} -> {tp['win_after']}, "
                                 f"best {tp['best_san']}, {tp['phase']})" if tp else "none (Claude never fell below 45% for good)"))
    print("Stockfish mistakes: " + (", ".join(f"{m['move_number']}...{m['san']} ({m['cls']}) "
                                               f"{'punished' if m['punished'] else 'missed, best ' + str(m['best_reply'])}"
                                               for m in summary["opponent_mistakes"]) or "none"))
    print("Phase changes: " + (", ".join(f"move {t['move_number']} {t['from']} -> {t['to']} ({t['reason']})"
                                         for t in summary["transitions"]) or "none"))

def print_calibration(cal):
    print("\nClaude's self-assessment vs the engine:")
    if not cal["moves_with_eval"]:
        print("  (no EVAL lines in this game)")
    else:
        print(f"  {cal['moves_with_eval']} moves with an EVAL, mean error {cal['mae']} pawns, correlation {cal['correlation']}")
    for s in cal["missed_slides"]:
        print(f"  missed slide: moves {s['from_move']}-{s['to_move']}, engine win% -{s['win_drop']}, Claude said {'/'.join(s['trends'])}")

if __name__ == "__main__":   # python review.py 3 [4 5 ...] [--dir games_full]
    args = sys.argv[1:]
    games_dir = args[args.index("--dir") + 1] if "--dir" in args else None
    numbers = [int(a) for a in args if a.isdigit()]
    if not numbers:
        sys.exit("usage: python review.py <game number> [more numbers] [--dir games_folder]")
    for n in numbers:
        review_game(n, games_dir)
