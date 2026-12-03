"""Set drills: a drill is the turning point plus a few logged positions with the same idea (one puzzle step each),
1-2 stored lessons linked to their positions when they are stored, ONE test with one fix if it fails, and delayed
retests 3 and 10 games later - a drill is learned only when it passes a delayed retest."""
import json, os
import chess, pytest, yaml
import assess, drills, examples, match, memory, puzzle, transfer
from fakes import FakeAnalyst, FakeClaude, claude_reply, judge_reply, legal_moves, prompt_fen, sure_claim
from test_transfer import ADD, MID, middlegames, review_file

FIELDS = """<my_mistake>I played a slow move</my_mistake>
<opponent_good_move>it kept the pin</opponent_good_move>
<what_i_should_play>20.Bg5 at once</what_i_should_play>
<general_fix>when a knight shields the queen, pin it before making a quiet move</general_fix>
<changed_since_last_attempt>looking for the pin first</changed_since_last_attempt>
"""
LEARNING = FIELDS + f"""<knowledge>
- {{op: add_example, item: D1, root_cause: plan_execution, id: P02, example: {{move: 20, fen: "{MID}", side: mine, note: "the pin wins time"}}}}
</knowledge>
<lessons>
- {{item: D1, trigger: "a knight in front of the queen on my bishop's diagonal", feature: "the pinned knight cannot be supported by a pawn"}}
</lessons>"""

@pytest.fixture(autouse=True)
def sets(tmp_path, monkeypatch):
    games, here = tmp_path / "games", tmp_path / "games" / "drills"
    here.mkdir(parents=True)
    monkeypatch.setattr(drills, "FORMAT", "set")
    monkeypatch.setattr(match, "GAMES_DIR", str(games))
    monkeypatch.setattr(match, "CLAUDE_COLOR", chess.WHITE)
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(transfer, "PER_ATTEMPT", transfer.PER_SOURCE)
    return games, here

@pytest.fixture
def distinct(monkeypatch):   # the pools are small variations of one position: here they count as different positions
    monkeypatch.setattr(transfer, "too_similar", lambda a, b: False)

def errors_file(folder, name, fens, cls="Mistake", first_ply=41):   # a reviewed game where Claude went wrong in these positions
    with open(folder / f"review_{name}.jsonl", "w") as f:
        for k, fen in enumerate(fens):
            f.write(json.dumps(dict(ply=first_ply + 2 * k, player="Claude", fen_before=fen, san="h3", best_san="Kh1", phase="middlegame", cls=cls,
                                    win_before=55.0, win_after=40.0)) + "\n")

def new(game=5):
    return drills.new_drill(game, dict(turning_point=dict(move_number=20, fen=MID, phase="middlegame", win_before=50, san="h3", best_san="Bg5")))

def scripted(failing=(), first_try_wrong=(MID,), learning=LEARNING):
    """Claude plays its first legal move with a claim that holds. In the puzzle the judge rejects the first try on the
    positions in first_try_wrong; in a test it fails the positions in `failing` (a set that may change)."""
    tried = set()
    def player(prompt):
        fen = prompt_fen(prompt)
        san = legal_moves(prompt)[0]
        return claude_reply(san, claims=[sure_claim(fen, san)])
    def judge(prompt):
        fen = prompt_fen(prompt)
        if "covering_entry" not in prompt:        # a puzzle step
            if fen in first_try_wrong and fen not in tried:
                tried.add(fen)
                return judge_reply("wrong", wrong="it ignores the pin")
            return judge_reply("good")
        return judge_reply("wrong" if fen in failing else "good", wrong="it ignores the threat") + "<covering_entry>none</covering_entry>"
    def fix(prompt):
        fens = [l.split("): ")[1] for l in prompt.splitlines() if l.strip().startswith("position (")]
        body = "".join(ADD.format(k=k).replace("pin before the king is safe", f"pin idea {len(fake.fixed)} {k}") for k, _ in enumerate(fens, 1))
        return f"<wrong_ideas>\n- I moved before listing what the opponent threatens\n</wrong_ideas>\n<knowledge>\n{body}</knowledge>"
    fake = FakeClaude(player=player, judge=judge, fix=fix, learning=learning)
    return fake

