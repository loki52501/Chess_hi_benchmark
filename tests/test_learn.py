import copy, json, os, shutil, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # so "import learn" finds the repo files
import pytest, yaml
import learn, match, memory, review

PGN = '[White "Claude (test)"]\n[Black "Stockfish (skill 10)"]\n[Result "0-1"]\n\n1. e4 e5 2. Nf3 Nc6 3. Bc4 Nf6 4. Ng5 d5 0-1\n'

def row(ply, player, cls, phase="opening", loss=0.0, win_before=50, win_after=50, gap=None, san=None):
    return dict(ply=ply, side="white" if ply % 2 else "black", player=player, san=san or f"m{ply}", best_san=f"b{ply}",
                best_pv_san=f"{ply}. b{ply}", fen_before=f"fen{ply}", cls=cls, phase=phase, loss=loss, win_before=win_before,
                win_after=win_after, multipv_gap=gap, recapture=False)

ROWS = [row(1, "Claude", "Book", san="e4"), row(2, "Stockfish", "Book", san="e5"), row(3, "Claude", "Best", san="Nf3"),
        row(4, "Stockfish", "Mistake", loss=12, san="Nc6"), row(5, "Claude", "Inaccuracy", loss=7, san="Bc4"),
        row(6, "Stockfish", "Great", gap=30, san="Nf6"), row(7, "Claude", "Mistake", "middlegame", loss=15, win_after=30, san="Ng5"),
        row(8, "Stockfish", "Best", "middlegame", san="d5")]
SUMMARY = dict(result="0-1", sides={"white": dict(player="Claude", accuracy=80.0, accuracy_by_phase={}), "black": dict(player="Stockfish")},
               turning_point=None, opponent_mistakes=review.opponent_mistakes(ROWS),
               calibration=dict(missed_slides=[dict(from_move=2, to_move=4, win_drop=9.0, fen_start="fA", fen_end="fB",
                                                    best_pv_start="2. b3", trends=["same"] * 3, whys=["ok"] * 3)]))
MOVES = {1: dict(ply=1, retrieved=["OP01", "I01"], cited=["OP01"]), 3: dict(ply=3, retrieved=["OP01"], cited=[]),
         5: dict(ply=5, retrieved=["I01", "OP03"], cited=["I01"], why="develops", self_eval=0.3),
         7: dict(ply=7, retrieved=["PT03"], cited=["PT03"], why="attack f7", self_eval=0.8)}

@pytest.fixture
def setup(tmp_path, monkeypatch):
    knowledge = tmp_path / "knowledge"
    shutil.copytree(memory.KNOWLEDGE_DIR, knowledge)
    games = tmp_path / "games"
    games.mkdir()
    (games / "game_1.pgn").write_text(PGN)
    with open(games / "moves_1.jsonl", "w") as f:
        f.writelines(json.dumps(m) + "\n" for m in MOVES.values())
    monkeypatch.setattr(match, "GAMES_DIR", str(games))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(review, "review_game", lambda i, d=None, quiet=False: (copy.deepcopy(ROWS), copy.deepcopy(SUMMARY)))
    return knowledge, games

def reply(data):
    return "analysis...\n<postmortem>\n" + yaml.safe_dump(data, sort_keys=False) + "</postmortem>"

GOOD = dict(
    items=[dict(item="M1", root_cause="pattern_missed", phase="middlegame", entries=["PT03"], effect="missed_chance"),
           dict(item="G1", root_cause="opportunity_missed", phase="opening", entries=["I01"], effect="suffered")],
    changes=[dict(op="add", item="M1", root_cause="pattern_missed",
                  entry={"class": "Pin", "name": "pin against the castled king", "phase": ["middlegame"],
                         "applies_when": "an enemy bishop pins my knight to my queen before I castle",
                         "how_to_use": {"exploit": "attack the pinned piece again", "defend": "break the pin before it is attacked"},
                         "index": {"tags_required": ["my_piece_pinned"]}}),
             dict(op="add_example", item="G1", root_cause="opportunity_missed", id="O01",
                  example={"move": 3, "fen": "fen6", "side": "theirs"})],
    opening=dict(ideas="quick development toward the weak f-pawn", deviations="castle before the knight attack"))

