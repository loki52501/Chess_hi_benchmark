"""puzzle.py with a scripted engine and a scripted Claude: the move check, the claim checks, the judge, the hints, the
reveal, and the puzzle loop (limits, resume)."""
import json, os
import chess, pytest
import match, memory, puzzle, review
from fakes import FakeAnalyst, FakeClaude, after, claude_reply, judge_reply, legal_moves

MID = "r1bq1rk1/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 20"   # a middlegame, White to move
START = chess.STARTING_FEN                                                        # the opening

def scripted_middlegame():
    a = FakeAnalyst()
    board = chess.Board(MID)   # win%: Bg5 59.1, Be3 55.5, h3 50, a3 48.2, Nd5 45.4
    a.set(board, [(100, "Bg5 h6 Bh4"), (60, "Be3 Bxe3 fxe3"), (0, "h3 d6"), (-20, "a3 d6"), (-50, "Nd5 Nxd5")])
    a.set(after(board, "Kh1"), [(200, "d6 Bg5 h6")])     # not in the top 5 and clearly worse (win% 32.4 for White)
    return a, board

# --- the move check ---------------------------------------------------------------------------------------------

def test_middlegame_move_passes_only_in_the_top_5_and_within_5_points():
    a, board = scripted_middlegame()
    best, close, far, outside = (puzzle.check_move(a, board, board.parse_san(s)) for s in ("Bg5", "Be3", "h3", "Kh1"))
    assert best["passed"] and best["rank"] == 1 and best["gap"] == 0
    assert close["passed"] and close["rank"] == 2 and close["gap"] == 3.6          # top 5 and within 5 win%
    assert not far["passed"] and far["rank"] == 3 and far["gap"] == 9.1           # top 5 but more than 5 below the best
    assert not outside["passed"] and outside["rank"] is None and outside["win"] == 32.4
    assert outside["punishment"] == "after 20. Kh1 d6 21. Bg5 h6: win% 59.1 -> 32.4"
    assert "not in the engine's top 5" in puzzle.compared(outside) and "Bg5" not in puzzle.compared(outside)
    assert "the best move (Bg5)" in puzzle.compared(outside, name_best=True)

def test_opening_move_fails_only_as_a_clear_blunder():
    a, board = FakeAnalyst(), chess.Board(START)
    a.set(board, [(30, "e4 e5"), (25, "d4 d5"), (20, "Nf3 d5"), (15, "c4 e5"), (10, "g3 d5")])   # best 52.8
    a.set(after(board, "g4"), [(150, "d5 Bg2")])    # 36.5: 16.3 below the best
    a.set(after(board, "a4"), [(100, "e5 e4")])     # 40.9: 11.9 below, not in the top 5 - still no blunder
    blunder, odd = puzzle.check_move(a, board, board.parse_san("g4")), puzzle.check_move(a, board, board.parse_san("a4"))
    assert blunder["phase"] == "opening" and not blunder["passed"] and blunder["gap"] > puzzle.OPENING_BLUNDER
    assert odd["passed"] and odd["rank"] is None and "in the opening a move fails only if" in puzzle.compared(odd)

# --- the claims, checked by code ------------------------------------------------------------------------------------

def claim(a, fen, line, expect, my_move=None):
    board = chess.Board(fen)
    c = puzzle.parse_claims(f'- line: "{line}"\n  expect: {expect}\n')[0]
    return puzzle.check_claim(a, board, board.turn, c, board.parse_san(my_move) if my_move else None)

def test_material_gain_counts_the_recapture():
    a = FakeAnalyst()
    free, guarded = "4k3/8/8/4p3/8/5N2/8/4K3 w - - 0 30", "4k3/8/3p4/4p3/8/5N2/8/4K3 w - - 0 30"
    assert claim(a, free, "Nxe5", "material_gain 1")["ok"]
    r = claim(a, free, "Nxe5", "material_gain 3")
    assert not r["ok"] and not r["technical"] and "+1" in r["why"]
    a.set(after(guarded, "Nxe5"), [(300, "dxe5")])                      # the engine's best reply takes back
    r = claim(a, guarded, "Nxe5", "material_gain 1")
    assert not r["ok"] and "dxe5" in r["why"] and "-2" in r["why"]

