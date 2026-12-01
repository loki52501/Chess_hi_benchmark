import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # so "import review" finds the repo files
import chess, chess.engine, chess.pgn, pytest
import match, review

# --- win% and accuracy -------------------------------------------------------

def test_win_pct_even_is_50():
    assert review.win_pct(0) == 50

def test_win_pct_is_symmetric():
    for cp in (35, 100, 250, 900):
        assert review.win_pct(cp) + review.win_pct(-cp) == pytest.approx(100)

def test_win_pct_known_values():
    assert review.win_pct(100) == pytest.approx(59.1, abs=0.1)
    assert review.win_pct(-300) == pytest.approx(24.9, abs=0.1)
    assert review.win_pct(review.MATE_CP) > 99.9 and review.win_pct(-review.MATE_CP) < 0.1

def test_move_accuracy_range():
    assert review.move_accuracy(0) == pytest.approx(100, abs=0.001)
    assert review.move_accuracy(100) == 0
    assert 0 < review.move_accuracy(10) < review.move_accuracy(5) < 100

# --- class boundaries ----------------------------------------------------------

def cls(loss):   # a normal non-best move from an equal position
    return review.classify(loss, played_best=False, cp_best=0, cp_after=0, win_best=50)

@pytest.mark.parametrize("loss, expected", [
    (0, "Excellent"), (1.99, "Excellent"), (2, "Good"), (4.99, "Good"), (5, "Inaccuracy"),
    (9.99, "Inaccuracy"), (10, "Mistake"), (19.99, "Mistake"), (20, "Blunder"), (60, "Blunder")])
def test_loss_boundaries(loss, expected):
    assert cls(loss) == expected

def test_great_needs_15_percent_gap():
    assert review.classify(0, True, 300, 300, win_best=70, win_second=55) == "Great"
    assert review.classify(0, True, 300, 300, win_best=70, win_second=55.1) == "Best"
    assert review.classify(0, True, 300, 300, win_best=70, win_second=None) == "Best"   # only one legal move

def test_recapture_is_never_great():
    assert review.classify(0, True, 300, 300, win_best=90, win_second=10, recapture=True) == "Best"
    assert review.classify(0, True, 300, 300, win_best=90, win_second=10, recapture=False) == "Great"

def test_miss_boundaries():
    assert review.classify(30, False, cp_best=200, cp_after=99, win_best=67) == "Miss"
    assert review.classify(30, False, cp_best=review.MATE_CP - 3, cp_after=50, win_best=100) == "Miss"   # missed a mate
    assert review.classify(30, False, cp_best=199, cp_after=0, win_best=67) == "Blunder"            # wasn't winning
    assert review.classify(8, False, cp_best=300, cp_after=100, win_best=75) == "Inaccuracy"        # still +1

def test_book_wins():
    assert review.classify(50, False, 0, -500, 50, book=True) == "Book"
    assert review.is_book(["e4", "e5", "Nf3"]) and not review.is_book(["e4", "e5", "Qh5"])
    assert not review.is_book("e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O".split())   # past 8 plies

def test_book_lines_are_legal():
    for line in review.BOOK_LINES:
        board = chess.Board()
        for san in line:
            board.push_san(san)   # raises if a line has a typo

# --- phase ---------------------------------------------------------------------

# --- Great and Miss with real Stockfish on a hand-made position ----------------
# White to move: the black queen on d5 hangs to Rd1 (and attacks Rd1 itself).
# Rxd5 is the only good move -> Great. Anything else lets Black take the rook -> Miss.

HANGING_QUEEN = "6k1/5ppp/8/3q4/8/8/5PPP/3R2K1 w - - 0 30"
needs_stockfish = pytest.mark.skipif(not os.path.exists(match.STOCKFISH), reason="Stockfish not found")

def review_one_move(fen, san):
    game = chess.pgn.Game(headers={"White": "Claude (test)", "Black": "Stockfish (test)"})
    board = chess.Board(fen)
    game.setup(board)
    game.add_variation(board.parse_san(san))
    engine = chess.engine.SimpleEngine.popen_uci(match.STOCKFISH)
    try:
        review.REVIEW_DEPTH, depth = 12, review.REVIEW_DEPTH   # quicker for tests
        return review.review_pgn(game, engine)[0]
    finally:
        review.REVIEW_DEPTH = depth
        engine.quit()

