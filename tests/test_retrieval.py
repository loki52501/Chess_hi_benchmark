import copy, os, random, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # so "import retrieval" finds the repo files
import chess, pytest
import features, memory, retrieval

@pytest.fixture
def mem():
    return memory.load()

@pytest.fixture
def policy():
    return retrieval.load_policy()

def test_every_index_tag_exists_in_features(mem):
    used = {t for e in memory.entries(mem) for key in ("tags_required", "tags_boost") for t in (e["index"].get(key) or [])}
    assert used - set(features.TAGS) == set()

def tags(fen, me=chess.WHITE, moves=()):
    board = chess.Board(fen)
    for san in moves:
        board.push_san(san)
    return set(features.tags(board, me))

@pytest.mark.parametrize("fen, me, expected", [
    ("r3k2r/pp3ppp/8/8/1b6/q7/PPP5/2KR4 w kq - 0 20", chess.WHITE, {"open_file_to_my_king", "king_exposed", "material_down", "my_piece_pinned"}),
    ("2kr3r/ppp2ppp/8/8/8/8/5PPP/R4RK1 w - - 0 20", chess.WHITE, {"opposite_castling", "open_file"}),
    ("6k1/5p2/8/8/6pp/8/5PPP/6K1 w - - 0 30", chess.WHITE, {"pawn_storm_toward_my_king", "queens_off", "pawn_endgame"}),
    ("6k1/8/8/8/3n4/8/8/R3K3 b - - 0 40", chess.WHITE, {"knight_forkable_majors", "material_up"}),
    ("8/5pk1/6p1/3P4/8/p5P1/5PK1/R7 w - - 0 40", chess.WHITE, {"enemy_passer_6th", "my_passed_pawn", "rook_endgame"}),
    ("4k3/3n4/8/1B6/8/8/8/4K3 w - - 0 30", chess.WHITE, {"enemy_piece_pinned", "minor_piece_endgame"}),
    ("6k1/5ppp/8/8/8/8/8/R5K1 w - - 0 30", chess.BLACK, {"back_rank_weak", "material_down"}),
    ("4k3/8/8/3p4/8/8/8/4K3 w - - 0 30", chess.WHITE, {"isolated_pawn_enemy", "pawn_endgame"}),   # only 1 pawn down: not material_down
])
def test_tags_on_positions(fen, me, expected):
    found = tags(fen, me)
    assert expected <= found, expected - found
    assert found <= set(features.TAGS)

def test_history_tags():
    assert "early_queen_moves" in tags(chess.STARTING_FEN, chess.WHITE, ["e4", "e5", "Qh5", "Nc6", "Qf3", "Nf6"])
    assert "undeveloped_minors" in tags(chess.STARTING_FEN)
    # Black's last move ...Nf6-g4 leaves the knight undefended (it was defended by the e7 pawn? no: by g7/e7) -> loosened
    board = chess.Board()
    for san in ["e4", "Nf6", "Nc3", "Ng4"]:
        board.push_san(san)
    assert "last_move_loosened" in features.tags(board, chess.WHITE)

def test_material_signature_and_hints():
    board = chess.Board("8/5pk1/6p1/3P4/8/p5P1/5PK1/R7 w - - 0 40")
    sig = features.signature(board)
    assert sig["material_signature"] == "KRP-KP" and sig["phase"] == "endgame"
    assert sig["imbalance_hints"]["material"] == 2 and set(sig["imbalance_hints"]) <= set(memory.IMBALANCES)
    assert features.signature_matches("KP-KRP", ["KRP-KP"])

def test_filter_score_and_order(mem, policy):
    board = chess.Board("8/5pk1/6p1/3P4/8/p5P1/5PK1/R7 w - - 0 40")   # rook endgame, my passer, enemy passer on the 6th
    r = retrieval.Retriever(copy.deepcopy(mem), policy)
    result = r.retrieve(features.signature(board))
    ids = [l["id"] for l in result["packed"]]
    assert {"P08", "I05", "E06", "P09"} <= set(ids)   # rook-endgame plan, passer invariant, rook behind passer, blockade
    assert all("endgame" in l["phase"] for l in result["packed"])
    groups = [retrieval.group(l, policy["order"]["endgame"]) for l in result["packed"]]
    order = policy["order"]["endgame"]
    assert groups == sorted(groups, key=order.index)   # packed in the phase's group order
    assert result["tokens"] <= policy["budgets"]["endgame"]

def test_stage_one_rules(mem):
    leaf = memory.resolve(mem, memory.find(mem, "P01"))   # requires opposite_castling
    sig = dict(phase="middlegame", tags=["opposite_castling"], move_prefix=[], material_signature="KQRRBBNNP-KQRRBBNNP",
               imbalance_hints={})
    assert retrieval.passes_filter(leaf, sig)
    assert not retrieval.passes_filter(leaf, dict(sig, tags=["open_file"]))
    assert not retrieval.passes_filter(leaf, dict(sig, phase="endgame"))
    always = memory.resolve(mem, memory.find(mem, "I02"))     # no requirement: always passes in its phases
    assert retrieval.passes_filter(always, dict(sig, tags=[]))
    lucena = memory.resolve(mem, memory.find(mem, "E01"))
    assert retrieval.passes_filter(lucena, dict(sig, phase="endgame", tags=[], material_signature="KR-KRP"))

