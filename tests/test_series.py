import json, os, random, shutil, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # so "import series" finds the repo files
import chess, chess.pgn, pytest, yaml
import benchmark, drills, experiment, match, memory, metrics, puzzle, refactor, review, series, transfer

needs_stockfish = pytest.mark.skipif(not os.path.exists(match.STOCKFISH), reason="Stockfish not found")

POSTMORTEM = {"items": [], "changes": [], "opening": {"ideas": "develop and castle", "deviations": ""}}
ANALYSIS = ("<my_mistake>slow</my_mistake><opponent_good_move>central</opponent_good_move><what_i_should_play>develop</what_i_should_play>"
            "<general_fix>develop before attacking</general_fix><changed_since_last_attempt>faster</changed_since_last_attempt>")

def fake_claude(seed=1):
    """Answers every kind of prompt the pipeline sends, with no knowledge of chess."""
    rng = random.Random(seed)
    def answer(prompt, timeout=None, effort=None):
        if "<postmortem>" in prompt:
            return "<postmortem>\n" + yaml.safe_dump(POSTMORTEM) + "</postmortem>"
        if prompt.startswith("PUZZLE DRILL REVIEW"):
            return ANALYSIS
        if prompt.startswith("TRANSFER ASSESSMENT"):
            return "<per_lesson>none</per_lesson><why>nothing to say</why><changes>\n[]\n</changes>"
        if prompt.startswith("TRANSFER TEST REVIEW"):
            return "<wrong_ideas>\n- count the defenders first\n</wrong_ideas>\n<knowledge>\n[]\n</knowledge>"
        if prompt.startswith("You are a chess coach"):   # the puzzle judge
            return "<verdict>good</verdict><correct_idea>development</correct_idea><what_was_wrong></what_was_wrong><hint>look at the centre</hint>"
        if "<refactor>" in prompt:
            return "<refactor>\n[]\n</refactor>"
        legal = prompt.split("Legal moves: ")[1].split("\n")[0].split(", ")
        move = rng.choice(legal)
        claims = f'<reason>fake</reason><claims>\n- line: "{move}"\n  expect: win_at_least 0\n</claims>' if ("PUZZLE DRILL" in prompt or "TEST POSITION" in prompt) else ""
        return f'<plan>keep</plan><assessment eval="0" trend="same" why="fake"/><cited>I01</cited><move>{move}</move>{claims}'
    return answer

@pytest.fixture
def run_dir(tmp_path, monkeypatch):
    knowledge = tmp_path / "knowledge"
    shutil.copytree(memory.KNOWLEDGE_DIR, knowledge)
    monkeypatch.setattr(memory, "KNOWLEDGE_DIR", str(knowledge))
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path / "games"))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(match, "ask_claude", fake_claude())
    monkeypatch.setattr(review, "REVIEW_DEPTH", 6)
    monkeypatch.setattr(puzzle, "MAX_STEPS", 3)
    monkeypatch.setattr(transfer, "TEST_POSITIONS", 2)
    monkeypatch.setattr(transfer, "MAX_CYCLES", 1)
    monkeypatch.setattr(series, "MAINTENANCE_EVERY", 2)
    monkeypatch.setattr(series, "RESEARCH_EVERY", 2)
    monkeypatch.setattr(benchmark, "MIN_EXAMPLES", 1)
    monkeypatch.setattr(benchmark, "REPORT", str(tmp_path / "RETRIEVAL.md"))
    monkeypatch.setattr(match, "CLAUDE_COLOR", chess.WHITE)
    return tmp_path