def test_items_from_both_sides():
    found = learn.items(ROWS, SUMMARY, MOVES)
    assert set(found) == {"M1", "M2", "G1", "X1", "S1"}
    assert found["M1"]["move"] == "4.Ng5" and found["M1"]["my_why"] == "attack f7" and found["M1"]["cited"] == ["PT03"]
    assert [c["move"] for c in found["G1"]["my_previous_moves"]] == ["2.Nf3", "3.Bc4"]
    assert found["X1"]["kind"] == "their_blunder_missed" and found["X1"]["my_reply"]["move"] == "3.Bc4"

def test_postmortem_applies_valid_changes(setup, monkeypatch):
    knowledge, games = setup
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: reply(GOOD))
    lines = learn.learn_from_game(1, str(knowledge))
    m = memory.load(str(knowledge))
    new = [e for e in memory.entries(m) if e.get("name") == "pin against the castled king"]
    assert new and new[0]["id"] == "PT06" and new[0]["class"] == "Pin"
    assert memory.find(m, "O01")["examples"][0] == {"move": 3, "fen": "fen6", "side": "theirs", "game": 1}
    pt03, i01 = memory.find(m, "PT03")["stats"], memory.find(m, "I01")["stats"]
    assert pt03["mine"]["missed_chance"] == 1 and pt03["confidence"] == 0.45 and pt03["cited"] == 1 and pt03["helped"] == 0
    assert i01["theirs"]["suffered"] == 1 and i01["retrieved"] == 2 and i01["cited"] == 1
    opening = [e for e in m["opening"] if e["class"] == "OpeningLine"]
    assert opening and opening[0]["moves"] == ["e4", "Nf3", "Bc4"] and opening[0]["index"]["move_prefix"] == ["e4", "e5", "Nf3", "Nc6", "Bc4", "Nf6"]
    assert (games / "knowledge_after_game_1" / "memory.yaml").exists()
    assert "postmortem of game 1" in m["changelog"][-1]["change"]
    log = (games / "learn_1.log").read_text(encoding="utf-8")
    assert "added PT06" in log and "pattern_missed" in log

@pytest.mark.parametrize("answer, why", [
    (dict(GOOD, items=[dict(item="M1", root_cause="bad_luck")]), "root_cause must be"),
    (dict(GOOD, changes=[GOOD["changes"][0]]), "at least one change must come"),          # only an own-mistake change
    (dict(GOOD, changes=[GOOD["changes"][1]] * 7), "content changes (max 6)"),
    (dict(GOOD, changes=[dict(op="reword", item="M1", root_cause="pattern_missed", id="PT03", fields={"applies_when": "x y z"})]),
     "rewording needs 2+"),
    (dict(GOOD, changes=[dict(GOOD["changes"][0], entry=dict(GOOD["changes"][0]["entry"], applies_when="my knight on f3"))] + [GOOD["changes"][1]]),
     "exact squares"),
])
def test_bad_answers_are_rejected(answer, why, monkeypatch):
    monkeypatch.setattr(learn, "MAX_CHANGES", 6)   # no cap by default; a set cap is enforced
    mem = memory.load()
    found = learn.items(ROWS, SUMMARY, MOVES)
    _, _, problems = learn.apply_changes(mem, answer, found, 1)
    assert any(why in p for p in problems), problems

def test_no_change_limit_by_default():
    found = learn.items(ROWS, SUMMARY, MOVES)
    _, _, problems = learn.apply_changes(memory.load(), dict(GOOD, changes=GOOD["changes"] * 4), found, 1)
    assert not any("content changes" in p for p in problems), problems

def test_reword_allowed_after_two_failures():
    mem = memory.load()
    memory.find(mem, "PT03")["stats"]["theirs"]["suffered"] = 2
    change = dict(op="reword", item="M1", root_cause="pattern_missed", id="PT03",
                  fields={"applies_when": "a piece stands between an enemy long-range piece and my king or queen"})
    answer = dict(items=[], changes=[change, GOOD["changes"][1]])
    new, lines, problems = learn.apply_changes(mem, answer, learn.items(ROWS, SUMMARY, MOVES), 1)
    assert problems == [] and "my king or queen" in memory.find(new, "PT03")["applies_when"]

