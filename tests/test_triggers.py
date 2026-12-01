"""Batch C1: code-checked triggers. The vocabulary, the safe parser, validation against an entry's own examples,
retrieval leaving out an entry whose trigger_code is false, the logs, and the one-time backfill."""
import chess, pytest
import features, guard, learn, match, memory, retrieval, triggers

PIN = "4k3/4r3/8/8/8/8/3B4/4RK2 w - - 0 1"          # White's rook attacks the rook pinned to the king on the e-file
PASSER = "8/8/8/3P4/8/8/k7/4K3 w - - 0 1"           # a passed d-pawn with a free next square
QUIET = "4k3/pppp4/8/8/8/8/PPPP4/4K3 w - - 0 1"

@pytest.fixture(autouse=True)
def folders(monkeypatch, tmp_path):
    (tmp_path / "games").mkdir()
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path / "games"))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)

def test_the_vocabulary_is_the_tags_plus_engine_free_primitives():
    v = triggers.vocabulary()
    assert set(features.TAGS) < set(v) and set(triggers.PRIMITIVES) < set(v) and len(triggers.PRIMITIVES) == 10
    pin = triggers.facts(chess.Board(PIN))
    assert {"capture_of_pinned_piece", "my_heavy_on_enemy_king_file", "enemy_piece_pinned"} <= pin and "my_pinned_piece_attacked" not in pin
    black = triggers.facts(chess.Board(PIN), chess.BLACK)                       # the same board from the other side
    assert {"my_pinned_piece_attacked", "enemy_heavy_on_my_king_file"} <= black and "capture_of_pinned_piece" not in black
    assert "my_passer_can_advance" in triggers.facts(chess.Board(PASSER)) and "my_passer_can_advance" not in triggers.facts(chess.Board(QUIET))
    guarded = chess.Board("8/8/2k5/3P4/8/8/8/4K3 w - - 0 1")                    # the next square is attacked once, defended never
    assert "my_passer_can_advance" not in triggers.facts(guarded)
    lower = chess.Board("4k3/8/8/3q4/4P3/8/8/4K3 w - - 0 1")                    # my pawn attacks the queen
    assert "enemy_piece_attacked_by_lower" in triggers.facts(lower) and "my_piece_attacked_by_lower" in triggers.facts(lower, chess.BLACK)
    check = chess.Board("4k3/8/8/8/8/8/8/R3K3 w - - 0 1")
    assert "can_give_check" in triggers.facts(check) and "in_check" not in triggers.facts(check)
    assert "in_check" in triggers.facts(chess.Board("4k3/8/8/8/8/8/8/4RK2 b - - 0 1"))
    assert triggers.facts_at("not a fen") is None
    sig = features.signature(chess.Board(PIN))
    assert set(sig["tags"]) <= set(sig["predicates"]) and "capture_of_pinned_piece" in sig["predicates"]

def test_the_expression_is_parsed_by_code_and_never_run():
    assert triggers.parse("a and not b or c") == ("or", ("and", "a", ("not", "b")), "c")
    assert triggers.parse("a and (b or c)") == ("and", "a", ("or", "b", "c")) and triggers.parse("NOT a") == ("not", "a")
    true = {"open_file", "queens_off"}
    assert triggers.evaluate("open_file and not material_up", true) is True
    assert triggers.evaluate("open_file and material_up", true) is False
    assert triggers.evaluate("material_up or (queens_off and open_file)", true) is True
    for bad in ("", "open_file and", "(open_file", "open_file)", "open_file queens_off", "and open_file", "open_file && queens_off",
                "__import__('os').system('true')", "open_file or nothing_like_it", 5, "open_file and " * 40 + "queens_off"):
        assert triggers.problems(bad) and triggers.evaluate(bad, true) is None, bad
    assert "do not exist" in triggers.problems("open_file or nothing_like_it")[0]
    assert triggers.applies(dict(trigger_code="material_up"), true) is False and triggers.applies({}, true) is True
    assert triggers.applies(dict(trigger_code="what is this"), true) is True          # an unusable expression never hides an entry

