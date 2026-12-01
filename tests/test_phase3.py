"""Phase 3 (from game 11): relative pins and loose pieces in the tags, the reserved slot for a fully matching entry,
the never-cited factor, positions with no clear best move not counted, the index freeze, rule-level changes after a
reveal, the material line, and the automatic switch-off of the safety check."""
import chess, pytest
import assess, drills, examples, features, gameboard, learn, match, memory, metrics, retrieval, series, transfer, tuning
from fakes import FakeClaude

PIN = "r1b2rk1/qp2b1pp/8/8/N2N4/4Q3/8/4K3 w - - 0 19"   # the knight on d4 shields the queen on e3 from the queen on a7

def test_a_piece_shielding_its_queen_is_tagged_as_pinned():
    board = chess.Board(PIN)
    assert features.shields_queen(board, chess.WHITE) == {chess.D4} and "my_piece_pinned" in features.tags(board, chess.WHITE)
    assert "enemy_piece_pinned" in features.tags(board, chess.BLACK)
    defended = chess.Board(PIN.replace("4K3", "3RK3").replace("4Q3", "3Q4"))        # Qd3 guarded by Rd1, no line to it
    assert features.shields_queen(defended, chess.WHITE) == set()
    queen_guarded = chess.Board("r1b2rk1/qp2b1pp/8/8/N2N4/4Q3/8/4RK2 w - - 0 19")    # queen against a GUARDED queen: a trade offer
    assert features.shields_queen(queen_guarded, chess.WHITE) == set()
    bishop = chess.Board("6k1/8/1b6/8/3N4/4Q3/8/4RK2 w - - 0 19")                    # a bishop pins even to a guarded queen
    assert features.shields_queen(bishop, chess.WHITE) == {chess.D4}
    assert features.shields_queen(chess.Board(), chess.WHITE) == set() and "my_piece_pinned" not in features.tags(chess.Board(), chess.WHITE)

def test_a_loose_piece_a_pawn_can_hit_in_one_step_is_tagged_undefended():
    board = chess.Board(PIN)                                                         # ...b5 would hit the knight on a4, which nothing guards
    assert features.pawn_can_hit(board, chess.WHITE) == {chess.A4} and "piece_undefended" in features.tags(board, chess.WHITE)
    guarded = chess.Board("6k1/1p6/8/8/N7/1P6/8/6K1 w - - 0 19")                     # the same knight guarded by a pawn
    assert features.pawn_can_hit(guarded, chess.WHITE) == set() and "piece_undefended" not in features.tags(guarded, chess.WHITE)
    double = chess.Board("6k1/1p6/8/N7/8/8/8/6K1 w - - 0 19")                        # ...b6 hits a5
    assert features.pawn_can_hit(double, chess.WHITE) == {chess.A5}
    blocked = chess.Board("6k1/1p6/1P6/N7/8/8/8/6K1 w - - 0 19")                     # the pawn cannot step
    assert features.pawn_can_hit(blocked, chess.WHITE) == set()

def leaf(i, cls, cost, required=None):
    return dict(id=i, class_chain=["Concept", cls], cost_tokens=cost, phase=["middlegame"], index=dict(tags_required=required or []))

