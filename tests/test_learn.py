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
def test_bad_answers_are_rejected(answer, why):
    mem = memory.load()
    found = learn.items(ROWS, SUMMARY, MOVES)
    _, _, problems = learn.apply_changes(mem, answer, found, 1)
    assert any(why in p for p in problems), problems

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