def test_an_expression_false_in_the_entrys_own_example_is_rejected_and_dropped():
    entry = dict(id="X1", examples=[dict(fen=PIN, game=3, move=20, right="Rxe7+"), dict(fen=QUIET, game=4, move=9)])
    assert triggers.rejection(entry, "capture_of_pinned_piece") is None                # true where the right move was played; the other has none
    why = triggers.rejection(entry, "my_passer_can_advance and capture_of_pinned_piece")
    assert "false in the entry's own example (game 3, move 20)" in why and "my_passer_can_advance" in why
    new = dict(id="X2", examples=[dict(fen=QUIET, game=4, move=9)])                    # no right move stored yet: every position counts
    assert triggers.rejection(new, "capture_of_pinned_piece") and triggers.rejection(new, "not capture_of_pinned_piece") is None
    assert triggers.rejection(dict(id="X3", examples=[]), "open_file") is None and triggers.rejection(new, "open_file and") .startswith("trigger_code does not parse")
    entry["trigger_code"], new["trigger_code"] = "my_passer_can_advance", "not capture_of_pinned_piece"
    lines, problems = triggers.check_all(None, [entry, new, dict(id="X4")])
    assert problems == []
    assert "trigger_code" not in entry and new["trigger_code"] and len(lines) == 1 and lines[0].startswith("trigger_code of X1 rejected ('my_passer_can_advance')")

def with_trigger(expr, entry="P02", fen=None):
    mem = memory.load()
    e = memory.find(mem, entry)
    e["trigger_code"] = expr
    if fen:
        e["examples"].append(dict(fen=fen, game=1, move=1, side="mine", note="here"))
    return mem

def ids(mem, sig):
    r = retrieval.Retriever(mem=mem)
    return [l["id"] for _, l, _ in retrieval.rank(r.leaves, sig, r.policy)], r

def test_retrieval_leaves_out_an_entry_whose_trigger_code_is_false_here(monkeypatch):
    board = chess.Board("r1bq1rk1/pp2ppbp/2np1np1/8/3NP3/2N1BP2/PPPQ2PP/R3KB1R w KQ - 3 9")
    sig = features.signature(board)
    base, _ = ids(memory.load(), sig)
    entry = next(i for i in base if i not in retrieval.CORE)
    off, r = ids(with_trigger("pawn_endgame", entry), sig)                              # false here, but the switch is off: as today
    assert off == base and r.retrieve(sig)["trigger_code"] == {entry: False}            # ... and the value is logged all the same
    monkeypatch.setattr(triggers, "ENABLED", True)
    on, r = ids(with_trigger("pawn_endgame", entry), sig)
    assert entry not in on and [i for i in base if i != entry] == on
    result = r.retrieve(sig)
    assert entry not in [l["id"] for l in result["packed"]] and entry not in result["slot"] and result["trigger_code"] == {entry: False}
    assert ids(with_trigger("not pawn_endgame", entry), sig)[0] == base                 # true here: as today
    assert ids(with_trigger("what is this", entry), sig)[0] == base                     # unusable: as today
    core = retrieval.CORE[0]
    assert core in ids(with_trigger("pawn_endgame", core), sig)[0]                      # the general checks are never hidden
    assert entry in ids(with_trigger("pawn_endgame", entry, fen=board.fen()), sig)[0]   # nor an entry at its own stored position
    assert entry in ids(with_trigger("pawn_endgame", entry), {k: v for k, v in sig.items() if k != "predicates"})[0]   # no facts: no check

def test_the_cache_does_not_keep_an_entry_whose_trigger_turned_false(monkeypatch):
    monkeypatch.setattr(triggers, "ENABLED", True)
    board = chess.Board("r1bq1rk1/pp2ppbp/2np1np1/8/3NP3/2N1BP2/PPPQ2PP/R3KB1R w KQ - 3 9")
    sig = features.signature(board)
    r = retrieval.Retriever(mem=memory.load())
    r.policy = dict(r.policy, cache=dict(enabled=True, max_vector_change=1))
    first = r.retrieve(sig)
    entry = next(l for l in first["packed"] if l["id"] not in retrieval.CORE and not any(n in l["class_chain"] for n in r.policy.get("always_rerun") or []))
    entry["trigger_code"] = "can_give_check"                                            # the leaf in the cache now has a trigger
    again = r.retrieve(dict(sig, predicates=[p for p in sig["predicates"] if p != "can_give_check"]))
    assert again["from_cache"] and entry["id"] not in [l["id"] for l in again["packed"]]

