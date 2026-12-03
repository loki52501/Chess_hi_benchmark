import argparse, json, os, shutil, subprocess, time, collections
import chess
import match, phase as phases   # same settings as match.py: CLAUDE_MODEL, STOCKFISH_SKILL, PROTOCOL, ...

TOTAL_GAMES = 50
MAINTENANCE_EVERY = 5        # retune retrieval weights and offer Claude a refactor every this many games
RESEARCH_EVERY = 10          # the retrieval research task (once 10 games exist, then every 10)
CONTROL_EVERY = 5            # every 5th game is a CONTROL game: the same harness and safety check, but no memory in any prompt
CONTROL_FROM = 10            # ... from game 10 on (games 10, 15, 20, ...); on the ladder from the first 5th game
LADDER = dict(start=1320, step=100, cap=match.ELO_MAX)   # a NEW series is a rating ladder: Stockfish starts at UCI_Elo `start`
                                                          # and goes up `step` after every win Claude scores with memory; None =
                                                          # the fixed skill level. A series keeps what its checkpoint says.

def is_control(i, state=None):
    first = CONTROL_EVERY if (state or {}).get("ladder") else CONTROL_FROM
    return i >= first and i % CONTROL_EVERY == 0

def won(game):
    return "result" in game and match.outcome(game["result"], chess.WHITE if game["color"] == "white" else chess.BLACK) == "win"

def level(state, i):
    """The Stockfish Elo game i is played at: the start level plus one step per win in the earlier games. A loss or a
    draw keeps the level; a control game is played at the current level and never moves it. None = not a ladder."""
    ladder = state.get("ladder")
    if not ladder:
        return None
    wins = sum(1 for n, g in state["games"].items() if int(n) < i and not g.get("control") and won(g))
    return min(ladder["cap"], ladder["start"] + ladder["step"] * wins)

def highest_beaten(state):   # the highest level Claude has won at (control games included: it is a fact about the games)
    return max((g["elo"] for g in state["games"].values() if g.get("elo") and won(g)), default=None)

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
    if LADDER:
        state["ladder"] = dict(LADDER)
    save(state)
    print(f"New series: games {state['first']}..{state['first'] + state['total'] - 1}"
          + (f" - rating ladder from Elo {LADDER['start']}, +{LADDER['step']} after each win, {match.STOCKFISH_MOVE_TIME} s per Stockfish move" if LADDER else ""))
    return state

def color_of(state, i):   # colours alternate: the series' first game is White
    return chess.WHITE if (i - state["first"]) % 2 == 0 else chess.BLACK

def score(state):   # wins / draws / losses so far (drills never count)
    c = collections.Counter(match.outcome(g["result"], chess.WHITE if g["color"] == "white" else chess.BLACK)
                            for g in state["games"].values() if "result" in g)
    return dict(wins=c["win"], draws=c["draw"], losses=c["loss"])

def write_status(state, i, board=None, step="playing", drill=None):   # games/status.json: how a cloud run is doing
    status = dict(game=i, step=step, color=state["games"].get(str(i), {}).get("color"), series=score(state),
                  updated=time.strftime("%Y-%m-%d %H:%M:%S"))
    if board is not None:
        status.update(move=board.fullmove_number, phase=phases.phase(board))
    game = state["games"].get(str(i), {})
    if state.get("ladder"):
        status.update(stockfish_elo=game.get("elo") or level(state, i),
                      ladder=dict(level=level(state, i + 1) if "result" in game else game.get("elo") or level(state, i),
                                  highest_beaten=highest_beaten(state), start=state["ladder"]["start"]))
    if game.get("control"):
        status.update(control="control game: no memory")
    if game.get("safety_check") or game.get("phase"):
        ph = "ladder" if game.get("elo") else game.get("phase") or 2
        name = match.PHASES.get(ph, f"phase {ph}") + ("" if game.get("safety_check") else " (safety check off)")
        status.update(phase=name if "phase" not in status else status["phase"], experiment=name)
    if drill is not None and drill.get("assessment"):
        status.update(assessment=drill["assessment"])
    if drill is not None:   # a drill in progress: "puzzle: step N, correct C/20, revealed R" and, once it is being tested,
        import puzzle, transfer   # "transfer cycle K: S/8 (recall a/b, transfer c/d)"
        status.update(drill=f"{drill['game']}/{drill['move']}", puzzle=puzzle.progress_line(drill))
        if transfer.progress_line(drill):
            status.update(transfer=transfer.progress_line(drill))
    with open(match.games_file("status.json"), "w", encoding="utf-8") as f:
        json.dump(status, f, indent=2)