@needs_stockfish
def test_great_on_hanging_queen():
    row = review_one_move(HANGING_QUEEN, "Rxd5")
    assert row["cls"] == "Great" and row["best_san"] == "Rxd5" and row["loss"] == 0
    assert row["player"] == "Claude" and row["phase"] == "endgame" and row["multipv_gap"] >= 15

@needs_stockfish
def test_miss_on_hanging_queen():
    row = review_one_move(HANGING_QUEEN, "h3")
    assert row["cls"] == "Miss" and row["best_san"] == "Rxd5"
    assert row["cp_before"] >= 200 and row["cp_after"] < 100

@needs_stockfish
def test_queen_trade_recapture_is_best_not_great():
    game = chess.pgn.Game(headers={"White": "Claude (test)", "Black": "Stockfish (test)"})
    board = chess.Board("3qk3/8/8/8/8/8/8/3QK3 w - - 0 30")   # 1.Qxd8+ Kxd8: the king must recapture (Kf7 loses the queen)
    game.setup(board)
    node = game.add_variation(board.parse_san("Qxd8+"))
    node.add_variation(node.board().parse_san("Kxd8"))
    engine = chess.engine.SimpleEngine.popen_uci(match.STOCKFISH)
    try:
        review.REVIEW_DEPTH, depth = 12, review.REVIEW_DEPTH
        first, recapture = review.review_pgn(game, engine)
    finally:
        review.REVIEW_DEPTH = depth
        engine.quit()
    assert not first["recapture"]   # Qxd8+ captures, but not on a square just captured on
    assert recapture["recapture"] and recapture["cls"] == "Best" and recapture["multipv_gap"] >= 15

# --- annotated PGN and printed lists ------------------------------------------

def fake_rows(classes):   # rows for 1.e4 e5 2.Nf3 Nc6 ... with the given classes, no engine needed
    sans = ["e4", "e5", "Nf3", "Nc6", "Bc4", "Nd4"][:len(classes)]
    return [dict(ply=n, side="white" if n % 2 else "black", player="Claude" if n % 2 else "Stockfish",
                 san=s, best_san="Nf3", best_pv_san="", cls=c, loss=12.4 if c in review.WORSE_THAN_GOOD else 0,
                 cp_before=250, cp_after=50, multipv_gap=20)
            for n, (s, c) in enumerate(zip(sans, classes), 1)]

def test_annotated_pgn_round_trip(tmp_path):
    classes = ["Book", "Great", "Inaccuracy", "Blunder", "Miss", "Best"]
    game = chess.pgn.Game()
    node = game
    for san in ["e4", "e5", "Nf3", "Nc6", "Bc4", "Nd4"]:
        node = node.add_variation(node.board().parse_san(san))
    summary = {"sides": {"white": {"accuracy": 80.0}, "black": {"accuracy": 86.7}}}
    path = tmp_path / "game_1_annotated.pgn"
    review.write_annotated(game, fake_rows(classes), summary, str(path))
    back = chess.pgn.read_game(open(path, encoding="utf-8"))
    assert not back.errors
    nodes = list(back.mainline())
    assert [n.comment for n in nodes][:2] == ["Book", "Great"]
    assert nodes[1].nags == {chess.pgn.NAG_BRILLIANT_MOVE}
    assert nodes[2].nags == {chess.pgn.NAG_DUBIOUS_MOVE} and nodes[2].comment == "Inaccuracy, -12.4%, best was Nf3"
    assert nodes[3].nags == {chess.pgn.NAG_BLUNDER}
    assert nodes[4].nags == {chess.pgn.NAG_MISTAKE} and nodes[4].comment.startswith("Miss")
    assert nodes[5].nags == {chess.pgn.NAG_GOOD_MOVE}
    assert "$3" in path.read_text() and "$4" in path.read_text()   # standard NAG codes that GUIs read

def test_move_list_marks(capsys):
    review.print_moves(fake_rows(["Great", "Best", "Mistake", "Best", "Miss"]))
    out = capsys.readouterr().out
    assert "!!" in out and "2. Nf3" in out and "Mistake" in out and "(-12.4%, best Nf3)" in out and "MISS" in out

def claude_rows(wins, trends, evals=None):   # one Claude move per entry: win% before -> next entry's before
    rows = []
    for k, (w, t) in enumerate(zip(wins, trends)):
        after = wins[k + 1] if k + 1 < len(wins) else w
        rows.append(dict(ply=2 * k + 1, player="Claude", win_before=w, win_after=after, trend=t, why=f"why{k}",
                         fen_before=f"fen{k}", best_pv_san=f"pv{k}", cp_after=(evals[k] if evals else 0)))
    return rows

