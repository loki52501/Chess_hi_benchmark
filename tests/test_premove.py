import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chess, chess.pgn, pytest
import features, gameboard, guard, match, proof, retrieval

def after(*sans):
    board = chess.Board()
    for san in sans:
        board.push_san(san)
    return board

def fake_claude(monkeypatch, tmp_path, answer):
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    match.claude_log = open(tmp_path / "c.log", "w", encoding="utf-8")
    monkeypatch.setattr(match, "log", lambda text: match.log_file(text))
    monkeypatch.setattr(proof, "ENABLED", False)
    prompts = []
    def fake(prompt, timeout=None, effort=None):
        prompts.append(prompt)
        match.last_call = dict(seconds=2.0, tokens_in=900, tokens_out=120, cost=0.02)
        return answer(prompt)
    monkeypatch.setattr(match, "ask_claude", fake)
    return prompts

def new_board(n=1):
    return gameboard.GameBoard(n, chess.BLACK, retriever=retrieval.Retriever())

def test_the_premove_tag_is_in_the_prompt_only_from_the_named_move_of_a_named_game(tmp_path, monkeypatch):
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    gb, board = new_board(), after("e4")
    prompt = lambda b: gb.prompt(b, features.signature(b, gb.color), [])
    assert 53 in match.PREMOVE_FROM and match.premove_from is None and match.MAX_PREMOVES == 3
    plain = prompt(board)
    assert "premove" not in plain                                   # no game names it: the prompt is what it was
    monkeypatch.setattr(match, "premove_from", 2)
    assert prompt(board) == plain                                   # before the named move
    monkeypatch.setattr(match, "premove_from", 1)
    assert prompt(board) == plain + gameboard.PREMOVE_LINE and "<premoves>OPP_REPLY: MY_MOVE" in gameboard.PREMOVE_LINE
    monkeypatch.setattr(match, "resign_from", 1)
    monkeypatch.setattr(match, "draw_from", 1)                      # directly after the answer format, before the resign and draw lines
    assert prompt(board) == plain + gameboard.PREMOVE_LINE + gameboard.RESIGN_LINE + gameboard.DRAW_LINE

def test_premoves_are_read_as_moves_against_the_position_after_the_move():
    board = after("e4")
    good, bad = gameboard.listed_premoves("2.Nf3: Nc6; 2. d4: exd4; Bc4: Qh4; Nc3: Nf6", board, "e5")
    assert [(p["reply"], p["move"]) for p in good] == [("Nf3", "Nc6"), ("d4", "exd4"), ("Bc4", "Qh4")] and bad == []   # at most three pairs
    good, bad = gameboard.listed_premoves("Nf3 - Nc6; Qh5: Ke7; Ke2: Nf6", board, "e5")
    assert [(p["reply"], p["move"]) for p in good] == [("Qh5", "Ke7"), ("Ke2", "Nf6")] and bad == ["Nf3 - Nc6"]
    good, bad = gameboard.listed_premoves("Nf3: Nc6; Ng1f3: d6; Qh5: Qh5; Bb5: resign", board, "e5")
    assert [(p["reply"], p["move"]) for p in good] == [("Nf3", "Nc6")]   # the same reply twice: the first answer; an illegal answer is no premove
    assert bad == ["Ng1f3: d6", "Qh5: Qh5"]                              # "resign" is beyond the three pairs here and never a move anyway
    assert gameboard.listed_premoves("Nf3: resign; d4: draw", board, "e5") == ([], ["Nf3: resign", "d4: draw"])
    assert gameboard.listed_premoves(None, board, "e5") == ([], [])

def test_a_listed_answer_is_played_without_a_call_and_the_next_move_is_asked_and_told(tmp_path, monkeypatch):
    prompts = fake_claude(monkeypatch, tmp_path, lambda p: "<reason>r</reason><move>e5</move>\n<premoves>Nf3: Nc6; d4: exd4</premoves>" if "Last moves: 1. e4\n" in p
                          else "<move>Nf6</move><premoves>Bb5: a6</premoves>")
    monkeypatch.setattr(match, "premove_from", 1)
    gb, board = new_board(), after("e4")
    move, info = gb.choose_move(board)
    assert board.san(move) == "e5" and info["premoves"] == [dict(reply="Nf3", move="Nc6"), dict(reply="d4", move="exd4")] and info["premoves_not_valid"] == []
    board.push(move); board.push_san("Nf3")
    assert gb.choose_move is not None and len(prompts) == 1
    move, info = gb.premove(board)
    assert board.san(move) == "Nc6" and len(prompts) == 1                           # no call
    assert info["premove"] is True and info["premove_from_ply"] == 2 and info["premove_from_move"] == 1 and info["premove_reply"] == "Nf3"
    assert info["cost"] == 0.0 and info["seconds"] == 0.0 and info["tokens_out"] == 0 and "premoves" not in info   # it lists nothing itself
    assert "[premove] Nf3 -> Nc6 (from move 1)" in (tmp_path / "c.log").read_text(encoding="utf-8")
    board.push(move); board.push_san("Bc4")
    assert gb.premove(board) is None                                                # one level deep: the next move is asked
    move, info = gb.choose_move(board)
    assert board.san(move) == "Nf6" and len(prompts) == 2
    assert prompts[1].endswith("Your premove Nc6 was played against Nf3 without asking you.")
    board.push(move); board.push_san("d3")
    assert gb.premove(board) is None                                                # Bb5 was listed, d3 was played
    gb.choose_move(board)
    assert "Your premove" not in prompts[2]

