"""examples.py: stored examples get their position and teaching data, and the ones similar to the position on the
board are shown in the prompt - but never the very same position in a transfer test."""
import json, os
import chess, pytest, yaml
import examples, features, gameboard, match, memory, transfer, tuning
from fakes import FakeAnalyst, FakeClaude, claude_reply, judge_reply, legal_moves

MID = "r1bq1rk1/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 20"
NEAR = "r1bq1rk1/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N1P/PPP2PP1/R1BQ1RK1 w - - 0 21"       # the same middlegame with h3 played
FAR = "8/5pk1/6p1/8/8/1P6/P4PPP/3R2K1 w - - 0 40"                                       # a rook endgame
TEACH = dict(played="Kh1", played_win=32.4, punishment="after 20. Kh1 d6 21. Bg5 h6", right="Bg5", right_win=59.1,
             reason="the pin on the knight wins time. Verified: Bg5 -> piece_attacked: the knight on f6 is attacked")

def with_example(fen=MID, entry="P02", **fields):   # memory with one enriched example on an entry
    mem = memory.load()
    memory.find(mem, entry)["examples"].append(dict(game=3, move=20, fen=fen, side="mine", note="20.Kh1 lost time; 20.Bg5 pins"))
    examples.enrich(mem, {" ".join(fen.split()[:4]): dict(TEACH, **fields)})
    memory.save(mem, change="test: an example")
    return memory.load()

def test_describe_and_similarity():
    a, b, c = examples.describe(MID), examples.describe(NEAR), examples.describe(FAR)
    assert a["mover"] == "white" and a["phase"] == "middlegame" and a["material"] == "KQRRBBNNP-KQRRBBNNP" and a["pawns"].startswith("P:a2,b2,c2,d3,e4")
    assert examples.similarity(a, a) == 1.0 and 0.8 < examples.similarity(a, b) < 1.0 and examples.similarity(a, c) < 0.4
    assert examples.same_position(MID, MID.replace("0 20", "7 31")) and not examples.same_position(MID, NEAR)
    assert examples.describe("not a fen") is None

def test_enriched_example_is_valid_memory_and_renders_the_teaching_form():
    mem = with_example()
    ex = memory.find(mem, "P02")["examples"][-1]
    assert ex["tags"] == features.tags(chess.Board(MID), chess.WHITE) and ex["phase"] == "middlegame" and ex["mover"] == "white" and ex["right"] == "Bg5"
    assert memory.problems(mem) == []                                     # the new fields are part of the contract
    text = examples.render(memory.find(mem, "P02"), ex)
    assert text.startswith("Similar position (game 3, move 20) - what it shares with this one: ")       # the key feature, in words
    assert "\n  WORKED: Bg5 (win% 59.1) - the pin on the knight wins time." in text                      # the move that worked
    assert "\n  FAILED: Kh1, refuted after 20. Kh1 d6 21. Bg5 h6 (win% fell to 32.4)." in text            # the move that failed
    here = examples.describe(MID)
    now = examples.render(memory.find(mem, "P02"), ex, here, chess.Board(MID))
    assert "Kh1 is legal here too: do not play it unless you can show why this position differs." in now
    assert "is legal here too" not in examples.render(memory.find(mem, "P02"), ex, here, chess.Board())   # not a legal move there
    assert "\n  Rule [P02] central pawn break: prepare a pawn break in the centre" in text      # the example and its idea are linked
    bare = dict(game=1, move=8, fen=MID, side="mine", note="8.O-O left the knight loose", tags=[], pawns="P:|p:")
    assert "Similar position (game 1, move 8)\n  8.O-O left the knight loose" in examples.render(memory.find(mem, "P02"), bare)

def test_similar_examples_need_the_same_phase_side_and_a_minimum_score():
    mem = with_example()
    near = examples.similar(mem, chess.Board(NEAR))
    assert [(x["id"], x["game"], x["move"], x["played"], x["right"]) for x in near] == [("P02", 3, 20, "Kh1", "Bg5")] and near[0]["score"] >= 0.8
    assert examples.label(near) == [f"P02@g3m20:{near[0]['score']}"] and examples.block(near).startswith("SIMILAR POSITIONS FROM YOUR OWN GAMES")
    assert examples.similar(mem, chess.Board(FAR)) == []                                  # another phase
    assert examples.similar(mem, chess.Board(NEAR.replace(" w ", " b "))) == []            # the other side to move
    tuning.apply("example_min_similarity", None, 0.95, "test", "5/20", [])
    assert examples.similar(mem, chess.Board(NEAR)) == []                                  # below the minimum now
    assert [x["score"] for x in examples.similar(mem, chess.Board(MID))] == [1.0] and examples.block([]) == ""   # the same position scores 1

def test_example_count_and_token_budget():
    mem = with_example()
    for k, fen in enumerate((NEAR, NEAR.replace("PPP2PP1", "PP3PP1").replace("2NP1N1P", "2PP1N1P")), 1):   # two more similar positions
        memory.find(mem, "P03")["examples"].append(dict(game=4, move=20 + k, fen=fen, side="mine", note="n"))
        examples.enrich(mem, {" ".join(fen.split()[:4]): TEACH})
    board = chess.Board(MID)
    assert len(examples.similar(mem, board)) == 2                                          # examples_shown is 2
    tuning.apply("examples_shown", None, 3, "test", "5/20", [])
    tuning.apply("example_budget", None, 500, "test", "5/20", [])
    three = examples.similar(mem, board)
    assert len(three) == 3 and sum(memory.estimate_tokens(x["text"]) for x in three) <= tuning.value("example_budget")
    tuning.apply("example_budget", None, 200, "test", "5/20", [])
    assert len(examples.similar(mem, board)) == 1                                          # only what fits the budget
    tuning.apply("examples_shown", None, 0, "test", "5/20", [])
    assert examples.similar(mem, board) == []

