"""safety.py: the opponent's forcing replies to a chosen move, listed by code, and the follow-up that keeps or
changes the move."""
import json
import chess, pytest
import gameboard, match, safety, tuning
from fakes import FakeClaude

KF2 = "4r1k1/1p3pp1/2p5/p2pn1q1/P2R4/1NN1P1P1/1PP1B2P/R5K1 w - - 5 24"      # game 3: 24.Kf2 allowed ...Qf5+ hitting c2

@pytest.fixture(autouse=True)
def safety_on(monkeypatch, tmp_path):
    monkeypatch.setattr(match, "SAFETY_CHECK", True)
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)

def replies(fen, san):
    board = chess.Board(fen)
    return safety.forcing_replies(board, board.parse_san(san))

def test_forcing_replies_are_every_check_and_capture_with_what_they_hit():
    found = replies(KF2, "Kf2")
    texts = {r["san"]: r["text"] for r in found}
    assert texts["Qf5+"] == "Qf5+ (check; also attacks the pawn on c2)" and texts["Qxe3+"] == "Qxe3+ (captures the pawn on e3; check)"
    assert {"Nd3+", "Ng4+", "Qf4+", "Qf6+", "Qxg3+"} <= set(texts) and all(r["check"] or r["capture"] for r in found)
    assert "Re7" not in texts and "Qh5" not in texts                                         # quiet moves are not listed
    assert found[0]["capture"] or found[0]["check"]

def test_loose_captures_and_mates_come_first():
    assert replies("6k1/5ppp/8/8/8/8/5PPP/3r2K1 b - - 0 30", "Rd8") == []                      # no check and no capture: nothing to list
    back = {r["san"]: r for r in replies("6k1/5ppp/8/8/8/8/r4PPP/6K1 w - - 0 30", "h4")}       # ...Ra1+ is check (not mate: Kh2)
    assert back["Ra1+"]["check"] and not back["Ra1+"]["mate"] and back["Rxf2"]["capture"] and not back["Rxf2"]["loose"]
    mated = replies("6k1/5ppp/8/8/8/8/r4PPP/6K1 w - - 0 30", "Kh1")
    assert mated[0]["san"] == "Ra1#" and mated[0]["mate"] and "CHECKMATE" in mated[0]["text"]  # a mate is listed first
    taken = replies("4k3/8/8/3b4/8/8/8/R3K3 w - - 0 30", "Ra2")
    assert taken[0]["san"] == "Bxa2" and taken[0]["loose"] and "captures the UNDEFENDED rook on a2" in taken[0]["text"]

def test_static_exchange_and_the_dangers_code_finds():
    board = chess.Board("r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3")
    assert safety.see(board, board.parse_san("Nxe5")) == -2                                    # a pawn for a knight
    loss, found = safety.dangers(board, board.parse_san("Nxe5"))
    assert loss == 2 and found == ["Nxe5 wins material (about 2, pawn = 1)"]                   # the pawn it took is counted
    assert safety.dangers(board, board.parse_san("Ba6"))[0] == 3 and safety.dangers(board, board.parse_san("Bb5")) == (0, [])
    trade = chess.Board("4k3/8/8/3q4/8/8/3Q4/3RK3 w - - 0 30")
    assert safety.dangers(trade, trade.parse_san("Qxd5")) == (0, [])                           # nothing can retake: no danger
    back = chess.Board("6k1/5ppp/8/8/8/8/r4PPP/6K1 w - - 0 30")
    loss, found = safety.dangers(back, back.parse_san("Kh1"))
    assert loss == 100 and found[0] == "Ra1# is checkmate"                                     # the worst comes first
    kf2 = chess.Board(KF2)
    assert safety.dangers(kf2, kf2.parse_san("Kf2")) == (1, ["Qf5+ is check and also attacks the pawn on c2"])
    assert safety.dangers(kf2, kf2.parse_san("Nd1")) == (0, [])

