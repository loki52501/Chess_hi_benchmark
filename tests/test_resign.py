import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chess, chess.pgn, pytest
import features, gameboard, match, retrieval

RESIGNS = '<assessment eval="-4" trend="worse" why="lost"/>\n<reason>the a-pawn queens and there is no perpetual</reason>\n<move>resign</move>'

def board_at_move(n):   # a legal position with Black to move at move n
    board = chess.Board()
    board.push_san("e4")
    board.fullmove_number = n
    return board

def prompt_of(gb, board):
    sig = features.signature(board, gb.color)
    return gb.prompt(board, sig, [])

def test_the_resign_option_is_in_the_prompt_only_from_the_named_move_of_the_named_game(tmp_path, monkeypatch):
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    gb = gameboard.GameBoard(1, chess.BLACK, retriever=retrieval.Retriever())
    assert match.RESIGN_FROM == {52: 61, 53: 1, 54: 1, 55: 1, 56: 1, 57: 1, 58: 1} and match.resign_from is None
    plain = prompt_of(gb, board_at_move(61))
    assert "resign" not in plain                                   # no game names the option: the prompt is what it was
    monkeypatch.setattr(match, "resign_from", 61)
    assert "resign" not in prompt_of(gb, board_at_move(60))        # before the named move
    with_option = prompt_of(gb, board_at_move(61))
    assert with_option == plain + gameboard.RESIGN_LINE            # the one added line, nothing else changed
    assert "<move>resign</move>" in with_option and "say why in <reason>" in with_option

def fake_claude(monkeypatch, tmp_path, reply):
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    match.claude_log = open(tmp_path / "c.log", "w", encoding="utf-8")
    monkeypatch.setattr(match, "log", lambda text: match.log_file(text))
    def fake(prompt, timeout=None, effort=None):
        match.last_call = dict(seconds=2.0, tokens_in=900, tokens_out=120, cost=0.02)
        return reply
    monkeypatch.setattr(match, "ask_claude", fake)

def test_a_resignation_is_claudes_own_answer_and_is_returned_with_its_reason(tmp_path, monkeypatch):
    fake_claude(monkeypatch, tmp_path, RESIGNS)
    monkeypatch.setattr(match, "resign_from", 61)
    move, info = gameboard.GameBoard(1, chess.BLACK, retriever=retrieval.Retriever()).choose_move(board_at_move(61))
    assert move == match.RESIGN and info["resigned"] is True and info["attempts"] == 1
    assert info["reason"] == "the a-pawn queens and there is no perpetual" and info["self_eval"] == -4.0 and info["cost"] == 0.02

def test_without_the_option_resign_is_not_an_answer(tmp_path, monkeypatch):
    fake_claude(monkeypatch, tmp_path, RESIGNS)
    move, info = gameboard.GameBoard(1, chess.BLACK, retriever=retrieval.Retriever()).choose_move(board_at_move(61))
    assert move is None and info["attempts"] == 3                  # as any answer with no legal move
    monkeypatch.setattr(match, "resign_from", 61)
    move, info = gameboard.GameBoard(2, chess.BLACK, retriever=retrieval.Retriever()).choose_move(board_at_move(60))
    assert move is None                                            # the named game, before the named move

@pytest.mark.skipif(not os.path.exists(match.STOCKFISH), reason="Stockfish not found")
def test_a_resignation_ends_the_game_as_a_loss_with_the_termination_on_record(tmp_path, monkeypatch):
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(match, "CLAUDE_COLOR", chess.BLACK)
    monkeypatch.setattr(match, "resign_from", 3)
    def fake(prompt, timeout=None, effort=None):   # a legal move while there is no option, a resignation as soon as there is
        legal = prompt.split("Legal moves: ")[1].split("\n")[0].split(", ")
        return RESIGNS if "<move>resign</move>" in prompt else f"<move>{legal[0]}</move>"
    monkeypatch.setattr(match, "ask_claude", fake)
    assert match.play_game(i=1) == "1-0"                           # Claude is Black: its resignation is White's win
    game = chess.pgn.read_game(open(tmp_path / "game_1.pgn"))
    assert game.headers["Result"] == "1-0" and game.headers["Termination"] == "Black resigns"
    assert len(list(game.mainline_moves())) == 5                   # two full moves and White's third: no move is played for a resignation
    lines = [json.loads(l) for l in open(tmp_path / "moves_1.jsonl")]
    assert [l["san"] for l in lines][2:] == ["resign"] and lines[2]["resigned"] is True and lines[2]["ply"] == 6 and lines[2]["move_number"] == 3
    assert lines[2]["reason"] == "the a-pawn queens and there is no perpetual"
    assert "3... resigns  (Claude)" in (tmp_path / "game_1.log").read_text(encoding="utf-8")