def test_attacked_and_undefended_claims():
    a = FakeAnalyst()
    knight, queen = "4k3/8/5n2/8/8/8/3B4/4K3 w - - 0 30", "3qk3/8/8/8/8/8/3R4/4K3 w - - 0 30"
    assert claim(a, knight, "Bg5", "piece_attacked black knight")["ok"]
    assert not claim(a, knight, "Be3", "piece_attacked black knight")["ok"]
    assert claim(a, knight, "Bg5", "piece_attacked knight on f6")["ok"]          # a square works as a target too
    assert claim(a, queen, "Kf1", "queen_attacked")["ok"] and not claim(a, queen, "Rh2", "queen_attacked")["ok"]
    r = claim(a, knight, "Bg5", "queen_attacked")
    assert not r["ok"] and r["technical"] and "no piece matching" in r["why"]    # there is no queen: untestable as written
    assert claim(a, knight, "Kd1", "piece_undefended black knight")["ok"]
    assert not claim(a, "4k3/6p1/5n2/8/8/8/8/4K3 w - - 0 30", "Kd1", "piece_undefended black knight")["ok"]

def test_check_mate_and_threat_mate():
    a = FakeAnalyst()
    rook, back_rank = "4k3/8/8/8/8/8/8/R4K2 w - - 0 30", "6k1/5ppp/8/8/8/8/R7/6K1 w - - 0 30"
    assert claim(a, rook, "Re1+", "check")["ok"] and not claim(a, rook, "Ra2", "check")["ok"]
    assert claim(a, back_rank, "Ra8#", "mate")["ok"] and not claim(a, back_rank, "Ra7", "mate")["ok"]
    assert not claim(a, back_rank, "Kg2", "threat_mate")["ok"]                   # the unscripted engine finds no mate
    a.set(after(back_rank, "Kg2", "--"), [(review.MATE_CP - 1, "Ra8#")])         # if Black passes, mate in 1
    assert claim(a, back_rank, "Kg2", "threat_mate")["ok"]
    assert claim(a, back_rank, "Ra8#", "threat_mate")["ok"]                      # already mate

def test_win_at_least_and_opponent_best_reply():
    a, fen = FakeAnalyst(), "6k1/5ppp/8/8/8/8/R7/6K1 w - - 0 30"
    a.set(after(fen, "Kg2"), [(-200, "h6 Kf3"), (-205, "g6 Kf3"), (-600, "Kf8 Ra8+")])   # Black to move: White stands at 67.6%
    assert claim(a, fen, "Kg2", "win_at_least 60")["ok"]
    r = claim(a, fen, "Kg2", "win_at_least 80")
    assert not r["ok"] and "67.6" in r["why"]
    assert claim(a, fen, "Kg2", "opponent_best_reply h6")["ok"]
    assert "equally good" in claim(a, fen, "Kg2", "opponent_best_reply g6")["why"]   # within 2 win% of the best: accepted
    r = claim(a, fen, "Kg2", "opponent_best_reply Kf8")
    assert not r["ok"] and "best reply is h6" in r["why"]
    assert claim(a, fen, "Kg2 h6", "opponent_best_reply Kf3")["technical"]           # the line must end on my move

def test_stops_threat():
    a, fen = FakeAnalyst(), "6k1/5ppp/8/8/8/2q5/5PPP/R5K1 w - - 0 30"              # Black threatens Qxa1+
    a.set(chess.Board(fen), [(0, "Rb1 Qc2")])
    ok = claim(a, fen, "Rb1", "stops_threat Qxa1+")                               # if I pass it is mate; after Rb1 it wins nothing
    assert ok["ok"] and "gains the opponent +50.0 win%; after 30. Rb1 it gains +0.0" in ok["why"]
    gone = claim(a, fen, "Ra8+", "stops_threat Qxa1+")                            # after the check the move is not even legal
    assert gone["ok"] and "no longer possible" in gone["why"]
    no = claim(a, fen, "Kh1", "stops_threat Qxa1+")                               # Kh1 changes nothing: still mate
    assert not no["ok"] and not no["technical"] and "it gains +50.0" in no["why"]
    assert not claim(a, fen, "Rb1", "stops_threat Qc2")["ok"]                      # Qc2 was never a threat (gains nothing)