def test_retrieval_miss_changes_stats_not_knowledge():
    mem = memory.load()
    answer = dict(items=[], changes=[dict(op="retrieval_miss", item="M2", root_cause="retrieval_miss", id="P06")])
    new, lines, problems = learn.apply_changes(mem, answer, {"M2": {}}, 1)
    assert problems == [] and memory.find(new, "P06")["stats"]["retrieval_misses"] == 1
    assert memory.find(new, "P06")["how_to_use"] == memory.find(mem, "P06")["how_to_use"]

def test_reasks_once_then_keeps_old_memory(setup, monkeypatch):
    knowledge, games = setup
    before = memory.load(str(knowledge))
    calls = []
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: calls.append(p) or "no block here")
    lines = learn.learn_from_game(1, str(knowledge))
    after = memory.load(str(knowledge))
    assert len(calls) == 2 and "rejected" in calls[1]
    assert len(memory.entries(after)) == len(memory.entries(before)) + 1   # only the opening record was added
    assert any("memory kept" in l for l in lines)
    assert memory.find(after, "I01")["stats"]["retrieved"] == 2            # usage stats are always updated

def test_second_answer_used_after_a_bad_first(setup, monkeypatch):
    knowledge, _ = setup
    answers = iter([reply(dict(GOOD, items=[dict(item="M1", root_cause="nonsense")])), reply(GOOD)])
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: next(answers))
    learn.learn_from_game(1, str(knowledge))
    assert any(e.get("name") == "pin against the castled king" for e in memory.entries(memory.load(str(knowledge))))

def test_opening_line_updated_by_a_second_game():
    mem = memory.load()
    rec = dict(line=["e4", "e5", "Nf3", "Nc6", "Bc4", "Nf6"], my_moves=["e4", "Nf3", "Bc4"], outcome=55.0, side="white")
    learn.record_opening(mem, rec, {"ideas": "develop fast"}, 1)
    line = next(e for e in mem["opening"] if e["class"] == "OpeningLine")
    bad = dict(rec, line=["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5"], outcome=40.0)
    note = learn.record_opening(mem, bad, {"deviations": "play c3 before d4"}, 2)
    assert note.startswith(f"updated {line['id']}") and line["stats"]["confidence"] == 0.45
    assert "deviate here (ply 6)" in line["deviations"][-1] and "c3 before d4" in line["deviations"][-1]
    memory.validate(memory.normalize(mem))

def test_prompt_stays_under_12000_tokens():
    many = {f"M{n}": dict(kind="my_blunder", fen="x" * 80, best_line="1. e4 " * 20, my_why="why " * 30) for n in range(1, 60)}
    prompt = learn.build_prompt(many, memory.entries(memory.load())[:10], memory.load(), SUMMARY, None, True)
    assert memory.estimate_tokens(prompt) <= learn.MAX_PROMPT_TOKENS

# --- every added entry is indexed and filed under a real class; ids that no longer exist are reported, not crashed on ---

def good_add(**entry):   # GOOD's add with some entry fields replaced (index=None removes the index)
    e = dict(GOOD["changes"][0]["entry"], **entry)
    return [dict(GOOD["changes"][0], entry={k: v for k, v in e.items() if v is not None}), GOOD["changes"][1]]

@pytest.mark.parametrize("changes, why", [
    (good_add(index=None), "index is missing"),
    (good_add(index={}), "index is missing"),
    (good_add(index={"tags_boost": ["my_piece_pinned"]}), "index is missing"),             # boost only: still everywhere
    (good_add(index={"tags_required": ["knight_near_my_king"]}), "tags that do not exist (knight_near_my_king)"),
    (good_add(index={"tags_required": "my_piece_pinned"}), "must be lists"),
    (good_add(**{"class": "Concept", "how_to_use": "break the pin"}), "Concept is the root"),
])
def test_an_add_needs_an_index_and_a_real_class(changes, why):
    new, lines, problems = learn.apply_changes(memory.load(), dict(GOOD, changes=changes), learn.items(ROWS, SUMMARY, MOVES), 1)
    assert any(why in p for p in problems), problems
    assert len(memory.entries(new)) == len(memory.entries(memory.load()))   # nothing was added

def test_an_add_with_tags_or_a_material_signature_is_accepted():
    for index in ({"tags_required": ["my_piece_pinned"], "tags_boost": ["king_exposed"]}, {"material_signature": ["KRP-KR"]}):
        new, lines, problems = learn.apply_changes(memory.load(), dict(GOOD, changes=good_add(index=index)),
                                                   learn.items(ROWS, SUMMARY, MOVES), 1)
        assert problems == [] and memory.find(new, "PT06")["index"] == index

