"""Replay drills after a lost game: from the turning point, play again (normal pipeline) until Claude wins, up to 10
attempts. Before the first attempt and after each failed one Claude writes a drill analysis with the engine review of
the failed attempt; its general fix goes into memory.yaml (at most 3 changes per drill, low confidence) and is only
raised to learned after a win and a transfer test on 3 similar positions from other games."""
import copy, glob, json, os, re
import chess, chess.engine, chess.pgn
import yaml
import features, learn, match, memory, review

MAX_ATTEMPTS = 10
MAX_CHANGES = 3              # knowledge changes per drill (counted apart from the game's 6)
LOW_CONFIDENCE, LEARNED_CONFIDENCE = 0.3, 0.6
TRANSFER_POSITIONS = 3       # positions from other games with a similar signature
TRANSFER_NEEDED = 2          # handled positions needed to count the knowledge as learned
TRANSFER_MOVES = 10          # Claude moves played from each transfer position
TRANSFER_DROP = 10           # "handled" = not lost and the engine win% fell by less than this
RETRY_AFTER_GAMES = 5
TIMEOUT = 600
FIELDS = ("my_mistake", "opponent_good_move", "what_i_should_play", "general_fix", "changed_since_last_attempt")

def folder():
    return match.games_file("drills")

def drill_path(drill):
    return os.path.join(folder(), f"drill_{drill['game']}_{drill['move']}.yaml")

def save(drill):
    os.makedirs(folder(), exist_ok=True)
    with open(drill_path(drill), "w", encoding="utf-8") as f:
        yaml.safe_dump(drill, f, sort_keys=False, allow_unicode=True, width=110)

def new_drill(game_i, summary):   # None when there is no turning point to drill from
    tp = summary.get("turning_point")
    if not tp:
        return None
    color = "white" if " " in tp["fen"] and tp["fen"].split()[1] == "w" else "black"
    return dict(game=game_i, move=tp["move_number"], fen=tp["fen"], phase=tp["phase"], win=tp["win_before"], color=color,
                played=tp["san"], best=tp["best_san"], status="open", attempts=[], analyses=[], changes=[], transfer=None)

# --- the analysis --------------------------------------------------------------------------------------------------

def parse_analysis(reply):
    found = {f: (m.group(1).strip() if (m := re.search(rf"<{f}>(.*?)</{f}>", reply or "", re.S)) else "") for f in FIELDS}
    block = re.search(r"<knowledge>(.*?)</knowledge>", reply or "", re.S)
    try:
        changes = (yaml.safe_load(block.group(1)) or []) if block else []
    except yaml.YAMLError:
        changes = None
    return found, changes if isinstance(changes, list) else None

def review_lines(rows, limit=8):   # the key moments of an attempt: Claude's bad moves and Stockfish's Great moves
    out = []
    for r in rows:
        if (r["player"] == "Claude" and r["cls"] in review.WORSE_THAN_GOOD) or (r["player"] == "Stockfish" and r["cls"] == "Great"):
            out.append(f"{review.move_number(r)}{r['san']} ({r['player']}, {r['cls']}, win% {r['win_before']} -> {r['win_after']}); "
                       f"best {r['best_san']}, line {r['best_pv_san']}")
    return out[:limit] or ["no Claude mistakes or Stockfish Great moves found"]

def analysis_prompt(drill, rows, attempt):
    earlier = "\n".join(f"attempt {a['attempt']}: {a.get('changed_since_last_attempt') or '-'} | fix: {a.get('general_fix') or '-'}"
                        for a in drill["analyses"]) or "(none)"
    return (f"DRILL: you lost game {drill['game']}. From the turning point (move {drill['move']}, {drill['phase']}, you were at "
            f"{drill['win']} win% as {drill['color']}) you played {drill['played']}; the engine preferred {drill['best']}.\n"
            f"Position: {drill['fen']}\nYour goal: WIN from this position. Next attempt: {attempt} of {MAX_ATTEMPTS}.\n\n"
            "ENGINE REVIEW of the " + ("original game from the turning point" if attempt == 1 else f"failed attempt {attempt - 1}")
            + ":\n- " + "\n- ".join(review_lines(rows)) + f"\n\nYOUR EARLIER ANALYSES:\n{earlier}\n\n"
            "Write your drill analysis, each part short:\n"
            "<my_mistake>which moves went wrong and what I believed when I chose them</my_mistake>\n"
            "<opponent_good_move>what the opponent did well and what the idea was</opponent_good_move>\n"
            "<what_i_should_play>the moves and plan I should play from here, with reasons</what_i_should_play>\n"
            "<general_fix>how to play this KIND of position, written so it applies to other games</general_fix>\n"
            "<changed_since_last_attempt>what I am doing differently this time</changed_since_last_attempt>\n"
            f"Then, optionally, up to {MAX_CHANGES - len(drill['changes'])} memory changes that carry the general fix, as a YAML list "
            "between <knowledge> and </knowledge>, in the postmortem format (op: add / add_example / reword, item: D1, root_cause, ...). "
            "Entries describe patterns: no exact squares in applies_when or how_to_use.")

