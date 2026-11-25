import json, os, random, shutil, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # so "import series" finds the repo files
import chess, chess.pgn, pytest, yaml
import benchmark, drills, experiment, match, memory, metrics, refactor, review, series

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
        if prompt.startswith("DRILL:"):
            return ANALYSIS
        if "<refactor>" in prompt:
            return "<refactor>\n[]\n</refactor>"
        legal = prompt.split("Legal moves: ")[1].split("\n")[0].split(", ")
        return f'<plan>keep</plan><assessment eval="0" trend="same" why="fake"/><cited>I01</cited><move>{rng.choice(legal)}</move>'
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
    monkeypatch.setattr(drills, "MAX_ATTEMPTS", 2)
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