STOP_AFTER_GAME = "STOP_AFTER_GAME"   # a file with this name in games/ stops the series only BETWEEN games (games/STOP stops between moves too)

def step(state, game, name, fn):   # run one step of a game once; a finished step is skipped on resume
    if not game.get(name):
        game[name] = fn() or True
        save(state)

def check_safety(state):
    """Turn the safety check off for the rest of the series if this phase's first 3 memory games say it does more harm
    than good (metrics.safety_verdict). The decision is kept in the checkpoint, so a restart does not undo it."""
    if not state.get("safety_off"):
        import metrics
        try:
            state["safety_off"] = metrics.safety_verdict(metrics.collect(), match.phase())
        except Exception as e:   # a broken review file must not stop the series
            print(f"[!] safety verdict not available: {e}")
        if state.get("safety_off"):
            print(state["safety_off"])
            save(state)
    if state.get("safety_off"):
        match.SAFETY_CHECK = False

def check_proof(state):
    """Turn the move proof (proof.py) off for the rest of the series if its first 5 memory games say its changes do more
    harm than good (metrics.proof_verdict). The decision is kept in the checkpoint, so a restart does not undo it."""
    import proof
    if proof.ENABLED and not state.get("proof_off"):
        import metrics
        try:
            state["proof_off"] = metrics.proof_verdict(metrics.collect())
        except Exception as e:   # a broken review file must not stop the series
            print(f"[!] move proof verdict not available: {e}")
        if state.get("proof_off"):
            print(state["proof_off"])
            save(state)
    if state.get("proof_off"):
        proof.ENABLED = False

