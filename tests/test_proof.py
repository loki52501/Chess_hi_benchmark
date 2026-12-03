"""D1: a move must hold against every reply - proven threats only (captures, checks, mate; material only)."""
import chess, pytest
import match, proof
from fakes import FakeClaude

@pytest.fixture(autouse=True)
def quiet(monkeypatch, tmp_path):
    (tmp_path / "games").mkdir()
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path / "games"))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(match, "log_file", lambda *a, **k: None)

ITALIAN = "r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 0 1"
FOOL = "rnbqkbnr/pppp1ppp/8/4p3/5P2/8/PPPPP1PP/RNBQKBNR w KQkq - 0 2"

def found(fen, san):
    b = chess.Board(fen)
    return proof.threats(b, b.parse_san(san))[0]

def test_material_and_the_capture_search():
    assert proof.balance(chess.Board(), chess.WHITE) == 0 and proof.balance(chess.Board("4k3/8/8/8/8/8/8/R3K3 w - - 0 1"), chess.BLACK) == -5
    hanging = chess.Board("4k3/8/8/3q4/4P3/8/8/4K3 w - - 0 1")                       # I take the queen: +9 on top of the pawn
    assert proof.quiesce(hanging, -2000, 2000, proof.CAPTURE_PLIES, 1e18) == 1                       # exd5: a pawn against a bare king
    guarded = chess.Board("4k3/2p5/3p4/8/8/8/3R4/4K3 w - - 0 1")                      # Rxd6 cxd6 loses the rook for a pawn: the search stands pat
    assert proof.quiesce(guarded, -2000, 2000, proof.CAPTURE_PLIES, 1e18) == proof.balance(guarded, chess.WHITE)
    mated = chess.Board("rnb1kbnr/pppp1ppp/8/4p3/5PPq/8/PPPPP2P/RNBQKBNR w KQkq - 1 3")
    assert proof.quiesce(mated, -2000, 2000, proof.CAPTURE_PLIES, 1e18) <= -proof.MATE

def test_a_reply_is_a_threat_only_when_it_is_proven():
    t = found(ITALIAN, "Ng5")                                                         # the knight is simply taken
    assert t and t[0]["reply"] == "Qxg5" and t[0]["wins"] == 3 and t[0]["line"][0] == "Qxg5"
    assert found(FOOL, "g4") == [dict(reply="Qh4#", wins="mate", line=["Qh4#"])]
    assert found(chess.Board().fen(), "e4") == [] and found(ITALIAN, "O-O") == []     # nothing proven: nothing shown
    assert found(ITALIAN, "Bxf7+")[0]["wins"] >= 2                                    # a bishop for a pawn
    quiet_threat = "4k3/8/8/8/1n6/8/8/R3K2R w KQ - 0 1"                               # after a slow move ...Nc2+ is a quiet reply that wins the rook
    assert any(t["reply"] == "Nc2+" and t["wins"] >= 2 for t in found(quiet_threat, "Rg1"))
    back = "6k1/5ppp/8/8/8/8/5PPP/3R2K1 b - - 0 1"                                    # Black to move: a slow move allows Rd8 mate
    assert any(t["wins"] == "mate" and t["reply"] == "Rd8#" for t in found(back, "Kh8")) and found(back, "h6") == []

def test_a_sacrifice_that_wins_it_back_is_not_flagged():
    trade = "4k3/8/8/3r4/8/8/3R4/3RK3 w - - 0 1"                                      # Rxd5: I win a rook, nothing is lost
    assert found(trade, "Rxd5") == []
    even = "4k3/3r4/8/3r4/8/8/3R4/3RK3 w - - 0 1"                                     # Rxd5 Rxd5 Rxd5: rook for rook, then I am a rook up
    assert found(even, "Rxd5") == []

def test_the_time_cap_stops_the_search_and_says_so():
    b = chess.Board("r1bq1rk1/pp2ppbp/2np1np1/8/3NP3/2N1BP2/PPPQ2PP/R3KB1R w KQ - 3 9")
    t, finished = proof.threats(b, b.parse_san("O-O-O"), cap=0.0)
    assert t == [] and finished is False
    assert proof.threats(b, b.parse_san("O-O-O"))[1] is True