def test_an_illegal_line_or_an_unknown_type_is_refuted_as_a_technicality():
    a, fen = FakeAnalyst(), "4k3/8/8/4p3/8/5N2/8/4K3 w - - 0 30"
    bad = claim(a, fen, "Nxe5 Qd4", "material_gain 1")
    assert not bad["ok"] and bad["technical"] and "illegal line: Qd4 is not a legal move after 30. Nxe5" in bad["why"]
    assert claim(a, fen, "Nxe5", "wins_the_game")["technical"]
    # forgiving about notation: move numbers, '...', long form, and a line that leaves my own move out
    assert claim(a, fen, "30.Nf3xe5 30...Kd8", "material_gain 1")["ok"]
    assert claim(a, fen, "Kd8", "material_gain 1", my_move="Nxe5")["ok"]
    assert claim(a, fen, "", "material_gain 1", my_move="Nxe5")["ok"]            # an empty line means just my move

def test_parse_claims_reads_the_documented_format_and_keeps_three():
    text = ('- line: "exd6 Nd4xc6"          # moves from the current position\n  expect: queen_attacked\n  target: black queen\n'
            "- line: Nf5\n  expect: material_gain\n  n: 3\n- expect: threat_mate\n- line: Qh5\n  expect: check\n")
    claims = puzzle.parse_claims(text)
    assert claims == [dict(line="exd6 Nd4xc6", expect="queen_attacked", arg="black queen"), dict(line="Nf5", expect="material_gain", arg="3"),
                      dict(line="", expect="threat_mate", arg="")]

# --- the judge ---------------------------------------------------------------------------------------------------

def test_judge_sees_the_engine_data_but_not_the_knowledge_and_judges_the_idea(monkeypatch):
    a, board = scripted_middlegame()
    chk = puzzle.check_move(a, board, board.parse_san("Be3"))
    refuted = puzzle.check_claims(a, board, chess.WHITE, [dict(line="Be3", expect="win_at_least", arg="90")], board.parse_san("Be3"))
    seen = []
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: seen.append(p) or judge_reply("good", hint="the bishop on Bg5 pins"))
    judged = puzzle.ask_judge(board, chess.WHITE, "Be3", "trades the active bishop", refuted, chk, 1)
    assert judged["verdict"] == "good"                           # the verdict is the judge's: a verified claim is not needed for it
    assert "Give 'wrong' ONLY when the main idea is wrong" in seen[0] and "Never reject a move for wording" in seen[0]
    assert "an inexact material count" in seen[0] and "A 'good' or 'partly' verdict lets a sound move be played" in seen[0]
    assert all(t in seen[0] for t in ("ENGINE'S TOP 5 MOVES", "Bg5 (win% 59.1): 20. Bg5 h6 21. Bh4", "REFUTED", MID, "trades the active bishop"))
    assert "KNOWLEDGE" not in seen[0] and "GAME STATE" not in seen[0]                                # not Claude's own prompt
    assert judged["hint"] == puzzle.FALLBACK_HINTS[1]                                                # the hint named a move: replaced
    bar = puzzle.check_claims(a, board, chess.WHITE, [dict(line="Be3", expect="win_at_least", arg="50")], board.parse_san("Be3"))
    held = puzzle.check_claims(a, board, chess.WHITE, [dict(line="Be3", expect="material_gain", arg="0")], board.parse_san("Be3"))
    assert bar[0]["ok"] and not puzzle.counting(bar) and puzzle.counting(held)   # for MEMORY a win% bar alone still does not count
    assert "<best_claims>" in puzzle.judge_prompt(board, chess.WHITE, "Be3", "r", held, chk, 3, best_claims=True)