def run_game(state, i, learn_on=True, drills_on=True):
    import learn, drills, benchmark, refactor, review   # here, so the basic harness runs without them
    game = state["games"].setdefault(str(i), {})
    game.setdefault("color", "white" if color_of(state, i) == chess.WHITE else "black")
    match.CLAUDE_COLOR = chess.WHITE if game["color"] == "white" else chess.BLACK   # the row decides: a colour set there beforehand is kept
    start = time.time()
    if state.get("ladder"):
        game.setdefault("elo", level(state, i))   # fixed when the game starts; its review and drills use the same level
    match.STOCKFISH_ELO = game.get("elo")
    if "result" not in game:
        game.setdefault("control", is_control(i, state))                            # a control game is played without memory
        if "safety_check" not in game:   # a new game: is the safety check still earning its place? (decided once, kept)
            check_safety(state)
        game.setdefault("safety_check", match.SAFETY_CHECK and match.PROTOCOL == "full")
        if "proof" not in game:          # the same for the move proof, judged after its first 5 memory games
            check_proof(state)
            import proof
            game["proof"] = proof.ENABLED
        if "twice" not in game:          # is the move question asked twice in this game? (kept in the record)
            import twice
            game["twice"] = twice.ENABLED
        game.setdefault("phase", match.phase())   # the experiment phase the game is played in
        save(state)
        write_status(state, i)
        match.MEMORY = not game["control"]
        match.move_big = match.big_allowance(i)   # the larger thinking allowance, for the PLAY only
        match.rule_draws = i in match.RULE_DRAWS       # threefold repetition and the 50-move rule end this game
        match.premove_from = match.PREMOVE_FROM.get(i) # premoves, the same way
        match.consult_on = i in match.CONSULT_GAMES    # medium, with the top call by rule or as a second look
        match.choice_on = i in match.CHOICE_GAMES      # Claude chooses the effort and model of its moves
        match.draw_from = match.DRAW_FROM.get(i)       # the draw offer, the same way
        match.resign_from = match.RESIGN_FROM.get(i)   # the resign option, from that move on (None: no such option)
        safety_default = match.SAFETY_CHECK
        match.SAFETY_CHECK = bool(game["safety_check"])   # a game is played under what its row says: a game resumed mid-way
        try:                                              # skips check_safety above, and must not fall back to the default
            game["result"] = match.play_game(i=i, resume=True, on_move=lambda b: write_status(state, i, b))
        finally:
            match.MEMORY = True   # only the PLAY is without memory: the review, postmortem and drill run as normal
            match.move_big = None
            match.resign_from = None
            match.draw_from = None
            match.choice_on = False
            match.consult_on = False
            match.premove_from = None
            match.rule_draws = False
            match.SAFETY_CHECK = safety_default
        save(state)
    write_status(state, i, step="review")   # every game is reviewed, also without learning (metrics need it)
    step(state, game, "reviewed", lambda: review.review_game(i, quiet=True)[1]["result"])
    if learn_on:
        write_status(state, i, step="postmortem")
        step(state, game, "learned", lambda: learn.learn_from_game(i) and True)
    lost = match.outcome(game["result"], match.CLAUDE_COLOR) == "loss"
    if drills_on and learn_on:
        write_status(state, i, step="drills")
        drills.progress = lambda d: write_status(state, i, step="drills", drill=d)
        if lost or state.get("ladder"):   # on the ladder every game is drilled if it has something to drill, wins included
            step(state, game, "drilled", lambda: drill_summary(drills.run(i, drill_from(i, lost))))
        step(state, game, "queued_drills", lambda: [drill_summary(d) for d in drills.run_due(i)] or True)
        step(state, game, "retests", lambda: [dict(drill=f"{d['game']}/{d['move']}", status=d["status"], retests=d["retests"])
                                              for d in drills.run_retests(i)] or True)   # set drills asked again 3 and 10 games later
    if learn_on:
        n = i - state["first"] + 1
        if n % MAINTENANCE_EVERY == 0:
            write_status(state, i, step="maintenance")
            step(state, game, "retuned", lambda: list(benchmark.retune() or ["not enough benchmark positions"]))
            step(state, game, "refactor", lambda: refactor.run(i)["status"])
        if n >= RESEARCH_EVERY and n % RESEARCH_EVERY == 0:
            step(state, game, "research", lambda: (benchmark.research() or ["not enough benchmark positions"])[0])
    try:   # the lesson log's last part: what the postmortem, drills and retests of this game created or changed
        import lessons
        lessons.close(i)
    except Exception as e:
        print(f"lesson log of game {i}: {type(e).__name__}: {e}")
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

def drill_from(i, lost):
    """What game i's drill starts from: a lost game's turning point as before; otherwise (a win, a draw, or a loss
    without a turning point on the ladder) Claude's worst Mistake or Blunder. No such move = no drill."""
    import review
    summary = review_summary(i)
    if lost and summary.get("turning_point"):
        return summary
    if match.STOCKFISH_ELO is None:   # the skill-level series drills lost games from their turning point only
        return summary
    rows = review.load_review(i)[0] or []
    return dict(summary, turning_point=review.worst_mistake(rows))

def drill_summary(d):
    if not d:
        return "nothing to drill: no turning point" + (", no Mistake or Blunder" if match.STOCKFISH_ELO else "")
    import puzzle, transfer
    return dict(status=d["status"], puzzle=puzzle.progress_line(d), **({"transfer": transfer.progress_line(d)} if transfer.progress_line(d) else {}),
                **({"assessment": d["assessment"]} if d.get("assessment") else {}))