def analyse(drill, rows, attempt, mem_folder=None):
    """Ask for the drill analysis, store it, and apply its knowledge changes (re-asked once if they break the contract)."""
    prompt = analysis_prompt(drill, rows, attempt)
    for tries in (1, 2):
        reply = match.ask_claude(prompt, timeout=TIMEOUT)
        match.log_file(reply)
        found, changes = parse_analysis(reply)
        problems, room = [], MAX_CHANGES - len(drill["changes"])
        if changes is None:
            problems = ["the <knowledge> block is not a YAML list"]
        elif len([c for c in changes if c.get("op") in learn.CONTENT_OPS]) > room:
            problems = [f"too many knowledge changes ({room} left for this drill)"]
        else:
            mem = memory.load(mem_folder)
            new, lines, problems = learn.apply_changes(mem, dict(items=[], changes=changes), {"D1": {}}, drill["game"])
        if not problems:
            break
        prompt += "\n\nYour knowledge changes were rejected:\n- " + "\n- ".join(problems) + "\nSend the analysis again."
    drill["analyses"].append(dict(attempt=attempt, **found))
    if not problems and changes:
        ids = [e["id"] for e in memory.entries(new) if e["id"] not in {x["id"] for x in memory.entries(mem)}]
        ids += [c["id"] for c in changes if c.get("id")]
        for x in ids:   # new drill knowledge starts at low confidence until a win transfers
            if c := memory.find(new, x):
                c["stats"]["confidence"] = min(c["stats"]["confidence"], LOW_CONFIDENCE)
        memory.save(new, mem_folder, change=f"drill {drill['game']}/{drill['move']} attempt {attempt}: " + "; ".join(lines))
        drill["changes"] += [dict(attempt=attempt, id=x) for x in dict.fromkeys(ids)]
    return found

# --- attempts ----------------------------------------------------------------------------------------------------

def attempt_label(drill, k):
    return f"drill_{drill['game']}_{drill['move']}_{k}"

def play_attempt(drill, k, notes=None):
    """Play one attempt from the checkpoint (normal pipeline) in games/drills/; returns (outcome, review rows)."""
    games, color, here = match.GAMES_DIR, match.CLAUDE_COLOR, folder()   # folder() before GAMES_DIR changes
    try:
        match.GAMES_DIR = here
        match.CLAUDE_COLOR = chess.WHITE if drill["color"] == "white" else chess.BLACK
        result = match.play_game(i=attempt_label(drill, k), start_fen=drill["fen"], notes=notes)
        rows, summary = review.review_game(attempt_label(drill, k), here, quiet=True)
        return match.outcome(result), rows, summary
    finally:
        match.GAMES_DIR, match.CLAUDE_COLOR = games, color

def notes_from(analysis):   # what the attempt carries into the game state
    return {"commitments": [x for x in [analysis.get("what_i_should_play")] if x][:1],
            "watchlist": [x for x in [analysis.get("opponent_good_move")] if x][:1]}

# --- transfer ---------------------------------------------------------------------------------------------------

def similar_positions(drill, n=TRANSFER_POSITIONS):
    """Claude-to-move positions from other games with the same phase and material signature, most tags in common first."""
    target = chess.Board(drill["fen"])
    me = target.turn
    want, want_sig = set(features.tags(target, me)), features.material_signature(target, me)
    found = []
    for path in glob.glob(match.games_file("review_*.jsonl")):
        if re.search(rf"review_{drill['game']}\.jsonl$", path):
            continue
        for line in open(path, encoding="utf-8"):
            r = json.loads(line)
            if r["player"] != "Claude" or r["phase"] != drill["phase"]:
                continue
            b = chess.Board(r["fen_before"])
            if features.material_signature(b, b.turn) != want_sig:
                continue
            tags = set(features.tags(b, b.turn))
            found.append((len(tags & want) / max(1, len(tags | want)), r["fen_before"], r["win_before"]))
    found.sort(key=lambda x: -x[0])
    return [dict(fen=f, win=w, similarity=round(s, 2)) for s, f, w in found[:n]]

def win_now(fen_or_board, color, engine):   # engine win% for color (post-game analysis only)
    board = chess.Board(fen_or_board) if isinstance(fen_or_board, str) else fen_or_board
    cp = review.evaluate(engine, board)[0][0]
    return review.win_pct(cp if board.turn == color else -cp)

