import copy, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # so "import memory" finds the repo files
import chess, pytest
import memory, memory_tool

@pytest.fixture
def seed():
    return memory.load()

def test_seed_is_valid_and_general(seed):
    assert memory.problems(seed) == []
    assert len(seed["invariants"]) <= 8 and 2 <= len(seed["opportunities"]) <= 4
    assert not [e for e in memory.entries(seed) if e["class"] == "OpeningLine"]   # no opening lines: Claude builds its own
    assert all(e["examples"] == [] for e in memory.entries(seed))                 # nothing game-specific
    assert set(seed["imbalances"]) == set(memory.IMBALANCES)

def test_endgame_reference_fens_are_legal(seed):
    refs = [e for e in memory.entries(seed) if e["class"] == "EndgameRef"]
    assert len(refs) >= 8
    for e in refs:
        board = chess.Board(e["fen"])
        assert board.is_valid() and not board.is_game_over(), e["id"]

def test_flattening_inherits_down_the_chain(seed):
    leaf = memory.resolve(seed, memory.find(seed, "PT01"))
    assert leaf["class_chain"] == ["Concept", "Pattern", "DoubleAttack", "KnightFork"]
    assert leaf["kind"] == "tactic" and leaf["priority"] == "advise" and leaf["cost_tokens"] > 0
    assert memory.resolve(seed, memory.find(seed, "I01"))["priority"] == "veto"
    assert memory.resolve(seed, memory.find(seed, "OP01"))["priority"] == "direct"   # OpeningPrinciple inherits Plan's

def test_leaves_by_phase(seed):
    opening = {e["id"] for e in memory.leaves(seed, "opening")}
    assert "OP01" in opening and "E01" not in opening

@pytest.mark.parametrize("break_it, why", [
    (lambda m: m["invariants"][0].pop("applies_when"), "missing applies_when"),
    (lambda m: m["invariants"][0].update(applies_when="my king on g1"), "exact squares"),
    (lambda m: m["middlegame"][0].update(**{"class": "Nope"}), "unknown class"),
    (lambda m: m["middlegame"][0].update(phase=["late"]), "phase must be"),
    (lambda m: m["middlegame"].append(copy.deepcopy(m["middlegame"][0])), "duplicate id"),
    (lambda m: memory.find(m, "PT01").update(how_to_use="just do it"), "exploit and defend"),
    (lambda m: m["invariants"][0]["index"].update(weights=1), "index keys"),
    (lambda m: m["classes"]["KnightFork"].update(parent="Ghost"), "unknown class"),
    (lambda m: m["classes"]["Pattern"].update(parent="KnightFork"), "cycle"),
    (lambda m: m["classes"].update(TooDeep={"parent": "KnightFork"}), "levels deep"),
    (lambda m: m["opportunities"].extend(copy.deepcopy(m["opportunities"][0]) | {"id": f"OX{n}"} for n in range(3)), "max 4"),
    (lambda m: m["imbalances"].pop("space"), "no definition"),
])
def test_contract_violations_fail_loudly(seed, break_it, why):
    m = copy.deepcopy(seed)
    break_it(m)
    with pytest.raises(memory.KnowledgeError) as err:
        memory.validate(m)
    assert why in str(err.value)

def test_save_load_round_trip_and_changelog(seed, tmp_path):
    memory.save(seed, tmp_path, change="test change")
    back = memory.load(tmp_path)
    assert back["changelog"][-1]["change"] == "test change"
    assert [e["id"] for e in memory.entries(back)] == [e["id"] for e in memory.entries(seed)]

def test_save_refuses_a_broken_memory(seed, tmp_path):
    seed["invariants"][0]["phase"] = []
    with pytest.raises(memory.KnowledgeError):
        memory.save(seed, tmp_path)
    assert not (tmp_path / "memory.yaml").exists()

def test_tool_tree_diff_rollback_validate(seed, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    memory.save(seed, a)
    changed = copy.deepcopy(seed)
    memory.find(changed, "P01")["how_to_use"] = "push the pawns at the enemy king faster"
    changed["middlegame"] = [e for e in changed["middlegame"] if e["id"] != "P03"]
    memory.save(changed, b)
    assert "KnightFork" in "\n".join(memory_tool.tree(seed))
    lines = memory_tool.diff(str(a), str(b))
    assert "~ P01: how_to_use" in lines and any(l.startswith("- P03") for l in lines)
    assert memory_tool.main(["validate", str(a)]).startswith("OK")
    aside = memory_tool.rollback(str(a), str(b))
    assert os.path.isdir(aside) and memory.find(memory.load(str(b)), "P03")   # b is now a's content again