# --- the set ---------------------------------------------------------------------------------------------------------------

def test_the_set_is_the_turning_point_and_the_most_similar_positions_where_claude_went_wrong(sets, distinct):
    games, here = sets
    assert new()["format"] == "set"
    fens = middlegames(8)
    errors_file(games, "3", fens[:2])
    errors_file(games, "2", fens[2:4])
    errors_file(games, "1", fens[4:6])
    errors_file(games, "4", fens[6:], cls="Best")                              # nothing went wrong there: no idea to find
    errors_file(games, "6", [chess.STARTING_FEN, MID])                         # another phase; the turning point itself
    d = new()
    positions = drills.same_idea(d, str(games), str(here))
    assert [p["n"] for p in positions] == [1, 2, 3, 4, 5] and positions[0]["fen"] == MID and positions[0]["how"] == "the turning point"
    rest = positions[1:]
    assert {p["fen"] for p in rest} <= set(fens[:6]) and all(p["source"] in ("game 1", "game 2", "game 3") and p["best"] == "Kh1" for p in rest)
    assert max(sum(p["source"] == g for p in rest) for g in ("game 1", "game 2", "game 3")) <= transfer.PER_SOURCE
    start = examples.describe(MID)
    scores = [examples.similarity(start, examples.describe(p["fen"])) for p in rest]
    assert scores == sorted(scores, reverse=True) and all(f"similarity {s}" in p["how"] for s, p in zip(scores, rest))

def test_near_duplicates_are_not_two_positions_of_one_set(sets):
    games, here = sets
    errors_file(games, "3", middlegames(8))                                    # all nearly the same position as the turning point
    assert [p["fen"] for p in drills.same_idea(new(), str(games), str(here))] == [MID]

def test_every_set_position_is_one_puzzle_step_and_a_stopped_set_continues(sets, distinct, monkeypatch):
    games, here = sets
    errors_file(games, "3", middlegames(2))
    errors_file(games, "2", middlegames(1, skip=2))
    d = new()
    d["positions"] = drills.same_idea(d, str(games), str(here))
    fake = scripted()
    monkeypatch.setattr(match, "ask_claude", fake)
    monkeypatch.setattr(match, "GAMES_DIR", str(here))
    first_done = lambda: any(r.get("accepted") for r in puzzle.load_rows(d))     # stopped after the first position
    with pytest.raises(match.StopRequested):
        puzzle.play_set(d, FakeAnalyst(), should_stop=first_done)
    assert {r["set"] for r in puzzle.load_rows(d)} == {1}
    assert puzzle.play_set(d, FakeAnalyst()) == ("*", "set")
    rows = puzzle.load_rows(d)
    assert [r["set"] for r in rows] == [1, 1, 2, 3, 4] and [r["accepted"] for r in rows] == [False, True, True, True, True]
    assert {r["fen"] for r in rows} == {p["fen"] for p in d["positions"]} and all(r["ply"] == 1 for r in rows)   # no continuation
    assert (d["steps"], d["correct_moves"], d["first_try_correct"]) == (4, 4, 3)
    assert puzzle.progress_line(d) == "puzzle: position 4/4, correct 4, revealed 0"
    found = puzzle.lessons(rows)                                               # one lesson per POSITION, though every ply is 1
    assert [(l["set"], l["fen"], l["how"]) for l in found] == [(1, MID, "found on try 2")]
    assert "TRY 1 WAS NOT ACCEPTED" in fake.moves[1] and len(fake.moves) == 5

# --- the stored lessons ----------------------------------------------------------------------------------------------------

def a_lesson(n, fen, how="found on try 2", tries=1):
    return dict(ply=1, set=n, move_number=20, fen=fen, phase="middlegame", answer="Bg5", how=how, verified=True, correct_idea="the pin wins time",
                tried=[dict(move="h3", verdict="wrong", what_was_wrong="slow", punishment="after 20. h3 d6: win% 59 -> 48", compared="x", claims=[])] * tries,
                top3=["Bg5 (win% 59.0): 20. Bg5"], verified_claims=["Bg5 -> piece_attacked - the knight is attacked"])

