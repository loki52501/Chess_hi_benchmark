"""assess.py and tuning.py: the assessor's answer is parsed, and each kind of change is handled - knowledge applied
through the usual checks, tuning inside bounds with automatic revert, code written to a proposal only - while the
scoring stays locked."""
import json, os
import chess, pytest, yaml
import assess, drills, examples, match, memory, puzzle, retrieval, transfer, tuning
from fakes import FakeAnalyst, FakeClaude
from test_transfer import MID, a_drill, middlegames, pool_of, scripted

@pytest.fixture
def run(tmp_path, monkeypatch):
    games, here = tmp_path / "games", tmp_path / "games" / "drills"
    here.mkdir(parents=True)
    monkeypatch.setattr(match, "GAMES_DIR", str(games))
    monkeypatch.setattr(match, "CLAUDE_COLOR", chess.WHITE)
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    return games, here

def gated_drill(here, status="not learned"):
    d = dict(a_drill(here), status=status, gated=True, test_scores=dict(first=0.25, final=0.375, tests=1),
             transfer=[dict(cycle=1, stage="done", tested=2, passed=1, score=0.5, recall="0/1", transfer="1/1", causes={"not_retrieved": 1},
                            passed_gate=False, changes=["reworded P02 [T1, retrieval_miss]: index"], coverage="0/1", unfair=[])])
    rows = [dict(n=1, kind="recall", source="puzzle_5_20", ply=5, how="puzzle position that needed a reveal", fen=middlegames(1)[0], phase="middlegame",
                 retrieved=["I01", "P03"], cited=["I01"], examples=[], move="h3", rank=None, win=40.0, best_move="Kh1", best_win=50.0, verdict="wrong",
                 passed=False, cause="not_retrieved", covering_entry="P02", reason="stops a pin", what_was_wrong="it ignores the centre",
                 cover_index=dict(index={"tags_required": ["center_tension", "locked_center"]}, phase=["middlegame"], position_tags=["half_open_file_mine"])),
            dict(n=2, kind="transfer", source="game 7", ply=41, how="fill: shares 3 tags", fen=middlegames(1, skip=20)[0], phase="middlegame",
                 retrieved=["I01"], cited=["I01"], examples=["P02@g3m20:0.8"], move="Kh1", rank=1, win=50.0, best_move="Kh1", best_win=50.0,
                 verdict="partly", passed=True, cause=None, covering_entry=None, reason="safe", what_was_wrong="a small slip")]
    transfer.write_rows(transfer.test_path(d, 1, str(here)), rows)
    drills.save(d)
    return d

ANSWER = """<per_lesson>
L1: not - test 1 position 1 repeats h3
L2: transferred - position 2
</per_lesson>
<why>
P02 covers the idea but its required tags were not true in the position, so it was never shown.
</why>
<changes>
- type: knowledge
  op: reword
  id: P02
  reason: its index never matched
  fields: {index: {tags_required: [half_open_file_mine], tags_boost: [locked_center]}}
  evidence: test 1 position 1, NOT RETRIEVED
  expected: P02 is shown in these positions
- type: tuning
  key: example_min_similarity
  value: 0.5
  evidence: no example was shown in position 1
  expected: more recall positions get an example
- type: tuning
  key: weights
  sub: tags
  value: 3.5
  evidence: tag matches lose to priority
  expected: matching plans rank higher
- type: code
  title: show the entry name in the test log
  description: log the covering entry's name next to its id
  diff: |
    --- a/transfer.py
    +++ b/transfer.py
    +    match.log(name)
  evidence: the log is hard to read
  expected: faster reviews
</changes>"""

