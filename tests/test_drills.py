"""drills.py: a drill is a puzzle (puzzle.py) plus one learning call from its verified lessons, the transfer test,
the retry queue and resuming. The engine and Claude are scripted (fakes.py)."""
import copy, json, os, shutil
import chess, chess.pgn, pytest, yaml
import drills, match, memory, metrics, puzzle, review, transfer
from fakes import FakeAnalyst, FakeClaude, claude_reply, judge_reply, legal_moves

FEN = "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4"   # White (Claude) to move: Qxf7 is mate
SUMMARY = dict(turning_point=dict(ply=7, move_number=4, san="d3", best_san="Qxf7+", fen=FEN, win_before=60,
                                  win_after=40, phase="opening", cls="Mistake"))
ROWS = [dict(ply=7, player="Claude", side="white", san="d3", cls="Mistake", win_before=60, win_after=40, best_san="Qxf7+",
             best_pv_san="4. Qxf7#", fen_before=FEN, phase="opening")]
FIELDS = """<my_mistake>I played a slow move</my_mistake>
<opponent_good_move>it defended the pawn</opponent_good_move>
<what_i_should_play>4.Qxf7# at once</what_i_should_play>
<general_fix>when the queen and bishop both hit the weak pawn next to the enemy king, check for mate first</general_fix>
<changed_since_last_attempt>looking for mate</changed_since_last_attempt>
"""
ADD = """<knowledge>
- op: add
  item: D1
  root_cause: opportunity_missed
  entry:
    class: Opportunity
    name: mate on the weak pawn beside the king
    phase: [opening]
    applies_when: my queen and bishop both attack the pawn next to the uncastled enemy king
    how_to_use: take the pawn with the queen when it is defended only by the king
    check: "is the pawn next to the enemy king attacked twice and defended once?"
    exploit: capture it with check or mate
    index: {tags_required: [enemy_king_exposed], tags_boost: [open_file_to_enemy_king]}
</knowledge>"""
ANALYSIS = FIELDS + ADD

@pytest.fixture
def setup(tmp_path, monkeypatch):
    knowledge = tmp_path / "knowledge"
    shutil.copytree(memory.KNOWLEDGE_DIR, knowledge)
    games = tmp_path / "games"
    games.mkdir()
    monkeypatch.setattr(match, "GAMES_DIR", str(games))
    monkeypatch.setattr(match, "CLAUDE_COLOR", chess.WHITE)
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(memory, "KNOWLEDGE_DIR", str(knowledge))
    return knowledge, games

def gate(monkeypatch, passed=True, seen=None):
    """Stand in for the transfer gate (tested in test_transfer.py): it passes or fails at once."""
    def fake(drill, analyst, games_dir, drills_dir, mem_folder=None, save=lambda: None, should_stop=lambda: False):
        if seen is not None:
            seen.append(drill.get("outcome"))
        n = 6 if passed else 3
        drill["transfer"] = [dict(cycle=1, stage="done", tested=8, passed=n, score=n / 8, recall=f"{n // 2}/4", transfer=f"{n - n // 2}/4",
                                  causes={}, passed_gate=passed)]
        return passed
    monkeypatch.setattr(transfer, "gate", fake)

def mating(first="d3"):   # Claude's first answer is the game's slow move; after the feedback it finds the mate
    def player(prompt):
        if "WAS NOT ACCEPTED" not in prompt and first:
            return claude_reply(first, "develops", [(first, "win_at_least 99")])
        return claude_reply("Qxf7#", "the pawn is attacked twice and only the king defends it", [("Qxf7#", "mate")])
    return player

def lesson(fen=FEN, verified=True):
    return dict(ply=1, move_number=4, fen=fen, phase="opening", answer="Qxf7#", how="found on try 2", verified=verified,
                tried=[dict(move="d3", verdict="wrong", what_was_wrong="it ignores the mate", punishment="after 4. d3 g6: win% 100 -> 55",
                            compared="not in top 5, win% 55 vs best 100", claims=["d3 -> win_at_least 99: refuted - win% 55"])],
                correct_idea="queen and bishop both hit the pawn beside the king", top3=["Qxf7# (win% 100.0): 4. Qxf7#"],
                verified_claims=["Qxf7# -> mate - after 4. Qxf7# the enemy king is checkmated"] if verified else [])

