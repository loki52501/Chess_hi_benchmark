"""lessons.py: the per-game lesson log."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chess, pytest
import gameboard, lessons, match, memory, retrieval
from fakes import FakeClaude

RC2 = "5rk1/3bbp1p/p3p2Q/3pP3/2pP4/q4N2/P3BPPP/2R3K1 w - - 2 25"

@pytest.fixture(autouse=True)
def folders(monkeypatch, tmp_path):
    games = tmp_path / "games"
    games.mkdir(parents=True)
    monkeypatch.setattr(match, "GAMES_DIR", str(games))
    monkeypatch.setattr(lessons, "_seen", {})
    return games

def test_every_related_entry_is_logged_per_move_with_its_text_once_and_the_games_changes_at_the_end(folders, monkeypatch):
    board = chess.Board(RC2)
    monkeypatch.setattr(match, "ask_claude", FakeClaude(player=lambda p: "<cited>I01</cited><move>Bd1</move>"))
    lessons.start(7)
    gb = gameboard.GameBoard(7, chess.WHITE)
    plain = gameboard.GameBoard(8, chess.WHITE)
    for g in (gb, plain):
        g.save_state = lambda: None
    gb.lessons = 7
    prompts = []
    for g in (gb, plain, gb):   # the log changes nothing in the prompt
        fake = FakeClaude(player=lambda p: "<cited>I01</cited><move>Bd1</move>")
        monkeypatch.setattr(match, "ask_claude", fake)
        move, info = g.choose_move(board)
        prompts.append(fake.moves[0])
    assert prompts[0] == prompts[1] and not os.path.exists(lessons.path(8))
    recs = lessons.records(7)
    assert [r["type"] for r in recs] == ["start", "move", "move"] and recs[1]["san"] == "Bd1" and recs[1]["move_number"] == 25
    first, second = recs[1]["entries"], recs[2]["entries"]
    assert set(recs[1]["shown"]) == set(info["retrieved"]) and all(e["id"] in info["retrieved"] for e in first if e["shown"])
    assert all(e["status"] for e in first)
    leaf = lambda i: dict(id=i)                                                                       # an entry that is not in the prompt says why
    result = dict(packed=[leaf("I01"), leaf("P02"), leaf("P05")], core_added=["I01"], slot=["P02"], evicted=["P03"], crowded=["P04"],
                  trigger_code={"P06": False}, ranked=[(1, leaf("P03"), []), (1, leaf("P04"), []), (1, leaf("P07"), [])])
    assert [lessons.status(leaf(i), result) for i in ("I01", "P02", "P05", "P03", "P04", "P06", "P07")] == [
        (True, "core entry, added outside the budget"), (True, "reserved place"), (True, "budget"), (False, "evicted by a reserved place"),
        (False, "crowded out by the group order (budget)"), (False, "excluded: trigger_code false"), (False, "below the budget cut")]
    assert all("text" in e and e["text"].startswith(f"[{e['id']}]") for e in first)                   # full text the first time ...
    assert not any("text" in e for e in second if e["id"] in {x["id"] for x in first})                # ... and only then
    assert [e["cited"] for e in first if e["id"] == "I01"] == [True]
    assert {e["tag_match"] for e in first} <= {"full", "partial", "none", "no required tags"}
    mem = memory.load()
    memory.find(mem, "I01")["check"] = "is every piece guarded?"
    memory.save(mem, change="postmortem of game 7: reworded I01 [M1, invariant_broken]: check")
    end = lessons.close(7)
    assert end["changelog"] == ["postmortem of game 7: reworded I01 [M1, invariant_broken]: check"]
    assert [(c["id"], c["change"]) for c in end["entries"]] == [("I01", "changed")] and "is every piece guarded?" in end["entries"][0]["text"]
    assert lessons.close(7) is None                                                                   # written once
    text = open(lessons.path(7, "txt"), encoding="utf-8").read()
    assert "Move 25 Bd1" in text and "AFTER THE GAME" in text and "CHANGED I01" in text

def test_a_control_game_logs_its_moves_without_entries(folders, monkeypatch):
    monkeypatch.setattr(match, "ask_claude", FakeClaude(player=lambda p: "<move>Bd1</move>"))
    gb = gameboard.GameBoard(9, chess.WHITE, memory_on=False)
    gb.save_state = lambda: None
    gb.lessons = 9
    gb.choose_move(chess.Board(RC2))
    recs = lessons.records(9)
    assert len(recs) == 1 and recs[0]["entries"] == [] and recs[0]["san"] == "Bd1"