def test_a_fully_matching_entry_gets_the_reserved_slot_and_misses_are_logged_with_their_rank():
    policy = retrieval.load_policy()
    ranked = [(9.0, leaf("P1", "Plan", 100, ["a", "zz"]), []), (8.0, leaf("P2", "Plan", 100, ["a"]), []), (3.0, leaf("PT1", "Pattern", 100, ["a", "b"]), []),
              (2.0, leaf("PT2", "Pattern", 100, ["b"]), [])]
    sig = dict(phase="middlegame", tags=["a", "b"])
    plain = dict(policy, budgets=dict(middlegame=200), core_slot=0, match_slots=0)
    packed, used = retrieval.pack(ranked, sig, plain)
    assert [l["id"] for l in packed] == ["P1", "P2"] and used == 200                  # by score and group order alone
    assert retrieval.full_matches(ranked, sig) == [(2, ranked[1][1]), (3, ranked[2][1]), (4, ranked[3][1])]   # P1 needs zz: only partly
    assert retrieval.missed_matches(ranked, packed, sig) == [dict(id="PT1", rank=3), dict(id="PT2", rank=4)]
    one, used = retrieval.pack(ranked, sig, dict(plain, match_slots=1))
    assert [l["id"] for l in one] == ["P1", "PT1"] and used == 200                    # the most specific full match (two required tags) gets the place
    lower = [(9.0, leaf("P1", "Plan", 100, ["a", "zz"]), []), (8.0, leaf("P2", "Plan", 100, ["zz"]), []), (3.0, leaf("PT1", "Pattern", 100, ["a", "b"]), [])]
    assert [l["id"] for l in retrieval.pack(lower, sig, plain)[0]] == ["P1", "P2"]
    kept, used = retrieval.pack(lower, sig, dict(plain, match_slots=1))
    assert [l["id"] for l in kept] == ["P1", "PT1"] and used == 200                   # PT1 is paid first, so the weakest other entry gives way
    assert retrieval.missed_matches(lower, kept, sig) == []
    result = dict(packed=kept, tokens=used, top=[], from_cache=False, crowded=[], missed_matches=[dict(id="PT9", rank=14)])
    assert "full tag match but not shown: PT9 (rank 14)" in retrieval.log_lines(result, dict(phase="middlegame", material_signature="x", tags=[]))[-1]
    assert retrieval.tuned(policy)["match_slots"] == 2 and tuning.problem("match_slots", None, 3) and not tuning.problem("match_slots", None, 2)

def test_an_entry_retrieved_often_and_never_cited_scores_lower():
    mem = memory.load()
    r = retrieval.Retriever(mem)
    sig = features.signature(chess.Board("r1bq1rk1/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 20"))
    entry = next(l for l in r.leaves if l["id"] == "P02")
    fresh = retrieval.score(entry, sig, r.policy)[0]
    entry["stats"].update(retrieved=8, cited=1)
    used = retrieval.score(entry, sig, r.policy)[0]                                    # cited once: no penalty (only the novelty term fell)
    entry["stats"].update(retrieved=8, cited=0)
    idle = retrieval.score(entry, sig, r.policy)[0]
    assert idle == pytest.approx(used * 0.5, abs=0.01) and idle < fresh
    core = next(l for l in r.leaves if l["id"] == "I01")
    core["stats"].update(retrieved=50, cited=0)
    assert retrieval.score(core, sig, r.policy)[0] == retrieval.score(core, sig, dict(r.policy, never_cited_factor=1.0))[0]   # never the core
    assert tuning.problem("never_cited_factor", None, 0.05) and not tuning.problem("never_cited_factor", None, 1.0)

def test_a_position_with_no_clear_best_move_does_not_count_for_or_against_the_gate(monkeypatch):
    monkeypatch.setattr(transfer, "counted", REAL_COUNTED)
    flat = f"{transfer.NOT_COUNTED}: the engine's top 5 are within 1.2 win%"
    row = lambda n, kind, passed, unfair=None: dict(n=n, kind=kind, passed=passed, cause=None if passed else "no_lesson", unfair=unfair)
    rows = [row(1, "recall", True), row(2, "recall", False), row(3, "transfer", False, flat), row(4, "transfer", False, flat), row(5, "transfer", True)]
    s = transfer.score(rows)
    assert (s["tested"], s["passed"], s["passed_gate"], s["not_counted"]) == (3, 2, True, [3, 4])   # 2 of 3, not 2 of 5
    assert s["recall"] == "1/2" and s["transfer"] == "1/1" and s["causes"] == {"no_lesson": 1} and s["unfair"] == [3, 4]
    lucky = [row(1, "recall", False), row(2, "transfer", True, flat), row(3, "transfer", True, flat)]
    assert transfer.score(lucky)["passed_gate"] is False and transfer.score(lucky)["tested"] == 1   # nor can they pass a drill
    decided = [row(1, "recall", True), row(2, "transfer", False, "decided position: win% 3 even with the best move")]
    assert transfer.score(decided)["tested"] == 2 and transfer.score(decided)["not_counted"] == []   # only "no clear best move" is left out
    assert transfer.PASS_ABOVE == 0.5                                                 # the pass mark itself is unchanged