def test_backfill_fills_stored_examples_from_the_puzzle_transfer_and_review_files(tmp_path, monkeypatch):
    games = tmp_path / "games"
    (games / "drills").mkdir(parents=True)
    monkeypatch.setattr(match, "GAMES_DIR", str(games))
    mem = memory.load()
    for entry, fen in (("P02", MID), ("P03", NEAR), ("P04", FAR)):
        memory.find(mem, entry)["examples"].append(dict(game=3, move=20, fen=fen, side="mine", note="n"))
    memory.save(mem, change="test")
    common = dict(kind="try", ply=1, fen=MID, phase="middlegame", best_move="Bg5", best_win=59.1)
    rows = [dict(common, **{"try": 1}, move="Kh1", win=32.4, accepted=False, revealed=False, punishment="after 20. Kh1 d6: win% 59.1 -> 32.4",
                 correct_idea="pin first", claim_results=[]),
            dict(common, **{"try": 2}, move="Bg5", win=59.1, accepted=True, revealed=False, correct_idea="the pin wins time",
                 claim_results=[dict(line="Bg5", expect="piece_attacked", arg="knight", ok=True, why="the knight on f6 is attacked"),
                                dict(line="Bg5", expect="win_at_least", arg="50", ok=True, why="win% 59")])]
    (games / "drills" / "puzzle_3_20.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    (games / "drills" / "transfer_3_20_1.jsonl").write_text(json.dumps(dict(n=1, fen=NEAR, move="a3", win=40.0, best_move="Bg5", best_win=58.0,
                                                                         passed=False, correct_idea="develop with a threat")))
    (games / "review_4.jsonl").write_text(json.dumps(dict(ply=79, player="Claude", fen_before=FAR, san="Rd7", cls="Mistake", win_before=60.0, win_after=45.0,
                                                          best_san="Kf1", best_pv_san="40. Kf1 Kf6", line_after="40. Rd7 Kf6 41. Rb7")))
    assert examples.backfill() == 3 and examples.backfill() == 0                          # filled once; nothing left the second time
    m = memory.load()
    a, b, c = (memory.find(m, x)["examples"][-1] for x in ("P02", "P03", "P04"))
    assert (a["played"], a["played_win"], a["right"], a["right_win"]) == ("Kh1", 32.4, "Bg5", 59.1) and a["punishment"] == "after 20. Kh1 d6"
    assert a["reason"] == "the pin wins time Verified: Bg5 -> piece_attacked: the knight on f6 is attacked"    # win_at_least is not a reason
    assert (b["played"], b["right"], b["reason"]) == ("a3", "Bg5", "develop with a threat") and b["tags"] is not None
    assert (c["played"], c["right"], c["punishment"], c["phase"]) == ("Rd7", "Kf1", "after 40. Rd7 Kf6 41. Rb7", "endgame")
    assert "examples: filled position data and teaching fields for 3 examples" in m["changelog"][-1]["change"]

# --- in the prompts --------------------------------------------------------------------------------------------------------

def test_a_game_prompt_shows_the_similar_example_and_logs_it(tmp_path, monkeypatch):
    with_example()
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    asked = []
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: asked.append(p) or "<cited>P02</cited><move>Bg5</move>")
    gb = gameboard.GameBoard(1, chess.WHITE)
    move, info = gb.choose_move(chess.Board(MID))                                          # a real game: the exact position is shown too
    assert "SIMILAR POSITIONS FROM YOUR OWN GAMES" in asked[0] and "FAILED: Kh1" in asked[0] and "WORKED: Bg5" in asked[0]
    assert asked[0].index("KNOWLEDGE for this position") < asked[0].index("SIMILAR POSITIONS") < asked[0].index("MIDDLEGAME:")
    assert info["examples"] == ["P02@g3m20:1.0"] and info["example_moves"] == [dict(played="Kh1", right="Bg5")] and info["memory"] is True
    assert memory.estimate_tokens(asked[0]) <= gameboard.PROMPT_TOKENS

def test_a_transfer_test_never_shows_the_example_of_its_own_position(tmp_path, monkeypatch):
    with_example()
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    drill = dict(game=3, move=20, fen=MID, color="white")
    def position(fen):
        fake = FakeClaude(player=lambda p: claude_reply("Kh1"), judge=lambda p: judge_reply("wrong") + "<covering_entry>P02</covering_entry>")
        monkeypatch.setattr(match, "ask_claude", fake)
        row = transfer.test_position(drill, dict(n=1, kind="recall", source="puzzle_3_20", ply=1, fen=fen, best="Bg5", how="t"), FakeAnalyst())
        return row, fake.tests[0]
    same, asked = position(MID)
    assert "Similar position" not in asked and same["examples"] == [] and same["example_shown"] is False    # recall is not reading the answer
    near, asked = position(NEAR)
    assert "Similar position (game 3, move 20)" in asked and "FAILED: Kh1" in asked and near["example_shown"] and near["examples"][0].startswith("P02@g3m20:")
    # the example showed Kh1 being refuted and Kh1 was played again: that is "not applied", whatever else is true
    assert near["played_refuted_example"] and near["cause"] == "not_applied" and not near["followed_example"]
    assert transfer.score([dict(near, kind="recall")])["example_shown"] == 1