def test_a_reword_cannot_empty_the_index():
    mem = memory.load()
    change = dict(op="reword", item="M1", root_cause="pattern_missed", id="PT03", fields={"index": {}})
    _, _, problems = learn.apply_changes(mem, dict(items=[], changes=[change]), {"M1": {}}, 1, reword_free={"PT03"})
    assert any("reword PT03: index is missing" in p for p in problems), problems

def test_reword_free_ids_skip_the_two_failures_rule():
    mem = memory.load()
    change = dict(op="reword", item="D1", root_cause="plan_wrong", id="P02", reason="attempt 3 showed the break came too late",
                  fields={"how_to_use": "push the break on the first sound move"})
    _, _, problems = learn.apply_changes(mem, dict(items=[], changes=[change]), {"D1": {}}, 1)
    assert any("rewording needs 2+" in p for p in problems)                  # not its own entry: the rule holds
    new, lines, problems = learn.apply_changes(mem, dict(items=[], changes=[change]), {"D1": {}}, 1, reword_free={"P02"})
    assert problems == [] and memory.find(new, "P02")["how_to_use"].startswith("push the break")
    assert "attempt 3 showed" in lines[0]                                    # the reason is logged

@pytest.mark.parametrize("change", [
    dict(op="reword", item="M1", root_cause="plan_wrong", id="P99", fields={"how_to_use": "x"}),
    dict(op="add_example", item="M1", root_cause="plan_wrong", id="P99", example={"move": 3, "fen": "f", "side": "mine"}),
    dict(op="retrieval_miss", item="M1", root_cause="retrieval_miss", id="P99"),
])
def test_an_id_that_no_longer_exists_is_a_problem_not_a_crash(change):   # e.g. an entry merged away since the game
    mem = memory.load()
    new, lines, problems = learn.apply_changes(mem, dict(items=[], changes=[change]), {"M1": {}}, 1)
    assert any("P99: there is no entry with that id" in p for p in problems), problems
    assert lines == [] and len(memory.entries(new)) == len(memory.entries(mem))

def test_stats_for_ids_that_no_longer_exist_are_skipped():
    mem = memory.load()
    learn.update_usage_stats(mem, ROWS, {1: dict(ply=1, retrieved=["P99", "I01"], cited=["P99"])})
    assert memory.find(mem, "I01")["stats"]["retrieved"] == 1
    assert learn.apply_effects(mem, dict(items=[dict(item="M1", entries=["P99"], effect="suffered")])) == []

def test_items_carry_the_position_tags_and_the_rules_list_them():
    import chess, features
    fen = "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4"
    rows = [dict(row(7, "Claude", "Mistake", "opening", loss=15), fen_before=fen)]
    found = learn.items(rows, dict(SUMMARY, opponent_mistakes=[], calibration={}), {})
    assert found["M1"]["tags"] == features.tags(chess.Board(fen), chess.WHITE) and "my_king_uncastled" in found["M1"]["tags"]
    assert learn.position_tags("not a fen") == []
    prompt = learn.build_prompt(found, [], memory.load(), SUMMARY, None, True)
    assert "pawn_storm_toward_my_king" in prompt and "filed directly under Concept, is rejected" in prompt

# --- the postmortem gets the teaching data, and stores ideas ---------------------------------------------------------------

def test_postmortem_prompt_shows_the_punishment_line_and_the_top_3_for_mistakes():
    top3 = [dict(san="d4", win=55.0, line="4. d4 exd4 5. O-O"), dict(san="d3", win=52.0, line="4. d3 Bc5"), dict(san="Nc3", win=51.0, line="4. Nc3 Bc5")]
    rows = [dict(r, line_after="4. Ng5 d5 5. exd5 Na5", top3=top3) if r["ply"] == 7 else dict(r, line_after="x") for r in ROWS]
    found = learn.items(rows, SUMMARY, MOVES)
    assert found["M1"]["punishment"] == "after 4. Ng5 d5 5. exd5 Na5: win% 50 -> 30"
    assert found["M1"]["top3"] == ["d4 (win% 55.0): 4. d4 exd4 5. O-O", "d3 (win% 52.0): 4. d3 Bc5", "Nc3 (win% 51.0): 4. Nc3 Bc5"]
    assert "top3" not in found["M2"] and "punishment" not in found["G1"]      # an Inaccuracy has no top 3; their moves have neither
    prompt = learn.build_prompt(found, [], memory.load(), SUMMARY, None, True)
    assert "punishment: 'after 4. Ng5 d5 5. exd5 Na5: win% 50 -> 30'" in prompt and "d4 (win% 55.0): 4. d4 exd4 5. O-O" in prompt
    assert "STORE THE IDEA, NOT THE MOVE ORDER" in prompt and "only into an example" in prompt
    assert "punishment" not in learn.items(ROWS, SUMMARY, MOVES)["M1"]        # reviews written before this simply lack it

