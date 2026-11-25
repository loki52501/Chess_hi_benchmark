import io, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # so "import match" finds the repo files
import chess, chess.pgn, pytest
import match

def test_outcome_from_claudes_side():
    assert match.outcome("1-0", chess.WHITE) == "win" and match.outcome("1-0", chess.BLACK) == "loss"
    assert match.outcome("0-1", chess.BLACK) == "win" and match.outcome("1/2-1/2", chess.WHITE) == "draw"
    assert match.outcome("*", chess.WHITE) == "*"

def test_parse_move_takes_the_last_legal_one():
    legal = ["e4", "d4", "Nf3"]
    assert match.parse_move("Maybe MOVE: d4 ... no.\nMOVE: e4", legal) == "e4"
    assert match.parse_move("MOVE: Nf3.", legal) == "Nf3"
    assert match.parse_move("MOVE: Qh5", legal) is None and match.parse_move("no move here", legal) is None

def test_prompt_has_position_and_legal_moves():
    prompt = match.move_prompt(chess.Board())
    assert "You are playing White" in prompt and "Legal moves: " in prompt and "MOVE: <move>" in prompt

def test_pgn_follows_claude_color(tmp_path, monkeypatch):
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    monkeypatch.setattr(match, "CLAUDE_COLOR", chess.BLACK)
    match.save_pgn(1, chess.Board())
    headers = chess.pgn.read_headers(open(tmp_path / "game_1.pgn"))
    assert headers["White"].startswith("Stockfish") and headers["Black"].startswith("Claude")

def test_log_survives_characters_the_console_cannot_show(tmp_path, monkeypatch):
    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")   # like Windows when the output goes to a file
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(match, "claude_log", open(tmp_path / "c.log", "w", encoding="utf-8"))
    match.log("PLAN: Qxf7+ → mate")
    match.claude_log.close()
    assert (tmp_path / "c.log").read_text(encoding="utf-8") == "PLAN: Qxf7+ → mate\n"

@pytest.mark.skipif(not os.path.exists(match.STOCKFISH), reason="Stockfish not found")
def test_resume_a_game_stopped_halfway(tmp_path, monkeypatch):
    monkeypatch.setattr(match, "PROTOCOL", "basic")   # this test fakes claude_move, which only the basic protocol uses
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    monkeypatch.setattr(match, "log", lambda text: match.log_file(text))   # keep the test output quiet
    calls = {"n": 0}
    def fake(board):   # stand-in for Claude: stopped while thinking about its 4th move
        calls["n"] += 1
        if calls["n"] == 4:
            raise KeyboardInterrupt
        return sorted(board.legal_moves, key=str)[0]
    monkeypatch.setattr(match, "claude_move", fake)
    with pytest.raises(KeyboardInterrupt):
        match.play_game(i=1)
    before = list(chess.pgn.read_game(open(tmp_path / "game_1.pgn")).mainline_moves())
    assert len(before) == 6 and chess.pgn.read_headers(open(tmp_path / "game_1.pgn"))["Result"] == "*"
    match.play_game(i=1, resume=True)
    after = list(chess.pgn.read_game(open(tmp_path / "game_1.pgn")).mainline_moves())
    assert after[:6] == before and len(after) > 6
    assert "resumed after 6 half-moves" in (tmp_path / "game_1.log").read_text()
