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