def test_missed_slide_found_and_merged():
    wins = [60, 58, 56, 54, 52, 50, 48, 47]                   # -2 per move, never a big drop
    slides = review.missed_slides(claude_rows(wins, ["same"] * 8))
    assert len(slides) == 1 and slides[0]["from_move"] == 1 and slides[0]["to_move"] == 7   # window from move 4 only drops 7
    assert slides[0]["fen_start"] == "fen0" and slides[0]["best_pv_start"] == "pv0" and slides[0]["whys"][0] == "why0"

def test_no_slide_when_claude_said_worse_or_drop_small():
    wins = [60, 58, 56, 54, 52, 50]
    assert review.missed_slides(claude_rows(wins, ["same", "same", "worse", "same", "same", "same"])) == []
    assert review.missed_slides(claude_rows([60, 59, 58, 57, 56, 55], ["same"] * 6)) == []   # 5 moves, -4 only
    assert review.missed_slides(claude_rows(wins, [None] * 6)) == []                          # old game, no TREND

def test_calibration_mae_and_correlation():
    rows = claude_rows([50] * 4, ["same"] * 4, evals=[100, -200, 300, 900])   # engine: +1, -2, +3, +5 (clipped)
    for r, own in zip(rows, [1.5, -2.0, 2.0, 5.0]):
        r["self_eval"] = own
    cal = review.calibration(rows)
    assert cal["moves_with_eval"] == 4 and cal["mae"] == pytest.approx((0.5 + 0 + 1 + 0) / 4, abs=0.01)
    assert cal["correlation"] > 0.9
    assert review.calibration(claude_rows([50] * 3, ["same"] * 3))["mae"] is None   # no self_eval at all

def test_pairs(capsys):
    review.print_pairs(fake_rows(["Best", "Great", "Best", "Mistake", "Miss"]))
    out = capsys.readouterr().out
    assert "Stockfish found 1... e5!!" in out and "after Stockfish's 2... Nc6 (Mistake), Claude played 3. Bc4 instead of Nf3" in out

# --- segments, turning point, opponent mistakes (step 1 of PLAN.md) -----------

def rows_for(wins, classes=None):   # alternating Claude (White) / Stockfish rows; wins = Claude's win% before each Claude move
    rows = []
    for k, w in enumerate(wins):
        after = wins[k + 1] if k + 1 < len(wins) else w - 5
        rows.append(dict(ply=2 * k + 1, side="white", player="Claude", san=f"c{k}", best_san=f"b{k}", fen_before=f"f{k}",
                         win_before=w, win_after=after, cls=(classes or {}).get(2 * k + 1, "Good"), phase="middlegame", loss=1.0))
        rows.append(dict(ply=2 * k + 2, side="black", player="Stockfish", san=f"s{k}", best_san=f"sb{k}", fen_before=f"g{k}",
                         win_before=50, win_after=50, cls=(classes or {}).get(2 * k + 2, "Best"), phase="middlegame", loss=0.0))
    return rows

def test_turning_point():
    tp = review.turning_point(rows_for([55, 50, 47, 40, 30, 20]))
    assert tp["ply"] == 5 and tp["san"] == "c2" and tp["move_number"] == 3
    assert review.turning_point(rows_for([55, 40, 50, 60])) is None        # recovered: final win% >= 45
    assert review.turning_point(rows_for([40, 30, 20])) is None            # never had 45%

def test_opponent_mistakes_punished_or_missed():
    rows = rows_for([50, 50, 50], classes={2: "Mistake", 3: "Best", 4: "Blunder", 5: "Inaccuracy"})
    found = review.opponent_mistakes(rows)
    assert [(m["san"], m["punished"]) for m in found] == [("s0", True), ("s1", False)]
    assert found[1]["best_reply"] == "b2"

def test_segments():
    rows = [dict(ply=p, cls="Best" if p < 20 else "Mistake", loss=0 if p < 20 else 15) for p in range(1, 42, 2)]
    acc = lambda rs: round(sum(review.move_accuracy(r["loss"]) for r in rs) / len(rs), 1)
    seg = review.segments(rows, acc)
    assert list(seg) == ["1-10", "11-20", "21-30"]
    assert seg["1-10"]["counts"] == {"Best": 10} and seg["11-20"]["counts"] == {"Mistake": 10} and seg["1-10"]["accuracy"] == 100.0