def test_new_drill_and_parse():
    d = drills.new_drill(5, SUMMARY)
    assert d["fen"] == FEN and d["color"] == "white" and d["move"] == 4 and d["status"] == "open" and d["format"] == "puzzle"
    assert d["steps"] == 0 and d["hints_used"] == {1: 0, 2: 0, 3: 0} and "attempts" not in d
    assert drills.new_drill(5, dict(turning_point=None)) is None
    found, changes = drills.parse_analysis(ANALYSIS)
    assert found["general_fix"].startswith("when the queen") and changes[0]["op"] == "add"

# --- a whole drill ---------------------------------------------------------------------------------------------------

def test_a_won_drill_learns_from_the_verified_lesson_then_passes_the_gate(setup, monkeypatch):
    knowledge, games = setup
    fake = FakeClaude(player=mating(), verdicts=["wrong", "good"], learning=ANALYSIS)
    monkeypatch.setattr(match, "ask_claude", fake)
    tested = []
    gate(monkeypatch, True, tested)
    seen = []
    monkeypatch.setattr(drills, "progress", lambda d: seen.append(puzzle.progress_line(d)))
    d = drills.run(5, SUMMARY, analyst=FakeAnalyst())
    assert d["status"] == "learned" and d["result"] == "1-0" and d["ended"] == "won" and tested == ["win"] and d["gated"]
    assert d["test_scores"] == dict(first=0.75, final=0.75, tests=1) and drills.load_queue() == []
    assert (d["steps"], d["correct_moves"], d["revealed_moves"], d["first_try_correct"]) == (1, 1, 0, 0)
    assert d["hints_used"] == {1: 1, 2: 0, 3: 0} and d["claims_verified"] == 1 and d["claims_refuted"] == 1
    assert d["lessons"] == dict(verified=1, not_saved=0) and len(fake.learned) == 1
    # the learning call got the verified lesson: what was tried, the punishment, the answer, the verified claim, the top moves
    told = fake.learned[0]
    assert "LESSON 1 (move 4, middlegame)" in told and "tried d3" in told and "Punishment: after 4. d3" in told
    assert "The answer: Qxf7# (found on try 2)" in told and "Verified by code: Qxf7# -> mate" in told and "Engine's top moves:" in told
    assert "STORE THE IDEA, NOT THE MOVE ORDER" in told and "puzzle: step 1, correct 1/20, revealed 0" in told
    added = [c["id"] for c in d["changes"] if c["op"] == "add"]
    m = memory.load(str(knowledge))
    assert len(added) == 1 and memory.find(m, added[0])["stats"]["confidence"] == drills.LEARNED_CONFIDENCE   # raised after transfer
    files = set(os.listdir(games / "drills"))
    assert {"drill_5_4.yaml", "puzzle_5_4.jsonl", "game_drill_5_4_puzzle.pgn", "best_drill_5_4.pgn"} <= files
    assert yaml.safe_load(open(drills.drill_path(d)))["status"] == "learned" and seen[-1] == "puzzle: step 1, correct 1/20, revealed 0"
    kinds = [json.loads(l)["kind"] for l in open(games / "drills" / "puzzle_5_4.jsonl")]
    assert kinds == ["try", "try", "lesson"]
    assert match.GAMES_DIR == str(games) and match.CLAUDE_COLOR == chess.WHITE        # restored afterwards

def test_a_failed_gate_keeps_low_confidence_and_queues_even_after_a_win(setup, monkeypatch):
    knowledge, _ = setup
    monkeypatch.setattr(match, "ask_claude", FakeClaude(player=mating(), verdicts=["wrong", "good"], learning=ANALYSIS))
    gate(monkeypatch, False)
    d = drills.run(5, SUMMARY, analyst=FakeAnalyst())
    m = memory.load(str(knowledge))
    assert d["status"] == "not learned" and d["outcome"] == "win"
    assert memory.find(m, d["changes"][0]["id"])["stats"]["confidence"] == drills.LOW_CONFIDENCE
    assert drills.load_queue() == [dict(drill="drill_5_4.yaml", retry_after_game=10, why="not learned: 3/8", from_game=5)]
    assert os.path.exists(os.path.join(drills.folder(), "best_drill_5_4.pgn"))      # the won game is still kept

