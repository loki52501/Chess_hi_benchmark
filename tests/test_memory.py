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

# --- an entry is an idea, not a move order ----------------------------------------------------------------------------

@pytest.mark.parametrize("field, value, found", [
    ("how_to_use", "play Nf5 and then take on the outpost", "Nf5"),
    ("applies_when", "at move 14 the knight is still at home", "move 14"),
    ("goal", "win a pawn with 14.Nxc6 bxc6", "14.Nxc6"),
    ("steps", ["guard the outpost", "answer ...Qb6+ with the king step"], "...Qb6"),
    ("check", "can I castle with O-O before the centre opens?", "O-O"),
    ("on_fail", "push the passer and promote with e8=Q", "e8=Q"),
    ("exploit", "open the file with exd6", "exd6"),
    ("defend", "meet the check Bb4+ by blocking", "Bb4+"),
])
def test_rule_fields_reject_moves_and_move_numbers(seed, field, value, found):
    memory.find(seed, "P02")[field] = value
    bad = memory.problems(seed)
    assert len(bad) == 1 and f"entry P02: {field} names concrete moves or move numbers" in bad[0] and found in bad[0]
    assert "put this game's moves in an example" in bad[0]

def test_a_pattern_s_how_to_use_mapping_is_checked_too(seed):
    memory.find(seed, "PT03")["how_to_use"] = dict(exploit="attack the pinned piece with Bg5", defend="unpin before it is attacked again")
    assert any("entry PT03: how_to_use names concrete moves or move numbers (Bg5)" in p for p in memory.problems(seed))

def test_ideas_pass_and_moves_are_allowed_in_examples_and_non_rule_fields(seed):
    e = memory.find(seed, "P02")
    e.update(how_to_use="when a break opens a line on an x-rayed queen, follow up with a forcing capture by the masking piece",
             steps=["1. put rooks behind the break pawn", "2. push it once the b-pawn is guarded", "in 3 moves or fewer"],
             goal="open the a-file and the long diagonal; the Kings stay apart")
    e["examples"] = [dict(game=2, move=14, fen="r3rbk1/pppq2pp/1np1bp2/4p3/P3P1PN/3PBQ1P/1PPN1P2/R3K2R b KQ - 6 14", side="mine",
                          note="14...Nc8 15.Qg3 Ne7 guards f5; after 16.Nf5 the claim opponent_best_reply was verified")]
    e["deviations"] = ["game 2: 9...Bf8 was passive; 9...Bb4+ 10.Bd2 a5 keeps the bishop active"]     # not a rule field
    assert memory.problems(seed) == []
    assert memory.move_order("castle early; trade the Bishops; R and N against two pawns") == []
