"""Ask twice: the move question again, a disagreement settled by the proof search or by Claude choosing between its two answers."""
import chess, chess.engine, chess.pgn, pytest
import gameboard, match, proof, retrieval, review, twice

ITALIAN = "r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 0 1"
A = lambda mv: f"<candidates>{mv}</candidates><cited>I01</cited><move>{mv}</move>"

@pytest.fixture(autouse=True)
def quiet(monkeypatch, tmp_path):
    (tmp_path / "games").mkdir()
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path / "games"))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(match, "log", lambda *a, **k: None)
    monkeypatch.setattr(match, "log_file", lambda *a, **k: None)
    monkeypatch.setattr(match, "SAFETY_CHECK", False)

def play(monkeypatch, answers, choose="<move>d3</move>"):
    """One choose_move on the Italian position; answers = Claude's replies to the move question, in order."""
    calls, left = [], list(answers)
    def ask(prompt, **k):
        calls.append((prompt, k.get("effort")))
        match.last_call = dict(seconds=1.0, tokens_in=10, tokens_out=5, cost=0.01)
        if "The same question was put to you twice" in prompt: return choose
        if prompt.startswith("MOVE PROOF"): return "<move>O-O</move>"
        return left.pop(0)
    monkeypatch.setattr(match, "ask_claude", ask)
    gb = gameboard.GameBoard("t", chess.WHITE, retriever=retrieval.Retriever())
    monkeypatch.setattr(gb, "save_state", lambda: None)
    board = chess.Board(ITALIAN)
    move, info = gb.choose_move(board)
    return board.san(move), info, calls

def test_off_or_outside_its_phases_nothing_is_asked_twice(monkeypatch):
    san, info, calls = play(monkeypatch, [A("d3")])
    assert san == "d3" and len(calls) == 1 and "twice_how" not in info
    first_prompt, phase = calls[0][0], info["phase"]
    monkeypatch.setattr(twice, "ENABLED", True)
    monkeypatch.setattr(twice, "PHASES", tuple(p for p in ("opening", "middlegame", "endgame") if p != phase))
    san, info, calls = play(monkeypatch, [A("d3")])
    assert san == "d3" and len(calls) == 1 and "twice_how" not in info and calls[0][0] == first_prompt   # another phase: byte-identical, one call
    monkeypatch.setattr(twice, "PHASES", (phase,))
    san, info, calls = play(monkeypatch, [A("d3"), A("d3")])
    assert calls[0][0] == first_prompt and calls[1] == calls[0] and len(calls) == 2                       # the same question, the same effort
    assert san == "d3" and (info["twice_how"], info["twice_first"], info["twice_second"], info["twice_final"], info["twice_calls"]) == ("agree", "d3", "d3", "d3", 1)
    assert info["cost"] == pytest.approx(0.02) and info["tokens_out"] == 10                               # both calls are counted

def test_the_proof_search_settles_it_when_it_flags_exactly_one(monkeypatch):
    monkeypatch.setattr(twice, "ENABLED", True)
    san, info, calls = play(monkeypatch, [A("Ng5"), A("O-O")])          # Ng5 loses the knight to Qxg5; O-O holds
    assert san == "O-O" and len(calls) == 2 and info["twice_how"] == "D1" and info["twice_first"] == "Ng5" and info["twice_flags"][0] >= 3 and info["twice_flags"][1] == 0
    san, info, calls = play(monkeypatch, [A("O-O"), A("Ng5")])
    assert san == "O-O" and len(calls) == 2 and info["twice_how"] == "D1" and info["twice_final"] == "O-O"

def test_claude_chooses_between_its_two_answers_when_the_search_does_not(monkeypatch):
    monkeypatch.setattr(twice, "ENABLED", True)
    san, info, calls = play(monkeypatch, [A("O-O"), A("d3")], choose="because <move>d3</move>")
    assert san == "d3" and len(calls) == 3 and info["twice_how"] == "chooser" and info["twice_calls"] == 2 and info["twice_flags"] == [0, 0]
    chooser = calls[2][0]
    assert chooser.startswith(calls[0][0]) and A("O-O") in chooser and A("d3") in chooser and "<move>O-O</move> or <move>d3</move>" in chooser
    assert calls[2][1] == calls[0][1]                                                                  # at the move's own effort
    assert "engine" in chooser and "No engine has looked at either" in chooser
    san, info, calls = play(monkeypatch, [A("O-O"), A("d3")], choose="<move>Nc3</move>")                # a third move, or nothing readable: the first answer stands
    assert san == "O-O" and info["twice_final"] == "O-O" and info["twice_how"] == "chooser"
    san, info, calls = play(monkeypatch, [A("O-O"), "no move here"])
    assert san == "O-O" and len(calls) == 2 and info["twice_how"] == "second unreadable" and info["twice_second"] is None

def test_the_move_proof_checks_the_settled_move_once(monkeypatch):
    monkeypatch.setattr(twice, "ENABLED", True)
    monkeypatch.setattr(proof, "ENABLED", True)
    monkeypatch.setattr(proof, "ROUNDS", 1)
    san, info, calls = play(monkeypatch, [A("Ng5"), A("Ng5")])          # both answers agree on the losing move: the proof asks once
    assert info["twice_how"] == "agree" and info["proof_fired"] and info["proof_first"] == "Ng5" and san == "O-O" and len(calls) == 3
    assert calls[2][0].startswith("MOVE PROOF")
    san, info, calls = play(monkeypatch, [A("Ng5"), A("O-O")])          # settled onto the move that holds: the proof has nothing to ask
    assert san == "O-O" and info["twice_how"] == "D1" and info["proof_fired"] is False and len(calls) == 2

def test_a_failure_in_the_second_question_never_costs_the_move(monkeypatch):
    monkeypatch.setattr(twice, "ENABLED", True)
    def boom(*a, **k): raise RuntimeError("x")
    monkeypatch.setattr(twice, "settle", boom)
    san, info, calls = play(monkeypatch, [A("d3")])
    assert san == "d3" and "twice_how" not in info

needs_stockfish = pytest.mark.skipif(not match.STOCKFISH, reason="stockfish not installed")

@needs_stockfish
def test_the_review_rates_the_first_answer_when_it_is_not_the_move_played():
    game = chess.pgn.Game(headers={"White": "Claude (test)", "Black": "Stockfish (test)"})
    board = chess.Board(ITALIAN)
    game.setup(board)
    game.add_variation(board.parse_san("O-O"))
    engine = chess.engine.SimpleEngine.popen_uci(match.STOCKFISH)
    try:
        review.REVIEW_DEPTH, depth = 10, review.REVIEW_DEPTH
        fixed = review.review_pgn(game, engine, {1: dict(twice_first="Ng5", twice_second="O-O", twice_how="D1", twice_final="O-O")})[0]
        same = review.review_pgn(game, engine, {1: dict(twice_first="O-O", twice_second="O-O", twice_how="agree", twice_final="O-O")})[0]
        off = review.review_pgn(game, engine, {1: dict()})[0]
    finally:
        review.REVIEW_DEPTH = depth
        engine.quit()
    assert fixed["twice_first"] == "Ng5" and fixed["twice_first_win"] < fixed["win_after"] and fixed["twice_gain"] > 5
    assert fixed["twice_first_cls"] in ("Mistake", "Blunder") and fixed["twice_first_loss"] > 5 and "twice_second_win" not in fixed
    assert same["twice_how"] == "agree" and "twice_first_win" not in same and "twice_gain" not in same
    assert "twice_how" not in off