def test_a_first_try_win_has_no_lesson_and_makes_no_learning_call(setup, monkeypatch):
    fake = FakeClaude(player=mating(first=None), learning=ANALYSIS)
    monkeypatch.setattr(match, "ask_claude", fake)
    gate(monkeypatch, True)
    d = drills.run(5, SUMMARY, analyst=FakeAnalyst())
    assert d["status"] == "learned" and d["first_try_correct"] == 1 and fake.learned == [] and d["changes"] == [] and d["learned"]
    assert len(memory.entries(memory.load())) == 41

def test_a_capped_drill_that_fails_the_gate_is_queued_and_retried_as_a_new_round(setup, monkeypatch):
    knowledge, games = setup
    monkeypatch.setattr(puzzle, "MAX_CORRECT_MOVES", 2)
    quiet = lambda prompt: claude_reply(next(m for m in legal_moves(prompt) if "#" not in m and "x" not in m))
    monkeypatch.setattr(match, "ask_claude", FakeClaude(player=quiet))
    gate(monkeypatch, False)
    d = drills.run(5, SUMMARY, analyst=FakeAnalyst())
    assert d["status"] == "not learned" and d["result"] == "*" and d["ended"] == "2 correct moves found" and d["correct_moves"] == 2
    assert drills.due(9) == [] and drills.due(10)[0]["drill"] == "drill_5_4.yaml"
    assert drills.run(5, SUMMARY, analyst=FakeAnalyst())["round"] == 1                 # a finished drill is not played again by run()
    monkeypatch.setattr(match, "ask_claude", FakeClaude(player=mating(first=None)))
    gate(monkeypatch, True)
    again = drills.run_due(10, analyst=FakeAnalyst())[0]                               # from the queue: a fresh puzzle, round 2
    assert again["status"] == "learned" and drills.load_queue() == [] and again["round"] == 2 and again["correct_moves"] == 1 and again["steps"] == 1
    first = again["rounds"][0]
    assert {k: first[k] for k in ("round", "status", "result", "steps", "correct_moves", "first_try_correct")} == dict(
        round=1, status="not learned", result="*", steps=2, correct_moves=2, first_try_correct=2)
    assert first["transfer"][0]["passed"] == 3 and again["transfer"][0]["passed"] == 6      # each round keeps its own test
    rounds = [json.loads(l)["round"] for l in open(games / "drills" / "puzzle_5_4.jsonl")]
    assert rounds == [1, 1, 2]                                                         # the puzzle file keeps every round
    game = chess.pgn.read_game(open(games / "drills" / "game_drill_5_4_puzzle.pgn"))
    assert game.headers["Result"] == "1-0" and len(list(game.mainline_moves())) == 1   # the PGN is the new round's game

def test_a_lost_puzzle_is_tested_too(setup, monkeypatch):
    fen = "6k1/8/8/8/8/8/5PPP/3r2K1 w - - 0 40"            # White is being mated on the back rank; every move loses
    a = FakeAnalyst()
    summary = dict(turning_point=dict(move_number=40, san="h3", best_san="g3", fen=fen, win_before=50, phase="endgame"))
    monkeypatch.setattr(match, "ask_claude", FakeClaude())
    gate(monkeypatch, False)
    d = drills.run(7, summary, analyst=a)
    assert d["status"] == "not learned" and d["gated"] and drills.load_queue()[0]["drill"] == "drill_7_40.yaml"

# --- resuming and converting ------------------------------------------------------------------------------------------