def test_opening_line_by_move_prefix(mem):
    mem["opening"].append(dict(id="OL01", **{"class": "OpeningLine"}, name="my Italian", phase=["opening"],
                               applies_when="the game started with the king's pawn and the Italian bishop",
                               how_to_use="follow the line while the opponent stays in it", moves=["e4", "e5", "Nf3", "Nc6", "Bc4"],
                               index={"move_prefix": ["e4", "e5", "Nf3", "Nc6", "Bc4"]}))
    leaf = memory.resolve(memory.normalize(mem), memory.find(mem, "OL01"))
    sig = dict(phase="opening", tags=[], move_prefix=["e4", "e5", "Nf3"], material_signature="x-x", imbalance_hints={})
    assert retrieval.passes_filter(leaf, sig)
    assert not retrieval.passes_filter(leaf, dict(sig, move_prefix=["d4", "d5"]))

def test_similarity():
    assert retrieval.similarity({"material": 2}, {"material": 2}) == 1.0
    assert retrieval.similarity({"material": 2}, {"material": -2}) == 0.0
    assert retrieval.similarity({}, {"material": 1}) == 0.0

def test_budget_is_respected_when_the_budget_is_tiny(mem, policy):
    policy = dict(policy, budgets={"opening": 130, "middlegame": 130, "endgame": 130})
    result = retrieval.Retriever(copy.deepcopy(mem), policy).retrieve(features.signature(chess.Board()))
    assert result["tokens"] <= 130 and len(result["packed"]) >= 1

def test_cache_reuses_but_reruns_invariants(mem, policy):
    r = retrieval.Retriever(copy.deepcopy(mem), policy)
    board = chess.Board("2kr3r/ppp2ppp/8/8/8/8/5PPP/R4RK1 w - - 0 20")
    first = r.retrieve(features.signature(board))
    second = r.retrieve(features.signature(board))
    assert not first["from_cache"] and second["from_cache"]
    assert {l["id"] for l in second["packed"]} == {l["id"] for l in first["packed"]}

def random_game(plies=120, seed=7):   # a 60-move game of random legal moves (no engine needed)
    rng, board = random.Random(seed), chess.Board()
    positions = []
    while not board.is_game_over() and len(board.move_stack) < plies:
        positions.append(board.copy())
        board.push(rng.choice(sorted(board.legal_moves, key=str)))
    return positions

def test_token_budget_over_a_60_move_game(mem, policy):
    r = retrieval.Retriever(copy.deepcopy(mem), policy)
    seen = set()
    for board in random_game():
        sig = features.signature(board)
        result = r.retrieve(sig)
        seen.add(sig["phase"])
        assert result["tokens"] <= policy["budgets"][sig["phase"]], (len(board.move_stack), sig["phase"], result["tokens"])
        assert "packed" in " ".join(retrieval.log_lines(result, sig))
    assert {"opening", "middlegame"} <= seen

# --- retrieval quality: the core slot, tuned weights, crowding ----------------------------------------------------------------

def test_core_entries_use_their_own_slot_not_the_phase_budget(mem, policy):
    import tuning
    board = chess.Board("r1bq1rk1/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 20")
    sig = features.signature(board)
    ranked = retrieval.rank(memory.leaves(mem), sig, policy)
    core = [l for _, l, _ in ranked if l["id"] in retrieval.CORE]
    assert {l["id"] for l in core} == {"I01"} and retrieval.CORE == ("I01", "I08", "P144")      # the seed has no I08; I02 competes like any entry
    tight = dict(policy, budgets=dict(policy["budgets"], middlegame=200))
    without, used_without = retrieval.pack(ranked, sig, dict(tight, core_slot=0))
    with_slot, used = retrieval.pack(ranked, sig, dict(tight, core_slot=300))
    assert "I01" in {l["id"] for l in with_slot} and used <= 200                        # the core entry is there and costs the budget nothing
    assert len(with_slot) >= len(without) and used_without <= 200
    small, _ = retrieval.pack(ranked, sig, dict(tight, core_slot=70))                   # a slot for one: the other competes for the budget
    assert sum(l["id"] in retrieval.CORE for l in small) >= 1
    assert retrieval.tuned(policy)["core_slot"] == tuning.DEFAULTS["core_slot"] == 300 and tuning.problem("core_slot", None, 700)

def test_scoring_weights_come_from_tuning_and_stay_in_bounds(mem):
    import tuning
    base = retrieval.load_policy()
    assert retrieval.tuned(base)["weights"] == base["weights"]                          # nothing tuned: retrieval.yaml's values
    assert tuning.apply("weights", "tags", 4.5, "tag matches should win", "5/20", [0.3])[0]
    assert tuning.apply("weights", "novelty", 0, "no novelty bonus", "5/20", [0.3])[0]
    for bad in (5.5, -0.1, "high", True):
        assert tuning.apply("weights", "tags", bad, "x", "5/20", [])[0] is False
    r = retrieval.Retriever(mem)
    assert r.policy["weights"]["tags"] == 4.5 and r.policy["weights"]["novelty"] == 0.0 and r.policy["weights"]["priority"] == base["weights"]["priority"]
    leaf = next(l for l in r.leaves if l["id"] == "P02")
    sig = features.signature(chess.Board("r1bq1rk1/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 20"))
    assert retrieval.score(leaf, sig, r.policy)[0] > retrieval.score(leaf, sig, base)[0]   # the tuned weight is what scores

