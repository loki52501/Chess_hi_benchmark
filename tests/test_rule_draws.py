import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chess, chess.pgn, pytest
import match

def shuffled(times):   # both sides move a knight out and back `times` times: the start position stands for the (times + 1)th time
    board = chess.Board()
    for _ in range(times):
        for san in ("Nf3", "Nf6", "Ng1", "Ng8"):
            board.push_san(san)
    return board

def test_the_rules_apply_only_while_a_named_game_is_played(monkeypatch):
    assert match.RULE_DRAWS == (53, 54, 55, 56, 57, 58) and match.rule_draws is False
    assert match.rule_draw(shuffled(2)) is None                    # third occurrence, but no game names the rules
    monkeypatch.setattr(match, "rule_draws", True)
    assert match.rule_draw(shuffled(1)) is None                    # second occurrence only
    assert match.rule_draw(shuffled(2)) == "Threefold repetition"
    board = chess.Board("8/8/4k3/8/8/4K3/7R/8 w - - 99 80")
    assert match.rule_draw(board) is None                          # 49.5 moves
    board.push_san("Rh1")
    assert match.rule_draw(board) == "50-move rule"
    assert match.rule_draw(chess.Board("7k/5Q2/6K1/8/8/8/8/8 b - - 100 90")) is None   # stalemate is its own ending, not a rule draw

def knight_shuffle(monkeypatch, tmp_path):
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(match, "CLAUDE_COLOR", chess.BLACK)
    class Reply:
        def __init__(self, move): self.move = move
    class Engine:   # an opponent that only moves its king's knight out and back
        def configure(self, options): pass
        def quit(self): pass
        def play(self, board, limit):
            return Reply(board.parse_san("Nf3" if "Nf3" in [board.san(m) for m in board.legal_moves] else "Ng1"))
    monkeypatch.setattr(match.chess.engine.SimpleEngine, "popen_uci", lambda path: Engine())
    def fake(prompt, timeout=None, effort=None):   # and so does Claude
        legal = prompt.split("Legal moves: ")[1].split("\n")[0].split(", ")
        return f"<move>{'Nf6' if 'Nf6' in legal else 'Ng8'}</move>"
    monkeypatch.setattr(match, "ask_claude", fake)

def test_a_named_game_ends_when_a_position_stands_for_the_third_time(tmp_path, monkeypatch):
    knight_shuffle(monkeypatch, tmp_path)
    monkeypatch.setattr(match, "rule_draws", True)
    assert match.play_game(i=1) == "1/2-1/2"
    game = chess.pgn.read_game(open(tmp_path / "game_1.pgn"))
    assert game.headers["Result"] == "1/2-1/2" and game.headers["Termination"] == "Threefold repetition"
    assert len(list(game.mainline_moves())) == 8                   # two rounds out and back: the starting position stands for the third time

def test_any_other_game_goes_on_to_the_fivefold_repetition_as_before(tmp_path, monkeypatch):
    knight_shuffle(monkeypatch, tmp_path)
    assert match.play_game(i=1) == "1/2-1/2"
    game = chess.pgn.read_game(open(tmp_path / "game_1.pgn"))
    assert "Termination" not in game.headers and len(list(game.mainline_moves())) == 16