def test_only_legal_move_is_never_great():
    assert review.classify(0, True, 0, 0, win_best=90, win_second=None) == "Best"

@needs_stockfish
def test_review_keeps_the_punishment_line_and_the_top_3_for_a_blunder():
    miss, great = review_one_move(HANGING_QUEEN, "Rd3"), review_one_move(HANGING_QUEEN, "Rxd5")
    assert miss["cls"] in ("Miss", "Blunder", "Mistake") and miss["line_after"].startswith("30. Rd3 Qxd3")   # what followed the move played
    if miss["cls"] in ("Mistake", "Blunder"):
        assert [t["san"] for t in miss["top3"]][0] == "Rxd5" and miss["top3"][0]["line"].startswith("30. Rxd5")
    assert great["line_after"].startswith("30. Rxd5") and "top3" not in great                                # only for Mistakes and Blunders

@needs_stockfish
def test_top_lines_gives_win_percent_and_lines():
    engine = chess.engine.SimpleEngine.popen_uci(match.STOCKFISH)
    try:
        top = review.top_lines(engine, chess.Board(HANGING_QUEEN))
    finally:
        engine.quit()
    assert len(top) == 3 and top[0]["san"] == "Rxd5" and top[0]["win"] > top[1]["win"] and top[0]["line"].startswith("30. Rxd5")

@needs_stockfish
def test_review_says_whether_a_safety_check_change_was_better():
    game = chess.pgn.Game(headers={"White": "Claude (test)", "Black": "Stockfish (test)"})
    board = chess.Board(HANGING_QUEEN)
    game.setup(board)
    game.add_variation(board.parse_san("Rxd5"))
    engine = chess.engine.SimpleEngine.popen_uci(match.STOCKFISH)
    try:
        review.REVIEW_DEPTH, depth = 10, review.REVIEW_DEPTH
        better = review.review_pgn(game, engine, {1: dict(first_move="Rd3", safety_changed=True)})[0]   # the check turned Rd3 into Rxd5
        same = review.review_pgn(game, engine, {1: dict(first_move="Rxd5", safety_changed=False)})[0]
    finally:
        review.REVIEW_DEPTH = depth
        engine.quit()
    assert better["first_move"] == "Rd3" and better["safety_better"] is True and better["first_move_win"] < better["win_after"]
    assert "first_move" not in same and "safety_better" not in same

def test_evaluations_given_from_the_other_side_in_a_game_as_black_are_turned_and_mixed_ones_left_out():
    def game(own, black=True):   # the engine, from Claude's side: +2, +3, -2, -3, +2
        rows = claude_rows([50] * 5, ["same"] * 5, evals=[200, 300, -200, -300, 200])
        for n, (r, e) in enumerate(zip(rows, own)):
            r["self_eval"], r["ply"] = e, 2 * n + (2 if black else 1)
        return review.calibration(rows)
    own = game([2.0, 3.0, -2.0, -3.0, 2.0])
    assert own["eval_sign"] == "own side" and own["mae"] == 0 and own["correlation"] > 0.99
    flipped = game([-2.0, -3.0, 2.0, 3.0, -2.0])                    # every sign the other way round: White's view
    assert flipped["eval_sign"] == "flipped" and flipped["mae"] == 0 and flipped["correlation"] > 0.99
    mixed = game([2.0, 3.0, 2.0, 3.0, -2.0])                        # 2 of 5 as the review, 3 against: neither side has 75%
    assert mixed["eval_sign"] == "mixed" and mixed["mae"] is None and mixed["correlation"] is None and mixed["moves_with_eval"] == 5
    white = game([-2.0, -3.0, 2.0, 3.0, -2.0], black=False)         # as White there is no second reading: wrong stays wrong
    assert white["eval_sign"] == "own side" and white["mae"] == pytest.approx(4.8) and white["correlation"] < -0.99
    few = game([-2.0, 0.1, 0.2, 0.0, 0.1])                          # one clear pair only: too few to judge, read as given
    assert few["eval_sign"] == "own side"
    assert review.eval_sign([(1.0, 2.0)] * 3 + [(-1.0, 2.0)], black=True) == 1 and review.eval_sign([(1.0, 2.0)] + [(-1.0, 2.0)] * 3, black=True) == -1