def test_a_stopped_drill_continues_from_its_files(setup, monkeypatch):
    knowledge, games = setup
    monkeypatch.setattr(puzzle, "MAX_CORRECT_MOVES", 3)
    quiet = lambda prompt: claude_reply(next(m for m in legal_moves(prompt) if "#" not in m and "x" not in m))
    monkeypatch.setattr(match, "ask_claude", FakeClaude(player=quiet))
    stop = games / "STOP"
    steps = []
    def stop_after_two(d):                                   # games/STOP appears after the second accepted move
        steps.append(d["steps"])
        if d["steps"] == 2:
            stop.write_text("")
    monkeypatch.setattr(drills, "progress", stop_after_two)
    gate(monkeypatch, False)
    with pytest.raises(match.StopRequested):
        drills.run(5, SUMMARY, analyst=FakeAnalyst())
    stop.unlink()
    on_file = yaml.safe_load(open(games / "drills" / "drill_5_4.yaml"))
    assert on_file["status"] == "open" and on_file["steps"] == 2 and on_file["result"] is None
    monkeypatch.setattr(drills, "progress", None)
    fake = FakeClaude(player=quiet)
    monkeypatch.setattr(match, "ask_claude", fake)
    d = drills.run(5, SUMMARY, analyst=FakeAnalyst())        # the restart
    assert d["status"] == "not learned" and d["steps"] == 3 and d["correct_moves"] == 3 and len(fake.moves) == 1   # one more move, not three
    rows = [json.loads(l) for l in open(games / "drills" / "puzzle_5_4.jsonl")]
    assert [r["ply"] for r in rows] == [1, 3, 5]
    game = chess.pgn.read_game(open(games / "drills" / "game_drill_5_4_puzzle.pgn"))
    assert game.headers["FEN"] == FEN and len(list(game.mainline_moves())) == 6   # three moves each: one continuous game

def test_an_old_replay_drill_is_converted_to_a_fresh_puzzle(setup, monkeypatch):
    knowledge, games = setup
    old = dict(game=5, move=4, fen=FEN, phase="opening", win=60, color="white", played="d3", best="Qxf7+", status="unsolved",
               attempts=[dict(attempt=k, outcome="loss", accuracy=80) for k in (1, 2, 3)], analyses=[dict(attempt=1, general_fix="x")],
               changes=[dict(attempt=1, id="P02")], transfer=None, best_attempt=2)
    os.makedirs(games / "drills")
    yaml.safe_dump(old, open(games / "drills" / "drill_5_4.yaml", "w"))
    drills.save_queue([dict(drill="drill_5_4.yaml", retry_after_game=10, why="no win in 3 attempts")])
    monkeypatch.setattr(match, "ask_claude", FakeClaude(player=mating(first=None)))
    gate(monkeypatch, True)
    d = drills.run_due(10, analyst=FakeAnalyst())[0]
    assert d["format"] == "puzzle" and d["round"] == 1 and d["status"] == "learned" and "attempts" not in d
    assert d["converted_from"] == "replay drill with 3 attempts (unsolved)" and d["changes"][0]["id"] == "P02"
    kept = yaml.safe_load(open(games / "drills" / "drill_5_4_old.yaml"))
    assert kept == old                                                                   # the old file is kept as it was
    assert memory.find(memory.load(), "P02")["stats"]["confidence"] == drills.LEARNED_CONFIDENCE   # its old changes still count
    # an old drill that was still in progress is converted the same way when the series comes back to it
    yaml.safe_dump(dict(old, game=6, status="open"), open(games / "drills" / "drill_6_4.yaml", "w"))
    d = drills.run(6, SUMMARY, analyst=FakeAnalyst())
    assert d["format"] == "puzzle" and d["status"] == "learned" and os.path.exists(games / "drills" / "drill_6_4_old.yaml")

# --- the learning call: only verified ideas, stored as ideas ----------------------------------------------------------

def test_a_lesson_without_a_verified_claim_is_logged_but_not_saved(setup, monkeypatch):
    knowledge, games = setup
    monkeypatch.setattr(puzzle, "MAX_STEPS", 1)
    never = lambda prompt: claude_reply("d3", "develops", [("d3", "win_at_least 99")])   # no claim ever holds, also at the reveal
    fake = FakeClaude(player=never, verdicts=["wrong"] * 9, learning=ANALYSIS)
    monkeypatch.setattr(match, "ask_claude", fake)
    gate(monkeypatch, False)
    quiet = FakeAnalyst()
    quiet.set(chess.Board(FEN), [(0, "a3 g6"), (0, "a4 g6"), (0, "b3 g6")])                # this engine does not see the mate either
    d = drills.run(5, SUMMARY, analyst=quiet)
    assert d["revealed_moves"] == 1 and d["lessons"] == dict(verified=0, not_saved=1) and d["learned"]
    assert fake.learned == [] and d["changes"] == [] and len(memory.entries(memory.load())) == 41
    logged = [json.loads(l) for l in open(games / "drills" / "puzzle_5_4.jsonl")][-1]
    assert logged["kind"] == "lesson" and logged["saved"] is False and logged["verified_claims"] == [] and logged["how"] == "revealed"