def test_a_set_stores_at_most_two_lessons_the_turning_point_first():
    a, b, c, d = middlegames(4)
    lessons = [a_lesson(3, a), a_lesson(4, b, "revealed", 3), a_lesson(1, c), a_lesson(2, d, tries=2)]
    assert [l["set"] for l in drills.pick_lessons(lessons)] == [1, 4]
    assert [l["set"] for l in drills.pick_lessons(lessons[:1])] == [3]

def test_the_answer_must_name_a_trigger_a_feature_and_a_change_for_every_lesson():
    lessons = [a_lesson(1, MID), a_lesson(2, middlegames(1)[0])]
    change = lambda item: dict(op="add_example", item=item, id="P02")
    full = dict(D1=dict(trigger="t", feature="f"), D2=dict(trigger="t", feature="f"))
    assert drills.stored_problems(full, [change("D1"), change("D2")], lessons) == []
    problems = drills.stored_problems(dict(D1=dict(trigger="t", feature="")), [change("D1")], lessons)
    assert len(problems) == 3 and "LESSON 1: the <lessons> block needs a line for item D1" in problems[0] and "item: D2" in problems[2]
    assert drills.parse_stored(LEARNING) == dict(D1=dict(trigger="a knight in front of the queen on my bishop's diagonal",
                                                         feature="the pinned knight cannot be supported by a pawn"))
    assert drills.parse_stored("no block") == {} and drills.parse_stored("<lessons>\n- [broken\n</lessons>") == {}

def test_a_stored_lesson_is_linked_to_its_position_with_the_right_and_the_bad_move(sets, monkeypatch):
    other = middlegames(1)[0]
    d = dict(new(), result="*", outcome="set")
    monkeypatch.setattr(match, "ask_claude", FakeClaude(learning=LEARNING))
    monkeypatch.setattr(drills, "MAX_LESSONS", 1)
    drills.learn_from_puzzle(d, [a_lesson(2, other), a_lesson(1, MID)])
    assert d["stored_lessons"] == [dict(item="D1", entry="P02", fen=MID, trigger="a knight in front of the queen on my bishop's diagonal",
                                        feature="the pinned knight cannot be supported by a pawn", right="Bg5", bad="h3", refutation="after 20. h3 d6")]
    exs = {ex["fen"]: ex for ex in memory.find(memory.load(), "P02")["examples"] if isinstance(ex, dict)}
    assert (exs[MID]["played"], exs[MID]["right"], exs[MID]["punishment"]) == ("h3", "Bg5", "after 20. h3 d6") and exs[MID]["tags"] is not None
    assert exs[MID]["lesson"] is True and not exs[other].get("lesson")                  # the mark that gives the entry its reserved place there
    assert exs[MID]["note"] == "the pin wins time"                                      # Claude's own example is kept and completed
    assert (exs[other]["played"], exs[other]["right"]) == ("h3", "Bg5")                 # the set's other position that needed help
    assert d["changes"] == [dict(attempt=1, id="P02", op="change")]
    drills.save(d)                                                                      # a lesson stored before the mark existed gets it from the drill record
    mem = memory.load()
    next(ex for ex in memory.find(mem, "P02")["examples"] if isinstance(ex, dict) and ex.get("fen") == MID).pop("lesson")
    memory.save(mem, change="test: no mark")
    assert drills.mark_lessons() == ["P02"] and drills.mark_lessons() == []
    assert next(ex for ex in memory.find(memory.load(), "P02")["examples"] if isinstance(ex, dict) and ex.get("fen") == MID)["lesson"] is True
    two = FIELDS + "<knowledge>\n" + ADD.format(k=1).replace("T1", "D1") + "</knowledge>\n<lessons>\n- {item: D1, trigger: t1, feature: f1}\n</lessons>"
    d2 = dict(new(6), result="*", outcome="set")
    monkeypatch.setattr(match, "ask_claude", FakeClaude(learning=two))
    drills.learn_from_puzzle(d2, [a_lesson(1, other)])
    added = d2["stored_lessons"][0]["entry"]                                             # an add: the lesson's entry is the new one
    ex = memory.find(memory.load(), added)["examples"][-1]
    assert d2["changes"][0] == dict(attempt=1, id=added, op="add") and ex["fen"] == other and ex["right"] == "Bg5"
    assert ex["note"].startswith("Trigger: t1. Distinguishing feature: f1. Idea: the pin wins time")
    bad = FakeClaude(learning=FIELDS + "<knowledge>\n[]\n</knowledge>")                 # no lessons block, no change: rejected twice, memory kept
    monkeypatch.setattr(match, "ask_claude", bad)
    before = memory.load()
    d3 = dict(new(7), result="*", outcome="set")
    drills.learn_from_puzzle(d3, [a_lesson(1, middlegames(2)[1])])
    assert len(bad.learned) == 2 and "THIS DRILL STORES 1 LESSON(S)" in bad.learned[0] and "needs a line for item D1" in bad.learned[1]
    assert memory.load() == before and not d3.get("stored_lessons") and d3["analyses"][-1]["accepted"] is False

