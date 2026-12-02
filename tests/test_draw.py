import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chess, chess.pgn, pytest
import features, gameboard, match, retrieval

OFFERS = '<assessment eval="0.0" trend="same" why="fortress"/>\n<reason>neither side can make progress</reason>\n<move>draw</move>'

def board_at_move(n):   # a legal position with Black to move at move n
    board = chess.Board()
    board.push_san("e4")
    board.fullmove_number = n
    return board

def prompt_of(gb, board):
    return gb.prompt(board, features.signature(board, gb.color), [])

def fake_claude(monkeypatch, tmp_path, answer):
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    match.claude_log = open(tmp_path / "c.log", "w", encoding="utf-8")
    monkeypatch.setattr(match, "log", lambda text: match.log_file(text))
    prompts = []
    def fake(prompt, timeout=None, effort=None):
        prompts.append(prompt)
        match.last_call = dict(seconds=2.0, tokens_in=900, tokens_out=120, cost=0.02)
        return answer(prompt)
    monkeypatch.setattr(match, "ask_claude", fake)
    return prompts

def test_the_draw_option_is_in_the_prompt_only_from_the_named_move_and_once_in_five_moves(tmp_path, monkeypatch):
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    gb = gameboard.GameBoard(1, chess.BLACK, retriever=retrieval.Retriever())
    assert set(match.DRAW_FROM) == {53, 54, 55, 56, 57, 58} and all(match.DRAW_FROM[g] == 1 for g in range(54, 59)) and match.draw_from is None and match.DRAW_EVERY == 5
    plain = prompt_of(gb, board_at_move(40))
    assert "draw</move>" not in plain                               # no game names the option: the prompt is what it was
    monkeypatch.setattr(match, "draw_from", 40)
    assert "draw</move>" not in prompt_of(gb, board_at_move(39))    # before the named move
    assert prompt_of(gb, board_at_move(40)) == plain + gameboard.DRAW_LINE
    monkeypatch.setattr(match, "resign_from", 1)                    # next to the resign line, after it
    assert prompt_of(gb, board_at_move(40)) == plain + gameboard.RESIGN_LINE + gameboard.DRAW_LINE
    gb.state["draw_offered"] = 40                                   # an offer made at move 40: none until move 45
    assert all("draw</move>" not in prompt_of(gb, board_at_move(n)) for n in (40, 41, 44))
    assert gameboard.DRAW_LINE in prompt_of(gb, board_at_move(45))

def test_an_offer_is_claudes_own_answer_and_a_declined_one_is_followed_by_a_move_in_the_same_position(tmp_path, monkeypatch):
    prompts = fake_claude(monkeypatch, tmp_path, lambda p: OFFERS if "<move>draw</move>" in p else "<move>e5</move>")
    monkeypatch.setattr(match, "draw_from", 40)
    gb = gameboard.GameBoard(1, chess.BLACK, retriever=retrieval.Retriever())
    board = board_at_move(40)
    move, info = gb.choose_move(board)
    assert move == match.DRAW and info["draw_offered"] is True and info["reason"] == "neither side can make progress"
    assert info["self_eval"] == 0.0 and info["cost"] == 0.02 and gb.state["draw_offered"] == 40
    move, info = gb.choose_move(board)                              # asked again: the offer was declined
    assert move == board.parse_san("e5") and "draw_offered" not in info
    assert prompts[1].endswith(gameboard.DRAW_DECLINED) and "<move>draw</move>" not in prompts[1]
    assert prompts[1].replace(gameboard.DRAW_DECLINED, "") == prompts[0].replace(gameboard.DRAW_LINE, "")   # nothing else differs: no eval, no reason