def test_learning_changes_must_be_ideas_and_examples_must_use_a_lesson_position(setup, monkeypatch):
    d = drills.new_drill(5, SUMMARY)
    moves_in_rule = ANALYSIS.replace("take the pawn with the queen when it is defended only by the king", "play Qxf7# at move 4")
    moves_in_fix = ANALYSIS.replace("check for mate first", "play Qxf7# first")
    other_fen = FIELDS + '<knowledge>\n- {op: add_example, item: D1, root_cause: opportunity_missed, id: O01, example: {move: 4, fen: "8/8/8/8/8/8/8/K6k w - - 0 1", side: mine, note: n}}\n</knowledge>'
    no_note = FIELDS + f'<knowledge>\n- {{op: add_example, item: D1, root_cause: opportunity_missed, id: O01, example: {{move: 4, fen: "{FEN}", side: mine}}}}\n</knowledge>'
    for bad, why in ((moves_in_rule, "names concrete moves or move numbers (Qxf7#, move 4)"), (moves_in_fix, "general_fix names concrete moves or squares (Qxf7#)"),
                     (other_fen, "must be the position of one of the lessons"), (no_note, "needs a note")):
        calls = []
        monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: calls.append(p) or bad)
        drills.learn_from_puzzle(d, [lesson()])
        assert len(calls) == 2 and why in calls[1] and d["changes"] == [] and len(memory.entries(memory.load())) == 41
        assert d["analyses"][-1]["accepted"] is False
    good = FIELDS + (f'<knowledge>\n- {{op: add_example, item: D1, root_cause: opportunity_missed, id: O01, example: {{move: 4, fen: "{FEN}", '
                     'side: mine, note: "4.Qxf7# was mate: the claim mate was verified, the pawn had only the king as defender"}}\n</knowledge>')
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: good)
    found = drills.learn_from_puzzle(d, [lesson()])
    ex = memory.find(memory.load(), "O01")["examples"][0]
    assert ex["fen"] == FEN and "Qxf7#" in ex["note"] and d["changes"] == [dict(attempt=1, id="O01", op="change")]   # moves live in the example
    assert "4.Qxf7#" in found["what_i_should_play"] and d["analyses"][-1]["accepted"]       # concrete moves are fine there

def test_learning_prompt_shows_related_entries_and_the_drills_own(setup, monkeypatch):
    d = drills.new_drill(5, SUMMARY)
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: ANALYSIS)
    drills.learn_from_puzzle(d, [lesson()])
    own = d["changes"][0]["id"]
    assert d["changes"][0]["op"] == "add" and drills.own_ids(d, memory.load()) == {own}
    prompt = drills.analysis_prompt(d, [lesson()])
    block = prompt.split("MEMORY ENTRIES THAT ALREADY COVER THIS KIND OF POSITION")[1].split("Write your drill analysis")[0]
    assert f"[{own}]* mate on the weak pawn beside the king (Opportunity) - when: my queen and bishop" in block
    assert "[OP01] develop and castle" in block and "[OP01]*" not in block     # a seed entry whose tag (my_king_uncastled) is true here
    assert "[P08]" not in block and "[I02]" not in block                       # another phase; no tag in common
    assert "my_king_uncastled" in prompt.split("Tags true in the drill position: ")[1].split("\n")[0]
    assert "class: Plan                # one of: Invariant" in prompt and "one of: Concept" not in prompt
    assert "If one already covers the idea, change THAT entry" in prompt and "general_fix" in prompt

def test_own_ids_from_the_changelog_of_older_drill_files(setup):
    mem = memory.load()
    d = dict(drills.new_drill(5, SUMMARY), changes=[dict(attempt=1, id="P02"), dict(attempt=1, id="O01"), dict(attempt=2, id="P99")])
    memory.save(mem, change="drill 5/4 attempt 1: added P02 (Plan) [D1, plan_wrong]: a plan; example for O01 [D1, plan_wrong]")
    memory.save(mem, change="drill 7/9 attempt 1: added P03 (Plan) [D1, plan_wrong]: another drill's plan")
    assert drills.own_ids(d, memory.load()) == {"P02"}     # not O01 (only an example), not P03 (another drill), not P99 (gone)

REWORD = FIELDS + """<knowledge>
- op: reword
  item: D1
  root_cause: opportunity_missed
  id: {id}
  reason: the second lesson showed the pawn must also be pinned
  fields: {{how_to_use: take the pawn with the queen only when the king is its sole defender and cannot take back}}
</knowledge>"""