def test_listed_candidates_are_read_from_the_reply():
    b = chess.Board(ITALIAN)
    reply = "<candidates>Ng5 (Qxg5); 5. O-O (Nf6 d3); d3 (Nf6); Zz9 (x); c3</candidates><move>Ng5</move>"
    assert proof.listed(b, reply, "Ng5") == ["O-O", "d3"] and proof.listed(b, "", "Ng5") == []

def test_claude_is_asked_only_about_a_proven_threat_and_is_never_given_codes_move(monkeypatch):
    b = chess.Board(ITALIAN)
    asked = []
    def ask(prompt, **k):
        asked.append(prompt)
        return "<move>d3</move>"
    monkeypatch.setattr(match, "ask_claude", ask)
    monkeypatch.setattr(match, "log", lambda *a, **k: None)
    reply = "<candidates>Ng5 (Qxg5); O-O (Nf6); Bxf7+ (Kxf7)</candidates>"
    quiet = proof.check(b, "O-O", reply)
    assert not quiet["fired"] and asked == [] and proof.fields(quiet)["proof_fired"] is False
    c = proof.check(b, "Ng5", reply)
    assert (c["fired"], c["first"], c["final"], c["changed"], c["to_threat"], c["held"], c["rounds"]) == (True, "Ng5", "d3", True, False, True, 1)
    assert "You chose Ng5" in asked[0] and "- Qxg5 wins 3 points (line by code: Qxg5" in asked[0]
    assert "Of your own candidates, these hold in the same search: O-O." in asked[0] and "these do not hold either: Bxf7+." in asked[0]
    assert "code does not name it" in asked[0] and "d3" not in asked[0].split("Legal moves")[0] and len(asked) == 1   # no move found by code is shown

def test_a_change_into_another_proven_threat_goes_back_once_more_then_it_is_final(monkeypatch):
    b = chess.Board(ITALIAN)
    answers, asked = ["<move>Bxf7+</move>", "<move>O-O</move>"], []
    monkeypatch.setattr(match, "ask_claude", lambda prompt, **k: asked.append(prompt) or answers[len(asked) - 1])
    monkeypatch.setattr(match, "log", lambda *a, **k: None)
    c = proof.check(b, "Ng5", "<candidates>O-O; Bxf7+</candidates>")
    assert (c["final"], c["to_threat"], c["held"], c["rounds"]) == ("O-O", True, True, 2) and "You chose Bxf7+" in asked[1] and "Kxf7" in asked[1]
    answers[:], asked[:] = ["<move>Bxf7+</move>", "<move>Bxf7+</move>"], []
    c = proof.check(b, "Ng5", "")
    assert (c["final"], c["to_threat"], c["held"], c["rounds"]) == ("Bxf7+", True, False, 2) and len(asked) == 2      # kept the second time: final
    assert proof.fields(c)["proof_held"] is False and proof.fields(c)["proof_rounds"] == 2
    answers[:], asked[:] = ["no move here"], []
    assert proof.check(b, "Ng5", "")["final"] == "Ng5" and len(asked) == 1                                           # unreadable: the move stands

def test_one_quiet_opponent_move_is_followed_when_deep_is_on(monkeypatch):
    fen = "8/pp1k1r1p/6p1/5n2/4RN2/3P2PP/PP3K2/8 w - - 7 34"                           # ladder game 9: 34.d4 Nd6 35.Re5 g5 wins the pinned knight
    assert found(fen, "d4") == []
    monkeypatch.setattr(proof, "DEEP", True)
    t = found(fen, "d4")
    assert t and t[0]["reply"] == "Nd6" and t[0]["wins"] >= 2 and "g5" in t[0]["line"]
    assert found(chess.Board().fen(), "e4") == [] and found(ITALIAN, "O-O") == []