def test_without_the_option_draw_is_not_an_answer(tmp_path, monkeypatch):
    fake_claude(monkeypatch, tmp_path, lambda p: OFFERS)
    move, info = gameboard.GameBoard(1, chess.BLACK, retriever=retrieval.Retriever()).choose_move(board_at_move(40))
    assert move is None and info["attempts"] == 3                   # as any answer with no legal move
    monkeypatch.setattr(match, "draw_from", 40)
    gb = gameboard.GameBoard(2, chess.BLACK, retriever=retrieval.Retriever())
    gb.state["draw_offered"] = 38                                   # an offer two moves ago: not again yet
    move, info = gb.choose_move(board_at_move(40))
    assert move is None

def play(tmp_path, monkeypatch, accept_cp):
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(match, "CLAUDE_COLOR", chess.BLACK)
    monkeypatch.setattr(match, "draw_from", 2)
    monkeypatch.setattr(match, "DRAW_ACCEPT_CP", accept_cp)
    prompts = []
    def fake(prompt, timeout=None, effort=None):   # offers whenever the option is there, else plays the first legal move
        prompts.append(prompt)
        legal = prompt.split("Legal moves: ")[1].split("\n")[0].split(", ")
        sound = [m for m in ("e5", "Nc6", "Nf6", "d6", "Be7", "O-O", "h6", "a6", "Re8", "Bd7") if m in legal]
        return OFFERS if "<move>draw</move>" in prompt else f"<move>{(sound or legal)[0]}</move>"
    monkeypatch.setattr(match, "ask_claude", fake)
    return prompts

@pytest.mark.skipif(not os.path.exists(match.STOCKFISH), reason="Stockfish not found")
def test_an_accepted_offer_ends_the_game_as_a_draw_with_the_termination_on_record(tmp_path, monkeypatch):
    play(tmp_path, monkeypatch, accept_cp=100_000)                  # the opponent accepts whatever its search says
    assert match.play_game(i=1) == "1/2-1/2"
    game = chess.pgn.read_game(open(tmp_path / "game_1.pgn"))
    assert game.headers["Result"] == "1/2-1/2" and game.headers["Termination"] == "Draw agreed"
    assert len(list(game.mainline_moves())) == 3                    # 1. w b 2. w: no move is played for the offer
    lines = [json.loads(l) for l in open(tmp_path / "moves_1.jsonl")]
    assert [l["san"] for l in lines][1:] == ["draw"] and lines[1]["draw_offered"] is True and lines[1]["draw_accepted"] is True
    assert lines[1]["ply"] == 4 and lines[1]["reason"] == "neither side can make progress" and isinstance(lines[1]["opponent_eval"], float)
    log = (tmp_path / "claude_1.log").read_text(encoding="utf-8")
    assert "[draw offer] move 2: accepted - neither side can make progress" in log
    assert str(lines[1]["opponent_eval"]) not in log.split("[draw offer]")[1].split("\n")[0]   # the opponent's number stays out of the line

@pytest.mark.skipif(not os.path.exists(match.STOCKFISH), reason="Stockfish not found")
def test_a_declined_offer_is_asked_again_in_the_same_position_and_the_game_goes_on(tmp_path, monkeypatch):
    prompts = play(tmp_path, monkeypatch, accept_cp=-100_000)       # the opponent declines whatever its search says
    result = match.play_game(i=1, max_claude_moves=7)
    assert result == "*"                                            # stopped by the test's move limit, not by an offer
    lines = [json.loads(l) for l in open(tmp_path / "moves_1.jsonl")]
    offers = [l for l in lines if l["san"] == "draw"]
    assert [l["move_number"] for l in offers] == [2, 7] and not any(l["draw_accepted"] for l in offers)   # one offer in five moves
    moves = [l for l in lines if l["san"] != "draw"]
    assert [l["move_number"] for l in moves] == list(range(1, 8))   # every move was still played, the offer moves too
    declined = [p for p in prompts if p.endswith(gameboard.DRAW_DECLINED)]
    assert len(declined) == 2 and all("<move>draw</move>" not in p and "eval" not in p.split("Your draw offer")[1] for p in declined)
    assert "[draw offer] move 2: declined" in (tmp_path / "claude_1.log").read_text(encoding="utf-8")
