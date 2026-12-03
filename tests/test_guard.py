"""guard.py: the lesson check before a move (one line per reserved entry, an overrule needs a concrete line) and the
refuted-move veto (a move already refuted in this or a similar position goes back once; the safety check never
switches to one)."""
import json, os
import chess, pytest
import examples, features, gameboard, guard, match, memory, retrieval, safety, transfer
from fakes import FakeAnalyst, FakeClaude, after, claude_reply, judge_reply

RC2 = "5rk1/3bbp1p/p3p2Q/3pP3/2pP4/q4N2/P3BPPP/2R3K1 w - - 2 25"     # skill-10 game 11: 25.Rc2 lost, 25.Bd1 was right
NEAR = "5rk1/3bbp1p/4p2Q/p2pP3/2pP4/q4N2/P3BPPP/2R3K1 w - - 2 25"    # the a-pawn one square on: similarity 0.95

@pytest.fixture(autouse=True)
def folders(monkeypatch, tmp_path):
    games = tmp_path / "games"
    (games / "drills").mkdir(parents=True)
    monkeypatch.setattr(match, "GAMES_DIR", str(games))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    return games

def stored(entry="P02", **fields):
    """The RC2 position stored as an example of `entry`: h4 was played and refuted there, Bd1 was right."""
    mem = memory.load()
    ex = dict(fen=RC2, game=11, move=25, side="mine", note="the rook must stay on the back rank", played="h4", right="Bd1",
              punishment="after 25. h4 Kh8 26. Bd1 Rg8", played_win=50.0, right_win=58.3, reason="the bishop guards the back rank")
    memory.find(mem, entry)["examples"].append(dict(ex, **fields))
    examples.enrich(mem)
    memory.save(mem, change="test: an example")
    return memory.load()

def failed_in_tests(games, move="Rc2", win=33.6, best_win=58.3, passed=False):   # what the transfer files recorded at RC2
    row = dict(n=1, kind="recall", fen=RC2, move=move, win=win, best_move="Bd1", best_win=best_win, move_pass=passed, passed=passed)
    with open(games / "drills" / "transfer_3_27_1.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")

# --- the lesson check --------------------------------------------------------------------------------------------------------

@pytest.fixture
def lesson_check_on(monkeypatch):   # the mandatory lesson check is off in play (guard.LESSON_CHECK); these tests cover it switched on
    monkeypatch.setattr(guard, "LESSON_CHECK", True)

def test_the_prompt_asks_one_line_per_reserved_entry_at_most_two(lesson_check_on):
    assert guard.request([]) == ""
    text = guard.request(["P46", "P28", "PT05"])
    assert text.count("<lesson_check id=") == 2 and '<lesson_check id="P46">' in text and "PT05" not in text
    assert "trigger present: yes/no | what it suggests here: SAN or idea | follow: yes, or no because" in text
    assert memory.estimate_tokens(text) < 140

def test_each_check_gets_one_outcome_and_a_missing_one_never_blocks(lesson_check_on):
    board = chess.Board(RC2)
    reply = ('<lesson_check id="P46">trigger present: yes | what it suggests here: Bd1 | follow: yes</lesson_check>\n'
             '<lesson_check id="P28">trigger present: no | what it suggests here: nothing | follow: no because it is not that kind of position</lesson_check>\n'
             '<lesson_check id="P50">trigger present: yes | what it suggests here: Bd1 | follow: no because it is too slow</lesson_check>\n'
             '<lesson_check id="P09">trigger present: yes | what it suggests here: Bd1 | follow: no because 25. Bd1 Qxa2 26. h4 and the pawn is gone</lesson_check>\n'
             '<lesson_check id="P10">garbled</lesson_check><move>Rc2</move>')
    found = guard.parse(reply)
    assert found["P46"] == dict(trigger=True, suggests="Bd1", follow=True, because="")
    assert found["P09"]["because"].startswith("25. Bd1 Qxa2") and found["P10"]["follow"] is None
    outcome = lambda x, analyst=None: guard.outcome(board, found.get(x), "Rc2", analyst)
    assert outcome("P46")["outcome"] == "followed" and outcome("P28")["outcome"] == "trigger_denied"
    assert outcome("P50")["outcome"] == "rejected_no_line" and outcome("P10")["outcome"] == "missing" and outcome("I01")["outcome"] == "missing"
    line = outcome("P09")
    assert line["outcome"] == "rejected_with_line" and line["line"] == "25. Bd1 Qxa2 26. h4" and line["verified"] is None   # no engine: taken as given
    rows = guard.checks(board, reply, ["P46", "P28", "P50"], "Rc2")                                # the reserved ones only, at most two
    assert [(r["id"], r["outcome"]) for r in rows] == [("P46", "followed"), ("P28", "trigger_denied")]
    assert guard.checks(board, "<move>Rc2</move>", ["P46"], "Rc2")[0]["outcome"] == "missing"      # no line at all: logged, not an error

