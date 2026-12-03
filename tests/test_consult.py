import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chess, pytest
import gameboard, match, proof, retrieval

OPUS = match.CHOICE_MODELS["opus"]
MEDIUM, TOP = ("medium", OPUS, None, match.NO_TIMEOUT), ("max", OPUS, 128_000, match.NO_TIMEOUT)

def after(*sans):
    board = chess.Board()
    for san in sans:
        board.push_san(san)
    return board

@pytest.fixture
def game(tmp_path, monkeypatch):
    """A consult game with a scripted Claude: answers are popped in order; every call's settings and prompt are recorded."""
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    match.claude_log = open(tmp_path / "c.log", "w", encoding="utf-8")
    monkeypatch.setattr(match, "log", lambda text: match.log_file(text))
    monkeypatch.setattr(proof, "ENABLED", False)
    monkeypatch.setattr(proof, "shadow", lambda b, san, reply="": dict(proof_shadow_fired=False))
    monkeypatch.setattr(match, "consult_on", True)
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

def test_the_settings():
    assert list(match.CONSULT_GAMES) == [55, 56, 57, 58] and match.consult_on is False and list(match.CHOICE_GAMES) == [54]
    assert match.CONSULT_BASE == dict(effort="medium", model="opus") and match.CONSULT_UNEVEN == 1 and match.CONSULT_SHARE == 4

def test_material_is_uneven_either_way_except_for_a_trade_in_progress():
    assert match.material_uneven(chess.Board(), chess.BLACK) is None
    down = after("e4", "d5", "exd5", "Nf6", "d4")                                   # Black a pawn down
    assert match.material_uneven(down, chess.BLACK) == "material"
    assert match.material_uneven(after("e4", "d5", "exd5", "Nf6", "d4", "e6"), chess.WHITE) == "material"   # ... and White a pawn up
    assert match.material_uneven(after("e4", "d5", "exd5"), chess.BLACK) == "recapture"                     # ...Qxd5 takes it back
    assert match.material_uneven(after("e4", "d5", "exd5", "c6", "dxc6", "e5", "cxb7"), chess.BLACK) == "material"   # taking back leaves one
    assert match.material_uneven(after("e4", "d5", "exd5", "Qxd5", "Nc3", "Qe5+", "Be2", "Qxe2+", "Qxe2"), chess.BLACK) == "material"

def test_a_sure_medium_answer_is_played_and_an_unsure_one_is_looked_at_again(game):
    gb, board = game["gb"], after("e4")
    game["answers"] += ["<reason>centre</reason><move>e5</move><sure>yes</sure>"]
    move, info = gb.choose_move(board)
    assert board.san(move) == "e5" and info["effort"] == "medium" and info["model"] == "opus" and info["consult"] is None and game["calls"] == [MEDIUM]
    assert game["prompts"][0].endswith(gameboard.SURE_LINE) and "<next>" not in game["prompts"][0] and "escalate" not in game["prompts"][0]
    assert [c["effort"] for c in info["calls"]] == ["medium"] and "consult_first" not in info
    game["answers"] += ["<reason>looks fine</reason><move>e5</move><sure>no</sure>", "<reason>better</reason><move>c5</move>"]
    move, info = gameboard.GameBoard(2, chess.BLACK, retriever=retrieval.Retriever()).choose_move(board)
    assert board.san(move) == "c5" and info["effort"] == "max" and info["consult"] == "not_sure" and game["calls"][1:] == [MEDIUM, TOP]
    assert info["consult_first"] == "e5" and info["consult_first_reason"] == "looks fine" and info["consult_move"] == "c5" and info["consult_agreed"] is False
    assert [c["effort"] for c in info["calls"]] == ["medium", "max"] and info["cost"] == pytest.approx(0.04) and info["attempts"] == 2
    second = game["prompts"][2]
    assert second.endswith(gameboard.first_opinion("e5", "looks fine")) and "<sure>" not in second
    assert second.replace(gameboard.first_opinion("e5", "looks fine"), "") == game["prompts"][1].replace(gameboard.SURE_LINE, "")   # the same position, nothing else
    game["answers"] += ["<move>e5</move>", "<move>e5</move>"]                       # no tag at all is not sure; the top call may agree
    move, info = gameboard.GameBoard(3, chess.BLACK, retriever=retrieval.Retriever()).choose_move(board)
    assert info["consult"] == "not_sure" and info["consult_agreed"] is True and info["reason"] is None
    assert "[consult] move 1: not_sure; first opinion e5" in open(match.games_file("c.log"), encoding="utf-8").read()

def test_uneven_material_goes_straight_to_the_top_call(game):
    board = after("e4", "d5", "exd5", "Nf6", "d4")
    game["answers"] += ["<move>Nxd5</move>"]
    move, info = game["gb"].choose_move(board)
    assert game["calls"] == [TOP] and info["consult"] == "forced_material" and info["effort"] == "max" and "consult_first" not in info
    assert "<sure>" not in game["prompts"][0] and "first opinion" not in game["prompts"][0]
    game["answers"] += ["<move>Qxd5</move><sure>yes</sure>"]                        # a trade in progress: medium, and noted
    move, info = gameboard.GameBoard(2, chess.BLACK, retriever=retrieval.Retriever()).choose_move(after("e4", "d5", "exd5"))
    assert game["calls"][1] == MEDIUM and info["consult"] is None and info["consult_not_forced"] == "recapture"