def test_the_follow_up_is_asked_only_when_code_finds_a_danger_and_a_change_must_be_safer(monkeypatch):
    board = chess.Board(KF2)
    keep = FakeClaude()
    monkeypatch.setattr(match, "ask_claude", keep)
    out = safety.check(board, "Kf2")
    assert (out["first"], out["final"], out["changed"], out["asked"]) == ("Kf2", "Kf2", False, True) and out["forcing"] >= 7
    assert out["check"] == "nothing is lost" and out["danger"] == ["Qf5+ is check and also attacks the pawn on c2"]
    asked = keep.checked[0]
    assert asked.startswith("SAFETY CHECK. You chose Kf2.") and "- Qf5+ (check; also attacks the pawn on c2)" in asked and "Legal moves:" in asked
    assert "CODE FOUND AGAINST Kf2: Qf5+ is check and also attacks the pawn on c2" in asked
    sound = FakeClaude(safety=lambda p: "<check>x</check><move>Kf2</move>")
    monkeypatch.setattr(match, "ask_claude", sound)
    out = safety.check(board, "Nd1")                                                           # forcing replies exist, but code finds nothing
    assert out["forcing"] == 3 and not out["asked"] and sound.checked == [] and out["final"] == "Nd1"   # a sound move is never swapped
    worse = FakeClaude(safety=lambda p: "<check>x</check><move>Kg2</move>")                     # as much against Kg2 (a pawn falls)
    monkeypatch.setattr(match, "ask_claude", worse)
    out = safety.check(board, "Kf2")
    assert out["final"] == "Kf2" and not out["changed"] and out["rejected"] == "Kg2"           # not safer by code: the first move stands
    change = FakeClaude(safety=lambda p: "<check>Qf5+ wins c2</check>\n<move>Nd1</move>")
    monkeypatch.setattr(match, "ask_claude", change)
    out = safety.check(board, "Kf2")
    assert (out["final"], out["changed"]) == ("Nd1", True)
    illegal = FakeClaude(safety=lambda p: "<check>x</check><move>Qh5</move>")                   # not a legal move: the first move stands
    monkeypatch.setattr(match, "ask_claude", illegal)
    assert safety.check(board, "Kf2")["final"] == "Kf2"
    quiet = FakeClaude()
    monkeypatch.setattr(match, "ask_claude", quiet)
    out = safety.check(chess.Board(), "e4")                                                    # no check or capture possible: no call
    assert out["forcing"] == 0 and quiet.checked == [] and not out["changed"]

def test_the_follow_up_text_is_a_tunable_section(monkeypatch):
    fake = FakeClaude(safety=lambda p: "<move>Kf2</move>")
    monkeypatch.setattr(match, "ask_claude", fake)
    ok, _ = tuning.apply("prompts", "safety_check", "DANGER after {move}:\n{forcing}\nAnswer <check>..</check> and <move>..</move>", "test", "3/12", [])
    assert ok
    safety.check(chess.Board(KF2), "Kf2")
    assert fake.moves[0].startswith("DANGER after Kf2:\n- ") and "SAFETY CHECK" not in fake.moves[0]

def test_a_game_move_logs_the_first_and_the_final_move(monkeypatch):
    fake = FakeClaude(player=lambda p: "<cited>I01</cited><move>Kf2</move>", safety=lambda p: "<check>Qf5+ hits c2</check><move>Nd1</move>")
    monkeypatch.setattr(match, "ask_claude", fake)
    gb = gameboard.GameBoard(1, chess.WHITE)
    board = chess.Board(KF2)
    move, info = gb.choose_move(board)
    assert board.san(move) == "Nd1" and info["first_move"] == "Kf2" and info["safety_changed"] is True and info["safety_forcing"] >= 7
    assert info["safety_asked"] is True and info["safety_danger"] == ["Qf5+ is check and also attacks the pawn on c2"]
    assert len(fake.moves) == 1 and len(fake.checked) == 1
    kept = FakeClaude(player=lambda p: "<move>Nd1</move>")
    monkeypatch.setattr(match, "ask_claude", kept)
    move, info = gameboard.GameBoard(2, chess.WHITE).choose_move(board)
    assert board.san(move) == "Nd1" and info["first_move"] == "Nd1" and info["safety_changed"] is False
    assert info["safety_asked"] is False and kept.checked == []                                # code found nothing against Nd1: no call
    monkeypatch.setattr(match, "SAFETY_CHECK", False)
    move, info = gameboard.GameBoard(3, chess.WHITE).choose_move(board)
    assert "first_move" not in info and len(kept.checked) == 0                                 # off: no follow-up, nothing logged