def test_a_postmortem_entry_with_moves_in_its_rule_is_rejected():
    entry = dict(GOOD["changes"][0]["entry"], how_to_use={"exploit": "attack the pinned piece again with Bg5", "defend": "break the pin"})
    new, lines, problems = learn.apply_changes(memory.load(), dict(GOOD, changes=[dict(GOOD["changes"][0], entry=entry), GOOD["changes"][1]]),
                                               learn.items(ROWS, SUMMARY, MOVES), 1)
    assert any("how_to_use names concrete moves or move numbers (Bg5)" in p for p in problems), problems

# --- an added entry's example is filed in examples; stray ones are repaired on the next save -----------------------------

def test_an_added_entry_s_example_goes_into_examples_with_the_game_number():
    ex = {"move": 24, "fen": "4r1k1/1p3pp1/2p5/p2pn1q1/P2R4/1NN1P1P1/1PP1B2P/R5K1 w - - 5 24", "side": "mine", "note": "24.Kf2 Qf5+ lost the pawn"}
    entry = dict(GOOD["changes"][0]["entry"], example=ex)
    new, lines, problems = learn.apply_changes(memory.load(), dict(GOOD, changes=[dict(GOOD["changes"][0], entry=entry), GOOD["changes"][1]]),
                                               learn.items(ROWS, SUMMARY, MOVES), 7)
    added = memory.find(new, "PT06")
    assert problems == [] and "example" not in added and added["examples"] == [dict(ex, game=7)]

def test_stray_example_keys_are_repaired_on_the_next_save_with_a_log_line(tmp_path):
    mem = memory.load()
    ex = {"move": 24, "fen": "4r1k1/1p3pp1/2p5/p2pn1q1/P2R4/1NN1P1P1/1PP1B2P/R5K1 w - - 5 24", "side": "mine", "note": "24.Kf2 Qf5+"}
    mem["changelog"] += [dict(date="2026-11-26", schema_version=1, change="drill 2/14 attempt 5: added P02 (Plan) [D1, x]: an older entry with this id"),
                         dict(date="2026-11-26", schema_version=1, change="drill 3/12 attempt 1: added P02 (Plan) [D1, x]: pieces against a queen"),
                         dict(date="2026-11-26", schema_version=1, change="postmortem of game 4: added P03 (Plan) [M1, x]: no tempo targets")]
    memory.find(mem, "P02")["example"] = dict(ex)                    # as the old add path left it: a stray key, examples empty
    memory.find(mem, "P03")["example"] = dict(ex, game=9)            # an example that already names its game keeps it
    memory.save(mem, str(tmp_path), change="postmortem of game 5: stats only")
    fixed = memory.load(str(tmp_path))
    assert "example" not in memory.find(fixed, "P02") and memory.find(fixed, "P02")["examples"] == [dict(ex, game=3)]   # the latest add of that id
    assert memory.find(fixed, "P03")["examples"] == [dict(ex, game=9)] and "example" not in memory.find(fixed, "P03")
    assert [c["change"] for c in fixed["changelog"][-2:]] == ["repair: moved a stray example into examples for P02, P03",
                                                             "postmortem of game 5: stats only"]
    memory.save(fixed, str(tmp_path), change="again")
    assert sum("repair" in c["change"] for c in memory.load(str(tmp_path))["changelog"]) == 1          # once