def test_a_lesson_check_row_carries_the_code_value_next_to_claudes_answer(monkeypatch):
    monkeypatch.setattr(guard, "LESSON_CHECK", True)
    reply = '<lesson_check id="P02">trigger present: yes | what it suggests here: an idea | follow: yes</lesson_check><move>e4</move>'
    rows = guard.checks(chess.Board(), reply, ["P02", "P03"], "e4", code={"P02": False})
    assert rows[0]["code"] is False and rows[0]["trigger"] is True and "code" not in rows[1]

def test_learning_drops_a_rejected_trigger_code_and_keeps_the_entry(monkeypatch):
    mem = memory.load()
    cls = memory.find(mem, "P02")["class"]
    add = lambda expr: dict(op="add", item="M1", root_cause="plan_wrong", entry=dict(
        **{"class": cls}, name="a test idea", phase=["middlegame"], applies_when="a rook faces a pinned piece", how_to_use="take it",
        index=dict(tags_required=["enemy_piece_pinned"]), trigger_code=expr, example=dict(move=20, fen=PIN, side="mine", note="the pinned rook falls")))
    new, lines, problems = learn.apply_changes(mem, dict(items=[], changes=[add("capture_of_pinned_piece and enemy_piece_pinned")]), {"M1": {}}, 7)
    added = [e for e in memory.entries(new) if e.get("name") == "a test idea"][0]
    assert not problems and added["trigger_code"] == "capture_of_pinned_piece and enemy_piece_pinned"
    new, lines, problems = learn.apply_changes(mem, dict(items=[], changes=[add("pawn_endgame")]), {"M1": {}}, 7)
    added = [e for e in memory.entries(new) if e.get("name") == "a test idea"][0]
    assert not problems and "trigger_code" not in added                                 # the entry is stored, the expression is not
    assert any(l.startswith(f"trigger_code of {added['id']} rejected ('pawn_endgame'): it is false in the entry's own example") for l in lines)
    memory.validate(new)

def test_the_learning_prompts_ask_for_trigger_code_only_when_it_is_on(monkeypatch):
    text = triggers.prompt_rules([PIN])
    assert "capture_of_pinned_piece: I attack an enemy piece" in text and "True in the position of lesson 1: " in text and "open_file:" in text
    summary = dict(sides=dict(white=dict(player="Claude", accuracy=90, accuracy_by_phase={})), result="1-0", turning_point="-")
    assert "TRIGGER CODE" not in learn.build_prompt({}, [], memory.load(), summary, "-", chess.WHITE)
    monkeypatch.setattr(triggers, "ENABLED", True)
    assert "TRIGGER CODE" in learn.build_prompt({}, [], memory.load(), summary, "-", chess.WHITE)

