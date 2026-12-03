"""Batch C2: the nearest-neighbour lookup over stored example positions."""
import chess, pytest
import examples, features, guard, match, memory, neighbours, retrieval

RC2 = "5rk1/3bbp1p/p3p2Q/3pP3/2pP4/q4N2/P3BPPP/2R3K1 w - - 2 25"
NEAR = "5rk1/3bbp1p/4p2Q/p2pP3/2pP4/q4N2/P3BPPP/2R3K1 w - - 2 25"    # the a-pawn one square on
FAR = "r1bq1rk1/pp2ppbp/2np1np1/8/3NP3/2N1BP2/PPPQ2PP/R3KB1R w KQ - 3 9"

@pytest.fixture(autouse=True)
def folders(monkeypatch, tmp_path):
    (tmp_path / "games" / "drills").mkdir(parents=True)
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path / "games"))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)

def stored(entry="P02", fen=RC2, **fields):
    mem = memory.load()
    memory.find(mem, entry)["examples"].append(dict(dict(fen=fen, game=11, move=25, side="mine", note="the rook stays", played="h4", right="Bd1",
                                                         punishment="after 25. h4 Kh8"), **fields))
    examples.enrich(mem)
    return mem

def test_the_vector_has_four_blocks_and_the_score_says_what_is_shared():
    a, b, c = (examples.describe(f) for f in (RC2, NEAR, FAR))
    x = neighbours.blocks(a)
    assert set(x) == set(neighbours.WEIGHTS) and abs(sum(neighbours.WEIGHTS.values()) - 1) < 1e-9
    assert "Rc1" in x["squares"] and "qa3" in x["squares"] and len(x["squares"]) == len(chess.Board(RC2).piece_map())
    assert "w:file:a" in x["pawns"] and "b:file:c" in x["pawns"] and x["tags"] == frozenset(a["tags"])
    assert neighbours.similarity(a, a) == 1.0 and 0.8 < neighbours.similarity(a, b) < 1.0 and neighbours.similarity(a, c) < neighbours.similarity(a, b)
    assert neighbours.similarity(a, dict(fen="nonsense", tags=[], material="K-K")) == 0.0
    said = neighbours.shared(a, b)
    assert "pieces on the same squares" in said and "material the same" in said and said.startswith("tags ")
    assert f"{len(x['squares']) - 1} of {len(x['squares'])} pieces" in said                 # only the a-pawn moved

def test_the_k_nearest_stored_positions_put_their_entries_forward(monkeypatch):
    mem = stored()
    memory.find(mem, "P03")["examples"].append(dict(fen=FAR, game=2, move=9, side="mine", note="far away"))
    examples.enrich(mem)
    here = examples.describe(NEAR)
    near = neighbours.nearest(memory.entries(mem), here)
    assert len(near) <= neighbours.K and near[0]["id"] == "P02" and near[0]["score"] == neighbours.similarity(here, examples.describe(RC2))
    assert near == sorted(near, key=lambda n: -n["score"]) and all(n["shares"] for n in near)
    assert neighbours.nearest(memory.entries(mem), here, k=1) == near[:1]
    black = examples.describe(NEAR.replace(" w ", " b "))                                    # the other side to move: never compared
    assert all(n["fen"] != RC2 for n in neighbours.nearest(memory.entries(mem), black))
    monkeypatch.setattr(neighbours, "ENABLED", True)
    forward = neighbours.put_forward(near)
    assert forward["P02"] == near[0]["score"] and all(v >= neighbours.threshold(neighbours.FLOOR) for v in forward.values())
    assert neighbours.put_forward([dict(id="P09", score=0.01)]) == {}

def test_thresholds_are_mapped_only_when_the_lookup_is_on(monkeypatch):
    assert neighbours.threshold(0.8) == 0.8
    monkeypatch.setattr(neighbours, "ENABLED", True)
    monkeypatch.setattr(neighbours, "MAPPING", [(0.6, 0.5), (0.7, 0.56), (0.8, 0.7)])
    assert neighbours.threshold(0.8) == 0.7 and neighbours.threshold(0.6) == 0.5 and neighbours.threshold(0.75) == 0.63
    assert neighbours.threshold(0.3) == 0.5 and neighbours.threshold(0.95) == 0.7           # outside the table: its ends
    rows = neighbours.calibrate([(0.9, 0.8), (0.7, 0.75), (0.5, 0.4), (0.3, 0.45)], olds=(0.6, 0.8, 0.95))
    assert rows == [(0.6, 0.75, 0.5, 0.5), (0.8, 0.8, 0.25, 0.25), (0.95, 1.0, 0.0, 0.0)]