def test_a_game_move_goes_through_the_proof_only_when_it_is_switched_on(monkeypatch):
    import gameboard, retrieval
    board = chess.Board(ITALIAN)
    reply = "<candidates>Ng5 (Qxg5); O-O (Nf6)</candidates><move>Ng5</move>"
    calls = []
    def ask(prompt, **k):
        calls.append(prompt)
        return "<move>O-O</move>" if prompt.startswith("MOVE PROOF") else reply
    monkeypatch.setattr(match, "ask_claude", ask)
    monkeypatch.setattr(match, "log", lambda *a, **k: None)
    monkeypatch.setattr(match, "SAFETY_CHECK", False)
    gb = gameboard.GameBoard("t", chess.WHITE, retriever=retrieval.Retriever())
    monkeypatch.setattr(gb, "save_state", lambda: None)
    move, info = gb.choose_move(board)
    assert board.san(move) == "Ng5" and "proof_fired" not in info and len(calls) == 1     # off: the move stands, nothing is asked
    monkeypatch.setattr(proof, "ENABLED", True)
    move, info = gb.choose_move(board)
    assert board.san(move) == "O-O" and info["proof_fired"] and info["proof_first"] == "Ng5" and info["proof_changed"] and not info["proof_to_threat"] and info["proof_held"]
    assert info["proof_threat"].startswith("Qxg5 wins 3 points") and len(calls) == 3

def test_a_loss_every_move_suffers_is_not_shown(monkeypatch):
    lost = chess.Board("4k3/8/8/8/8/8/2n5/R3K3 w - - 0 1")                            # the knight forks king and rook already
    move = next(lost.san(m) for m in lost.legal_moves)
    found = proof.threats(lost, lost.parse_san(move))[0]
    assert found and proof.clean_moves(lost, move, found) == []                       # whatever the king does, the rook goes
    asked = []
    monkeypatch.setattr(match, "ask_claude", lambda prompt, **k: asked.append(prompt) or "<move>Kd1</move>")
    c = proof.check(lost, move)
    assert not c["fired"] and asked == [] and c["final"] == move
    b = chess.Board(ITALIAN)
    ng5 = proof.threats(b, b.parse_san("Ng5"))[0]
    assert "O-O" in proof.clean_moves(b, "Ng5", ng5, first=["O-O"]) and proof.clean_moves(b, "Ng5", ng5, cap=0.0) == []

def test_the_proof_switches_itself_off_after_five_memory_games_if_its_changes_do_harm():
    import metrics
    game = lambda better, worse, gain, on=True, control=False: dict(proof_on=on, control=control, proof_better=better, proof_worse=worse,
                                                                    proof_changed=better + worse, proof_gain=gain)
    good = [game(1, 0, 6.0)] * 5
    assert metrics.proof_verdict(good) is None
    assert metrics.proof_verdict([game(0, 1, -4.0)] * 4) is None                       # four games: not judged yet
    assert metrics.proof_verdict([game(0, 1, -4.0)] * 4 + [game(0, 1, -4.0, control=True), game(0, 0, 0, on=False)]) is None   # control and unproved games do not count
    worse = metrics.proof_verdict([game(1, 0, 2.0), game(0, 1, -1.0), game(0, 1, -1.0), game(0, 0, 0.0), game(0, 0, 0.0)])
    assert worse.startswith("move proof turned off: in its first 5 memory games its 3 changes were rated 1 better and 2 worse")
    negative = metrics.proof_verdict([game(2, 1, -9.0)] + [game(0, 0, 0.0)] * 4)       # more better than worse, but a negative mean
    assert "mean win% change -3.0" in negative
    assert metrics.proof_verdict([game(0, 0, 0.0)] * 5) is None                        # it never changed a move: nothing to hold against it
    assert metrics.proof_verdict([game(1, 0, 6.0)] * 5 + [game(0, 3, -50.0)]) is None  # only the first five are judged