def test_a_drill_may_reword_its_own_entry_but_not_a_seed_entry(setup, monkeypatch):
    d = drills.new_drill(5, SUMMARY)
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: ANALYSIS)
    drills.learn_from_puzzle(d, [lesson()])
    own = d["changes"][0]["id"]
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: REWORD.format(id=own))
    drills.learn_from_puzzle(d, [lesson()])
    m = memory.load()
    assert memory.find(m, own)["how_to_use"].endswith("cannot take back") and len(memory.entries(m)) == 42   # reworded, not added
    assert memory.find(m, own)["stats"]["confidence"] == drills.LOW_CONFIDENCE
    assert "the second lesson showed the pawn must also be pinned" in m["changelog"][-1]["change"]
    before = memory.find(m, "O01")["how_to_use"]
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: REWORD.format(id="O01"))
    drills.learn_from_puzzle(d, [lesson()])                                     # a seed entry that has not failed twice
    assert memory.find(memory.load(), "O01")["how_to_use"] == before

def test_learning_adds_without_an_index_or_under_concept_are_rejected(setup, monkeypatch):
    for bad in (ANALYSIS.replace("    index: {tags_required: [enemy_king_exposed], tags_boost: [open_file_to_enemy_king]}\n", ""),
                ANALYSIS.replace("class: Opportunity", "class: Concept")):
        calls = []
        monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: calls.append(p) or bad)
        d = drills.new_drill(5, SUMMARY)
        drills.learn_from_puzzle(d, [lesson()])
        assert d["changes"] == [] and len(memory.entries(memory.load())) == 41 and len(calls) == 2
        assert "Your answer was rejected" in calls[1] and (("index is missing" in calls[1]) or ("Concept is the root" in calls[1]))

def test_too_many_changes_are_rejected_when_a_cap_is_set(setup, monkeypatch):
    monkeypatch.setattr(drills, "MAX_CHANGES", 1)   # no cap by default; a set cap is enforced
    two = FIELDS + "<knowledge>\n" + "\n".join(
        f'- {{op: add_example, item: D1, root_cause: opportunity_missed, id: O01, example: {{move: {n}, fen: "{FEN}", side: mine, note: n}}}}'
        for n in range(2)) + "\n</knowledge>"
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: two)
    d = drills.new_drill(5, SUMMARY)
    drills.learn_from_puzzle(d, [lesson()])
    assert d["changes"] == [] and memory.find(memory.load(), "O01")["examples"] == []

def test_set_confidence_skips_ids_that_were_merged_away(setup):
    d = dict(drills.new_drill(5, SUMMARY), changes=[dict(attempt=1, id="P02"), dict(attempt=2, id="P99")])
    drills.set_confidence(d, drills.LEARNED_CONFIDENCE)
    assert memory.find(memory.load(), "P02")["stats"]["confidence"] == drills.LEARNED_CONFIDENCE

def test_a_finished_drill_without_a_test_gets_one_and_only_once(setup, monkeypatch):
    knowledge, games = setup
    monkeypatch.setattr(match, "ask_claude", FakeClaude(player=mating(), verdicts=["wrong", "good"], learning=ANALYSIS))
    gate(monkeypatch, True)
    d = drills.run(5, SUMMARY, analyst=FakeAnalyst())
    before = dict(d, status="unsolved", gated=False, transfer=None)          # as a drill finished before the gate existed
    before.pop("test_scores")
    drills.save(before)
    drills.save_queue([dict(drill="drill_5_4.yaml", retry_after_game=10, why="not won")])
    fake, tested = FakeClaude(), []
    monkeypatch.setattr(match, "ask_claude", fake)
    gate(monkeypatch, True, tested)
    done = drills.gate_pending(analyst=FakeAnalyst())
    assert [x["status"] for x in done] == ["learned"] and tested == ["win"] and drills.load_queue() == []
    assert fake.moves == [] and fake.learned == [] and done[0]["round"] == 1   # no puzzle replay, no second learning call
    assert drills.gate_pending(analyst=FakeAnalyst()) == []                    # tested drills are left alone

