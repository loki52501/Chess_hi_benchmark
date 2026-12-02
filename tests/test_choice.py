import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chess, pytest
import gameboard, match, proof, retrieval

OPUS, SONNET = match.CHOICE_MODELS["opus"], match.CHOICE_MODELS["sonnet"]

def after(*sans):
    board = chess.Board()
    for san in sans:
        board.push_san(san)
    return board

@pytest.fixture
def game(tmp_path, monkeypatch):
    """A choice game with a scripted Claude: answers[n] is the reply to the nth move question; every call's settings are recorded."""
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    match.claude_log = open(tmp_path / "c.log", "w", encoding="utf-8")
    monkeypatch.setattr(match, "log", lambda text: match.log_file(text))
    monkeypatch.setattr(proof, "ENABLED", False)
    monkeypatch.setattr(match, "choice_on", True)
    seen = dict(calls=[], prompts=[], answers=[])
    def fake(prompt, timeout=None, effort=None):
        seen["calls"].append((effort, match.call_model, match.output_cap, timeout))
        seen["prompts"].append(prompt)
        match.last_call = dict(seconds=2.0, tokens_in=900, tokens_out=120, cost=0.02)
        return seen["answers"].pop(0)
    monkeypatch.setattr(match, "ask_claude", fake)
    seen["gb"] = gameboard.GameBoard(1, chess.BLACK, retriever=retrieval.Retriever())
    yield seen
    match.move_big = None

def test_the_choice_is_read_from_the_next_tag():
    read = lambda text: gameboard.chosen_call(f"<move>e5</move><next>{text}</next>")
    assert read("effort=max; model=opus") == dict(effort="max", model="opus")
    assert read("effort = low ; model = Sonnet") == dict(effort="low", model="sonnet")
    assert read("model=sonnet") == dict(effort="medium", model="sonnet") and read("effort: high") == dict(effort="high", model="opus")   # the part left out is the default's
    assert read("effort=extreme; model=haiku") is None and read("more please") is None and gameboard.chosen_call("<move>e5</move>") is None
    assert match.CHOICE_DEFAULT == dict(effort="medium", model="opus") and match.CHOICE_TOP == dict(effort="max", model="opus")
    assert list(match.CHOICE_GAMES) == [54] and match.choice_on is False

def test_a_chosen_call_gets_its_effort_model_cap_and_timeout():
    assert match.call_allowance(dict(effort="max", model="opus")) == dict(effort="max", max_output=128_000, timeout=None, model=OPUS)
    assert match.call_allowance(dict(effort="high", model="sonnet")) == dict(effort="high", max_output=None, timeout=None, model=SONNET)
    assert match.call_allowance(dict(effort="low", model="opus")) == dict(effort="low", max_output=None, timeout=None, model=OPUS)

def test_the_first_move_is_asked_at_the_default_and_the_next_at_what_claude_chose(game):
    gb, board = game["gb"], after("e4")
    game["answers"] += ["<move>e5</move><next>effort=low; model=sonnet</next>", "<move>Nc6</move>", "<move>Nf6</move><next>effort=max</next>", "<move>d6</move>"]
    move, info = gb.choose_move(board)
    assert info["effort"] == "medium" and info["model"] == "opus" and info["next_call"] == dict(effort="low", model="sonnet") and info["escalated"] is None
    assert info["calls"] == [dict(effort="medium", model="opus", seconds=2.0, tokens_out=120, cost=0.02)]
    board.push(move); board.push_san("Nf3")
    move, info = gb.choose_move(board)
    assert info["effort"] == "low" and info["model"] == "sonnet" and info["next_call"] is None       # nothing chosen: the default next
    board.push(move); board.push_san("Bc4")
    move, info = gb.choose_move(board)
    assert info["effort"] == "medium" and info["model"] == "opus" and info["next_call"] == dict(effort="max", model="opus")
    board.push(move); board.push_san("d3")
    move, info = gb.choose_move(board)
    assert info["effort"] == "max" and info["model"] == "opus"
    assert game["calls"] == [("medium", OPUS, None, match.NO_TIMEOUT), ("low", SONNET, None, match.NO_TIMEOUT),
                             ("medium", OPUS, None, match.NO_TIMEOUT), ("max", OPUS, 128_000, match.NO_TIMEOUT)]   # no call has a time limit
    first, second, last = game["prompts"][0], game["prompts"][1], game["prompts"][3]
    assert "<next>effort=low|medium|high|max; model=opus|sonnet</next>" in first and "This move is being decided at effort medium with Opus." in first
    assert "This move is being decided at effort low with Sonnet." in second and "answer <move>escalate</move>" in second
    assert "This move is being decided at effort max with Opus." in last and "escalate" not in last   # nothing above it
    text = open(match.games_file("c.log"), encoding="utf-8").read()
    assert "[next call] low/sonnet" in text and "[next call] none chosen: default" in text