def test_engine_move_names_are_scrubbed_before_hint_3():
    text = puzzle.scrub("You missed 20.Bg5 and Be3; h3 is slow. The bishop on g5 matters.", ["Bg5", "Be3", "h3"], keep=["h3"])
    assert text == "You missed [a better move] and [a better move]; h3 is slow. The bishop on g5 matters."

# --- one step: tries, hints, the reveal --------------------------------------------------------------------------------

@pytest.fixture
def table(tmp_path, monkeypatch):   # a drills folder with match pointed at it, as drills.run does
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    monkeypatch.setattr(match, "CLAUDE_COLOR", chess.WHITE)
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    return tmp_path

def drill_at(fen, **more):
    return dict(dict(game=5, move=chess.Board(fen).fullmove_number, fen=fen, color="white", round=1), **more)

def rows_of(drill):
    return [json.loads(l) for l in open(puzzle.rows_path(drill))]

def test_rejected_tries_get_the_punishment_and_graded_hints_then_the_reveal(table, monkeypatch):
    a, board = scripted_middlegame()
    a.set(after(board, "Bg5"), [(-100, "h6 Bh4")])
    drill = drill_at(MID)
    answers = iter([claude_reply("Kh1", "tucks the king away", [("Kh1", "win_at_least 55")]),      # fails the move check
                    claude_reply("h3", "stops a pin", [("h3 Qh4", "material_gain 1")]),             # top 5 but 9 points short
                    claude_reply("Be3", "trades bishops", [("Be3", "win_at_least 90")]),            # passes; the idea is judged wrong
                    claude_reply("Bg5", "pins the knight", [("Bg5", "win_at_least 55"), ("Bg5", "material_gain 0")])])   # the restatement
    best_claims = '- line: "Bg5"\n  expect: win_at_least 55\n- line: "Bg5"\n  expect: mate\n'
    fake = FakeClaude(player=lambda p: next(answers), verdicts=["wrong", "wrong", "wrong", "good"],
                      judge=None)
    fake.judge = lambda p: judge_reply(fake.verdicts.pop(0), idea="the pin on the knight wins time", wrong="it ignores Bg5 and the pin",
                                       hint="the f6 knight is short of defenders", best_claims=best_claims)
    monkeypatch.setattr(match, "ask_claude", fake)
    gb = __import__("gameboard").GameBoard(puzzle.label(drill), chess.WHITE)
    rows = []
    move, row = puzzle.step(drill, board, gb, a, rows)
    assert board.san(move) == "Bg5" and row["kind"] == "reveal" and row["revealed"] and not row["accepted"]
    assert [r["move"] for r in rows] == ["Kh1", "h3", "Be3", "Bg5"] and [r["try"] for r in rows] == [1, 2, 3, 4]
    assert [r["move_pass"] for r in rows[:3]] == [False, False, True] and [r["hint_level"] for r in rows] == [1, 2, 3, 3]
    first, second, third, restate = fake.moves
    assert "PUZZLE DRILL" in first and "TRY 1 WAS NOT ACCEPTED" not in first and "KNOWLEDGE for this position" in first
    # try 2 sees try 1's move, reason, punishment, comparison, claim results, the judge and hint 1 - and no engine move for White
    told = second.split("TRY 1 WAS NOT ACCEPTED")[1]
    assert "THE PUNISHMENT: after 20. Kh1 d6 21. Bg5 h6: win% 59.1 -> 32.4" in told and "Your reason: tucks the king away" in told
    assert "not in the engine's top 5; win% 32.4 against 59.1 for the best move" in told
    assert "Kh1 -> win_at_least 55: REFUTED - after 20. Kh1 the engine gives me win% 32.4" in told
    assert "HINT 1: the f6 knight is short of defenders" in told and "it ignores [a better move] and the pin" in told
    assert "Bg5" not in told.replace("21. Bg5", "") and "Be3" not in told          # only inside the opponent's refutation line
    told = third.split("TRY 2 WAS NOT ACCEPTED")[1]
    assert "rank 3 of the engine's top 5" in told and "HINT 2:" in told and "illegal line: Qh4" in told and "Be3 (win%" not in told
    # the reveal (hint 3): the top 3 with win% and lines, the best move, the judge's idea, and only the VERIFIED judge claims
    told = restate.split("THREE TRIES WERE NOT ACCEPTED")[1]
    assert "1. Bg5 (win% 59.1): 20. Bg5 h6 21. Bh4" in told and "2. Be3 (win% 55.5)" in told and "3. h3 (win% 50.0)" in told
    assert "The best move is Bg5." in told and "the pin on the knight wins time" in told
    assert "Bg5 -> win_at_least 55: VERIFIED" in told and "mate" not in told.split("Claims for it")[1]
    assert rows[2]["top3"][0]["san"] == "Bg5" and rows[0]["top3"] is None and row["top3"][2]["san"] == "h3"
    assert row["verdict"] == "good" and row["claim_results"][1]["ok"] and row["best_claim_results"][1]["ok"] is False
    assert rows_of(drill) == rows                                                     # every try is on file as it happened
    t = puzzle.tally(rows)
    assert t == dict(steps=1, correct_moves=0, revealed_moves=1, first_try_correct=0, hints_used={1: 1, 2: 1, 3: 1},
                     claims_verified=2, claims_refuted=3)