def test_the_series_keeps_the_proof_decision_in_the_checkpoint(monkeypatch):
    import metrics, series
    monkeypatch.setattr(series, "save", lambda state: None)
    monkeypatch.setattr(metrics, "collect", lambda *a, **k: [])
    monkeypatch.setattr(metrics, "proof_verdict", lambda rows: "move proof turned off: test")
    state = {}
    series.check_proof(state)
    assert state == {} and proof.ENABLED is False                                      # off anyway: nothing is judged
    monkeypatch.setattr(proof, "ENABLED", True)
    series.check_proof(state)
    assert state["proof_off"] == "move proof turned off: test" and proof.ENABLED is False
    monkeypatch.setattr(proof, "ENABLED", True)                                        # a restart: the checkpoint still says off
    monkeypatch.setattr(metrics, "proof_verdict", lambda rows: None)
    series.check_proof(state)
    assert proof.ENABLED is False

def test_shadow_mode_logs_what_the_proof_would_flag_and_changes_neither_prompt_nor_move(monkeypatch):
    import gameboard, retrieval
    board = chess.Board(ITALIAN)
    reply = "<candidates>Ng5 (Qxg5); O-O (Nf6)</candidates><move>Ng5</move>"
    def play(shadow):
        calls = []
        monkeypatch.setattr(match, "ask_claude", lambda prompt, **k: calls.append(prompt) or reply)
        monkeypatch.setattr(match, "log", lambda *a, **k: None)
        monkeypatch.setattr(match, "SAFETY_CHECK", False)
        monkeypatch.setattr(proof, "SHADOW", shadow)
        gb = gameboard.GameBoard("t", chess.WHITE, retriever=retrieval.Retriever())
        monkeypatch.setattr(gb, "save_state", lambda: None)
        move, info = gb.choose_move(board)
        return calls, board.san(move), info
    calls_off, move_off, info_off = play(False)
    calls_on, move_on, info_on = play(True)
    assert calls_on == calls_off and len(calls_on) == 1                       # the same single prompt, byte for byte; nothing else is asked
    assert move_on == move_off == "Ng5"                                       # the move is not touched, though a threat is proven
    assert info_on["proof_shadow_fired"] and info_on["proof_shadow_threat"].startswith("Qxg5 wins 3 points") and info_on["proof_shadow_points"] == 3
    assert info_on["proof_shadow_avoidable"] and info_on["proof_shadow_finished"] in (True, False) and info_on["proof_shadow_seconds"] >= 0
    shadow_keys = {k for k in info_on if k.startswith("proof_shadow_")}
    assert {k: v for k, v in info_on.items() if k not in shadow_keys and k != "seconds"} == {k: v for k, v in info_off.items() if k != "seconds"}   # every other logged field is the same
    assert "proof_fired" not in info_on and not any(k.startswith("proof_shadow_") for k in info_off)

def test_shadow_is_silent_on_a_sound_move_and_never_runs_beside_the_live_proof(monkeypatch):
    board = chess.Board(ITALIAN)
    monkeypatch.setattr(match, "ask_claude", lambda *a, **k: (_ for _ in ()).throw(AssertionError("shadow must not ask")))
    out = proof.shadow(board, "O-O", "")
    assert out["proof_shadow_fired"] is False and out["proof_shadow_threat"] is None and out["proof_shadow_points"] == 0