# --- the test: exact, near and far -------------------------------------------------------------------------------------------

def test_distance_and_the_three_scores():
    near = "r1bq1rk1/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N1P/PPP2PP1/R1BQ1RK1 w - - 0 20"
    assert transfer.distance(MID, [MID]) == ("exact", 1.0) and transfer.distance(near, [MID])[0] == "near"
    assert transfer.distance("8/5k2/8/8/8/8/4K3/4R3 w - - 0 60", [MID])[0] == "far"
    row = lambda n, d, passed, **more: dict(n=n, kind="recall" if d == "exact" else "transfer", distance=d, passed=passed, cause=None if passed else "not_applied",
                                            not_applied_kind=None if passed else "followed_wrong", **more)
    rows = [row(1, "exact", True), row(2, "exact", False), row(3, "near", True), row(4, "far", False, unfair="decided position: win% 9 even with the best move"),
            row(5, "far", True), row(6, "far", True)]
    s = transfer.score(rows)
    assert s["by_distance"] == dict(exact="1/2", near="1/1", far="2/3") and (s["passed"], s["tested"], s["passed_gate"]) == (4, 6, True)
    assert s["causes"] == dict(not_applied=1, decided_position=1) and s["not_applied_split"] == dict(followed_wrong=1)   # decided: its own line

def a_set_drill(games, here, monkeypatch, failing=(), extra=3):
    errors_file(games, "3", middlegames(2))
    errors_file(games, "2", middlegames(extra - 2, skip=2))
    review_file(games, "7", middlegames(12, skip=10))
    review_file(games, "8", middlegames(12, skip=22))
    for k in range(3):
        review_file(games, str(10 + k), middlegames(3, skip=34 + 3 * k))
    fake = scripted(failing)
    monkeypatch.setattr(match, "ask_claude", fake)
    return fake

def test_a_set_drill_is_tested_once_and_waits_for_its_retests(sets, distinct, monkeypatch):
    games, here = sets
    fake = a_set_drill(games, here, monkeypatch)
    d = drills.run(5, dict(turning_point=dict(move_number=20, fen=MID, phase="middlegame", win_before=50, san="h3", best_san="Bg5")), analyst=FakeAnalyst())
    assert d["status"] == "tested" and d["format"] == "set" and len(d["positions"]) == 4 and d["ended"] == "4 positions worked"
    assert d["immediate"]["passed"] is True and d["immediate"]["score"] == 1.0 and len(d["transfer"]) == 1
    assert d["retests"] == [dict(after=3, due_game=8, done=False), dict(after=10, due_game=15, done=False)] and drills.load_queue() == []
    assert d["stored_lessons"][0]["entry"] == "P02" and memory.find(memory.load(), "P02")["stats"]["confidence"] == drills.LOW_CONFIDENCE   # not raised yet
    positions = d["transfer"][0]["positions"]
    assert len(positions) == 8 and [p["kind"] for p in positions[:2]] == ["recall", "recall"] and positions[0]["fen"] == MID   # needed a hint: first
    assert positions[0]["distance"] == "exact" and {p["distance"] for p in positions[2:]} <= {"near", "far"}
    assert set(d["transfer"][0]["by_distance"]) >= {"exact"} and "by_distance" in d["immediate"]
    assert not {transfer.epd(p["fen"]) for p in positions[2:]} & {transfer.epd(p["fen"]) for p in d["positions"]}
    assert len(fake.learned) == 1 and "you worked the turning point and positions with the same idea as puzzles" in fake.learned[0]
    assert os.path.exists(assess.path(d)) and d["assessment"]
    assert drills.run(5, dict(turning_point=dict(move_number=20, fen=MID, phase="middlegame", win_before=50, san="h3", best_san="Bg5")))["status"] == "tested"