def listing(monkeypatch, tmp_path, pairs, first="e5"):
    fake_claude(monkeypatch, tmp_path, lambda p: f"<move>{first}</move><premoves>{pairs}</premoves>")
    monkeypatch.setattr(match, "premove_from", 1)
    gb, board = new_board(), after("e4")
    move, info = gb.choose_move(board)
    board.push(move)
    return gb, board

def test_a_premove_is_not_played_when_the_move_must_be_looked_at(tmp_path, monkeypatch):
    gb, board = listing(monkeypatch, tmp_path, "Nf3: Nc6")
    board.push_san("d4")
    assert gb.premove(board) is None                                                # another reply
    gb, board = listing(monkeypatch, tmp_path, "Nf3: Nc6")
    board.push_san("Nf3")
    monkeypatch.setattr(proof, "ENABLED", True)
    monkeypatch.setattr(proof, "shadow", lambda b, san, reply="": dict(proof_shadow_fired=True))
    assert gb.premove(board) is None and gb.state["premove_skipped"]["why"] == "the move proof would send it back"
    gb, board = listing(monkeypatch, tmp_path, "Nf3: Nc6")
    board.push_san("Nf3")
    monkeypatch.setattr(proof, "ENABLED", False)
    monkeypatch.setattr(guard, "refuted", lambda mem, b, games_dir=None: {"Nc6": {}})
    assert gb.premove(board) is None and gb.state["premove_skipped"]["why"] == "the veto would send it back"
    assert "[premove] Nf3 -> Nc6 (from move 1) not played: the veto would send it back" in (tmp_path / "c.log").read_text(encoding="utf-8")
    gb, board = listing(monkeypatch, tmp_path, "Nf3: Nc6")
    monkeypatch.setattr(guard, "refuted", lambda mem, b, games_dir=None: {})
    board.push_san("Nf3")
    monkeypatch.setattr(match, "SAFETY_CHECK", True)                                # the safety check asks about every move: no premoves with it
    assert gb.premove(board) is None

def test_a_premove_is_not_played_into_a_draw_claim(tmp_path, monkeypatch):
    fake_claude(monkeypatch, tmp_path, lambda p: "<move>Ng8</move><premoves>Nf3: Nf6</premoves>")
    monkeypatch.setattr(match, "premove_from", 1)
    board = after("Nf3", "Nf6", "Ng1", "Ng8", "Nf3", "Nf6", "Ng1")              # ...Ng8 brings the start position for the third time
    gb = new_board()
    move, info = gb.choose_move(board)
    board.push(move); board.push_san("Nf3")
    assert gb.premove(board) is None and "draw claim" in gb.state["premove_skipped"]["why"]

def test_a_changed_move_drops_its_premoves(tmp_path, monkeypatch):
    fake_claude(monkeypatch, tmp_path, lambda p: "<move>e5</move><premoves>Nf3: Nc6</premoves>")
    monkeypatch.setattr(match, "premove_from", 1)
    monkeypatch.setattr(guard, "veto", lambda board, san, bad: dict(fired=True, final="d6", first=san, changed=True, entry=None, reason=None, asked=True))
    monkeypatch.setattr(guard, "veto_fields", lambda v: {})
    gb, board = new_board(), after("e4")
    move, info = gb.choose_move(board)
    assert board.san(move) == "d6" and info["premoves"] == [] and info["premoves_not_valid"] == ["(the move was changed)"] and not gb.state.get("premoves")

@pytest.mark.skipif(not os.path.exists(match.STOCKFISH), reason="Stockfish not found")
def test_in_a_game_a_premove_is_a_row_without_cost_and_every_other_move_is_asked(tmp_path, monkeypatch):
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(match, "CLAUDE_COLOR", chess.BLACK)
    monkeypatch.setattr(match, "premove_from", 1)
    monkeypatch.setattr(proof, "ENABLED", False)
    class Reply:
        def __init__(self, move): self.move = move
    class Engine:   # an opponent that plays the first legal move
        def configure(self, options): pass
        def quit(self): pass
        def play(self, board, limit): return Reply(next(iter(board.legal_moves)))
    monkeypatch.setattr(match.chess.engine.SimpleEngine, "popen_uci", lambda path: Engine())
    calls = []
    def fake(prompt, timeout=None, effort=None):   # the first legal move, with a premove for every one of the opponent's replies it can name (three)
        calls.append(prompt)
        board = chess.Board(prompt.split("FEN: ")[1].split("\n")[0])
        mine = next(iter(board.legal_moves)); san = board.san(mine); board.push(mine)
        pairs = []
        for reply in list(board.legal_moves)[:3]:
            r = board.san(reply); board.push(reply)
            if not board.is_game_over():
                pairs.append(f"{r}: {board.san(next(iter(board.legal_moves)))}")
            board.pop()
        return f"<move>{san}</move><premoves>{'; '.join(pairs)}</premoves>"
    monkeypatch.setattr(match, "ask_claude", fake)
    assert match.play_game(i=1, max_claude_moves=6) == "*"
    lines = [json.loads(l) for l in open(tmp_path / "moves_1.jsonl")]
    assert [bool(l.get("premove")) for l in lines] == [False, True, False, True, False, True] and len(calls) == 3   # the opponent's first legal move is always listed
    assert all(l["cost"] == 0.0 and l["seconds"] == 0.0 and l["premove_from_ply"] == l["ply"] - 2 for l in lines if l.get("premove"))
    assert all(len(l["premoves"]) == 3 for l in lines if not l.get("premove"))
    assert all("Your premove" in p for p in calls[1:]) and "Your premove" not in calls[0]
    assert len(list(chess.pgn.read_game(open(tmp_path / "game_1.pgn")).mainline_moves())) == 13   # six moves each and the opponent's seventh