def test_the_learning_prompt_shows_three_recent_examples_per_entry_without_computed_fields():
    import copy, yaml
    mem = memory.load()
    e = memory.find(mem, "P02")
    e["examples"] = [dict(game=g, move=10 + g, fen=f"8/8/8/8/8/8/8/K6k w - - 0 {g}", note=f"note {g}", right="Kb1", reason="why", tags=["queens_off"],
                          material="K-K", pawns="P:|p:", mover="white", phase="endgame") for g in range(1, 6)]
    before = copy.deepcopy(e)
    shown = learn.for_prompt([e])[0]
    assert [x["game"] for x in shown["examples"]] == [3, 4, 5] and shown["older_examples_not_shown"] == 2
    assert all(set(x) == {"game", "move", "fen", "note", "right", "reason"} for x in shown["examples"]) and e == before   # memory untouched
    assert "older_examples_not_shown" not in learn.for_prompt([memory.find(mem, "P03")])[0]
    summary = dict(result="0-1", sides=dict(white=dict(player="Claude", accuracy=90, accuracy_by_phase={})), turning_point=None)
    prompt = learn.build_prompt({"M1": dict(kind="my_mistake")}, [e], mem, summary, None, True)
    block = prompt.split("MEMORY ENTRIES THESE ITEMS TOUCH:")[1].split("CLASS TREE:")[0]
    assert "note 5" in block and "note 2" not in block and "pawns:" not in block and "material:" not in block and "older_examples_not_shown: 2" in block

def test_the_eval_block_is_numbers_only_and_off_by_default():
    rows = [dict(ply=1, player="Claude", cls="Good", cp_after=140), dict(ply=2, player="Stockfish", cls="Best", cp_after=-140),
            dict(ply=3, player="Claude", cls="Good", cp_after=-900), dict(ply=5, player="Claude", cls="Book", cp_after=300),
            dict(ply=7, player="Claude", cls="Best", cp_after=20)]
    moves = {1: dict(self_eval=-0.4), 3: dict(self_eval=5.0), 5: dict(self_eval=0.0), 7: dict(self_eval=0.1)}
    text = learn.eval_block(rows, moves)
    assert "3 moves with an evaluation" in text
    assert "+1.0 or better: 1; your evaluation was 1+ pawn lower on 1 of them" in text
    assert "-1.0 or worse: 1; your evaluation was 1+ pawn higher on 1 of them" in text
    assert "biggest gaps: move 2: you +5.0, review -5.0; move 1: you -0.4, review +1.4" in text
    assert not any(w in text.lower() for w in ("should", "must", "try", "be more", "optimis", "pessimis", "attack"))   # no advice
    assert learn.eval_block([], {}) == "" and learn.EVAL_FEEDBACK is False

# --- a postmortem answer is no longer all-or-nothing -----------------------------------------------------------------------

BAD_ADD = dict(op="add", item="M1", root_cause="pattern_missed",
               entry={"class": "Pin", "name": "a second pin idea", "phase": ["middlegame"], "applies_when": "an enemy rook pins my bishop to my king",
                      "how_to_use": {"exploit": "x", "defend": "y"}, "index": {"tags_required": ["can_give_check"]}})

def test_the_valid_changes_are_kept_and_only_the_invalid_ones_dropped():
    mem, found = memory.load(), learn.items(ROWS, SUMMARY, MOVES)
    answer = dict(GOOD, items=GOOD["items"] + [dict(item="G7", root_cause="pattern_missed")],
                  changes=[BAD_ADD, GOOD["changes"][0], dict(op="add_example", item="G7", root_cause="x", id="O01", example={"move": 3, "fen": "f", "side": "theirs"}),
                           dict(op="reword", item="M1", root_cause="pattern_missed", id="PT03", fields={"applies_when": "x y z"}), GOOD["changes"][1]])
    new, lines, kept, dropped = learn.apply_valid(mem, answer, found, 1)
    assert [c.get("id") or c["entry"]["name"] for c in kept["changes"]] == ["pin against the castled king", "O01"]
    assert [i["item"] for i in kept["items"]] == ["M1", "G1"]
    assert any(e.get("name") == "pin against the castled king" for e in memory.entries(new)) and not any(e.get("name") == "a second pin idea" for e in memory.entries(new))
    text = "\\n".join(dropped)
    assert "dropped item G7" in text and "dropped change add 'a second pin idea' [M1]" in text and "can be used in trigger_code only, not in index tags" in text
    assert "dropped change add_example 'O01' [G7]: its item is not one of" in text and "dropped change reword 'PT03' [M1]" in text and "rewording needs 2+" in text
    assert len(dropped) == 4 and len(memory.entries(mem)) + 1 == len(memory.entries(new))          # the memory passed in is untouched