def test_a_failed_test_gets_one_fix_and_no_second_test(sets, distinct, monkeypatch):
    games, here = sets
    failing = set()
    fake = a_set_drill(games, here, monkeypatch, failing)
    original = transfer.pick_set
    def pick_and_fail(*args, **kwargs):
        chosen = original(*args, **kwargs)
        failing.update(p["fen"] for p in chosen[:5])                                   # five of eight fail
        return chosen
    monkeypatch.setattr(transfer, "pick_set", pick_and_fail)
    d = drills.run(5, dict(turning_point=dict(move_number=20, fen=MID, phase="middlegame", win_before=50, san="h3", best_san="Bg5")), analyst=FakeAnalyst())
    c = d["transfer"][0]
    assert d["status"] == "tested" and d["immediate"]["passed"] is False and len(d["transfer"]) == 1 and d["tests_run"] == 1
    assert (c["passed"], c["tested"], c["stage"]) == (3, 8, "done") and len(fake.fixed) == 1 and c["mini_found"] == 5
    assert [t["due_game"] for t in d["retests"]] == [8, 15]

# --- the delayed retests -----------------------------------------------------------------------------------------------------

def drill_tested(games, here, monkeypatch, failing):
    fake = a_set_drill(games, here, monkeypatch, failing)
    d = drills.run(5, dict(turning_point=dict(move_number=20, fen=MID, phase="middlegame", win_before=50, san="h3", best_san="Bg5")), analyst=FakeAnalyst())
    return d, fake

def test_a_drill_is_learned_when_it_passes_a_delayed_retest(sets, distinct, monkeypatch):
    games, here = sets
    d, fake = drill_tested(games, here, monkeypatch, set())
    asked = len(fake.tests)
    assert drills.run_retests(7, analyst=FakeAnalyst()) == [] and len(fake.tests) == asked           # not due yet
    out = drills.run_retests(8, analyst=FakeAnalyst())[0]
    first, second = out["retests"]
    assert out["status"] == "learned" and out["learned_after"] == 3 and (first["done"], first["passed"], first["score"], first["game"]) == (True, True, "2/2", 8)
    assert second["done"] is False and len(fake.tests) == asked + 2                                # 2 positions: the one that needed a hint first
    rows = transfer.read_rows(transfer.test_path(d, "r3", str(here)))
    assert [r["fen"] for r in rows][0] == MID and all(r["kind"] == "recall" and r["distance"] == "exact" and r["cycle"] == "r3" for r in rows)
    assert memory.find(memory.load(), "P02")["stats"]["confidence"] == drills.LEARNED_CONFIDENCE
    assert drills.run_retests(9, analyst=FakeAnalyst()) == []                                      # done once
    later = drills.run_retests(15, analyst=FakeAnalyst())[0]                                       # +10 is still asked and recorded
    assert later["status"] == "learned" and later["retests"][1]["done"] and later["retests"][1]["passed"] and drills.run_retests(16, analyst=FakeAnalyst()) == []