def transfer_test(drill):
    """Play TRANSFER_MOVES Claude moves from each similar position; handled = not lost and win% held within TRANSFER_DROP."""
    positions = similar_positions(drill)
    if len(positions) < TRANSFER_NEEDED:
        return dict(status="pending", reason=f"only {len(positions)} similar positions so far", positions=positions)
    engine = chess.engine.SimpleEngine.popen_uci(match.STOCKFISH)
    games, color, here = match.GAMES_DIR, match.CLAUDE_COLOR, folder()
    try:
        match.GAMES_DIR = here
        for k, p in enumerate(positions, 1):
            start = chess.Board(p["fen"])
            match.CLAUDE_COLOR = start.turn
            label = f"{attempt_label(drill, 'transfer')}_{k}"
            result = match.play_game(i=label, start_fen=p["fen"], max_claude_moves=TRANSFER_MOVES)
            game = chess.pgn.read_game(open(match.games_file(f"game_{label}.pgn"), encoding="utf-8"))
            end = game.end().board()
            p["result"] = result
            p["win_after"] = round(win_now(end, start.turn, engine), 1)
            p["handled"] = match.outcome(result, start.turn) != "loss" and p["win_after"] >= p["win"] - TRANSFER_DROP
    finally:
        match.GAMES_DIR, match.CLAUDE_COLOR = games, color
        engine.quit()
    handled = sum(p["handled"] for p in positions)
    return dict(status="passed" if handled >= TRANSFER_NEEDED else "failed", handled=handled, positions=positions)

def set_confidence(drill, value, mem_folder=None):
    mem = memory.load(mem_folder)
    for c in drill["changes"]:
        if e := memory.find(mem, c["id"]):
            e["stats"]["confidence"] = value
    memory.save(mem, mem_folder, change=f"drill {drill['game']}/{drill['move']}: confidence {value} for "
                                        + ", ".join(c["id"] for c in drill["changes"]))

# --- the queue ------------------------------------------------------------------------------------------------------

def queue_path():
    return os.path.join(folder(), "queue.yaml")

def load_queue():
    return (yaml.safe_load(open(queue_path(), encoding="utf-8")) or []) if os.path.exists(queue_path()) else []

def save_queue(queue):
    os.makedirs(folder(), exist_ok=True)
    with open(queue_path(), "w", encoding="utf-8") as f:
        yaml.safe_dump(queue, f, sort_keys=False)

def enqueue(drill, after_game, why):
    queue = [q for q in load_queue() if q["drill"] != os.path.basename(drill_path(drill))]
    queue.append(dict(drill=os.path.basename(drill_path(drill)), retry_after_game=after_game, why=why))
    save_queue(queue)

def due(game_i):   # queued drills whose retry game has come
    return [q for q in load_queue() if q["retry_after_game"] <= game_i]

# --- one drill ------------------------------------------------------------------------------------------------------

def run(game_i, summary=None, rows=None, mem_folder=None, max_attempts=MAX_ATTEMPTS, existing=None):
    """Drill the turning point of lost game game_i (or continue an existing drill dict). Returns the drill dict."""
    drill = existing or new_drill(game_i, summary)
    if drill is None:
        return None
    if existing is None and os.path.exists(drill_path(drill)):   # a drill stopped halfway continues from its file
        drill = yaml.safe_load(open(drill_path(drill), encoding="utf-8"))
        if drill["status"] in ("solved", "unsolved"):
            return drill
    match.claude_log = open(os.path.join(match.GAMES_DIR, f"drill_{drill['game']}_{drill['move']}.log"), "a", encoding="utf-8")
    try:
        drill["status"] = "open"
        start = len(drill["attempts"]) + 1
        if rows is None:   # the original game from the turning point: the saved review, else review it now
            rows = review.load_review(drill["game"])[0] or review.review_game(drill["game"], quiet=True)[0]
        last_rows = [r for r in rows if r["ply"] >= 2 * drill["move"] - 1]
        for k in range(start, start + max_attempts):
            analysis = analyse(drill, last_rows, k, mem_folder)
            outcome, last_rows, attempt_summary = play_attempt(drill, k, notes_from(analysis))
            me = next((s for s in attempt_summary["sides"].values() if s["player"] == "Claude"), {})
            drill["attempts"].append(dict(attempt=k, outcome=outcome, accuracy=me.get("accuracy"),
                                          final_win=last_rows[-1]["win_after"] if last_rows else None))
            save(drill)
            match.log(f"drill {drill['game']}/{drill['move']} attempt {k}: {outcome}")
            if outcome == "win":
                drill["status"] = "solved"
                drill["transfer"] = transfer_test(drill)
                if drill["transfer"]["status"] == "passed":
                    set_confidence(drill, LEARNED_CONFIDENCE, mem_folder)
                else:   # stays at low confidence; drill again later
                    enqueue(drill, drill["game"] + RETRY_AFTER_GAMES, f"transfer {drill['transfer']['status']}")
                break
        else:
            drill["status"] = "unsolved"
            best = max(drill["attempts"], key=lambda a: a.get("final_win") or 0, default=None)
            drill["best_attempt"] = best["attempt"] if best else None
            enqueue(drill, drill["game"] + RETRY_AFTER_GAMES, f"no win in {len(drill['attempts'])} attempts")
        save(drill)
        return drill
    finally:
        match.claude_log.close()

def run_due(game_i, mem_folder=None, max_attempts=MAX_ATTEMPTS):   # retry the queued drills whose time has come
    done = []
    for q in due(game_i):
        drill = yaml.safe_load(open(os.path.join(folder(), q["drill"]), encoding="utf-8"))
        save_queue([x for x in load_queue() if x["drill"] != q["drill"]])
        done.append(run(drill["game"], existing=drill, mem_folder=mem_folder, max_attempts=max_attempts))
    return done