def test_only_a_wrong_idea_rejects_a_move_that_passes(table, monkeypatch):
    a, board = scripted_middlegame()
    drill, gb = drill_at(MID), __import__("gameboard").GameBoard("x", chess.WHITE)
    fake = FakeClaude(player=lambda p: claude_reply("Be3", claims=[("Be3", "material_gain 0")]),
                      judge=lambda p: judge_reply("wrong" if len(fake.judged) == 1 else "partly", wrong="the material count is one pawn off"))
    monkeypatch.setattr(match, "ask_claude", fake)
    rows = []
    move, row = puzzle.step(drill, board, gb, a, rows)
    assert board.san(move) == "Be3" and row["accepted"] and row["try"] == 2 and len(rows) == 2 and not rows[0]["accepted"]   # wrong, then partly
    assert "The move itself was good enough: the idea behind it was wrong" in rows[0]["feedback"] and "THE ENGINE LINE AFTER YOUR MOVE" in rows[0]["feedback"]
    assert row["verdict"] == "partly" and row["hint"] is None and [t["san"] for t in row["top3"]] == ["Bg5", "Be3", "h3"]
    note = puzzle.after_note(row)                                                 # shown with the next position: no second ask
    assert "YOUR LAST PUZZLE MOVE Be3 was accepted" in note and "1. Bg5 (win% 59.1)" in note
    assert "NOTE ON YOUR LAST REASON (the move was right; this detail was not): the material count is one pawn off" in note
    assert "NOTE ON YOUR LAST REASON" not in puzzle.after_note(dict(row, verdict="good"))

def test_a_partly_verdict_is_accepted_at_once_without_a_verified_claim_and_the_note_follows(table, monkeypatch):
    monkeypatch.setattr(puzzle, "MAX_CORRECT_MOVES", 2)
    player = lambda p: claude_reply(legal_moves(p)[0], claims=[(legal_moves(p)[0], "win_at_least 99")])     # no claim ever holds
    fake = FakeClaude(player=player, judge=lambda p: judge_reply("partly", wrong="you overstate the advantage"))
    monkeypatch.setattr(match, "ask_claude", fake)
    drill = drill_at(START)
    puzzle.play(drill, FakeAnalyst())
    rows = rows_of(drill)
    assert [(r["try"], r["accepted"], r["verdict"]) for r in rows] == [(1, True, "partly"), (1, True, "partly")] and len(fake.moves) == 2
    assert not any(c["ok"] for r in rows for c in r["claim_results"]) and drill["first_try_correct"] == 2
    assert "NOTE ON YOUR LAST REASON" in fake.moves[1] and "you overstate the advantage" in fake.moves[1] and "NOTE ON" not in fake.moves[0]
    assert puzzle.lessons(rows) == []                                             # nothing failed, so there is nothing to learn