def test_a_rejection_line_is_checked_with_the_engine_when_there_is_one():
    board = chess.Board(RC2)
    check = guard.parse('<lesson_check id="P46">trigger present: yes | what it suggests here: Bd1 | follow: no because Bd1 Qxa2 h4</lesson_check>')["P46"]
    line_end, chosen_end = after(RC2, "Bd1", "Qxa2", "h4"), after(RC2, "Rc2")
    bad_line = FakeAnalyst().set(line_end, [(300, "Kh8")]).set(chosen_end, [(0, "Kh8")])        # after the line Black is far better: the lesson does fail
    held = guard.outcome(board, check, "Rc2", bad_line)
    assert held["outcome"] == "rejected_with_line" and held["verified"] is True and "win%" in held["why"]
    good_line = FakeAnalyst().set(line_end, [(0, "Kh8")]).set(chosen_end, [(300, "Kh8")])        # the line is fine for me, my move is worse: refuted
    refuted = guard.outcome(board, check, "Rc2", good_line)
    assert refuted["outcome"] == "rejected_line_refuted" and refuted["verified"] is False

def test_a_failed_not_applied_position_is_split_by_its_lesson_check():
    row = lambda outcome: dict(covering_entry="P46", lesson_checks=[dict(id="P46", outcome=outcome)] if outcome else [])
    kinds = [guard.not_applied_kind(row(o)) for o in (None, "missing", "followed", "rejected_with_line", "rejected_line_refuted", "trigger_denied")]
    assert kinds == ["ignored", "ignored", "followed_wrong", "rejected", "rejected", "trigger_misread"]
    assert guard.not_applied_kind(dict(covering_entry="P46", lesson_checks=[dict(id="P28", outcome="followed")])) == "ignored"   # another entry's check
    rows = [dict(n=k, kind="recall", passed=False, cause="not_applied", not_applied_kind=kind, veto_fired=k == 1, veto_changed=k == 1,
                 lesson_checks=[dict(id="P46", outcome="trigger_denied")]) for k, kind in enumerate(["ignored", "rejected", "rejected"], 1)]
    s = transfer.score(rows)
    assert s["not_applied_split"] == dict(ignored=1, rejected=2) and s["lesson_checks"] == dict(trigger_denied=3)
    assert (s["veto_fired"], s["veto_changed"]) == (1, 1) and s["causes"] == dict(not_applied=3)

# --- the refuted moves of a position ---------------------------------------------------------------------------------------

def test_refuted_moves_are_the_examples_own_and_those_the_files_show_failing_there(folders):
    mem = stored()
    assert set(guard.refuted(mem, chess.Board(RC2))) == {"h4"}
    failed_in_tests(folders)                                                     # Rc2 failed there in a test: a refuted move too
    failed_in_tests(folders, move="Bd1", win=58.3, passed=True)                  # the right move never is
    failed_in_tests(folders, move="Re1", win=42.4)
    failed_in_tests(folders, move="Re1", win=57.0, passed=True)                  # failed once, passed once: not refuted
    bad = guard.refuted(mem, chess.Board(RC2))
    assert set(bad) == {"h4", "Rc2"} and bad["Rc2"]["exact"] and bad["Rc2"]["entry"] == "P02" and bad["Rc2"]["right"] == "Bd1"
    assert (bad["Rc2"]["win"], bad["Rc2"]["right_win"]) == (33.6, 58.3)
    near = guard.refuted(mem, chess.Board(NEAR))                                 # a similar position where the move is legal too
    assert set(near) == {"h4", "Rc2"} and not near["Rc2"]["exact"] and near["Rc2"]["score"] >= guard.VETO_SIMILARITY
    assert guard.refuted(mem, chess.Board()) == {}                               # nothing like it: nothing refuted
    assert guard.refuted(memory.load(), chess.Board(RC2)) == guard.refuted(mem, chess.Board(RC2))