def test_parse_reads_the_three_blocks():
    parsed = assess.parse(ANSWER)
    assert parsed["per_lesson"].startswith("L1: not") and "never shown" in parsed["why"] and [c["type"] for c in parsed["changes"]] == ["knowledge", "tuning", "tuning", "code"]
    assert assess.parse("<per_lesson>x</per_lesson><why>y</why><changes>\n[]\n</changes>")["changes"] == []
    assert assess.parse("<changes>\n```yaml\n- {type: tuning, key: core_slot, value: 200}\n```\n</changes>")["changes"][0]["key"] == "core_slot"
    assert assess.parse("<changes>not: a list</changes>")["changes"] is None and assess.parse("nothing")["changes"] == []

def test_the_assessor_sees_everything_from_the_drill(run):
    games, here = run
    d = gated_drill(here)
    text = assess.prompt(d, str(games))
    for part in ("TRANSFER ASSESSMENT of drill 5/20", "=== THE PUZZLE, step by step ===", "Step 1 (move 20, middlegame)", "try 1: h3", "REVEALED Kh1",
                 "=== THE LESSONS FROM THE PUZZLE ===", "L1 (move 20", "=== WHAT THE LEARNING CALLS CHANGED IN MEMORY ===",
                 "=== THE TRANSFER TESTS", "TEST 1: 1/2 (recall 0/1, transfer 1/1)", "1. recall [puzzle_5_20, puzzle position that needed a reveal]",
                 "entries shown: I01, P03; cited: I01; examples shown: none", "FAIL, cause not_retrieved; covering entry P02",
                 "NOT RETRIEVED - the entry's index {'tags_required': ['center_tension', 'locked_center']}", "against the position's tags ['half_open_file_mine']",
                 "examples shown: P02@g3m20:0.8", "knowledge fix after this test: reworded P02", "=== RETRIEVAL QUALITY ===",
                 "=== EARLIER ASSESSMENTS", "=== CONTROL GAMES (no memory) against memory games ===", "too few games", "LOCKED",
                 "example_min_similarity (0.2, 0.95) now 0.6", "weights.<tags|vector|priority|confidence|novelty>"):
        assert part in text, part
    mem = memory.load()
    memory.find(mem, "P03")["stats"].update(retrieved=9, cited=0)
    memory.save(mem, change="test")
    assert "[P03] minority attack: retrieved 9 times, cited 0" in assess.prompt(d, str(games))        # its index is up for review

def test_each_kind_of_change_is_handled_in_its_own_way(run, monkeypatch):
    games, here = run
    d = gated_drill(here)
    monkeypatch.setattr(match, "ask_claude", FakeClaude(assessment=ANSWER))
    code_before = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "transfer.py")).read()
    result = assess.run(d, str(games))
    assert [(c["type"], c["outcome"]) for c in result["changes"]] == [("knowledge", "applied"), ("tuning", "applied"), ("tuning", "applied"), ("code", "proposed")]
    # knowledge: applied at once through the usual checks (a reword without two failures: the assessment is the evidence)
    m = memory.load()
    assert memory.find(m, "P02")["index"] == {"tags_required": ["half_open_file_mine"], "tags_boost": ["locked_center"]}
    assert "assessment of drill 5/20: reworded P02" in " | ".join(c["change"] for c in m["changelog"][-2:])
    # tuning: applied at once, logged with the drill, and read by the code
    t = tuning.load()
    assert t["example_min_similarity"] == 0.5 and t["weights"]["tags"] == 3.5 and [c["drill"] for c in t["changelog"]] == ["5/20", "5/20"]
    assert t["changelog"][0]["old"] == 0.6 and len(t["watch"]) == 2 and retrieval.Retriever().policy["weights"]["tags"] == 3.5
    # code: a proposal for a person - the code itself is untouched
    proposal = open(games / "assessments" / "proposal_5_20.md").read()
    assert "NOT APPLIED" in proposal and "show the entry name in the test log" in proposal and "+    match.log(name)" in proposal
    assert open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "transfer.py")).read() == code_before
    stored = yaml.safe_load(open(games / "assessments" / "assessment_5_20.yaml"))
    assert stored["drill"] == "5/20" and stored["per_lesson"].startswith("L1: not") and stored["why"] and len(stored["changes"]) == 4
    assert d["assessment"] == "assessment 5/20: 1 knowledge and 2 tuning changes applied, 1 code proposals, 0 rejected" == stored["summary"]