@needs_stockfish
def test_dry_run_of_the_whole_loop(run_dir, capsys):
    series.main(["--games", "2"])
    games = run_dir / "games"
    state = json.load(open(games / "series_checkpoint.json"))
    g1, g2 = state["games"]["1"], state["games"]["2"]
    assert g1["color"] == "white" and g2["color"] == "black" and g1["done"] and g2["done"]
    assert g1["learned"] and (games / "postmortem_1.json").exists() and (games / "knowledge_after_game_2" / "memory.yaml").exists()
    assert g2.get("refactor") and g2.get("retuned") and g2.get("research")   # maintenance ran after game 2
    for i, g in (("1", g1), ("2", g2)):
        if match.outcome(g["result"], chess.WHITE if g["color"] == "white" else chess.BLACK) == "loss":
            assert g.get("drilled")
            if isinstance(g["drilled"], str):   # a lost game without a turning point: the series records a line of text, not a drill
                assert g["drilled"].startswith("nothing to drill")
                continue
            assert g["drilled"]["puzzle"].startswith("puzzle: step ") and "correct " in g["drilled"]["puzzle"]
            assert [f for f in os.listdir(games / "drills") if f.startswith(f"puzzle_{i}_")]
            assert g["drilled"]["status"] in ("learned", "not learned")              # every drill ends with its test
    assert json.load(open(games / "status.json"))["step"] == "done"
    rows = list(open(games / "metrics.csv"))
    assert len(rows) == 3 and "accuracy" in rows[0]
    assert "2 games" in capsys.readouterr().out
    memory.load()   # the knowledge is still valid after the whole loop

@needs_stockfish
def test_stop_file_stops_between_moves_and_resume_continues(run_dir):
    games = run_dir / "games"
    original = match.play_game
    def play_with_stop(**kwargs):
        on_move = kwargs.pop("on_move")
        def stop_after(board):
            on_move(board)
            if len(board.move_stack) == 6:
                open(games / "STOP", "w").close()
        return original(on_move=stop_after, **kwargs)
    match.play_game = play_with_stop
    try:
        with pytest.raises(SystemExit):
            series.main(["--games", "1", "--no-learning"])
    finally:
        match.play_game = original
    assert not (games / "STOP").exists()                                     # removed on a clean stop
    status = json.load(open(games / "status.json"))
    assert status["step"] == "stopped" and status["game"] == 1
    assert chess.pgn.read_headers(open(games / "game_1.pgn"))["Result"] == "*"
    series.main(["--games", "1", "--no-learning"])                           # same command continues the game
    assert "resumed after 6 half-moves" in (games / "game_1.log").read_text()
    assert json.load(open(games / "series_checkpoint.json"))["games"]["1"]["done"]

def test_colours_alternate_and_score():
    state = dict(first=3, games={"3": dict(color="white", result="0-1"), "4": dict(color="black", result="0-1"),
                                 "5": dict(color="white", result="1/2-1/2")})
    assert series.color_of(state, 3) == chess.WHITE and series.color_of(state, 4) == chess.BLACK
    assert series.score(state) == dict(wins=1, draws=1, losses=1)

def test_experiment_configs():
    assert experiment.CONFIGS["baseline"]["protocol"] == "basic" and "--no-learning" in experiment.CONFIGS["baseline"]["flags"]
    assert experiment.CONFIGS["knowledge"]["flags"] == ["--no-drills"] and experiment.CONFIGS["full"]["flags"] == []

@needs_stockfish
def test_experiment_runs_a_config_in_its_own_folder(run_dir, monkeypatch):
    monkeypatch.chdir(run_dir)
    experiment.main(["baseline", "--games", "1"])
    assert (run_dir / "games_baseline" / "game_1.pgn").exists() and (run_dir / "games_baseline" / "knowledge" / "memory.yaml").exists()
    assert match.GAMES_DIR.endswith("games") and match.PROTOCOL == "full"          # restored afterwards
    assert "| baseline | 1 |" in open(run_dir / "experiments" / "summary.md", encoding="utf-8").read()

# --- deploy ---------------------------------------------------------------------------------------------------