def test_an_escalation_asks_the_same_position_once_more_at_what_claude_names(game):
    gb, board = game["gb"], after("e4")
    game["answers"] += ["<move>escalate</move><next>effort=high; model=opus</next>", "<move>escalate</move>", "<move>e5</move><next>effort=low</next>"]
    move, info = gb.choose_move(board)
    assert board.san(move) == "e5" and info["effort"] == "high" and info["model"] == "opus" and info["attempts"] == 3   # the second escalation is no move: asked again
    assert info["escalated"] == {"from": dict(effort="medium", model="opus"), "to": dict(effort="high", model="opus")}
    assert [(c["effort"], c["model"]) for c in info["calls"]] == [("medium", "opus"), ("high", "opus"), ("high", "opus")] and info["cost"] == pytest.approx(0.06)
    assert game["calls"][1] == ("high", OPUS, None, match.NO_TIMEOUT)
    assert "You asked for that by escalating; answer with a move." in game["prompts"][1] and "<move>escalate</move>" not in game["prompts"][1]
    assert game["prompts"][1].split("\n<next>")[0] == game["prompts"][0].split("\n<next>")[0]         # the same position and prompt
    assert info["next_call"] == dict(effort="low", model="opus")
    assert "[escalate] move 1: medium/opus -> high/opus" in open(match.games_file("c.log"), encoding="utf-8").read()

def test_an_escalation_that_names_nothing_goes_to_the_top(game):
    gb, board = game["gb"], after("e4")
    game["answers"] += ["<move>escalate</move>", "<move>e5</move>"]
    move, info = gb.choose_move(board)
    assert info["escalated"]["to"] == match.CHOICE_TOP and game["calls"][1] == ("max", OPUS, 128_000, match.NO_TIMEOUT) and info["attempts"] == 2

def test_an_escalation_on_the_last_attempt_still_gets_its_answer(game):
    gb, board = game["gb"], after("e4")
    game["answers"] += ["<move>Qh4</move>", "<move>Qh4</move>", "<move>escalate</move>", "<move>e5</move>"]
    move, info = gb.choose_move(board)
    assert board.san(move) == "e5" and info["attempts"] == 4

def test_the_move_after_a_premove_is_asked_at_the_default(game, monkeypatch):
    monkeypatch.setattr(match, "premove_from", 1)
    gb, board = game["gb"], after("e4")
    game["answers"] += ["<move>e5</move><premoves>Nf3: Nc6</premoves><next>effort=max; model=opus</next>", "<move>Nf6</move>"]
    move, info = gb.choose_move(board)
    board.push(move); board.push_san("Nf3")
    move, info = gb.premove(board)
    assert board.san(move) == "Nc6" and info["effort"] is None and "model" not in info
    board.push(move); board.push_san("Bc4")
    move, info = gb.choose_move(board)
    assert info["effort"] == "medium" and info["model"] == "opus" and len(game["calls"]) == 2

def test_outside_a_choice_game_nothing_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    match.claude_log = open(tmp_path / "c.log", "w", encoding="utf-8")
    monkeypatch.setattr(match, "log", lambda text: match.log_file(text))
    monkeypatch.setattr(proof, "ENABLED", False)
    seen = []
    def fake(prompt, timeout=None, effort=None):
        seen.append((prompt, effort, match.call_model, match.output_cap, timeout))
        return "<move>e5</move><next>effort=max; model=sonnet</next>" if len(seen) > 1 else "<move>escalate</move>"
    monkeypatch.setattr(match, "ask_claude", fake)
    move, info = gameboard.GameBoard(1, chess.BLACK, retriever=retrieval.Retriever()).choose_move(after("e4"))
    assert info["attempts"] == 2 and "model" not in info and "next_call" not in info                    # "escalate" is just no legal move
    assert all("<next>" not in p and "escalate" not in p.split("Your answer had no legal move")[0] for p, *_ in seen)
    assert [s[1:] for s in seen] == [("low", None, None, None)] * 2 and match.move_big is None