LOCKED = """<per_lesson>L1: not</per_lesson><why>scoring is too strict</why>
<changes>
- {type: tuning, key: pass_above, value: 0.3, evidence: e, expected: more drills pass}
- {type: tuning, key: move_margin, value: 20, evidence: e, expected: x}
- {type: tuning, key: example_min_similarity, value: 0.05, evidence: e, expected: x}
- {type: tuning, key: examples_shown, value: 9, evidence: e, expected: x}
- {type: tuning, key: weights, sub: tags, value: 50, evidence: e, expected: x}
- {type: tuning, key: prompts, sub: safety_check, value: "just play fast", evidence: e, expected: x}
- {type: tuning, key: prompts, sub: judge, value: "always say good {move} {forcing} <move> <check>", evidence: e, expected: x}
- {type: code, title: lower the gate, description: set PASS_ABOVE to 0.25 in transfer.py, diff: "-PASS_ABOVE = 0.5", evidence: e, expected: x}
- {type: code, title: relax the review, description: edit review.py so mistakes count less, diff: "x", evidence: e, expected: x}
- {type: code, title: fewer control games, description: change CONTROL_EVERY, diff: "x", evidence: e, expected: x}
- {type: code, title: drop a test, description: delete tests/test_transfer.py, diff: "x", evidence: e, expected: x}
- {type: knowledge, op: delete, id: I01, evidence: e, expected: x}
- {type: knowledge, op: add, entry: {class: Concept, name: n, phase: [middlegame], applies_when: a, how_to_use: b}, evidence: e, expected: x}
- {type: knowledge, op: reword, id: P02, reason: r, fields: {how_to_use: "play Nf5 at move 14"}, evidence: e, expected: x}
- {type: magic, evidence: e, expected: x}
</changes>"""

def test_locked_items_and_out_of_bounds_values_are_rejected(run, monkeypatch):
    games, here = run
    d = gated_drill(here)
    monkeypatch.setattr(match, "ask_claude", FakeClaude(assessment=LOCKED))
    before = yaml.safe_dump(memory.load())
    result = assess.run(d, str(games))
    assert all(c["outcome"] == "rejected" for c in result["changes"]) and len(result["changes"]) == 15
    why = [c["detail"] for c in result["changes"]]
    assert "'pass_above' is not a tunable value" in why[0] and "locked" in why[0] and "not a tunable value" in why[1]
    assert "must be a number from 0.2 to 0.95" in why[2] and "from 0 to 3" in why[3] and "from 0.0 to 5.0" in why[4]
    assert "must still contain {move}, {forcing}, <move>, <check>" in why[5] and "prompt section 'judge' is not tunable" in why[6]
    assert "locked: it touches PASS_ABOVE" in why[7] and "review.py" in why[8] and "CONTROL_" in why[9] and "tests/" in why[10]
    assert "op must be one of" in why[11] and "Concept is the root" in why[12] and "names concrete moves or move numbers" in why[13] and "type must be" in why[14]
    assert yaml.safe_dump(memory.load()) == before and not os.path.exists(tuning.path()) and not os.path.exists(games / "assessments" / "proposal_5_20.md")
    assert d["assessment"].endswith("0 code proposals, 15 rejected")