def test_the_sides_rule_is_logged_and_no_longer_rejects_the_postmortem(setup, monkeypatch):
    knowledge, games = setup
    calls = []
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: calls.append(p) or reply(dict(GOOD, changes=[GOOD["changes"][0]])))
    lines = learn.learn_from_game(1, str(knowledge))
    assert len(calls) == 1 and any(l.startswith("check failed (answer kept)") and "at least one change must come" in l for l in lines)
    assert any(e.get("name") == "pin against the castled king" for e in memory.entries(memory.load(str(knowledge))))
    post = json.load(open(games / "postmortem_1.json"))
    assert post["accepted"] and post["dropped"] == [] and len(post["checks_failed"]) == 1
    assert any("at least one change must come" in p for p in learn.apply_changes(memory.load(), dict(GOOD, changes=[GOOD["changes"][0]]), learn.items(ROWS, SUMMARY, MOVES), 1)[2])   # other callers: still a problem

def test_after_two_bad_answers_the_valid_parts_of_the_last_one_are_kept(setup, monkeypatch):
    knowledge, games = setup
    bad = reply(dict(GOOD, changes=[BAD_ADD] + GOOD["changes"]))
    calls = []
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: calls.append(p) or bad)
    lines = learn.learn_from_game(1, str(knowledge))
    after = memory.load(str(knowledge))
    assert len(calls) == 2 and "trigger_code only, not in index tags" in calls[1]                   # asked again once, with the reason
    assert any(e.get("name") == "pin against the castled king" for e in memory.entries(after)) and not any(e.get("name") == "a second pin idea" for e in memory.entries(after))
    assert any(l.startswith("dropped change add 'a second pin idea'") for l in lines) and not any("memory kept" in l for l in lines)
    post = json.load(open(games / "postmortem_1.json"))
    assert post["accepted"] and len(post["dropped"]) == 1 and [i["item"] for i in post["items"]] == ["M1", "G1"]
    assert "dropped change add 'a second pin idea'" in open(games / "learn_1.log").read()        # and in the game's learn log
    assert "dropped change add" in open(knowledge / "changelog.md").read() if (knowledge / "changelog.md").exists() else True

def test_an_unreadable_second_answer_falls_back_to_the_first(setup, monkeypatch):
    knowledge, _ = setup
    answers = iter([reply(dict(GOOD, changes=[BAD_ADD] + GOOD["changes"])), "no block here"])
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: next(answers))
    lines = learn.learn_from_game(1, str(knowledge))
    assert any(e.get("name") == "pin against the castled king" for e in memory.entries(memory.load(str(knowledge))))
    assert any(l.startswith("dropped change add 'a second pin idea'") for l in lines)

def test_the_trigger_rules_say_which_names_are_not_index_tags(monkeypatch):
    import triggers
    text = triggers.prompt_rules()
    assert "takes tags only" in text and "for trigger_code only and are not index tags: " in text and "can_give_check" in text.split("not index tags: ")[1]

def test_the_eval_block_turns_evaluations_given_from_the_other_side_and_drops_a_mixed_game():
    rows = [dict(ply=2 * n, player="Claude", cls="Good", cp_after=cp) for n, cp in enumerate([200, 300, -200, -300, 200], 1)]
    flipped = {r["ply"]: dict(self_eval=-r["cp_after"] / 100) for r in rows}          # as Black, every value from White's side
    text = learn.eval_block(rows, flipped)
    assert "+1.0 or better: 3; your evaluation was 1+ pawn lower on 0 of them" in text and "biggest gaps" not in text
    mixed = {2: dict(self_eval=2.0), 4: dict(self_eval=3.0), 6: dict(self_eval=2.0), 8: dict(self_eval=3.0), 10: dict(self_eval=-2.0)}
    assert learn.eval_block(rows, mixed) == ""
    white = [dict(r, ply=r["ply"] - 1) for r in rows]                                  # as White the values are read as given
    assert "your evaluation was 1+ pawn lower on 3 of them" in learn.eval_block(white, {r["ply"]: flipped[r["ply"] + 1] for r in white})