def test_the_backfill_asks_claude_once_per_entry_and_saves_what_holds(monkeypatch, tmp_path):
    import shutil
    folder = str(tmp_path / "knowledge")
    shutil.copytree(memory.KNOWLEDGE_DIR, folder)
    mem = memory.load(folder)
    memory.find(mem, "P02")["examples"].append(dict(fen=PIN, game=1, move=20, side="mine", note="the pinned rook falls", right="Rxe7+"))
    memory.save(mem, folder, change="test")
    asked = []
    def ask(prompt):
        asked.append(prompt)
        if "[P02]" in prompt:   # first an expression that is false in the example, then one that holds
            return "<trigger_code>pawn_endgame</trigger_code>" if "REJECTED" not in prompt else "<trigger_code>capture_of_pinned_piece or enemy_piece_pinned</trigger_code>"
        if "[P03]" in prompt:
            return "<trigger_code>none</trigger_code>"
        return "no answer"
    out = triggers.backfill(folder, only=("P02", "P03", "P04", "I01"), ask=ask)
    assert out == dict(written=["P02"], none=["P03"], rejected=["P04"]) and len(asked) == 5      # the core entry is never asked
    assert "true there: " in asked[0] and "the move that worked: Rxe7+" in asked[0] and "YOUR LAST ANSWER WAS REJECTED: 'pawn_endgame'" in asked[1]
    saved = memory.load(folder)
    assert memory.find(saved, "P02")["trigger_code"] == "capture_of_pinned_piece or enemy_piece_pinned" and "trigger_code" not in memory.find(saved, "P03")
    assert "trigger_code backfill" in saved["changelog"][-1]["change"] and "P02" in saved["changelog"][-1]["change"]
    assert triggers.backfill(folder, only=("P02",), ask=ask) == dict(written=[], none=[], rejected=[])   # done once