def main(argv=None):
    parser = argparse.ArgumentParser(description="Play a series of games with learning")
    parser.add_argument("--games", type=int, default=TOTAL_GAMES, help="games in a new series")
    parser.add_argument("--no-drills", action="store_true", help="skip the replay drills")
    parser.add_argument("--drills-only", action="store_true", help="only run the queued drills, play no games")
    parser.add_argument("--no-learning", action="store_true", help="play only (the basic harness)")
    args = parser.parse_args(argv)
    if match.stop_requested():
        os.remove(match.games_file("STOP"))   # a STOP left from last time must not stop this run
    if os.path.exists(match.games_file(STOP_AFTER_GAME)):
        os.remove(match.games_file(STOP_AFTER_GAME))   # and neither must a between-games stop left from last time
    if args.drills_only:
        import drills
        done = drills.run_due(10 ** 9)
        print(f"ran {len(done)} queued drills: " + ", ".join(str(drill_summary(d)) for d in done))
        return
    state = load_or_start(args.games)
    i = state["first"]
    try:
        if not (args.no_drills or args.no_learning):   # drills that finished without their transfer test get it first
            import drills
            i = next((n for n in range(state["first"], state["first"] + state["total"]) if not state["games"].get(str(n), {}).get("done")), i)
            import examples
            filled = examples.backfill()   # stored examples get their position data and teaching fields (once; then only new ones)
            if filled:
                print(f"examples: filled {filled} stored examples from the puzzle, transfer and review files")
            finished = [int(n) for n, g in state["games"].items() if g.get("done")]
            for line in drills.fix_queue(max(finished)) if finished else []:   # stale due games from before the retry fix
                print(f"drill queue: {line}")
            drills.progress = lambda d: write_status(state, i, step="assessment", drill=d)
            for d in drills.assess_pending():   # drills tested before the assessor existed: assessed from their stored records
                print(d["assessment"])
            drills.progress = lambda d: write_status(state, i, step="transfer test", drill=d)
            for d in drills.gate_pending():     # a drill stopped before or in its test: tested (and then assessed) now
                print(f"transfer test for drill {d['game']}/{d['move']}: {drill_summary(d)}")
        for n, i in enumerate(range(state["first"], state["first"] + state["total"]), 1):
            if state["games"].get(str(i), {}).get("done"):
                continue
            if match.stop_requested():
                raise match.StopRequested(f"games/STOP found before game {i}")
            if os.path.exists(match.games_file(STOP_AFTER_GAME)):   # honoured only here: every step of the game before is recorded, the next is not open
                os.remove(match.games_file(STOP_AFTER_GAME))
                raise match.StopRequested(f"games/{STOP_AFTER_GAME} found: stopped between games, before game {i}")
            run_game(state, i, learn_on=not args.no_learning, drills_on=not args.no_drills)
            g = state["games"][str(i)]
            print(f"\n##### [{n}/{state['total']}] game {i} ({g['color']}{', Elo ' + str(g['elo']) if g.get('elo') else ''}"
                  f"{', control' if g.get('control') else ''}): {g['result']} ({g['minutes']} min) - so far {score(state)}"
                  + (f"; next level {level(state, i + 1)}" if state.get("ladder") else "") + " #####\n")
    except (KeyboardInterrupt, match.StopRequested) as e:
        if match.stop_requested():
            os.remove(match.games_file("STOP"))
        write_status(state, i, step="stopped")
        print(f"\nStopped ({e or 'Ctrl+C'}). Run python series.py again to continue from game {i}.")
        raise SystemExit(1)
    last = state["first"] + state["total"] - 1
    text = (f"Claude [{match.CLAUDE_MODEL}] vs Stockfish [" + (f"rating ladder from Elo {state['ladder']['start']}, highest level beaten "
            f"{highest_beaten(state)}" if state.get("ladder") else f"skill {match.STOCKFISH_SKILL}") + f"], games {state['first']}..{last}: {score(state)}\n")
    print(text)
    with open(match.games_file(f"summary_{state['first']}-{last}.txt"), "w", encoding="utf-8") as f:
        f.write(text)
    import metrics
    metrics.main([])

if __name__ == "__main__":   # importing series.py (e.g. from a test) must not start a series
    main()
