import argparse, json, os, shutil, subprocess, time, collections
import chess
import match, phase as phases   # same settings as match.py: CLAUDE_MODEL, STOCKFISH_SKILL, PROTOCOL, ...

TOTAL_GAMES = 50
MAINTENANCE_EVERY = 5        # retune retrieval weights and offer Claude a refactor every this many games
RESEARCH_EVERY = 10          # the retrieval research task (once 10 games exist, then every 10)

# For each game: play (colours alternate) -> review + postmortem -> if lost, drill -> queued drills that are due ->
# every 5 games retune + refactor, every 10 the retrieval research -> next game.
# games/series_checkpoint.json records every step of every game, so after Ctrl+C, games/STOP or a crash,
# "python series.py" continues where it stopped (a game stopped halfway goes on from its last position).

def checkpoint_path():
    return match.games_file("series_checkpoint.json")

def save(state):
    with open(checkpoint_path(), "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)

def load_or_start(total):
    os.makedirs(match.GAMES_DIR, exist_ok=True)
    if os.path.exists(checkpoint_path()):
        state = json.load(open(checkpoint_path(), encoding="utf-8"))
        if not all(g.get("done") for g in state["games"].values()) or len(state["games"]) < state["total"]:
            print(f"Continuing the series from {checkpoint_path()}: games {state['first']}..{state['first'] + state['total'] - 1}")
            return state
    state = dict(first=match.next_game_number(), total=total, started=time.strftime("%Y-%m-%d %H:%M"), games={})
    save(state)
    print(f"New series: games {state['first']}..{state['first'] + state['total'] - 1}")
    return state

def color_of(state, i):   # colours alternate: the series' first game is White
    return chess.WHITE if (i - state["first"]) % 2 == 0 else chess.BLACK

def score(state):   # wins / draws / losses so far (drills never count)
    c = collections.Counter(match.outcome(g["result"], chess.WHITE if g["color"] == "white" else chess.BLACK)
                            for g in state["games"].values() if "result" in g)
    return dict(wins=c["win"], draws=c["draw"], losses=c["loss"])

def write_status(state, i, board=None, step="playing"):   # games/status.json: how a cloud run is doing
    status = dict(game=i, step=step, color=state["games"].get(str(i), {}).get("color"), series=score(state),
                  updated=time.strftime("%Y-%m-%d %H:%M:%S"))
    if board is not None:
        status.update(move=board.fullmove_number, phase=phases.phase(board))
    with open(match.games_file("status.json"), "w", encoding="utf-8") as f:
        json.dump(status, f, indent=2)

def step(state, game, name, fn):   # run one step of a game once; a finished step is skipped on resume
    if not game.get(name):
        game[name] = fn() or True
        save(state)

def run_game(state, i, learn_on=True, drills_on=True):
    import learn, drills, benchmark, refactor, review   # here, so the basic harness runs without them
    game = state["games"].setdefault(str(i), {})
    game.setdefault("color", "white" if color_of(state, i) == chess.WHITE else "black")
    match.CLAUDE_COLOR = color_of(state, i)
    start = time.time()
    if "result" not in game:
        write_status(state, i)
        game["result"] = match.play_game(i=i, resume=True, on_move=lambda b: write_status(state, i, b))
        save(state)
    write_status(state, i, step="review")   # every game is reviewed, also without learning (metrics need it)
    step(state, game, "reviewed", lambda: review.review_game(i, quiet=True)[1]["result"])
    if learn_on:
        write_status(state, i, step="postmortem")
        step(state, game, "learned", lambda: learn.learn_from_game(i) and True)
    lost = match.outcome(game["result"], match.CLAUDE_COLOR) == "loss"
    if drills_on and learn_on:
        write_status(state, i, step="drills")
        if lost:
            step(state, game, "drilled", lambda: drill_summary(drills.run(i, review_summary(i))))
        step(state, game, "queued_drills", lambda: [drill_summary(d) for d in drills.run_due(i)] or True)
    if learn_on:
        n = i - state["first"] + 1
        if n % MAINTENANCE_EVERY == 0:
            write_status(state, i, step="maintenance")
            step(state, game, "retuned", lambda: list(benchmark.retune() or ["not enough benchmark positions"]))
            step(state, game, "refactor", lambda: refactor.run(i)["status"])
        if n >= RESEARCH_EVERY and n % RESEARCH_EVERY == 0:
            step(state, game, "research", lambda: (benchmark.research() or ["not enough benchmark positions"])[0])
    game["done"] = True
    game["minutes"] = round((time.time() - start) / 60, 1)
    save(state)
    write_status(state, i, step="done")
    sync_to_s3()

def sync_to_s3():   # optional: copy games/ and knowledge/ to S3 after every game, so results survive the instance
    bucket = os.environ.get("S3_BUCKET")
    if not bucket:
        return None
    import memory
    prefix = os.environ.get("S3_PREFIX", "chess_comp")
    aws = shutil.which("aws")
    if not aws:
        print("[!] S3_BUCKET is set but the aws CLI is not installed - not syncing")
        return False
    ok = True
    for local, name in ((match.GAMES_DIR, "games"), (memory.KNOWLEDGE_DIR, "knowledge")):
        done = subprocess.run([aws, "s3", "sync", local, f"s3://{bucket}/{prefix}/{name}", "--only-show-errors"],
                              capture_output=True, text=True)
        if done.returncode != 0:
            ok = False
            print(f"[!] S3 sync of {local} failed: {done.stderr.strip()[:300]}")
    return ok

def review_summary(i):
    import review
    return review.load_review(i)[1] or review.review_game(i, quiet=True)[1]

def drill_summary(d):
    return dict(status=d["status"], attempts=len(d["attempts"])) if d else "no turning point"

def main(argv=None):
    parser = argparse.ArgumentParser(description="Play a series of games with learning")
    parser.add_argument("--games", type=int, default=TOTAL_GAMES, help="games in a new series")
    parser.add_argument("--no-drills", action="store_true", help="skip the replay drills")
    parser.add_argument("--drills-only", action="store_true", help="only run the queued drills, play no games")
    parser.add_argument("--no-learning", action="store_true", help="play only (the basic harness)")
    args = parser.parse_args(argv)
    if match.stop_requested():
        os.remove(match.games_file("STOP"))   # a STOP left from last time must not stop this run
    if args.drills_only:
        import drills
        done = drills.run_due(10 ** 9)
        print(f"ran {len(done)} queued drills: " + ", ".join(str(drill_summary(d)) for d in done))
        return
    state = load_or_start(args.games)
    i = state["first"]
    try:
        for n, i in enumerate(range(state["first"], state["first"] + state["total"]), 1):
            if state["games"].get(str(i), {}).get("done"):
                continue
            if match.stop_requested():
                raise match.StopRequested(f"games/STOP found before game {i}")
            run_game(state, i, learn_on=not args.no_learning, drills_on=not args.no_drills)
            g = state["games"][str(i)]
            print(f"\n##### [{n}/{state['total']}] game {i} ({g['color']}): {g['result']} ({g['minutes']} min) - "
                  f"so far {score(state)} #####\n")
    except (KeyboardInterrupt, match.StopRequested) as e:
        if match.stop_requested():
            os.remove(match.games_file("STOP"))
        write_status(state, i, step="stopped")
        print(f"\nStopped ({e or 'Ctrl+C'}). Run python series.py again to continue from game {i}.")
        raise SystemExit(1)
    last = state["first"] + state["total"] - 1
    text = f"Claude [{match.CLAUDE_MODEL}] vs Stockfish [skill {match.STOCKFISH_SKILL}], games {state['first']}..{last}: {score(state)}\n"
    print(text)
    with open(match.games_file(f"summary_{state['first']}-{last}.txt"), "w", encoding="utf-8") as f:
        f.write(text)
    import metrics
    metrics.main([])

if __name__ == "__main__":   # importing series.py (e.g. from a test) must not start a series
    main()