def test_a_position_without_a_stored_example_has_no_veto(folders):
    failed_in_tests(folders)
    assert guard.refuted(memory.load(), chess.Board(RC2)) == {}

# --- the veto --------------------------------------------------------------------------------------------------------------

def test_a_refuted_move_goes_back_once_with_the_refutation_and_the_move_that_worked(folders, monkeypatch):
    mem = stored()
    failed_in_tests(folders)
    board = chess.Board(RC2)
    bad = guard.refuted(mem, board)
    fake = FakeClaude(veto=lambda p: "<differs>none</differs><move>Bd1</move>")
    monkeypatch.setattr(match, "ask_claude", fake)
    v = guard.veto(board, "h4", bad)
    assert (v["fired"], v["first"], v["final"], v["changed"], v["entry"], v["exact"]) == (True, "h4", "Bd1", True, "P02", True)
    asked = fake.vetoed[0]
    assert "You chose h4. In this very position h4 was already played and refuted: 25. h4 Kh8 26. Bd1 Rg8 (win% fell to 50.0)" in asked
    assert "The move that worked there: Bd1 - it is legal here too (win% 58.3) - the bishop guards the back rank" in asked
    assert "Legal moves: " in asked and len(fake.vetoed) == 1
    fake.veto = None
    kept = guard.veto(board, "Rc2", bad, name_right=False)                        # the default reply keeps the move: no second bounce
    assert kept["fired"] and kept["final"] == "Rc2" and not kept["changed"] and len(fake.vetoed) == 2
    assert "The move that worked" not in fake.vetoed[1] and "Bd1 -" not in fake.vetoed[1]   # a puzzle step: the answer stays with the hints
    quiet = guard.veto(board, "Bd1", bad)                                         # not a refuted move: no call
    assert not quiet["fired"] and quiet["final"] == "Bd1" and len(fake.vetoed) == 2
    assert guard.veto_fields(quiet) == dict(veto_fired=False, veto_first=None, veto_changed=False, veto_entry=None, veto_exact=None,
                                            veto_listed=0, veto_to_refuted=False)
    fake.veto = lambda p: "<move>Zz9</move>"                                       # an unreadable answer: the move stands
    assert guard.veto(board, "h4", bad)["final"] == "h4"

def test_the_safety_check_never_switches_to_a_refuted_move(folders, monkeypatch):
    """Drill 3/27: Bd1 (right) allows ...Qxa2, Rc2 (the move that lost game 11) guards a2, so code found less against
    Rc2 and the check accepted the switch. With the position's refuted moves passed in, it no longer does."""
    monkeypatch.setattr(match, "SAFETY_CHECK", True)
    board = chess.Board(RC2)
    assert safety.dangers(board, board.parse_san("Bd1"))[0] == 1 and safety.dangers(board, board.parse_san("Rc2"))[0] == 0
    fake = FakeClaude(safety=lambda p: "<check>Qxa2 loses a pawn</check><move>Rc2</move>")
    monkeypatch.setattr(match, "ask_claude", fake)
    before = safety.check(board, "Bd1")
    assert before["changed"] and before["final"] == "Rc2"                         # what happened in the drill
    mem = stored()
    failed_in_tests(folders)
    checked = safety.check(board, "Bd1", avoid=tuple(guard.refuted(mem, board)))
    assert not checked["changed"] and checked["final"] == "Bd1" and checked["rejected"] == "Rc2"
    assert "Do NOT switch to h4, Rc2: already refuted" in fake.checked[-1]
    other = FakeClaude(safety=lambda p: "<check>Qxa2</check><move>Rb1</move>")     # another, unrefuted move is still judged as before
    monkeypatch.setattr(match, "ask_claude", other)
    assert safety.check(board, "Bd1", avoid=("Rc2",)).get("rejected") in (None, "Rb1")

# --- in a game move and in a transfer test -------------------------------------------------------------------------------------

LESSON = '<lesson_check id="P02">trigger present: yes | what it suggests here: Bd1 | follow: no because Bd1 Qxa2 h4</lesson_check>'