def test_a_bad_move_is_never_accepted_whatever_the_judge_says(table, monkeypatch):
    a, board = scripted_middlegame()
    drill, gb = drill_at(MID), __import__("gameboard").GameBoard("x", chess.WHITE)
    fake = FakeClaude(player=lambda p: claude_reply("Kh1", claims=[("Kh1", "win_at_least 10")]), verdicts=["good"] * 4)
    monkeypatch.setattr(match, "ask_claude", fake)
    move, row = puzzle.step(drill_at(MID, game=6), board, gb, a, [])
    assert row["revealed"] and board.san(move) == "Bg5"

def test_in_the_opening_the_judge_alone_decides_unless_it_is_a_blunder(table, monkeypatch):
    a, board = FakeAnalyst(), chess.Board(START)
    a.set(board, [(30, "e4 e5"), (25, "d4 d5"), (20, "Nf3 d5"), (15, "c4 e5"), (10, "g3 d5")])
    a.set(after(board, "g4"), [(150, "d5 Bg2")])
    gb = __import__("gameboard").GameBoard("x", chess.WHITE)
    monkeypatch.setattr(match, "ask_claude", FakeClaude(player=lambda p: claude_reply("a4", claims=[("a4", "material_gain 0")])))
    move, row = puzzle.step(drill_at(START), board, gb, a, [])
    assert board.san(move) == "a4" and row["accepted"] and row["rank"] is None and row["try"] == 1   # no ranking in the opening
    monkeypatch.setattr(match, "ask_claude", FakeClaude(player=lambda p: claude_reply("g4", claims=[("g4", "win_at_least 30")])))
    move, row = puzzle.step(drill_at(START, game=6), board, gb, a, [])
    assert row["revealed"] and board.san(move) == "e4"                              # the blunder check fails: never accepted

# --- the whole puzzle: limits, a win, resuming ---------------------------------------------------------------------------

def test_advances_only_after_acceptance_and_stops_at_the_correct_move_cap(table, monkeypatch):
    monkeypatch.setattr(puzzle, "MAX_CORRECT_MOVES", 2)
    fake = FakeClaude(verdicts=["wrong", "good", "good"])
    monkeypatch.setattr(match, "ask_claude", fake)
    drill = drill_at(START)
    result, why = puzzle.play(drill, FakeAnalyst())
    rows = rows_of(drill)
    assert (result, why) == ("*", "cap") and [r["accepted"] for r in rows] == [False, True, True]
    assert rows[0]["fen"] == rows[1]["fen"] != rows[2]["fen"] and [r["ply"] for r in rows] == [1, 1, 3]   # same position until accepted
    assert drill["steps"] == 2 and drill["correct_moves"] == 2 and drill["first_try_correct"] == 1 and drill["hints_used"][1] == 1
    game = chess.pgn.read_game(open(table / "game_drill_5_1_puzzle.pgn"))
    assert len(list(game.mainline_moves())) == 4 and "2 correct moves" in game.headers["Termination"]   # 2 moves each: Stockfish replied
    assert "YOUR LAST PUZZLE MOVE" in fake.moves[2] and "YOUR LAST PUZZLE MOVE" not in fake.moves[0]
    assert puzzle.progress_line(drill) == "puzzle: step 2, correct 2/2, revealed 0"

def test_reveals_do_not_count_as_correct_and_the_step_limit_ends_the_puzzle(table, monkeypatch):
    monkeypatch.setattr(puzzle, "MAX_STEPS", 2)
    monkeypatch.setattr(match, "ask_claude", FakeClaude(verdicts=["wrong"] * 20))
    drill = drill_at(START)
    result, why = puzzle.play(drill, FakeAnalyst())
    assert (result, why) == ("*", "steps") and drill["steps"] == 2 and drill["correct_moves"] == 0 and drill["revealed_moves"] == 2
    assert [r["kind"] for r in rows_of(drill)] == ["try", "try", "try", "reveal"] * 2