def test_a_long_or_rare_expression_is_rejected_as_fitted_to_its_examples(monkeypatch, tmp_path):
    import json
    assert triggers.clauses(triggers.parse("a and not b or (c and a)")) == 4
    long = "open_file and queens_off and material_up and not in_check"
    assert "has 4 clauses (at most 3)" in triggers.problems(long)[0] and not triggers.problems("open_file and queens_off and not in_check")
    monkeypatch.setattr(triggers, "LIMITS", False)
    assert not triggers.problems(long)                                                  # the backfill as it was: no limit
    monkeypatch.setattr(triggers, "LIMITS", True)
    games = tmp_path / "games"
    rows = [dict(player="Claude", fen_before=QUIET)] * 300 + [dict(player="Claude", fen_before=PIN), dict(player="Stockfish", fen_before=PIN)]
    (games / "review_1.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    assert len(triggers.logged_facts()) == 301                                          # Claude's positions only
    assert triggers.rate("capture_of_pinned_piece") == pytest.approx(1 / 301) and triggers.rate("not capture_of_pinned_piece") > 0.99
    entry = dict(id="X1", examples=[dict(fen=PIN, game=3, move=20, right="Rxe7+")])
    assert "true in only 0.33% of the logged positions" in triggers.rejection(entry, "capture_of_pinned_piece")
    assert triggers.rejection(entry, "capture_of_pinned_piece or pawn_endgame") is None
    monkeypatch.setattr(triggers, "MIN_LOGGED", 1000)                                   # too few logged positions: the share is not checked
    assert triggers.rejection(entry, "capture_of_pinned_piece") is None

def test_a_learning_call_is_asked_once_for_a_rejected_expression_then_it_is_dropped():
    mem = memory.load()
    cls = memory.find(mem, "P02")["class"]
    change = dict(op="add", item="M1", root_cause="plan_wrong", entry=dict(
        **{"class": cls}, name="a test idea", phase=["middlegame"], applies_when="a rook faces a pinned piece", how_to_use="take it",
        index=dict(tags_required=["enemy_piece_pinned"]), trigger_code="pawn_endgame", example=dict(move=20, fen=PIN, side="mine", note="the pinned rook falls")))
    new, lines, problems = learn.apply_changes(mem, dict(items=[], changes=[dict(change)]), {"M1": {}}, 7, trigger_retry=True)
    assert len(problems) == 1 and "('pawn_endgame') is rejected: it is false in the entry's own example" in problems[0] and "leave trigger_code out" in problems[0]
    new, lines, problems = learn.apply_changes(mem, dict(items=[], changes=[dict(change)]), {"M1": {}}, 7)
    assert not problems and any("rejected ('pawn_endgame')" in l for l in lines)
    old = memory.find(mem, "P03")                                                       # an expression already stored is never asked about: dropped and logged
    old["trigger_code"] = "open_file and"
    new, lines, problems = learn.apply_changes(mem, dict(items=[], changes=[]), {}, 7, trigger_retry=True)
    assert not problems and "trigger_code" not in memory.find(new, "P03") and any(l.startswith("trigger_code of P03 rejected") for l in lines)

def test_an_expression_false_on_the_entrys_logged_good_follows_is_too_narrow(monkeypatch):
    pin, quiet = frozenset(triggers.facts_at(PIN)), frozenset(triggers.facts_at(QUIET))
    rows = {"P02": [(4, pin)] * 6 + [(5, quiet)] * 2 + [(9, quiet)] * 4, "P03": [(4, quiet)] * 3}
    monkeypatch.setattr(triggers, "good_follows", lambda games_dir=None: rows)
    why = triggers.too_narrow("P02", "capture_of_pinned_piece")
    assert "false in 6 of the 12 logged positions where you followed this entry and the move was good" in why and "capture_of_pinned_piece" in why
    assert triggers.too_narrow("P02", "capture_of_pinned_piece or not in_check") is None
    monkeypatch.setattr(triggers, "HOLD_OUT", (5, 9))                                   # the games kept back are not looked at
    assert triggers.too_narrow("P02", "capture_of_pinned_piece") is None
    monkeypatch.setattr(triggers, "HOLD_OUT", ())
    assert triggers.too_narrow("P03", "capture_of_pinned_piece") is None                # three follows: too few to judge
    assert "too narrow" in triggers.rejection(dict(id="P02", examples=[]), "capture_of_pinned_piece")
    monkeypatch.setattr(triggers, "LIMITS", False)
    assert triggers.rejection(dict(id="P02", examples=[]), "capture_of_pinned_piece") is None

def test_good_follows_are_read_from_the_moves_the_review_and_the_game(tmp_path):
    import json, chess.pgn
    games = tmp_path / "games"
    game = chess.pgn.Game()
    node = game.add_variation(chess.Move.from_uci("e2e4")).add_variation(chess.Move.from_uci("e7e5")).add_variation(chess.Move.from_uci("g1f3"))
    (games / "game_3.pgn").write_text(str(game))
    check = lambda outcome: [dict(id="P02", outcome=outcome)]
    (games / "moves_3.jsonl").write_text("\n".join(json.dumps(m) for m in [dict(ply=1, lesson_checks=check("followed")), dict(ply=3, lesson_checks=check("followed")),
                                                                              dict(ply=5, lesson_checks=check("trigger_denied"))]) + "\n")
    (games / "review_3.jsonl").write_text("\n".join(json.dumps(r) for r in [dict(ply=1, loss=0.5), dict(ply=3, loss=6.0)]) + "\n")
    found = triggers.good_follows()
    assert list(found) == ["P02"] and len(found["P02"]) == 1 and found["P02"][0][0] == 3   # the good follow only, with its game
    assert found["P02"][0][1] == frozenset(triggers.facts(chess.Board()))

def test_measured_expressions_are_taken_over_only_if_they_still_hold(tmp_path):
    import shutil
    live, measured = str(tmp_path / "live"), str(tmp_path / "measured")
    shutil.copytree(memory.KNOWLEDGE_DIR, live)
    mem = memory.load(live)
    memory.find(mem, "P03")["examples"].append(dict(fen=PIN, game=9, move=20, side="mine", note="new since the measurement", right="Rxe7+"))
    memory.save(mem, live, change="test")
    shutil.copytree(memory.KNOWLEDGE_DIR, measured)
    old = memory.load(measured)
    memory.find(old, "P02")["trigger_code"] = "open_file or not open_file"
    memory.find(old, "P03")["trigger_code"] = "pawn_endgame"                          # false in the example the live entry has gained
    memory.find(old, "I01")["trigger_code"] = "open_file"                             # a core entry never takes one
    memory.save(old, measured, change="test")
    assert triggers.adopt(measured, live) == dict(adopted=["P02"], rejected=["P03"])
    now = memory.load(live)
    assert memory.find(now, "P02")["trigger_code"] == "open_file or not open_file" and "trigger_code" not in memory.find(now, "P03")
    assert "trigger_code" not in memory.find(now, "I01") and "taken over" in now["changelog"][-1]["change"]
    assert triggers.adopt(measured, live) == dict(adopted=[], rejected=["P03"])