def test_a_game_move_asks_the_lesson_check_and_bounces_the_refuted_move(folders, monkeypatch, lesson_check_on):
    stored()
    failed_in_tests(folders)
    monkeypatch.setattr(match, "SAFETY_CHECK", True)
    fake = FakeClaude(player=lambda p: LESSON + "<cited>P02</cited><move>Rc2</move>", veto=lambda p: "<differs>none</differs><move>Bd1</move>",
                      safety=lambda p: "<check>Qxa2</check><move>Rc2</move>")
    monkeypatch.setattr(match, "ask_claude", fake)
    board = chess.Board(RC2)
    move, info = gameboard.GameBoard(1, chess.WHITE).choose_move(board)
    assert "P02" in info["slot"] and '<lesson_check id="P02">' in fake.moves[0] and "LESSON CHECK - required" in fake.moves[0]
    assert [(c["id"], c["outcome"], c["line"]) for c in info["lesson_checks"]][0] == ("P02", "rejected_with_line", "25. Bd1 Qxa2 26. h4")
    assert len(info["lesson_checks"]) == len(info["slot"]) <= 2 and all(c["outcome"] == "missing" for c in info["lesson_checks"][1:])
    assert (info["veto_fired"], info["veto_first"], info["veto_changed"], info["veto_entry"], info["veto_exact"]) == (True, "Rc2", True, "P02", True)
    assert board.san(move) == "Bd1" and info["first_move"] == "Bd1" and info["safety_changed"] is False   # the check wanted Rc2 back: refused
    assert len(fake.vetoed) == 1 and len(fake.checked) == 1
    control = FakeClaude(player=lambda p: "<move>Rc2</move>")
    monkeypatch.setattr(match, "ask_claude", control)
    move, info = gameboard.GameBoard(2, chess.WHITE, memory_on=False).choose_move(board)             # a control game: no memory, no veto
    assert board.san(move) == "Rc2" and not info["veto_fired"] and info["lesson_checks"] == [] and "LESSON CHECK" not in control.moves[0]

def test_a_transfer_test_records_the_check_the_veto_and_the_split(folders, monkeypatch, lesson_check_on):
    stored()
    failed_in_tests(folders)
    drill = dict(game=3, move=27, fen=RC2, color="white")
    pos = dict(n=1, kind="recall", source="games_skill10 game 11", ply=49, fen=RC2, best="Bd1", how="t")
    analyst = FakeAnalyst().set(chess.Board(RC2), [(60, "Bd1 Qxa2"), (20, "h4 Kh8"), (10, "Rf1 Kh8"), (5, "Ra1 Kh8"), (0, "Re1 Kh8")])
    analyst.set(after(RC2, "Rc2"), [(250, "Ba4")])                                # Rc2 is far below the best
    judge = lambda p: judge_reply("wrong") + "<covering_entry>P02</covering_entry>"
    kept = FakeClaude(player=lambda p: LESSON + claude_reply("Rc2").replace("I01", "P02"), judge=judge)   # bounced, and kept
    monkeypatch.setattr(match, "ask_claude", kept)
    row = transfer.test_position(drill, pos, analyst)
    assert row["move"] == "Rc2" and not row["passed"] and row["veto_fired"] and not row["veto_changed"] and len(kept.vetoed) == 1
    assert row["cause"] == "not_applied" and row["not_applied_kind"] == "rejected" and row["lesson_checks"][0]["id"] == "P02"
    assert "The move that worked" not in kept.vetoed[0] and "was already played and refuted" in kept.vetoed[0] and "also give <reason> and <claims>" in kept.vetoed[0]
    changed = FakeClaude(player=lambda p: claude_reply("Rc2"), judge=lambda p: judge_reply("good") + "<covering_entry>P02</covering_entry>",
                         veto=lambda p: "<differs>none</differs>" + claude_reply("Bd1", reason="the bishop holds the back rank"))
    monkeypatch.setattr(match, "ask_claude", changed)
    row = transfer.test_position(drill, pos, analyst)
    assert row["move"] == "Bd1" and row["passed"] and row["veto_changed"] and row["veto_first"] == "Rc2" and row["veto_better"] is True
    assert row["reason"] == "the bishop holds the back rank" and row["lesson_checks"][0]["outcome"] == "missing"

# --- the veto names every refuted move; a drill lesson takes its reserved place first ----------------------------------------