MID = "r1bq1rk1/ppp2ppp/2n2n2/3pp3/1b2P3/2NP1N2/PPPBBPPP/R2Q1RK1 b - - 0 20"      # a middlegame by the move number, level material

def test_what_code_calls_critical():
    board = chess.Board(MID)
    assert gameboard.critical(board, "dxe4", chess.BLACK) == "capture" and gameboard.critical(board, "Bxc3", chess.BLACK) == "capture"
    assert gameboard.critical(board, "Bh3", chess.BLACK) == "en_prise"              # the bishop can be taken by a pawn
    assert gameboard.critical(board, "Nh5", chess.BLACK) is None and gameboard.critical(board, "a6", chess.BLACK) is None

def test_a_critical_middlegame_move_is_consulted_at_most_once_in_four(game, monkeypatch):
    board = chess.Board(MID)
    gb = game["gb"]
    assert gb.choose_move.__self__ is gb and gameboard.features.signature(board, chess.BLACK)["phase"] == "middlegame"
    seen = []
    for n in range(6):
        game["answers"] += ["<move>dxe4</move><sure>yes</sure>", "<move>d4</move>"]
        before = len(game["calls"])
        move, info = gb.choose_move(board)
        seen.append((info["consult"], info.get("consult_what"), info.get("consult_skipped"), len(game["calls"]) - before))
        del game["answers"][:]
    assert seen[0] == ("middlegame_critical", "capture", None, 2)                   # the first is looked at again
    assert seen[1:4] == [(None, None, "capture", 1)] * 3                            # then three are not: one in four
    assert seen[4] == ("middlegame_critical", "capture", None, 2) and seen[5] == (None, None, "capture", 1)
    game["answers"] += ["<move>a6</move><sure>yes</sure>"]
    move, info = gb.choose_move(board)
    assert info["consult"] is None and "consult_skipped" not in info                # a quiet move: nothing to consult
    game["answers"] += ["<move>e5</move><sure>yes</sure>"]
    move, info = gameboard.GameBoard(2, chess.BLACK, retriever=retrieval.Retriever()).choose_move(after("e4"))
    assert info["consult"] is None                                                  # an opening capture or not: the rule is for the middlegame

def test_a_resignation_or_a_draw_offer_at_medium_is_looked_at_again_first(game, monkeypatch):
    monkeypatch.setattr(match, "resign_from", 1)
    board = after("e4")
    game["answers"] += ["<reason>lost</reason><move>resign</move><sure>yes</sure>", "<reason>fine</reason><move>e5</move>"]
    move, info = game["gb"].choose_move(board)
    assert board.san(move) == "e5" and info["consult"] == "resign_or_draw" and info["consult_first"] == "resign" and game["calls"] == [MEDIUM, TOP]
    game["answers"] += ["<move>resign</move>", "<reason>lost indeed</reason><move>resign</move>"]
    move, info = gameboard.GameBoard(2, chess.BLACK, retriever=retrieval.Retriever()).choose_move(board)
    assert move == match.RESIGN and info["resigned"] is True and info["reason"] == "lost indeed" and info["effort"] == "max"   # the top call resigns: it stands

def test_a_premove_is_not_played_when_material_is_uneven(game, monkeypatch):
    monkeypatch.setattr(match, "premove_from", 1)
    gb, board = game["gb"], after("e4", "d5", "exd5", "Nf6", "d4")
    game["answers"] += ["<move>e6</move><premoves>Nc3: Nxd5; dxe6: Bxe6</premoves>"]
    move, info = gb.choose_move(board)
    board.push(move); board.push_san("Nc3")
    assert gb.premove(board) is None and gb.state["premove_skipped"]["why"] == "material is uneven: this move is asked"
    gb2, board = gameboard.GameBoard(2, chess.BLACK, retriever=retrieval.Retriever()), after("e4")
    game["answers"] += ["<move>e5</move><sure>yes</sure><premoves>Nf3: Nc6</premoves>"]
    move, info = gb2.choose_move(board)
    board.push(move); board.push_san("Nf3")
    move, info = gb2.premove(board)
    assert board.san(move) == "Nc6"                                                 # level material: played as before

def test_outside_a_consult_game_nothing_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    match.claude_log = open(tmp_path / "c.log", "w", encoding="utf-8")
    monkeypatch.setattr(match, "log", lambda text: match.log_file(text))
    monkeypatch.setattr(proof, "ENABLED", False)
    seen = []
    def fake(prompt, timeout=None, effort=None):
        seen.append((prompt, effort, match.call_model, match.output_cap, timeout))
        return "<move>e5</move><sure>no</sure>"
    monkeypatch.setattr(match, "ask_claude", fake)
    move, info = gameboard.GameBoard(1, chess.BLACK, retriever=retrieval.Retriever()).choose_move(after("e4"))
    assert len(seen) == 1 and "<sure>" not in seen[0][0] and "consult" not in info and "model" not in info and seen[0][1:] == ("low", None, None, None)