def test_the_proof_is_live_only_in_its_phases_and_the_other_phases_get_the_shadow_run(monkeypatch):
    import gameboard, retrieval
    board = chess.Board(ITALIAN)
    reply = "<candidates>Ng5 (Qxg5); O-O (Nf6)</candidates><move>Ng5</move>"
    calls = []
    def ask(prompt, **k):
        calls.append(prompt)
        return "<move>O-O</move>" if prompt.startswith("MOVE PROOF") else reply
    monkeypatch.setattr(match, "ask_claude", ask)
    monkeypatch.setattr(match, "log", lambda *a, **k: None)
    monkeypatch.setattr(match, "SAFETY_CHECK", False)
    gb = gameboard.GameBoard("t", chess.WHITE, retriever=retrieval.Retriever())
    monkeypatch.setattr(gb, "save_state", lambda: None)
    monkeypatch.setattr(proof, "ENABLED", True)
    monkeypatch.setattr(proof, "SHADOW", True)
    move, info = gb.choose_move(board)
    here = info["phase"]
    assert proof.live(here) and info["proof_fired"] and board.san(move) == "O-O" and "proof_shadow_fired" not in info      # every phase: live
    assert info["proof_first"] == "Ng5" and info["proof_final"] == "O-O" and info["proof_total_seconds"] >= info["proof_seconds"]
    first_prompt, calls[:] = calls[0], []
    monkeypatch.setattr(proof, "PHASES", tuple(p for p in ("opening", "middlegame", "endgame") if p != here))
    move, info = gb.choose_move(board)
    assert not proof.live(here) and board.san(move) == "Ng5" and "proof_fired" not in info and len(calls) == 1           # not this phase: nothing asked,
    assert info["proof_shadow_fired"] and info["proof_shadow_threat"].startswith("Qxg5 wins 3 points")                    # the shadow run logs it
    assert calls[0] == first_prompt                                                                                       # and the move prompt is the same
    monkeypatch.setattr(proof, "PHASES", (here,))
    calls[:] = []
    move, info = gb.choose_move(board)
    assert board.san(move) == "O-O" and info["proof_fired"] and calls[0] == first_prompt

def test_one_round_only_when_rounds_is_one(monkeypatch):
    b = chess.Board(ITALIAN)
    asked = []
    def ask(prompt, **k):
        asked.append(prompt)
        return "<move>Nxe5</move>" if len(asked) == 1 else "<move>O-O</move>"
    monkeypatch.setattr(match, "ask_claude", ask)
    monkeypatch.setattr(match, "log", lambda *a, **k: None)
    monkeypatch.setattr(match, "log_file", lambda *a, **k: None)
    two = proof.check(b, "Ng5", "")
    asked[:] = []
    monkeypatch.setattr(proof, "ROUNDS", 1)
    one = proof.check(b, "Ng5", "")
    assert one["rounds"] == 1 and len(asked) == 1 and two["rounds"] in (1, 2)

def test_a_proof_change_that_leaves_the_win_chance_where_it_was_is_neither_better_nor_worse():
    import metrics
    rows = [dict(proof_better=True, proof_gain=34.65), dict(proof_better=False, proof_gain=0.0), dict(proof_better=False, proof_gain=0.0),
            dict(proof_better=False, proof_gain=-6.0), dict(san="e4")]
    assert metrics.proof_worse_count(rows) == 1

def test_a_move_decision_is_asked_as_always_unless_a_big_game_is_being_played(monkeypatch):
    calls = []
    def ask(prompt, **k):
        calls.append((prompt, k, match.output_cap))
        return "<move>e4</move>"
    monkeypatch.setattr(match, "ask_claude", ask)
    monkeypatch.setattr(match, "move_big", None)
    assert match.ask_move("p", effort="low") == "<move>e4</move>" and match.move_effort("low") == "low"
    assert calls == [("p", dict(effort="low"), None)]
    monkeypatch.setattr(match, "move_big", match.MOVE_BIG)
    match.ask_move("p", effort="low")
    assert calls[1] == ("p", dict(timeout=match.NO_TIMEOUT, effort="max"), 128000)   # the same prompt, no time limit
    assert match.output_cap is None and match.move_effort("low") == "max"

def test_a_big_game_move_waits_for_the_answer_without_a_time_limit_and_other_calls_keep_theirs(monkeypatch, tmp_path):
    import subprocess
    monkeypatch.undo()                                         # the real ask_claude, not the fixture's guard
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    seen = []
    def run(args, **kw):
        seen.append(kw["timeout"])
        return subprocess.CompletedProcess(args, 0, stdout='{"result": "<move>e4</move>", "usage": {}, "modelUsage": {}}', stderr="")
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(match, "log_file", lambda *a, **k: None)
    monkeypatch.setattr(match, "move_big", match.MOVE_BIG)
    assert match.MOVE_BIG["timeout"] is None and match.ask_move("p") == "<move>e4</move>"
    monkeypatch.setattr(match, "move_big", None)
    match.ask_move("p"); match.ask_claude("p", timeout=77)
    assert seen == [None, match.CLAUDE_TIMEOUT, 77]