def test_the_veto_lists_every_move_refuted_there_and_notes_a_switch_to_one_of_them(folders, monkeypatch):
    mem = stored()
    failed_in_tests(folders)                                                      # h4 (the example) and Rc2 (a test) both failed at RC2
    board = chess.Board(RC2)
    bad = guard.refuted(mem, board)
    fake = FakeClaude(veto=lambda p: "<differs>none</differs><move>Rc2</move>")   # from one refuted move to the other
    monkeypatch.setattr(match, "ask_claude", fake)
    v = guard.veto(board, "h4", bad, name_right=False)
    assert "Also already refuted here: Rc2" in fake.vetoed[0] and "Switching to one of these needs a concrete line too" in fake.vetoed[0]
    assert "The move that worked" not in fake.vetoed[0] and "Bd1 -" not in fake.vetoed[0]      # a test still gets no right move
    assert (v["final"], v["changed"], v["listed"], v["to_refuted"]) == ("Rc2", True, 1, True)
    assert guard.veto_fields(v)["veto_listed"] == 1 and guard.veto_fields(v)["veto_to_refuted"] is True
    fake.veto = lambda p: "<move>Bd1</move>"
    fine = guard.veto(board, "Rc2", bad)
    assert "Also already refuted here: h4 (25. h4 Kh8 26. Bd1 Rg8)" in fake.vetoed[1] and not fine["to_refuted"]
    only = guard.veto(board, "h4", {"h4": bad["h4"]})                             # nothing else refuted: no extra line
    assert "Also already refuted" not in fake.vetoed[2] and only["listed"] == 0

def test_the_entry_of_a_drill_lesson_takes_a_reserved_place_first_at_its_position_whatever_the_budget(folders):
    board = chess.Board(RC2)
    sig = features.signature(board, board.turn)
    start = memory.load()
    other = next(e["id"] for e in memory.entries(start) if sig["phase"] in e["phase"] and e["id"] != "P02" and e["id"] not in retrieval.CORE
                 and "Invariant" not in e.get("class_chain", ()) and e.get("class") != "Invariant")
    stored()                                                                      # P02: an example at RC2, not a drill lesson
    stored(entry=other, lesson=True)                                              # the drill stored its lesson under `other` at RC2
    r = retrieval.Retriever()
    ranked = retrieval.rank(r.leaves, sig, r.policy)
    order = r.policy["order"][sig["phase"]]
    ids = [l["id"] for _, l in retrieval.slot_candidates(ranked, sig, order)]
    if other in ids:                                                              # (an entry outside the phase's order never takes a place)
        assert ids[0] == other and "P02" in ids
        leaf = next(l for _, l, _ in ranked if l["id"] == other)
        assert retrieval.lesson_here(leaf, sig) and not retrieval.lesson_here(next(l for _, l, _ in ranked if l["id"] == "P02"), sig)
        full = dict(r.policy, budgets=dict(r.policy["budgets"], **{sig["phase"]: 1}), match_slots=2)   # no budget left at all
        assert [l["id"] for l in retrieval.reserved(ranked, sig, full)] == [other]    # the lesson still gets its place; nothing else fits
        result = r.retrieve(sig)
        assert result["slot"][0] == other and result["slot_lesson"] == [other]
        assert not retrieval.lesson_here(leaf, dict(sig, fen=NEAR))                   # only at the very position
    assert other in ids

def test_the_move_prompt_has_no_length_limit_and_no_mandatory_lesson_check(folders, monkeypatch):
    stored()
    board = chess.Board(RC2)
    fake = FakeClaude(player=lambda p: LESSON + "<move>Rc2</move>")   # a lesson_check line nobody asked for is not read
    monkeypatch.setattr(match, "ask_claude", fake)
    move, info = gameboard.GameBoard(1, chess.WHITE).choose_move(board)
    prompt = fake.moves[0]
    assert guard.LESSON_CHECK is False and "P02" in info["slot"] and "P02" in prompt          # the entry is still shown as knowledge
    assert "LESSON CHECK" not in prompt and "lesson_check" not in prompt and "Overrule a lesson" not in prompt
    assert "Answer in this format. Only <move> is required." in prompt
    assert "stay under" not in prompt and "tokens)" not in prompt and "short" not in prompt.split("Answer in this format.")[1]
    assert info["lesson_checks"] == [] and guard.request(["P02"]) == "" and guard.checks(board, LESSON, ["P02"], "Rc2") == []