def test_crowding_names_entries_cut_while_a_lower_scoring_one_of_another_group_fit(policy):
    leaf = lambda i, cls, cost: dict(id=i, class_chain=["Concept", cls], cost_tokens=cost, phase=["middlegame"])
    ranked = [(9.0, leaf("PT1", "Pattern", 80), []), (5.0, leaf("P1", "Plan", 100), []), (4.0, leaf("P2", "Plan", 100), []), (1.0, leaf("PT2", "Pattern", 80), [])]
    sig, tight = dict(phase="middlegame"), dict(policy, budgets=dict(middlegame=200), core_slot=0)
    packed, used = retrieval.pack(ranked, sig, tight)
    assert [l["id"] for l in packed] == ["P1", "P2"] and used == 200                    # plans are packed before patterns
    assert retrieval.crowded(ranked, packed, policy["order"]["middlegame"]) == ["PT1"]  # the 9.0 pattern lost to 5.0 and 4.0 plans; PT2 did not
    roomy, _ = retrieval.pack(ranked, sig, dict(tight, budgets=dict(middlegame=400)))
    assert retrieval.crowded(ranked, roomy, policy["order"]["middlegame"]) == []
    r = retrieval.Retriever(memory.load(), tight)
    result = r.retrieve(features.signature(chess.Board("r1bq1rk1/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 20")))
    assert "crowded" in result and any("crowded out" in line or "packed" in line for line in retrieval.log_lines(result, dict(phase="middlegame", material_signature="x", tags=[])))

# --- the core entries in every prompt (CORE_ALWAYS) ---------------------------------------------------------------------

CORE_FENS = [chess.STARTING_FEN, "r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R b KQkq - 3 3",
             "r2q1rk1/pp2bppp/2n1pn2/3p4/3P4/2NBPN2/PP3PPP/R2Q1RK1 w - - 0 11", "8/5pk1/6p1/8/3K4/8/5PPP/8 w - - 0 40",
             "8/8/4k3/8/8/3K4/4P3/8 w - - 0 60", "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 30"]

@pytest.mark.parametrize("fen", CORE_FENS)
def test_core_always_adds_only_the_missing_core_entries(fen, mem, monkeypatch):
    board = chess.Board(fen)
    sig = features.signature(board, board.turn)
    off = retrieval.Retriever(mem=copy.deepcopy(mem)).retrieve(sig)
    monkeypatch.setattr(retrieval, "CORE_ALWAYS", True)
    on = retrieval.Retriever(mem=copy.deepcopy(mem)).retrieve(sig)
    ids_off, ids_on = [l["id"] for l in off["packed"]], [l["id"] for l in on["packed"]]
    leaves = {l["id"]: l for l in memory.leaves(mem)}
    due = [i for i in retrieval.CORE if i in leaves and sig["phase"] in leaves[i]["phase"]]   # a knowledge file may lack one
    assert all(i in ids_on for i in due)                                              # every core entry of the phase is in the prompt
    added = [i for i in due if i not in ids_off]
    assert on["core_added"] == added and ids_on == added + ids_off                     # in front, and nothing else moved or left
    assert on["slot"] == off["slot"] and on["evicted"] == off["evicted"]
    assert on["tokens"] == off["tokens"] + sum(leaves[i]["cost_tokens"] for i in added)
    assert off["core_added"] == []

def test_core_always_reaches_a_core_entry_the_tag_filter_drops(mem, monkeypatch):
    board = chess.Board("8/8/4k3/8/8/3K4/4P3/8 w - - 0 60")   # a bare pawn ending: none of I08's required tags is true
    sig = features.signature(board, board.turn)
    monkeypatch.setattr(retrieval, "CORE", ("I01", "I03"))   # the test knowledge has no I08: take an entry with required tags as core
    leaf = next(l for l in memory.leaves(mem) if l["id"] == "I03")
    leaf["index"] = dict(tags_required=["opposite_castling"]); leaf["phase"] = ["opening", "middlegame", "endgame"]
    mem = copy.deepcopy(mem)
    for e in memory.entries(mem):
        if e["id"] == "I03":
            e["index"] = dict(tags_required=["opposite_castling"]); e["phase"] = ["opening", "middlegame", "endgame"]
    assert not retrieval.passes_filter(leaf, sig)
    assert "I03" not in [l["id"] for l in retrieval.Retriever(mem=copy.deepcopy(mem)).retrieve(sig)["packed"]]
    monkeypatch.setattr(retrieval, "CORE_ALWAYS", True)
    assert "I03" in [l["id"] for l in retrieval.Retriever(mem=copy.deepcopy(mem)).retrieve(sig)["packed"]]