def test_s3_sync(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(series.shutil, "which", lambda name: "/usr/bin/aws")
    monkeypatch.setattr(series.subprocess, "run", lambda args, **kw: calls.append(args) or type("R", (), {"returncode": 0, "stderr": ""})())
    monkeypatch.delenv("S3_BUCKET", raising=False)
    assert series.sync_to_s3() is None and calls == []                      # off unless S3_BUCKET is set
    monkeypatch.setenv("S3_BUCKET", "my-bucket")
    monkeypatch.setenv("S3_PREFIX", "run1")
    assert series.sync_to_s3() is True
    assert [c[4] for c in calls] == ["s3://my-bucket/run1/games", "s3://my-bucket/run1/knowledge"]

DEPLOY = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "deploy")

def working_bash():   # a bash that really runs (on Windows, System32's bash.exe needs WSL and may not work)
    import subprocess
    for candidate in (os.environ.get("BASH"), r"C:\Program Files\Gitinash.exe", shutil.which("bash")):
        if candidate and os.path.exists(candidate):
            try:
                if subprocess.run([candidate, "-c", "exit 0"], capture_output=True, timeout=20).returncode == 0:
                    return candidate
            except (OSError, subprocess.TimeoutExpired):
                pass
    return None

@pytest.mark.skipif(not working_bash(), reason="no working bash")
@pytest.mark.parametrize("script", ["aws_setup.sh", "run.sh"])
def test_deploy_scripts_parse(script):
    import subprocess
    done = subprocess.run([working_bash(), "-n", os.path.join(DEPLOY, script)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr

def test_env_example_lists_the_variables_and_no_secrets():
    text = open(os.path.join(DEPLOY, "env.example"), encoding="utf-8").read()
    for var in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "S3_BUCKET", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        assert f"{var}=\n" in text   # listed, and empty
    assert ".env" in open(os.path.join(os.path.dirname(DEPLOY), ".gitignore"), encoding="utf-8").read().split()

def test_status_and_summary_show_the_puzzle_progress(run_dir):
    os.makedirs(run_dir / "games")
    d = dict(game=3, move=12, status="open", steps=7, correct_moves=5, revealed_moves=1)
    assert series.drill_summary(d) == dict(status="open", puzzle="puzzle: step 7, correct 5/20, revealed 1")
    tested = dict(d, transfer=[dict(cycle=1, passed=3, tested=8, recall="2/4", transfer="1/4"), dict(cycle=2, passed=5, tested=8, recall="3/4", transfer="2/4")])
    assert series.drill_summary(tested)["transfer"] == "transfer cycle 2: 5/8 (recall 3/4, transfer 2/4)"
    series.write_status(dict(games={"3": dict(color="white")}), 3, step="drills", drill=tested)
    assert json.load(open(run_dir / "games" / "status.json"))["transfer"] == "transfer cycle 2: 5/8 (recall 3/4, transfer 2/4)"
    assert series.drill_summary(None) == "nothing to drill: no turning point"
    series.write_status(dict(games={"3": dict(color="white")}), 3, step="drills", drill=d)
    status = json.load(open(run_dir / "games" / "status.json"))
    assert status["step"] == "drills" and status["drill"] == "3/12" and status["puzzle"] == "puzzle: step 7, correct 5/20, revealed 1"

def test_metrics_count_puzzle_drills_and_skip_the_old_files(run_dir):
    folder = run_dir / "games" / "drills"
    os.makedirs(folder)
    yaml.safe_dump(dict(status="learned", steps=6, correct_moves=5, revealed_moves=1, first_try_correct=3,
                        test_scores=dict(first=0.375, final=0.625, tests=2)), open(folder / "drill_3_12.yaml", "w"))
    yaml.safe_dump(dict(status="unsolved", attempts=[1, 2, 3]), open(folder / "drill_3_12_old.yaml", "w"))   # the replay drill it replaced
    stats = metrics.drill_stats(str(run_dir / "games"), 3)
    assert stats == dict(drills=1, drills_solved=0, drills_unsolved=0, drill_steps=6, drill_correct=5, drill_revealed=1,
                         drill_first_try=3, drill_transfer_passed=0, drills_learned=1, drills_not_learned=0, drills_parked=0, drill_rounds=1,
                         drill_first_test=0.375, drill_final_test=0.625, drill_tests=2)   # the learning curve: first and final test score

# --- control games (no memory) and the progress measures --------------------------------------------------------------------

def test_which_games_are_control_games():
    assert [i for i in range(1, 31) if series.is_control(i)] == [10, 15, 20, 25, 30]      # every 5th from game 10; 5 was played with memory

def test_a_control_game_prompt_has_no_entries_and_no_examples(run_dir, monkeypatch):
    import gameboard, examples as ex
    mem = memory.load()
    fen = "r1bq1rk1/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 20"
    memory.find(mem, "P02")["examples"].append(dict(game=3, move=20, fen=fen, side="mine", note="20.Kh1 lost time"))
    ex.enrich(mem, {" ".join(fen.split()[:4]): dict(played="Kh1", right="Bg5", reason="the pin")})
    memory.save(mem, change="test")
    os.makedirs(run_dir / "games")
    asked = []
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: asked.append(p) or "<cited>I01</cited><move>Bg5</move>")
    board = chess.Board(fen)
    move, info = gameboard.GameBoard(1, chess.WHITE).choose_move(board)
    assert "[I01]" in asked[0] and "SIMILAR POSITIONS" in asked[0] and info["memory"] is True and info["retrieved"] and info["examples"]
    monkeypatch.setattr(match, "MEMORY", False)                                           # as series.py sets it for a control game
    move, info = gameboard.GameBoard(2, chess.WHITE).choose_move(board)
    control = asked[1]
    assert "KNOWLEDGE for this position" in control and "(none)" in control and "[I01]" not in control and "SIMILAR POSITIONS" not in control
    assert "GAME STATE" in control and "CODE CHECKS" in control and "MIDDLEGAME:" in control    # everything else is the same harness
    assert info["memory"] is False and info["retrieved"] == [] and info["examples"] == [] and info["cited"] == []
    match.save_pgn(2, board)
    game = chess.pgn.read_game(open(run_dir / "games" / "game_2.pgn"))
    assert game.headers["Memory"] == "off"
    monkeypatch.setattr(match, "MEMORY", True)
    match.save_pgn(3, board)
    assert chess.pgn.read_game(open(run_dir / "games" / "game_3.pgn")).headers["Memory"] == "on"

@needs_stockfish
def test_a_control_game_is_marked_played_without_memory_and_learned_from_as_usual(run_dir, monkeypatch, capsys):
    monkeypatch.setattr(series, "CONTROL_FROM", 2)
    monkeypatch.setattr(series, "CONTROL_EVERY", 2)
    monkeypatch.setattr(match, "SAFETY_CHECK", True)
    seen = []
    original = match.play_game
    def play(**kwargs):
        seen.append((kwargs["i"], match.MEMORY))
        return original(**kwargs)
    monkeypatch.setattr(match, "play_game", play)
    series.main(["--games", "2", "--no-drills"])
    games = run_dir / "games"
    state = json.load(open(games / "series_checkpoint.json"))
    assert seen == [(1, True), (2, False)] and match.MEMORY is True                       # only the play of game 2 is without memory
    assert state["games"]["1"]["control"] is False and state["games"]["2"]["control"] is True and state["games"]["2"]["safety_check"] is True
    one, two = (chess.pgn.read_game(open(games / f"game_{i}.pgn")).headers for i in (1, 2))
    assert (one["Memory"], two["Memory"], two["SafetyCheck"]) == ("on", "off", "on")
    assert [state["games"][k][s] for k in ("1", "2") for s in ("proof", "twice")] == [False] * 4   # the record says, per game, whether the move proof and ask-twice ran
    moves = [json.loads(l) for l in open(games / "moves_2.jsonl")]
    assert moves and all(m["retrieved"] == [] and m["examples"] == [] and m["memory"] is False for m in moves) and "first_move" in moves[0]
    assert "CONTROL GAME: no memory" in open(games / "game_2.log").readline() and "phase 3: guarded safety check" in open(games / "game_1.log").readline()
    assert state["games"]["2"]["learned"] and (games / "postmortem_2.json").exists() and (games / "review_2.json").exists()   # learning as normal
    rows = metrics.collect(str(games))
    assert [(r["game"], r["phase"], r["control"]) for r in rows] == [(1, 3, False), (2, 3, True)]
    text = metrics.control_comparison(rows)["text"]
    assert "memory games : 1 games" in text and "control games: 1 games" in text and "too few games" in text
    assert all(k in rows[0] for k in ("mistakes", "blunders", "win_lost_per_move", "eval_correlation", "safety_changed", "safety_better",
                                      "examples_shown", "examples_followed", "retrieval_coverage", "crowded_moves"))

def test_control_comparison_and_progress_numbers():
    game = lambda n, control, outcome, acc, m, b: dict(game=n, phase=2, control=control, outcome=outcome, accuracy=acc, mistakes=m, blunders=b,
                                                       win_lost_per_move=2.0 + n / 10, eval_correlation=0.5)
    rows = [dict(game(5, False, "loss", 90, 2, 1), phase=1), game(7, False, "loss", 88.0, 3, 1), game(8, False, "win", 92.0, 1, 0),
            game(10, True, "loss", 86.0, 4, 2), game(15, True, "draw", 90.0, 2, 0)]
    cmp = metrics.control_comparison(rows)
    assert cmp["memory"] == dict(games=2, wins=1, draws=0, losses=1, accuracy=90.0, mistakes_and_blunders_per_game=2.5, win_lost_per_move=2.75, eval_correlation=0.5)
    assert cmp["control"]["games"] == 2 and cmp["control"]["mistakes_and_blunders_per_game"] == 4.0 and not cmp["enough"] and "too few games" in cmp["text"]
    more = rows + [game(20, True, "loss", 84.0, 3, 3)]
    assert metrics.control_comparison(more)["enough"] and "too few games" not in metrics.control_comparison(more)["text"]   # phase-1 games never count
    summary = dict(safety_check="on", memory="on", calibration=dict(correlation=0.42))
    mine = [dict(cls="Mistake", loss=12.0, first_move="Kf2", safety_better=True), dict(cls="Blunder", loss=30.0, first_move="c4", safety_better=False),
            dict(cls="Best", loss=0.0), dict(cls="Good", loss=3.0)]
    moves = {1: dict(san="Nd1", safety_forcing=7, safety_changed=True, examples=["P02@g3m20:0.8"], example_moves=[dict(played="Kf2", right="Nd1")]),
             3: dict(san="c4", safety_forcing=2, safety_changed=True, examples=["P03@g4m9:0.7"], example_moves=[dict(played="c4", right="b3")], crowded=["PT03"]),
             5: dict(san="e4", safety_forcing=0, safety_changed=False, examples=[]), 7: dict(san="d4", safety_forcing=3, safety_changed=False)}
    p = metrics.progress(summary, mine, moves)
    assert p == dict(stockfish_elo=None, phase=2, control=False, safety_on=True, safety_asked=0, mistakes=1, blunders=1, win_lost_per_move=11.25, eval_correlation=0.42, safety_checked=3, safety_changed=2,
                     safety_better=1, safety_worse=1, examples_shown=2, examples_followed=1, examples_repeated_refuted=1, crowded_moves=1,
                         proof_on=False, proof_fired=0, proof_changed=0, proof_held=0, proof_second_round=0, proof_better=0, proof_worse=0, proof_gain=0, proof_seconds=None,
                         veto_fired=0, veto_changed=0, veto_better=0, veto_worse=0, lesson_followed=0, lesson_rejected_with_line=0,
                         lesson_rejected_line_refuted=0, lesson_rejected_no_line=0, lesson_trigger_denied=0, lesson_missing=0)
    assert metrics.progress(dict(summary, safety_check="off", memory="off"), mine, moves)["phase"] == 1
    assert metrics.usefulness(memory.load())[0].keys() >= {"id", "retrieved", "cited", "helped", "ratio"}

@needs_stockfish
def test_a_ladder_series_plays_at_its_level_and_records_it(run_dir, monkeypatch, capsys):
    monkeypatch.setattr(series, "LADDER", dict(start=1320, step=100, cap=3190))
    seen = []
    original = match.play_game
    def play(**kwargs):
        seen.append((kwargs["i"], match.STOCKFISH_ELO, match.MEMORY))
        return original(**kwargs)
    monkeypatch.setattr(match, "play_game", play)
    series.main(["--games", "2", "--no-drills"])
    games = run_dir / "games"
    state = json.load(open(games / "series_checkpoint.json"))
    first = state["games"]["1"]
    won = match.outcome(first["result"], chess.WHITE) == "win"
    assert state["ladder"]["start"] == 1320 and first["elo"] == 1320 and state["games"]["2"]["elo"] == (1420 if won else 1320)
    assert seen[0] == (1, 1320, True) and seen[1][1] == state["games"]["2"]["elo"]
    headers = chess.pgn.read_game(open(games / "game_1.pgn")).headers
    assert headers["StockfishElo"] == "1320" and headers["StockfishMoveTime"] == "0.05" and "Stockfish (Elo 1320)" in headers["Black"]
    assert "Stockfish [Elo 1320]" in open(games / "game_1.log").readline()
    assert headers["Phase"] == "ladder" and first["phase"] == "ladder" and "ladder (phase 3 code)" in open(games / "game_1.log").readline()
    assert json.load(open(games / "status.json"))["experiment"].startswith("ladder (phase 3 code)")
    rows = metrics.collect(str(games))
    assert [r["phase"] for r in rows] == ["ladder", "ladder"]
    assert rows[0]["stockfish_elo"] == 1320 and metrics.ladder(rows)["path"][0] == dict(game=1, elo=1320, outcome=rows[0]["outcome"], control=False)
    assert "Rating ladder" in metrics.summary(rows) and json.load(open(games / "postmortem_1.json")).get("good_decisions") is not None

@needs_stockfish
def test_stop_after_game_file_stops_only_between_games(run_dir, capsys):
    games = run_dir / "games"
    original = match.play_game
    def play_with_stop(**kwargs):
        on_move = kwargs.pop("on_move")
        def stop_after(board):
            on_move(board)
            if len(board.move_stack) == 6:
                open(games / series.STOP_AFTER_GAME, "w").close()               # asked for in the middle of game 1
        return original(on_move=stop_after, **kwargs)
    match.play_game = play_with_stop
    try:
        with pytest.raises(SystemExit):
            series.main(["--games", "2", "--no-learning"])
    finally:
        match.play_game = original
    state = json.load(open(games / "series_checkpoint.json"))
    assert state["games"]["1"]["done"] and "2" not in state["games"]              # game 1 was played to its end; game 2 never opened
    assert chess.pgn.read_headers(open(games / "game_1.pgn"))["Result"] != "*" and not (games / "game_2.pgn").exists()
    assert not (games / series.STOP_AFTER_GAME).exists()                           # removed when honoured
    assert "stopped between games, before game 2" in capsys.readouterr().out
    open(games / series.STOP_AFTER_GAME, "w").close()                              # one left over does not stop the next run
    series.main(["--games", "2", "--no-learning"])
    assert json.load(open(games / "series_checkpoint.json"))["games"]["2"]["done"]

def test_the_big_allowance_is_on_only_while_a_big_game_is_played(run_dir, monkeypatch):
    monkeypatch.setattr(match, "BIG_GAMES", (2,))
    seen = []
    original = match.play_game
    def play(**kwargs):
        seen.append((kwargs["i"], match.move_big))
        return original(**kwargs)
    monkeypatch.setattr(match, "play_game", play)
    series.main(["--games", "2", "--no-drills"])
    assert seen == [(1, None), (2, match.MOVE_BIG)] and match.move_big is None   # only the play of game 2; the review and learning after it are as always

def test_a_big_game_can_be_played_at_its_own_effort_with_the_same_cap_and_timeout():
    assert match.big_allowance(51) == match.big_allowance(52) == match.MOVE_BIG and match.MOVE_BIG["effort"] == "max"
    assert match.big_allowance(50) is None and match.big_allowance(54) is None
    match.BIG_EFFORT[53] = "high"
    try:
        assert match.big_allowance(54) is None   # only a game of BIG_GAMES
        match.BIG_EFFORT[52] = "high"
        assert match.big_allowance(52) == dict(match.MOVE_BIG, effort="high")
    finally:
        match.BIG_EFFORT.clear()

def test_a_game_resumed_mid_way_is_played_with_the_safety_check_its_row_records(run_dir, monkeypatch):
    series.main(["--games", "1", "--no-learning"])
    path = os.path.join(match.GAMES_DIR, "series_checkpoint.json")
    state = json.load(open(path))
    row = state["games"]["1"]
    for key in ("result", "reviewed", "done"):
        row.pop(key, None)
    row["safety_check"] = False                      # the row of a game started while the check was off ...
    json.dump(state, open(path, "w"))
    monkeypatch.setattr(match, "SAFETY_CHECK", True)   # ... resumed by a fresh process, where the module default is on
    seen = []
    original = match.play_game
    def play(**kwargs):
        seen.append(match.SAFETY_CHECK)
        return original(**kwargs)
    monkeypatch.setattr(match, "play_game", play)
    series.main(["--games", "1", "--no-learning"])
    assert seen == [False] and match.SAFETY_CHECK is True

@needs_stockfish
def test_the_resign_option_is_given_to_the_named_game_only_and_taken_back(run_dir, monkeypatch):
    monkeypatch.setattr(match, "RESIGN_FROM", {2: 7})
    seen = []
    original = match.play_game
    def play(**kwargs):
        seen.append((kwargs["i"], match.resign_from))
        return original(**kwargs)
    monkeypatch.setattr(match, "play_game", play)
    series.main(["--games", "2", "--no-learning"])
    assert seen == [(1, None), (2, 7)] and match.resign_from is None

@needs_stockfish
def test_a_colour_already_in_a_games_row_is_kept(run_dir, monkeypatch):
    series.main(["--games", "1", "--no-learning"])                    # game 1: White, by the alternation
    path = os.path.join(match.GAMES_DIR, "series_checkpoint.json")
    state = json.load(open(path))
    assert state["games"]["1"]["color"] == "white"
    state["total"] = 3
    state["games"]["3"] = {"color": "black"}                          # game 3 would be White too; its row says Black
    json.dump(state, open(path, "w"))
    seen = []
    original = match.play_game
    def play(**kwargs):
        seen.append((kwargs["i"], match.CLAUDE_COLOR))
        return original(**kwargs)
    monkeypatch.setattr(match, "play_game", play)
    series.main(["--games", "3", "--no-learning"])
    assert seen == [(2, chess.BLACK), (3, chess.BLACK)]
    assert json.load(open(path))["games"]["3"]["color"] == "black"
    assert "Black \"Claude" in open(os.path.join(match.GAMES_DIR, "game_3.pgn")).read()

@needs_stockfish
def test_the_choice_of_effort_and_model_is_given_to_the_named_games_only_and_taken_back(run_dir, monkeypatch):
    monkeypatch.setattr(match, "CHOICE_GAMES", (2,))
    seen = []
    original = match.play_game
    def play(**kwargs):
        seen.append((kwargs["i"], match.choice_on))
        return original(**kwargs)
    monkeypatch.setattr(match, "play_game", play)
    series.main(["--games", "2", "--no-learning"])
    assert seen == [(1, False), (2, True)] and match.choice_on is False and match.move_big is None
    rows = [json.loads(l) for l in open(os.path.join(match.GAMES_DIR, "moves_2.jsonl"))]
    assert all(r["model"] == "opus" and r["effort"] == "medium" for r in rows)   # the fake Claude never chooses: the default every move
    assert "model" not in json.loads(open(os.path.join(match.GAMES_DIR, "moves_1.jsonl")).readline())
