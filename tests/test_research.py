import copy, json, os, shutil, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # so "import benchmark" finds the repo files
import chess, pytest, yaml
import benchmark, learn, match, memory, refactor, retrieval

ROOK_END = "8/5pk1/6p1/3P4/8/p5P1/5PK1/R7 w - - 0 40"
OPPOSITE = "2kr3r/ppp1qppp/8/8/8/8/4QPPP/R4RK1 w - - 0 20"   # queens on: middlegame
EXAMPLES = [dict(game=g, fen=ROOK_END, color="white", relevant=["P08", "E06"]) for g in range(4)] + \
           [dict(game=g, fen=OPPOSITE, color="white", relevant=["P01"]) for g in range(4)] + \
           [dict(game=9, fen=chess.STARTING_FEN, color="white", relevant=["OP01"])]

@pytest.fixture
def folders(tmp_path, monkeypatch):
    knowledge = tmp_path / "knowledge"
    shutil.copytree(memory.KNOWLEDGE_DIR, knowledge)
    games = tmp_path / "games"
    games.mkdir()
    monkeypatch.setattr(match, "GAMES_DIR", str(games))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(benchmark, "REPORT", str(tmp_path / "RETRIEVAL.md"))
    benchmark.add_examples(EXAMPLES)
    return knowledge, games, tmp_path

def test_evaluate_metrics(folders):
    table = benchmark.evaluate(benchmark.load(), retrieval.load_policy(), memory.load())
    assert set(table) >= {"endgame", "middlegame", "opening", "all"}
    assert table["endgame"]["recall"] == 1.0 and table["all"]["n"] == 9
    assert 0 < table["all"]["precision"] <= 1 and table["all"]["miss"] == 0 and table["all"]["tokens"] > 0

def test_research_writes_winner_and_report(folders):
    knowledge, _, tmp = folders
    winner, results = benchmark.research(folder=str(knowledge))
    assert len(results) == 4 and any("archetype" in name for name in results)
    assert retrieval.load_policy(str(knowledge))["technique"] == results[winner]["policy"]["technique"]
    report = open(tmp / "RETRIEVAL.md", encoding="utf-8").read()
    assert f"**{winner}**" in report and "| tags only | all |" in report

def test_archetype_bonus():
    sig = benchmark.signature(dict(fen=OPPOSITE, color="white"))
    policy = dict(retrieval.load_policy(), technique="tags+vector+archetype",
                  archetypes={benchmark.archetype(sig): {"P05": 3}})
    policy["weights"] = dict(policy["weights"], archetype=2.0)
    leaf = memory.resolve(memory.load(), memory.find(memory.load(), "P05"))
    plain = retrieval.score(leaf, sig, dict(policy, technique="tags+vector"))[0]
    assert retrieval.score(leaf, sig, policy)[0] == pytest.approx(plain + 2.0)

def test_retune_keeps_only_improvements(folders):
    knowledge, _, _ = folders
    bad = retrieval.load_policy(str(knowledge))
    bad["weights"] = {k: 0.0 for k in bad["weights"]}
    retrieval.save_policy(bad, str(knowledge))
    before, after = benchmark.retune(str(knowledge))
    assert after >= before

def test_postmortem_labels_examples():
    answer = dict(items=[dict(item="M1", entries=["PT03"])],
                  changes=[dict(op="add", item="M1", new_id="PT06"), dict(op="add_example", item="M1", id="O01")])
    examples = learn.labelled(answer, {"M1": dict(fen=OPPOSITE)}, chess.WHITE, 4)
    assert examples == [dict(game=4, item="M1", fen=OPPOSITE, color="white", relevant=["PT03", "PT06", "O01"])]

# --- refactor ---------------------------------------------------------------------------------------------------

def test_every_refactor_op(folders):
    mem = memory.load()
    ops = [dict(op="create_class", name="KingSafety", parent="Pattern", description="king attacks", reason="many king lessons"),
           dict(op="move_entry", id="PT04", to_class="KingSafety", reason="back rank is about the king"),
           dict(op="rename_class", name="Overload", to="OverloadedDefender", reason="clearer"),
           dict(op="split_class", name="Plan", new=dict(name="EndgamePlan"), entries=["P08", "P11"], reason="endgame plans differ"),
           dict(op="add_field", name="Plan", field="time_horizon", default="5 moves", reason="plans need a horizon"),
           dict(op="move_class", name="OverloadedDefender", parent="KingSafety", reason="overloads hit the king"),
           dict(op="create_class", name="Empty", parent="Concept", reason="test"),
           dict(op="delete_class", name="Empty", reason="not needed")]
    new, lines, problems = refactor.apply(mem, ops)
    assert problems == [] and len(lines) == 8
    assert memory.find(new, "PT05")["class"] == "OverloadedDefender" and memory.find(new, "PT04")["class"] == "KingSafety"
    assert memory.find(new, "P08")["class"] == "EndgamePlan" and memory.resolve(new, memory.find(new, "P08"))["time_horizon"] == "5 moves"
    assert "Empty" not in new["classes"] and "Overload" not in new["classes"]

def test_merge_moves_entries_and_children():
    new, _, problems = refactor.apply(memory.load(), [dict(op="merge_classes", name="DoubleAttack", into="Pattern", reason="flatter")])
    assert problems == [] and new["classes"]["KnightFork"]["parent"] == "Pattern" and memory.find(new, "PT02")["class"] == "Pattern"

@pytest.mark.parametrize("ops, why", [
    ([dict(op="move_class", name="Pattern", parent="KnightFork", reason="x")], "cycle"),
    ([dict(op="create_class", name="Deep", parent="KnightFork", reason="x")], "levels deep"),
    ([dict(op="rename_class", name="Plan", to="Pattern", reason="x")], "cannot rename"),
    ([dict(op="delete_class", name="Pin", reason="x")], "still has children or entries"),
    ([dict(op="move_entry", id="P01", to_class="Pin")], "needs a reason"),
    ([dict(op="explode", reason="x")], "unknown op"),
])
def test_bad_refactors_are_refused(ops, why):
    _, _, problems = refactor.apply(memory.load(), ops)
    assert any(why in p for p in problems), problems

def reply(ops):
    return "<refactor>\n" + yaml.safe_dump(ops) + "</refactor>"

def test_run_keeps_a_good_refactor(folders, monkeypatch):
    knowledge, games, _ = folders
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: reply(
        [dict(op="rename_class", name="Overload", to="OverloadedDefender", reason="clearer name")]))
    out = refactor.run(5, str(knowledge))
    m = memory.load(str(knowledge))
    assert out["status"] == "kept" and "OverloadedDefender" in m["classes"] and m["schema_version"] == 2
    assert (games / "knowledge_before_refactor_5" / "memory.yaml").exists()

def test_run_rolls_back_when_recall_drops(folders, monkeypatch):
    knowledge, _, _ = folders
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: reply(
        [dict(op="move_entry", id="P08", to_class="Pin", reason="test")]))
    recalls = iter([0.9, 0.5])
    monkeypatch.setattr(refactor, "recall", lambda mem, policy: next(recalls))
    out = refactor.run(5, str(knowledge))
    assert out["status"] == "rolled_back" and memory.find(memory.load(str(knowledge)), "P08")["class"] == "Plan"

def test_run_rolls_back_a_contract_break(folders, monkeypatch):
    knowledge, _, _ = folders
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: reply(
        [dict(op="move_class", name="Pattern", parent="KnightFork", reason="loop")]))
    assert refactor.run(5, str(knowledge))["status"] == "rolled_back"
    assert memory.load(str(knowledge))["classes"]["Pattern"]["parent"] == "Concept"