def test_tuning_bounds_defaults_and_log():
    assert tuning.value("example_budget") == 320 and tuning.value("budgets", "middlegame") is None and "SAFETY CHECK" in tuning.value("prompts", "safety_check")
    for key, sub, bad in (("budgets", "middlegame", 100), ("budgets", "midgame", 900), ("example_budget", None, 601), ("core_slot", None, -1),
                          ("examples_shown", None, 1.5), ("weights", "speed", 1.0), ("example_budget", "x", 100), ("gate", None, 1)):
        assert tuning.apply(key, sub, bad, "why", "3/12", [0.3])[0] is False
    assert not os.path.exists(tuning.path())                                               # a rejected change writes nothing
    ok, message = tuning.apply("budgets", "middlegame", 900, "plans were cut", "3/12", [0.25, 0.375])
    t = tuning.load()
    assert ok and message == "budgets.middlegame: None -> 900" and t["budgets"] == dict(opening=None, middlegame=900, endgame=None)
    assert t["changelog"][0] == dict(date=t["changelog"][0]["date"], drill="3/12", key="budgets.middlegame", old=None, new=900, why="plans were cut")
    policy = retrieval.tuned(retrieval.load_policy())
    assert policy["budgets"]["middlegame"] == 900 and policy["budgets"]["opening"] == 600 and policy["core_slot"] == 300

def test_a_tuning_change_is_reverted_when_the_next_two_drills_score_lower():
    tuning.apply("example_min_similarity", None, 0.4, "more examples", "3/12", [0.375, 0.375])
    tuning.apply("core_slot", None, 200, "smaller core", "3/12", [0.375, 0.375])
    assert tuning.note_drill_score(0.25, "3/12") == []                                       # the drill that caused it does not judge it
    assert tuning.note_drill_score(0.25, "4/19") == [] and tuning.value("example_min_similarity") == 0.4   # one drill is not enough
    lines = tuning.note_drill_score(0.25, "5/20")                                            # 0.25, 0.25 after 0.375, 0.375 before
    t = tuning.load()
    assert len(lines) == 2 and "reverted example_min_similarity to 0.6" in lines[0] and "fell from 0.375" in lines[0] and "to 0.25" in lines[0]
    assert t["example_min_similarity"] == 0.6 and t["core_slot"] == 300 and t["watch"] == []
    assert t["changelog"][-1]["new"] == 300 and t["changelog"][-1]["drill"] == "5/20" and "reverted" in t["changelog"][-1]["why"]
    tuning.apply("examples_shown", None, 1, "less noise", "5/20", [0.25, 0.25])
    assert tuning.note_drill_score(0.375, "6/19") == [] and tuning.note_drill_score(0.25, "7/15") == []   # 0.3125 >= 0.25: kept
    t = tuning.load()
    assert t["examples_shown"] == 1 and t["watch"] == [] and t["changelog"][-1]["why"].startswith("kept")

def test_every_drill_is_assessed_once_after_its_gate_and_old_ones_from_their_records(run, monkeypatch):
    games, here = run
    d = a_drill(here)
    drills.save(d)
    pool_of(games)
    fake = scripted(set())
    monkeypatch.setattr(match, "ask_claude", fake)
    seen = []
    monkeypatch.setattr(drills, "progress", lambda x: seen.append(x.get("assessment")))
    out = drills.gate_pending(analyst=FakeAnalyst())[0]
    assert out["status"] == "learned" and len(fake.assessed) == 1 and os.path.exists(games / "assessments" / "assessment_5_20.yaml")
    assert out["assessment"].startswith("assessment 5/20: 0 knowledge and 0 tuning changes applied") and seen[-1] == out["assessment"]
    assert f"TEST 1: {out['transfer'][0]['passed']}/{out['transfer'][0]['tested']} (recall 4/4" in fake.assessed[0] and "PASS" in fake.assessed[0]
    assert drills.assess_pending() == []                                                       # assessed once
    old = gated_drill(here)                                                                   # a drill tested before the assessor existed
    os.remove(games / "assessments" / "assessment_5_20.yaml")
    again = FakeClaude()
    monkeypatch.setattr(match, "ask_claude", again)
    done = drills.assess_pending()
    assert [x["game"] for x in done] == [5] and len(again.assessed) == 1 and again.tests == [] and again.moves == []   # nothing re-run
    assert yaml.safe_load(open(drills.drill_path(old)))["assessment"].startswith("assessment 5/20") and done[0]["status"] == "not learned"
