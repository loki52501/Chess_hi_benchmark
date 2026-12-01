"""The rating ladder: Stockfish at a UCI_Elo level that goes up after each win, learning from every game - drills after
wins and draws too, good decisions reinforced and stored as positive examples - and the ladder numbers in metrics."""
import chess, chess.pgn, pytest
import examples, learn, match, memory, metrics, review, series, transfer

class Engine:   # stands in for the opponent engine: records how it was configured
    def __init__(self):
        self.options = {}
    def configure(self, options):
        self.options.update(options)

def test_the_opponent_is_set_by_uci_elo_on_the_ladder_and_by_skill_otherwise(monkeypatch, tmp_path):
    e = Engine()
    match.configure_opponent(e)
    assert e.options == {"Skill Level": match.STOCKFISH_SKILL} and match.opponent() == "skill 10"
    monkeypatch.setattr(match, "STOCKFISH_ELO", 1420)
    e = Engine()
    match.configure_opponent(e)
    assert e.options == {"UCI_LimitStrength": True, "UCI_Elo": 1420} and "Skill Level" not in e.options and match.opponent() == "Elo 1420"
    for asked, used in ((1000, 1320), (9999, 3190)):                                  # Stockfish's own limits
        monkeypatch.setattr(match, "STOCKFISH_ELO", asked)
        e = Engine()
        match.configure_opponent(e)
        assert e.options["UCI_Elo"] == used
    monkeypatch.setattr(match, "STOCKFISH_ELO", 1420)
    monkeypatch.setattr(match, "STOCKFISH_MOVE_TIME", 1.0)
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    assert match.opponent_limit().time == 1.0 and "Stockfish [Elo 1420]" in match.players()
    match.save_pgn(1, chess.Board())
    headers = chess.pgn.read_game(open(tmp_path / "game_1.pgn")).headers
    assert headers["StockfishElo"] == "1420" and headers["StockfishMoveTime"] == "1.0" and "Stockfish (Elo 1420)" in headers["Black"]
    assert review.players(chess.pgn.read_game(open(tmp_path / "game_1.pgn")))[chess.WHITE] == "Claude"

def game(color, result, control=False, elo=None):
    return dict(color=color, result=result, control=control, elo=elo, done=True)

def test_the_level_rises_by_100_after_a_win_and_only_then():
    state = dict(first=1, total=50, ladder=dict(start=1320, step=100, cap=3190), games={})
    assert series.level(state, 1) == 1320
    state["games"] = {"1": game("white", "0-1"), "2": game("black", "1/2-1/2"), "3": game("white", "1-0"), "4": game("black", "0-1"),
                      "5": game("white", "1-0", control=True), "6": game("black", "1-0")}
    assert [series.level(state, i) for i in range(1, 8)] == [1320, 1320, 1320, 1420, 1520, 1520, 1520]
    #        a loss and a draw keep the level; the wins of games 3 and 4 raise it; the control win of game 5 does not; game 6 was lost
    state["games"]["7"] = dict(color="white")                                         # being played: no result yet
    assert series.level(state, 8) == 1520
    capped = dict(first=1, total=50, ladder=dict(start=3100, step=100, cap=3190), games={"1": game("white", "1-0"), "2": game("black", "0-1")})
    assert series.level(capped, 3) == 3190                                            # never above Stockfish's maximum
    assert series.level(dict(first=1, total=5, games={}), 1) is None                  # a skill-level series has no level
    assert [i for i in range(1, 21) if series.is_control(i, state)] == [5, 10, 15, 20]   # every 5th game on the ladder
    assert [i for i in range(1, 21) if series.is_control(i)] == [10, 15, 20]          # the skill-10 series: from game 10
    for n, elo in (("3", 1320), ("4", 1420), ("5", 1520)):
        state["games"][n]["elo"] = elo
    assert series.highest_beaten(state) == 1520