REAL_COUNTED = transfer.counted   # the real rule (conftest replaces it for the other tests)

def failure(cause, cover):
    return dict(n=1, kind="recall", source="puzzle", fen="r1bq1rk1/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 20", phase="middlegame",
                tags=["locked_center"], move="Kh1", rank=None, win=40.0, best_move="Bg5", best_win=59.0, reason="r", verdict="wrong", passed=False,
                cause=cause, what_was_wrong="w", correct_idea="c", covering_entry=cover, retrieved=["I01"], cited=[], top3=[], claim_results=[])

def test_an_index_reworded_twice_without_effect_is_frozen(tmp_path, monkeypatch):
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    mem = memory.load()
    memory.find(mem, "P02")["stats"]["retrieval_misses"] = transfer.INDEX_FREEZE
    memory.save(mem, change="test: two misses")
    before = memory.find(memory.load(), "P02")["index"]
    assert transfer.index_frozen(memory.find(memory.load(), "P02")) and not transfer.index_frozen(memory.find(memory.load(), "P03"))
    fake = FakeClaude(fix="unused")
    monkeypatch.setattr(match, "ask_claude", fake)
    drill = dict(game=5, move=20, changes=[])
    lines, changed, wrong = transfer.fix(drill, 1, [failure("not_retrieved", "P02")])
    assert fake.fixed == [] and changed == [] and "index of P02 frozen after 2 rewords: a ranking problem" in lines[0]   # no learning call at all
    assert memory.find(memory.load(), "P02")["index"] == before
    reword = [dict(op="reword", item="T1", id="P02", fields=dict(index=dict(tags_required=["open_file"])))]
    assert any("its index is frozen" in p for p in transfer.fix_problems([], reword, [], frozen={"P02"}))
    assert not any("frozen" in p for p in transfer.fix_problems([], reword, [], frozen=set()))
    done = assess.handle(drill, [dict(type="knowledge", op="reword", id="P02", reason="r", fields=dict(index=dict(tags_required=["open_file"])))],
                         games_dir=str(tmp_path))
    assert done[0]["outcome"] == "rejected" and "frozen" in done[0]["detail"] and memory.find(memory.load(), "P02")["index"] == before

def test_a_revealed_lesson_must_leave_a_rule_level_change():
    fen = "r1bq1rk1/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 20"
    example = dict(op="add_example", id="O01", example=dict(fen=fen, note="n"))
    rule = dict(op="reword", id="O01", fields=dict(how_to_use="before moving, list the pins"))
    for how, needs_rule in (("revealed", True), ("found on try 3", True), ("found on try 2", False)):
        lesson = [dict(fen=fen, how=how)]
        only_examples = drills.learning_problems({}, [example], lesson)
        assert any("must leave a rule-level change" in p for p in only_examples) == needs_rule
        assert drills.learning_problems({}, [example, rule], lesson) == []

def test_the_move_prompt_states_the_material_by_code():
    even = chess.Board()
    assert gameboard.material_line(even, chess.WHITE) == "material by code (pawn = 1): White 39, Black 39 - you are level"
    board = chess.Board("6k1/5ppp/8/8/8/8/5PPP/3Q2K1 b - - 0 30")
    assert gameboard.material_line(board, chess.BLACK) == "material by code (pawn = 1): White 12, Black 3 - you are -9; only White has a queen"
    gb = gameboard.GameBoard(1, chess.WHITE)
    sig = features.signature(even, chess.WHITE)
    assert "material by code (pawn = 1): White 39, Black 39 - you are level" in gb.prompt(even, sig, [])