def test_retrieval_gives_a_neighbours_entry_a_bonus_and_a_reserved_place(monkeypatch):
    mem = stored()
    board = chess.Board(NEAR)
    sig = features.signature(board)
    before = retrieval.Retriever(mem=mem).retrieve(sig)
    assert before["neighbours"] == []                                                        # off: nothing looked up, nothing changed
    monkeypatch.setattr(neighbours, "ENABLED", True)
    r = retrieval.Retriever(mem=mem)
    result = r.retrieve(sig)
    assert result["neighbours"][0]["id"] == "P02" and "fen" not in result["neighbours"][0] and "P02" in result["slot"]
    assert any(line.startswith("  neighbour P02@g11m25 ") and "pieces on the same squares" in line for line in retrieval.log_lines(result, sig))
    with_bonus = dict(sig, neighbours={"P02": 0.9})
    leaf = next(l for l in r.leaves if l["id"] == "P02")
    assert retrieval.score(leaf, with_bonus, r.policy)[0] == round(retrieval.score(leaf, sig, r.policy)[0] + neighbours.BONUS * 0.9, 3)
    far = retrieval.Retriever(mem=mem).retrieve(features.signature(chess.Board(FAR)))
    assert "P02" not in [n["id"] for n in far["neighbours"] if n["score"] >= neighbours.threshold(neighbours.FLOOR)]

def test_the_veto_and_the_examples_shown_use_the_lookup_when_it_is_on(monkeypatch):
    mem = stored()
    board = chess.Board(NEAR)
    old = guard.refuted(mem, board)
    assert "h4" in old and old["h4"]["score"] == examples.similarity(examples.describe(NEAR), examples.describe(RC2))
    monkeypatch.setattr(neighbours, "ENABLED", True)
    new = guard.refuted(mem, board)
    assert "h4" in new and new["h4"]["score"] == neighbours.similarity(examples.describe(NEAR), examples.describe(RC2))
    shown = examples.similar(mem, board)
    assert shown and shown[0]["id"] == "P02" and shown[0]["score"] == new["h4"]["score"]
    monkeypatch.setattr(neighbours, "MAPPING", [(0.0, 0.999), (1.0, 0.999)])               # a threshold nothing but the same position reaches
    assert guard.refuted(mem, board) == {} and examples.similar(mem, board) == [] and "h4" in guard.refuted(mem, chess.Board(RC2))

def test_the_two_milder_ways_a_neighbour_enters_the_reserved_places(monkeypatch):
    mem = stored()
    sig = features.signature(chess.Board(FAR))
    monkeypatch.setattr(neighbours, "ENABLED", True)
    r = retrieval.Retriever(mem=mem)
    order = r.policy["order"][sig["phase"]]
    plain = retrieval.rank(r.leaves, sig, r.policy)
    free = [l for _, l, _ in plain if l["id"] not in retrieval.CORE and retrieval.group(l, order) and "Invariant" not in l["class_chain"]]
    for l in free[:2]:                                                                   # two plain tag matches ...
        l["index"] = dict(tags_required=[sig["tags"][0]])
        l["stats"]["cited"] = 0
    for l in free[2:]:
        l["index"] = dict(tags_required=["pawn_endgame"])
    full, outsider = [l["id"] for l in free[:2]], free[2]["id"]                          # ... and an entry only a neighbour puts forward
    near = dict(sig, neighbours={outsider: 0.9})
    ranked = retrieval.rank(r.leaves, near, r.policy)
    ids = lambda: [l["id"] for _, l in retrieval.slot_candidates(ranked, near, order)]
    assert ids()[0] == outsider                                                          # full: ahead of every plain tag match
    monkeypatch.setattr(neighbours, "VARIANT", "bonus")
    assert outsider not in ids() and ids() == [l["id"] for _, l in retrieval.slot_candidates(ranked, sig, order)]   # the score bonus only
    monkeypatch.setattr(neighbours, "VARIANT", "fill")
    cited = next(l for _, l, _ in ranked if l["id"] == full[0])
    cited["stats"]["cited"] = 3                                                          # a tag match Claude has used keeps its place
    assert ids().index(full[0]) < ids().index(outsider) < ids().index(full[1])