def test_a_new_series_is_a_ladder_and_shows_its_level_in_the_status(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    monkeypatch.setattr(series, "LADDER", dict(start=1320, step=100, cap=3190))
    monkeypatch.setattr(series, "print", lambda *a, **k: None, raising=False)
    state = series.load_or_start(50)
    assert state["ladder"] == dict(start=1320, step=100, cap=3190) and state["first"] == 1
    state["games"]["1"] = dict(color="white", elo=1320, result="1-0", done=True)
    state["games"]["2"] = dict(color="black", elo=1420)
    series.write_status(state, 2)
    status = json.load(open(tmp_path / "status.json"))
    assert status["stockfish_elo"] == 1420 and status["ladder"] == dict(level=1420, highest_beaten=1320, start=1320)
    assert series.load_or_start(50)["ladder"]["start"] == 1320                        # a restart continues the same ladder

def row(ply, player, cls, loss=0.0, gap=None, san=None, recapture=False, win_after=55.0):
    return dict(ply=ply, side="white" if ply % 2 else "black", player=player, san=san or f"m{ply}", best_san=f"b{ply}", best_pv_san=f"{ply}. b{ply}",
                fen_before=chess.STARTING_FEN if ply == 1 else f"fen{ply}", cls=cls, phase="middlegame", loss=loss, win_before=50.0,
                win_after=win_after, multipv_gap=gap, recapture=recapture)

def test_a_won_game_drills_its_worst_mistake_and_a_clean_game_has_no_drill():
    rows = [row(1, "Claude", "Best"), row(3, "Claude", "Mistake", loss=12.0, san="Kh1"), row(5, "Claude", "Blunder", loss=31.0, san="Qh5"),
            row(6, "Stockfish", "Blunder", loss=60.0), row(7, "Claude", "Inaccuracy", loss=6.0)]
    worst = review.worst_mistake(rows)
    assert (worst["san"], worst["cls"], worst["move_number"], worst["fen"], worst["best_san"]) == ("Qh5", "Blunder", 3, "fen5", "b5")
    assert review.worst_mistake([r for r in rows if r["cls"] not in ("Mistake", "Blunder") or r["player"] != "Claude"]) is None

def test_drill_from_picks_the_turning_point_after_a_loss_and_the_worst_mistake_otherwise(monkeypatch):
    rows = [row(3, "Claude", "Mistake", loss=12.0, san="Kh1")]
    tp = dict(move_number=9, san="Qd2", fen="tp")
    monkeypatch.setattr(series, "review_summary", lambda i: dict(result="x", turning_point=tp))
    monkeypatch.setattr(review, "load_review", lambda i, games_dir=None: (rows, {}))
    monkeypatch.setattr(match, "STOCKFISH_ELO", 1320)
    assert series.drill_from(1, lost=True)["turning_point"] == tp                     # a loss: as before
    assert series.drill_from(1, lost=False)["turning_point"]["san"] == "Kh1"          # a win or draw: the worst Mistake or Blunder
    monkeypatch.setattr(series, "review_summary", lambda i: dict(result="x", turning_point=None))
    assert series.drill_from(1, lost=True)["turning_point"]["san"] == "Kh1"           # a loss without a turning point: the same
    monkeypatch.setattr(review, "load_review", lambda i, games_dir=None: ([row(3, "Claude", "Best")], {}))
    assert series.drill_from(1, lost=False)["turning_point"] is None                  # nothing to drill
    assert series.drill_summary(None) == "nothing to drill: no turning point, no Mistake or Blunder"

def test_good_decisions_are_the_cited_key_moves_and_they_raise_confidence_and_leave_a_positive_example():
    rows = [row(1, "Claude", "Great", gap=22.0, san="e4"), row(3, "Claude", "Best", gap=9.0, san="Nf3"), row(5, "Claude", "Best", gap=1.0, san="h3"),
            row(7, "Claude", "Best", gap=40.0, san="Bxf7", recapture=True), row(9, "Claude", "Best", gap=12.0, san="d4"),
            row(11, "Claude", "Mistake", loss=14.0, gap=30.0), row(12, "Stockfish", "Great", gap=50.0), row(13, "Claude", "Great", gap=6.0, san="Re1")]
    moves = {1: dict(cited=["OP01", "I01"], why="takes the centre"), 3: dict(cited=["I01"]), 5: dict(cited=["I01"]), 7: dict(cited=["I01"]),
             9: dict(cited=[]), 11: dict(cited=["I01"]), 13: dict(cited=["P02"])}
    good = learn.good_decisions(rows, moves)
    assert [(g["san"], g["cls"], g["gap"], g["cited"]) for g in good] == [("e4", "Great", 22.0, ["OP01", "I01"]), ("Nf3", "Best", 9.0, ["I01"]),
                                                                           ("Re1", "Great", 6.0, ["P02"])]
    #  h3 was no real choice (gap 1), Bxf7 a forced recapture, d4 cited nothing, move 11 was a mistake, move 12 was Stockfish's
    mem = memory.load()
    before = {x: memory.find(mem, x)["stats"]["confidence"] for x in ("OP01", "I01", "P02")}
    memory.find(mem, "P02")["stats"]["confidence"] = 0.88
    lines = learn.reinforce(mem, good, 4)
    assert memory.find(mem, "OP01")["stats"]["confidence"] == pytest.approx(before["OP01"] + 0.05)
    assert memory.find(mem, "I01")["stats"]["confidence"] == pytest.approx(min(0.9, before["I01"] + 0.10))      # cited for two of them
    assert memory.find(mem, "P02")["stats"]["confidence"] == learn.GOOD_CONFIDENCE_CAP                           # bounded
    ex = memory.find(mem, "OP01")["examples"][-1]                                     # on the first cited entry
    assert (ex["game"], ex["move"], ex["fen"], ex["right"], ex["right_win"]) == (4, 1, chess.STARTING_FEN, "e4", 55.0) and "played" not in ex
    assert ex["note"] == "1.e4 worked (Great: win% 55.0, 22.0 better than the next-best move)" and ex["reason"].startswith("takes the centre. engine line")
    assert "good decision 1.e4 (Great, +22.0): confidence up for OP01, I01; positive example on OP01" in lines and len(lines) == 3
    examples.enrich(mem)
    assert memory.problems(mem) == [] and "WORKED: e4 (win% 55.0)" in examples.render(memory.find(mem, "OP01"), ex) and "FAILED" not in examples.render(memory.find(mem, "OP01"), ex)
    assert learn.reinforce(mem, good, 4) == []                                        # the same position is not stored twice
    block = learn.good_block(good)
    assert block.startswith("GOOD DECISIONS") and "- move 1 e4 (Great): win% 50.0 -> 55.0, 22.0 win% better than the next-best move; cited OP01, I01" in block
    assert learn.good_block([]) == ""

def test_the_ladder_metrics_give_the_path_the_levels_the_highest_beaten_and_a_performance_rating():
    r = lambda n, elo, outcome, control=False: dict(game=n, stockfish_elo=elo, outcome=outcome, control=control)
    rows = [r(1, 1320, "loss"), r(2, 1320, "win"), r(3, 1420, "win"), r(4, 1520, "draw"), r(5, 1520, "win", control=True), r(6, 1520, "loss")]
    lad = metrics.ladder(rows)
    assert lad["levels"] == {1320: dict(games=2, wins=1, draws=0, losses=1), 1420: dict(games=1, wins=1, draws=0, losses=0),
                             1520: dict(games=3, wins=1, draws=1, losses=1)}
    assert lad["highest_beaten"] == 1520 and [p["elo"] for p in lad["path"]] == [1320, 1320, 1420, 1520, 1520, 1520]
    assert lad["performance"] == round((1320 + 1320 + 1420 + 1520 + 1520) / 5 + 400 * (2 - 2) / 5) == 1420      # the five memory games
    assert lad["performance_control"] == 1920                                          # one control win at 1520: a lower bound
    assert "path: 1: 1320 loss, 2: 1320 win, 3: 1420 win, 4: 1520 draw, 5c: 1520 win, 6: 1520 loss" in lad["text"]
    assert "by level: 1320: 2 games, 1 W / 0 D / 1 L" in lad["text"] and "highest level beaten: 1520; performance rating 1420 over 5 memory games" in lad["text"]
    assert "an upper bound" in metrics.ladder([r(1, 1320, "loss")])["text"] and metrics.ladder([dict(game=1, outcome="loss")]) is None

def test_the_transfer_pool_also_takes_positions_from_the_archived_run(tmp_path):
    import json
    games, old = tmp_path / "games", tmp_path / "games_skill10"
    (games / "drills").mkdir(parents=True)
    old.mkdir()
    fen = "r1bq1rk1/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 20"
    with open(old / "review_7.jsonl", "w") as f:
        f.write(json.dumps(dict(ply=39, player="Claude", fen_before=fen, best_san="Bg5", win_before=52.0)) + "\n")
        f.write(json.dumps(dict(ply=40, player="Stockfish", fen_before=fen, best_san="h6", win_before=48.0)) + "\n")
    pool = transfer.candidates(dict(game=1, move=12), str(games), str(games / "drills"))
    assert pool == [dict(source="games_skill10 game 7", ply=39, fen=fen, best="Bg5", win=52.0)]

def test_ladder_games_are_their_own_phase_and_never_mix_with_the_skill_ten_phases(monkeypatch):
    import chess.pgn, review
    assert match.phase() == 3 and match.PHASES["ladder"] == "ladder (phase 3 code)"
    monkeypatch.setattr(match, "STOCKFISH_ELO", 1320)
    assert match.phase() == "ladder"
    headers = lambda **h: chess.pgn.Headers(**h)
    assert review.experiment_phase(headers(Phase="ladder", StockfishElo="1420")) == "ladder"
    assert review.experiment_phase(headers(Phase="3", StockfishElo="1320")) == "ladder"      # ladder game 1 was written as "3"
    assert review.experiment_phase(headers(Phase="3")) == 3 and review.experiment_phase(headers(SafetyCheck="on")) == 2
    row = lambda n, ph, control, acc, better=0, worse=0: dict(
        game=n, phase=ph, control=control, outcome="loss", accuracy=acc, mistakes=1, blunders=0, win_lost_per_move=2.0, eval_correlation=0.5,
        safety_on=True, safety_better=better, safety_worse=worse, safety_changed=better + worse, safety_checked=5, examples_shown=0,
        examples_followed=0, examples_repeated_refuted=0, crowded_moves=0)
    rows = [row(11, 3, False, 70.0, worse=9), row(10, 3, True, 60.0), row(1, "ladder", False, 95.0, 1, 0), row(2, "ladder", False, 93.0, 0, 1),
            row(3, "ladder", False, 94.0, 1, 1), row(5, "ladder", True, 85.0)]
    assert metrics.later_phases(rows) == [3, "ladder"]
    comparison = metrics.control_comparison(rows)                                            # the ladder is the latest phase
    assert comparison["memory"]["games"] == 3 and comparison["control"]["accuracy"] == 85.0 and "(the ladder)" in comparison["text"]
    assert metrics.safety_verdict(rows, "ladder") is None                                    # phase 3's 9 worse do not count: 2 better, 2 worse
    rows[4] = row(3, "ladder", False, 94.0, 0, 1)
    assert metrics.safety_verdict(rows, "ladder").startswith("safety check turned off: in the ladder's first 3 memory games")

def test_a_prompt_too_long_for_an_argument_goes_to_claude_on_stdin(monkeypatch, tmp_path):
    import subprocess
    monkeypatch.undo()                                         # the real ask_claude, not the fixture's guard
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    monkeypatch.setattr(match, "log_file", lambda *a, **k: None)
    calls = []
    def run(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, stdout='{"result": "ok", "usage": {}, "modelUsage": {}}', stderr="")
    monkeypatch.setattr(subprocess, "run", run)
    match.ask_claude("short prompt")
    match.ask_claude("x" * (match.ARG_LIMIT + 1))
    (short, short_kw), (long, long_kw) = calls
    assert short[:3] == [match.CLAUDE, "-p", "short prompt"] and short_kw["input"] is None
    assert long[:3] == [match.CLAUDE, "-p", "--tools"] and len(long_kw["input"]) == match.ARG_LIMIT + 1 and all(len(a) < 1000 for a in long)