def test_the_safety_check_is_turned_off_after_three_net_negative_memory_games(tmp_path, monkeypatch):
    game = lambda n, better, worse, **more: dict(dict(game=n, phase=3, control=False, safety_on=True, safety_better=better, safety_worse=worse), **more)
    assert metrics.safety_verdict([game(11, 0, 1), game(12, 0, 2)], 3) is None                      # two games: too early
    assert metrics.safety_verdict([game(11, 1, 0), game(12, 0, 1), game(13, 1, 1)], 3) is None      # level: it stays
    bad = [game(7, 5, 0, phase=2), game(11, 0, 1), game(12, 1, 1), game(13, 0, 1), game(15, 0, 9, control=True)]
    assert "2 worse" not in (metrics.safety_verdict(bad[:3], 3) or "")
    assert metrics.safety_verdict(bad, 3) == ("safety check turned off: in phase 3's first 3 memory games its changes were rated "
                                              "1 better and 3 worse by the review")              # other phases and control games do not count
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    monkeypatch.setattr(match, "SAFETY_CHECK", True)
    monkeypatch.setattr(series, "print", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(metrics, "collect", lambda games_dir=None: bad[:2])
    state = dict(first=1, total=50, games={})
    series.check_safety(state)
    assert match.SAFETY_CHECK is True and not state.get("safety_off")
    monkeypatch.setattr(metrics, "collect", lambda games_dir=None: bad)
    series.check_safety(state)
    assert match.SAFETY_CHECK is False and state["safety_off"].startswith("safety check turned off")
    monkeypatch.setattr(match, "SAFETY_CHECK", True)                                                # a restart: the decision is kept
    monkeypatch.setattr(metrics, "collect", lambda games_dir=None: [])
    series.check_safety(state)
    assert match.SAFETY_CHECK is False

def test_new_games_are_phase_three_and_each_phase_has_its_own_control_comparison():
    assert match.PHASE == 3 and match.PHASES[3].startswith("phase 3: guarded safety check")
    row = lambda n, ph, control, acc: dict(game=n, phase=ph, control=control, outcome="loss", accuracy=acc, mistakes=1, blunders=0,
                                           win_lost_per_move=2.0, eval_correlation=0.5)
    rows = [row(7, 2, False, 90.0), row(10, 2, True, 80.0), row(11, 3, False, 95.0), row(15, 3, True, 85.0)]
    assert metrics.control_comparison(rows)["memory"]["accuracy"] == 95.0 and "phase 3" in metrics.control_comparison(rows)["text"]
    assert metrics.control_comparison(rows, 2)["control"]["accuracy"] == 80.0 and series.is_control(15) and series.is_control(20)


# --- the recall fix: indexes fitted to their positions, who gets a reserved place, what it evicts -----------------------------

def test_an_index_is_fitted_to_the_positions_its_entry_covers():
    freq = dict(n=98, counts=dict(open_file=80, locked_center=40, my_piece_pinned=4, back_rank_weak=20))
    entry = dict(id="P90", index=dict(tags_required=["enemy_overloaded_defender", "locked_center"], tags_boost=["open_file"]))
    line = learn.fit_index(entry, [["locked_center", "open_file"], ["locked_center", "back_rank_weak"]], freq)
    assert entry["index"] == dict(tags_required=["locked_center"], tags_boost=["open_file", "enemy_overloaded_defender"])   # true in both positions
    assert "fitted to its position" in line and "enemy_overloaded_defender not true there" in line
    assert learn.fit_index(entry, [["locked_center", "open_file"]], freq) is None                                   # already true there: untouched
    none = dict(id="P91", index=dict(tags_required=["pawn_storm_toward_my_king"]))
    learn.fit_index(none, [["open_file", "my_piece_pinned", "locked_center"]], freq)
    assert none["index"]["tags_required"] == ["my_piece_pinned"] and none["index"]["tags_boost"] == ["pawn_storm_toward_my_king"]   # the rarest tag, under 10%
    two = dict(id="P92", index=dict(tags_required=["material_up"]))
    learn.fit_index(two, [["open_file", "back_rank_weak", "locked_center"]], freq)
    assert two["index"]["tags_required"] == ["back_rank_weak", "locked_center"]                                     # no rare tag: the two rarest
    line = dict(id="OL9", index=dict(move_prefix=["e4", "e5"]))
    assert learn.fit_index(line, [["open_file"]], freq) is None and "tags_required" not in line["index"]              # an opening line keeps its index
    assert learn.fit_index(dict(id="P93", index=dict(tags_required=["material_up"])), [[]], freq) is None           # a position without tags: left alone
    assert learn.rarest(["open_file", "locked_center"]) == ["locked_center", "open_file"]                           # no logged games: by name, two

def test_the_reserved_places_go_to_the_source_then_the_specific_then_the_new_entry():
    policy = retrieval.load_policy()
    fen = "r1bq1rk1/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 20"
    sig = dict(phase="middlegame", tags=["a", "b", "c"], fen=fen)
    freq = dict(n=98, counts=dict(a=90, b=9, c=9))
    entry = lambda i, required, confidence=0.5, examples=(): dict(leaf(i, "Pattern", 100, required), stats=dict(confidence=confidence), examples=list(examples))
    generic, rare, new = entry("PT1", ["a"]), entry("PT2", ["b"], 0.6), entry("PT3", ["c"], 0.3)
    source = entry("PT4", ["zz"], examples=[dict(fen=fen.replace(" 0 20", " 4 31"))])           # its index does not match, but it was learned here
    ranked = [(9.0, generic, []), (5.0, rare, []), (4.0, new, []), (1.0, source, [])]
    assert retrieval.source_match(source, sig) and not retrieval.source_match(rare, sig) and not retrieval.source_match(source, dict(sig, fen=None))
    assert retrieval.specificity(rare, freq) > retrieval.specificity(generic, freq)
    assert [l["id"] for _, l in retrieval.slot_candidates(ranked, sig, None, freq)] == ["PT4", "PT3", "PT2", "PT1"]   # source, then rare tags (lower confidence first), then generic
    tight = dict(policy, budgets=dict(middlegame=200), core_slot=0)
    assert [l["id"] for l in retrieval.pack(ranked, sig, dict(tight, match_slots=0), freq)[0]] == ["PT1", "PT2"]      # by score alone
    assert [l["id"] for l in retrieval.pack(ranked, sig, dict(tight, match_slots=2), freq)[0]] == ["PT3", "PT4"]      # both places reserved
    assert [l["id"] for l in retrieval.reserved(ranked, sig, dict(tight, match_slots=1), freq)] == ["PT4"]
    similar = dict(examples.describe(fen), fen="r1bq1rk1/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 b - - 0 20")     # described as the same kind of position
    assert retrieval.source_match(entry("PT5", ["zz"], examples=[similar]), sig) == "similar" and retrieval.source_match(source, sig) == "exact"                                    # a stored example at least 0.8 like it
    far = dict(similar, tags=["queens_off", "rook_endgame"], material="KR-KR", pawns="P:a2|p:a7")
    assert not retrieval.source_match(entry("PT6", ["zz"], examples=[far]), sig)

def test_a_retrieval_says_who_got_the_reserved_places_and_who_gave_way(tmp_path, monkeypatch):
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    board = chess.Board("r1bq1rk1/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 20")
    sig = features.signature(board)
    assert sig["fen"] == board.fen() and retrieval.tag_frequency() == dict(n=0, counts={})
    policy = dict(retrieval.tuned(retrieval.load_policy()), budgets=dict(middlegame=300), cache=dict(enabled=False))
    result = retrieval.Retriever(policy=policy).retrieve(sig)
    plain = retrieval.Retriever(policy=dict(policy, match_slots=0)).retrieve(sig)
    assert len(result["slot"]) <= 2 and plain["slot"] == [] and plain["evicted"] == []
    assert set(result["evicted"]) == {l["id"] for l in plain["packed"]} - {l["id"] for l in result["packed"]}
    shown = dict(result, slot=["P46", "P20"], evicted=["P04"])
    assert "reserved place: P46, P20 (instead of P04)" in retrieval.log_lines(shown, sig)[-1]
    (tmp_path / "game_1.pgn").write_text('[Event "x"]\n\n1. e4 e5 2. Nf3 Nc6 *\n')
    freq = retrieval.tag_frequency()
    assert freq["n"] == 4 and freq["counts"]["undeveloped_minors"] == 4 and 0 < retrieval.frequency("locked_center", freq) < retrieval.frequency("undeveloped_minors", freq) < 1

def test_recall_coverage_counts_the_covering_entry_in_the_prompt():
    row = lambda kind, cover, shown, passed: dict(n=1, kind=kind, covering_entry=cover, retrieved=shown, passed=passed, cause="not_applied")
    rows = [row("recall", "P46", ["I01", "P46"], False), row("recall", "O01", ["I01"], False), row("recall", "P20", ["P20"], True),
            row("recall", None, ["I01"], False), row("transfer", "P09", ["I01"], False)]
    assert transfer.retrieval_quality(rows)["recall_cover"] == "2/3" and transfer.retrieval_quality(rows)["coverage"] == "1/3"

def test_a_reserved_place_never_pushes_out_a_core_entry_and_a_cached_prompt_still_finds_its_source():
    policy = retrieval.load_policy()
    sig = dict(phase="middlegame", tags=["a"], fen=None)
    core = dict(leaf("I01", "Invariant", 150), stats=dict(confidence=0.9))
    other = dict(leaf("I04", "Invariant", 100), stats=dict(confidence=0.9))
    lessons = [dict(leaf(f"PT{k}", "Pattern", 100, ["a"]), stats=dict(confidence=0.5)) for k in (1, 2)]
    ranked = [(9.0, core, []), (8.0, other, [])] + [(3.0 - k, l, []) for k, l in enumerate(lessons)]
    tight = dict(policy, budgets=dict(middlegame=300), core_slot=0)          # I01 is too big for its slot: it is paid from the budget
    assert [l["id"] for l in retrieval.pack(ranked, sig, dict(tight, match_slots=0))[0]] == ["I01", "I04"]
    packed, used, kept = retrieval.pack_with_slot(ranked, sig, dict(tight, match_slots=2))
    assert [l["id"] for l in packed] == ["I01", "PT1"] and used == 250 and [l["id"] for l in kept] == ["PT1"]   # I04 gives way, never I01
    assert [l["id"] for _, l in retrieval.slot_candidates(ranked, sig)] == ["PT1", "PT2"]                        # an Invariant takes no place
    # the cache keeps last move's plans and patterns; an entry learned from the new position still comes in
    fen = "r1bq1rk1/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 20"
    mem = memory.load()
    p02 = memory.find(mem, "P02")
    p02["index"], p02["examples"] = dict(tags_required=["queen_endgame"]), [dict(fen=fen, note="learned here")]
    live = dict(retrieval.tuned(policy), cache=dict(enabled=True, max_vector_change=4), match_slots=2)
    r = retrieval.Retriever(mem=mem, policy=live)
    first = r.retrieve(dict(features.signature(chess.Board(fen)), fen=None))
    assert "P02" not in [l["id"] for l in first["packed"]]                    # its index does not match and the position is not given
    again = r.retrieve(features.signature(chess.Board(fen)))
    assert again["from_cache"] and again["slot_source"] == {"P02": "exact"} and "P02" in again["slot"] and "P02" in [l["id"] for l in again["packed"]]