def test_a_failed_retest_is_fixed_and_the_last_one_decides(sets, distinct, monkeypatch):
    games, here = sets
    failing = set()
    d, fake = drill_tested(games, here, monkeypatch, failing)
    failing.update(p["fen"] for p in d["positions"])
    out = drills.run_retests(8, analyst=FakeAnalyst())[0]
    assert out["status"] == "tested" and out["retests"][0]["passed"] is False and out["retests"][0]["score"] == "0/2"
    assert len(fake.fixed) == 1 and "fixed" in out["retests"][0]                                   # the fix and the mini puzzles for its failures
    assert len([r for r in transfer.puzzle_rows(out, str(here)) if r.get("mini") == "r3"]) == 2
    final = drills.run_retests(15, analyst=FakeAnalyst())[0]
    assert final["status"] == "not learned" and final["retests"][1]["passed"] is False and len(fake.fixed) == 1   # the last one: no further fix
    q = drills.load_queue()[0]
    assert (q["drill"], q["retry_after_game"], q["from_game"]) == ("drill_5_20.yaml", 20, 15) and "failed the delayed retests" in q["why"]
    failing.clear()
    again = drills.run_due(20, analyst=FakeAnalyst())[0]                                           # the retry: a fresh set, tested, retests due again
    assert again["round"] == 2 and again["status"] == "tested" and [t["due_game"] for t in again["retests"]] == [23, 30]

def test_a_late_pass_still_counts_and_an_old_drill_retries_as_a_set(sets, distinct, monkeypatch):
    games, here = sets
    failing = set()
    d, fake = drill_tested(games, here, monkeypatch, failing)
    failing.update(p["fen"] for p in d["positions"])
    assert drills.run_retests(8, analyst=FakeAnalyst())[0]["status"] == "tested"
    failing.clear()
    late = drills.run_retests(15, analyst=FakeAnalyst())[0]
    assert late["status"] == "learned" and late["learned_after"] == 10
    old = dict(new(2), format="puzzle", status="not learned", gated=True, learned=True, result="*", move=28)
    drills.save(old)
    drills.save_queue([dict(drill="drill_2_28.yaml", retry_after_game=7, why="not learned", from_game=2)])
    out = drills.run_due(7, analyst=FakeAnalyst())[0]
    assert out["format"] == "set" and out["round"] == 2 and out["status"] == "tested" and [t["due_game"] for t in out["retests"]] == [10, 17]

def test_a_retest_with_no_counted_position_is_neither_pass_nor_fail(sets, distinct, monkeypatch):
    games, here = sets
    d, fake = drill_tested(games, here, monkeypatch, set())
    real = transfer.retest
    empty = lambda *a, **k: dict(passed=0, tested=0, passed_gate=False, not_counted=True, causes={})
    monkeypatch.setattr(transfer, "retest", empty)
    out = drills.run_retests(8, analyst=FakeAnalyst())[0]
    assert out["status"] == "tested" and out["retests"][0]["done"] and out["retests"][0]["passed"] is None and out["retests"][0]["score"] == "not counted"
    assert drills.load_queue() == [] and not out["retests"][1]["done"]                             # the later retest still runs
    monkeypatch.setattr(transfer, "retest", real)
    later = drills.run_retests(15, analyst=FakeAnalyst())[0]
    assert later["status"] == "learned" and later["retests"][1]["passed"] is True

def test_an_empty_last_retest_leaves_the_decision_to_the_earlier_ones(sets, distinct, monkeypatch):
    games, here = sets
    failing = set()
    d, fake = drill_tested(games, here, monkeypatch, failing)
    failing.update(p["fen"] for p in d["positions"])
    assert drills.run_retests(8, analyst=FakeAnalyst())[0]["retests"][0]["passed"] is False
    monkeypatch.setattr(transfer, "retest", lambda *a, **k: dict(passed=0, tested=0, passed_gate=False, not_counted=True, causes={}))
    final = drills.run_retests(15, analyst=FakeAnalyst())[0]
    assert final["status"] == "not learned" and final["retests"][1]["passed"] is None and len(drills.load_queue()) == 1

def test_two_empty_retests_decide_nothing(sets, distinct, monkeypatch):
    games, here = sets
    d, fake = drill_tested(games, here, monkeypatch, set())
    monkeypatch.setattr(transfer, "retest", lambda *a, **k: dict(passed=0, tested=0, passed_gate=False, not_counted=True, causes={}))
    drills.run_retests(8, analyst=FakeAnalyst())
    final = drills.run_retests(15, analyst=FakeAnalyst())[0]
    assert final["status"] == "tested" and drills.load_queue() == []