def test_a_mate_ends_the_puzzle_with_the_result(table, monkeypatch):
    fen = "6k1/5ppp/8/8/8/8/R7/6K1 w - - 0 30"
    monkeypatch.setattr(match, "ask_claude", FakeClaude(player=lambda p: claude_reply("Ra8#", "back-rank mate", [("Ra8#", "mate")])))
    drill = drill_at(fen)
    assert puzzle.play(drill, FakeAnalyst()) == ("1-0", "game over") and drill["correct_moves"] == 1
    assert chess.pgn.read_game(open(table / "game_drill_5_30_puzzle.pgn")).headers["Result"] == "1-0"

def test_a_stopped_puzzle_resumes_on_the_same_position_with_its_tries(table, monkeypatch):
    class Stop(Exception):
        pass
    calls = []
    def player(prompt):
        calls.append(prompt)
        if len(calls) == 3:
            raise Stop()                    # the run dies during the second try of the second position
        return claude_reply(legal_moves(prompt)[0])
    monkeypatch.setattr(match, "ask_claude", FakeClaude(player=player, verdicts=["good", "wrong"]))
    drill = drill_at(START)
    with pytest.raises(Stop):
        puzzle.play(drill, FakeAnalyst())
    before = rows_of(drill)
    assert [(r["ply"], r["try"], r["accepted"]) for r in before] == [(1, 1, True), (3, 1, False)]
    monkeypatch.setattr(puzzle, "MAX_CORRECT_MOVES", 2)
    fake = FakeClaude()
    monkeypatch.setattr(match, "ask_claude", fake)
    again = drill_at(START)                 # a new process: only the files are left
    result, why = puzzle.play(again, FakeAnalyst())
    rows = rows_of(again)
    assert [(r["ply"], r["try"], r["accepted"]) for r in rows] == [(1, 1, True), (3, 1, False), (3, 2, True)]
    assert "TRY 1 WAS NOT ACCEPTED" in fake.moves[0] and rows[2]["fen"] == before[1]["fen"]   # same position, next try, with the feedback
    assert (result, why) == ("*", "cap") and again["correct_moves"] == 2 and again["hints_used"][1] == 1

def test_stop_request_is_honoured_between_tries(table, monkeypatch):
    monkeypatch.setattr(match, "ask_claude", FakeClaude())
    with pytest.raises(match.StopRequested):
        puzzle.play(drill_at(START), FakeAnalyst(), should_stop=lambda: True)

# --- lessons ---------------------------------------------------------------------------------------------------------

def test_lessons_are_the_positions_that_needed_help_and_only_verified_ones_count(table, monkeypatch):
    monkeypatch.setattr(puzzle, "MAX_STEPS", 3)
    answers = {}
    def player(prompt):   # position 1: right at once; positions 2 and 3: one failed try; in position 3 no claim ever holds
        fen = prompt.split("FEN: ")[1].split("\n")[0]
        n = answers[fen] = answers.get(fen, 0) + 1
        move = legal_moves(prompt)[0]
        return claude_reply(move, claims=[(move, "win_at_least 99")] if len(answers) == 3 else None)
    monkeypatch.setattr(match, "ask_claude", FakeClaude(player=player, verdicts=["good", "wrong", "good", "wrong", "partly"]))
    drill = drill_at(START)
    puzzle.play(drill, FakeAnalyst())
    found = puzzle.lessons(rows_of(drill))
    # position 3 was accepted (partly, no verified claim) - but without a verified claim its lesson may not be saved
    assert [(l["ply"], l["how"], l["verified"]) for l in found] == [(3, "found on try 2", True), (5, "found on try 2", False)]
    assert found[0]["tried"][0]["verdict"] == "wrong" and found[0]["tried"][0]["punishment"].startswith("after 2.")
    assert found[0]["verified_claims"] and len(found[0]["top3"]) == 3 and found[1]["verified_claims"] == []