@pytest.mark.skipif(not os.path.exists(match.STOCKFISH), reason="Stockfish not found")
def test_a_real_puzzle_with_stockfish(setup, monkeypatch):   # the real engine: move check, claim check and the reply all work together
    monkeypatch.setattr(review, "REVIEW_DEPTH", 8)
    monkeypatch.setattr(match, "ask_claude", FakeClaude(player=mating()))
    gate(monkeypatch, True)
    d = drills.run(5, SUMMARY)
    rows = [json.loads(l) for l in open(os.path.join(drills.folder(), "puzzle_5_4.jsonl")) if '"try"' in l]
    assert d["status"] == "learned" and rows[0]["move"] == "d3" and not rows[0]["move_pass"] and rows[0]["best_move"] == "Qxf7#"
    assert rows[1]["move"] == "Qxf7#" and rows[1]["accepted"] and rows[1]["rank"] == 1 and rows[1]["claim_results"][0]["ok"]

def test_a_failed_retry_is_due_five_games_after_the_game_it_ran_in_and_parked_after_two_retries(setup, monkeypatch):
    knowledge, games = setup
    monkeypatch.setattr(puzzle, "MAX_CORRECT_MOVES", 2)
    quiet = lambda prompt: claude_reply(next(m for m in legal_moves(prompt) if "#" not in m and "x" not in m))
    monkeypatch.setattr(match, "ask_claude", FakeClaude(player=quiet))
    gate(monkeypatch, False)
    d = drills.run(5, SUMMARY, analyst=FakeAnalyst())
    q = drills.load_queue()[0]
    assert (q["retry_after_game"], q["from_game"]) == (10, 5) and drills.retries(d) == 0     # the first failure: its own game + 5
    assert drills.run_due(9, analyst=FakeAnalyst()) == []
    first = drills.run_due(12, analyst=FakeAnalyst())[0]                                 # retried during game 12, and failed again
    q = drills.load_queue()[0]
    assert first["round"] == 2 and (q["retry_after_game"], q["from_game"]) == (17, 12)   # counted from game 12, not from game 5
    assert drills.due(13) == [] and drills.due(16) == [] and drills.current_game is None  # so it is NOT due again at every later game
    second = drills.run_due(17, analyst=FakeAnalyst())[0]                                # the second retry fails too: parked
    assert second["round"] == 3 and second["status"] == "not learned" and second["parked"].startswith("parked after 2 retries (not learned: 3/8")
    assert drills.load_queue() == [] and drills.run_due(99, analyst=FakeAnalyst()) == []  # never run again
    stored = yaml.safe_load(open(games / "drills" / "drill_5_4.yaml"))
    assert stored["parked"] and len(stored["rounds"]) == 2                               # still in the record, with every round
    assert metrics.drill_stats(str(games), 5)["drills_parked"] == 1

def test_stale_queue_entries_are_moved_or_parked_once(setup):
    knowledge, games = setup
    os.makedirs(games / "drills", exist_ok=True)
    for name, rnd, status in (("drill_6_19.yaml", 1, "not learned"), ("drill_4_19.yaml", 2, "not learned"), ("drill_2_14.yaml", 3, "not learned"),
                              ("drill_5_20.yaml", 2, "open")):
        g, m = name[6:-5].split("_")
        yaml.safe_dump(dict(game=int(g), move=int(m), round=rnd, status=status), open(games / "drills" / name, "w"))
    drills.save_queue([dict(drill="drill_6_19.yaml", retry_after_game=11, why="a"), dict(drill="drill_4_19.yaml", retry_after_game=9, why="b"),
                       dict(drill="drill_2_14.yaml", retry_after_game=7, why="c"), dict(drill="drill_5_20.yaml", retry_after_game=10, why="d")])
    lines = drills.fix_queue(10)
    queue = {q["drill"]: q["retry_after_game"] for q in drills.load_queue()}
    assert queue == {"drill_6_19.yaml": 11, "drill_4_19.yaml": 15, "drill_5_20.yaml": 10}   # never retried: kept; retried once: 10 + 5;
    assert "drill 4/19: due game 9 -> 15" in lines[0] and "drill 2/14: parked after 2 retries (c)" in lines[1]   # a round in progress: kept
    assert yaml.safe_load(open(games / "drills" / "drill_2_14.yaml"))["parked"]
    assert drills.fix_queue(10) == []                                                    # once: the moved entry is new-style now
