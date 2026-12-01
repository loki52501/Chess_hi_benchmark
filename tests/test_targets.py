"""Batch C3, the multi-move part: target types, the steps left, the small search, and the target kept in the game state."""
import chess, pytest
import gameboard, match, memory, outcomes, retrieval, targets

@pytest.fixture(autouse=True)
def folders(monkeypatch, tmp_path):
    (tmp_path / "games").mkdir()
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path / "games"))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(match, "log_file", lambda *a, **k: None)

ROOKS = "6r1/5k2/8/1P6/2K5/8/8/1R6 w - - 0 1"         # KRP-KR: my rook behind my b-pawn on the 5th, my king next to it
WON = "6r1/5k2/1P6/8/2K5/8/8/1R6 w - - 0 1"           # the same, pawn on the 6th
TWO = "6rr/5k2/8/1P6/2K5/8/R7/1R6 w - - 0 1"         # two pairs of rooks

def test_a_type_is_read_off_the_board_from_either_side():
    k = targets.kind(chess.Board(ROOKS), chess.WHITE)
    assert k == dict(material="KRP-KR", queens=False, passer="near", protected=False, islands=1, king_near=True, enemy_king_ahead=False,
                     rook_behind=True, rook_7th=False)
    assert targets.kind(chess.Board(ROOKS).mirror(), chess.BLACK) == k                # the same position with the colours switched
    assert targets.kind(chess.Board(WON), chess.WHITE)["passer"] == "home" and targets.kind(chess.Board(), chess.WHITE)["passer"] == "none"
    assert targets.kind(chess.Board(), chess.WHITE)["queens"] and targets.kind(chess.Board(), chess.WHITE)["islands"] == 1
    assert targets.words(k) == "KRP-KR, queens off, a passed pawn on the 5th, my king next to it, my rook behind it"
    assert targets.words(dict(material="KRP-KR")) == "KRP-KR"

def test_the_steps_come_from_a_fixed_set_and_never_add_material():
    now, goal = targets.kind(chess.Board(ROOKS), chess.WHITE), targets.kind(chess.Board(WON), chess.WHITE)
    assert targets.steps(now, goal) == ["advance the passed pawn"] and targets.steps(goal, goal) == []
    assert targets.steps(goal, now) is None                                           # a pawn does not go back
    two = targets.kind(chess.Board(TWO), chess.WHITE)
    assert targets.steps(two, goal) == ["trade a pair of rooks", "advance the passed pawn"]
    assert targets.steps(now, two) is None                                            # needs material that is not there
    assert targets.trades("KQRBP-KQRNP", "KRP-KR") == ["trade the queens", "trade a pair of minor pieces"]
    assert targets.trades("KRBP-KRP", "KRP-KRP") is None                              # I would have to give a piece for nothing
    assert targets.trades("KR-KR", "KRP-KR") is None
    assert targets.steps(two, dict(material="KRP-KR")) == ["trade a pair of rooks"]   # a target given by material alone

def labelled(fen, label, game, n=1, source="own"):
    d = outcomes.described(chess.Board(fen))
    return [dict(d, label=label, win=70.0, source=source, game=game, ply=40 + k, run="games", entries=[], reason="") for k in range(n)]

def library(monkeypatch, extra=()):
    black_to_move = WON.replace(" w ", " b ")
    index = (labelled(black_to_move, "converted", 1, 3) + labelled(black_to_move, "converted", 2, 2) + labelled(black_to_move, "lost", 3, 2)
             + labelled(black_to_move, "technique_from_opponent", 4, 2, "opponent") + list(extra))
    monkeypatch.setattr(outcomes, "labelled", lambda games_dir=None: index)
    return targets.library(leaves=[dict(id="E01", index=dict(material_signature=["KP-K"]))])

def test_only_types_seen_in_three_games_and_mostly_converted_are_targets(monkeypatch):
    lib = library(monkeypatch)
    full = lib["types"][targets.key(targets.kind(chess.Board(WON), chess.WHITE))]
    assert (full["games"], full["won"], full["share"], full["sources"]) == (4, 3, 0.75, ["opponent", "own"])
    assert len(lib["types"]) == len(targets.LEVELS)                                   # the same four games count for the coarser types too
    assert lib["refs"] == [dict(kind=dict(material="KP-K"), entry="E01")]
    few = targets.library(skip=lambda p: p["game"] in (1, 2))                         # two games left: not a target
    assert few["types"] == {}
    monkeypatch.setattr(targets, "MIN_SHARE", 0.8)
    assert targets.library()["types"] == {}                                           # three of four is under 80%

def test_the_nearest_target_its_steps_and_a_first_move(monkeypatch):
    lib = library(monkeypatch)
    board = chess.Board(ROOKS)
    near = targets.nearest(board, chess.WHITE, lib)
    assert near[0]["steps"] == ["advance the passed pawn"] and len(near[0]["kind"]) == len(targets.ORDER)   # the fullest description first
    move, final, start = targets.search(board, chess.WHITE, near[0]["kind"])
    assert (move, final, start) == ("b6", 0, 1)
    found = targets.plan(board, chess.WHITE, lib=lib)
    text = targets.block(found)
    assert text.startswith("Target: KRP-KR, queens off, a passed pawn on the 6th or 7th, my king next to it, my rook behind it - won 3/4 times in your games or by the opponent.")
    assert "Steps left: advance the passed pawn. A first move that brings it closer: b6." in text and memory.estimate_tokens(text) < 80
    assert targets.plan(chess.Board(WON), chess.WHITE, lib=dict(types=lib["types"], refs=[])) is None or "advance" not in targets.block(targets.plan(chess.Board(WON), chess.WHITE, lib=dict(types=lib["types"], refs=[])))
    assert targets.search(chess.Board(ROOKS.replace(" w ", " b ")), chess.WHITE, near[0]["kind"])[0] is None     # not my move: nothing to suggest
    assert targets.block(None) == ""

def test_the_search_counts_the_opponents_captures(monkeypatch):
    hangs = chess.Board("8/5k2/8/1P6/8/2K5/6r1/1R6 w - - 0 1")                       # the black rook can take on b2... nothing hangs yet
    goal = targets.kind(chess.Board(WON), chess.WHITE)
    reply, worst = targets.reply_for(chess.Board("8/5k2/1P6/8/2K5/8/1r6/1R6 b - - 0 1"), chess.WHITE, goal)   # ...Rxb1 wins my rook: the type is gone
    assert reply is not None and worst == 99
    assert targets.left(hangs, chess.WHITE, goal) == 1 and targets.search(hangs, chess.WHITE, goal)[0] is not None

def test_a_kept_target_is_followed_and_dropped(monkeypatch):
    goal = targets.kind(chess.Board(WON), chess.WHITE)
    state = dict(kind=goal, type="the type", left=1, best=1, stalled=0)
    kept, note = targets.follow(dict(state), chess.Board(ROOKS), chess.WHITE)
    assert kept["stalled"] == 1 and "1 steps left (no progress)" in note
    for _ in range(targets.STALL - 2):
        kept, note = targets.follow(kept, chess.Board(ROOKS), chess.WHITE)
    assert kept["stalled"] == targets.STALL - 1
    assert targets.follow(kept, chess.Board(ROOKS), chess.WHITE) == (None, f"target dropped: the type - no progress in {targets.STALL} moves")
    assert targets.follow(dict(state), chess.Board(WON), chess.WHITE) == (None, "target reached: the type")
    lost = chess.Board("8/5k2/8/1P6/8/2K5/8/6r1 w - - 0 1")                           # my rook is gone
    assert targets.follow(dict(state), lost, chess.WHITE) == (None, "target dropped: the type can no longer be reached")
    closer, note = targets.follow(dict(state, left=2, best=2), chess.Board(ROOKS), chess.WHITE)
    assert closer["best"] == 1 and closer["stalled"] == 0 and "closer" in note and targets.follow(None, chess.Board(), chess.WHITE) == (None, "")

def test_the_game_shows_proposes_and_keeps_a_target_only_when_switched_on(monkeypatch):
    lib = library(monkeypatch)
    monkeypatch.setattr(targets, "library", lambda games_dir=None, leaves=(), skip=None: lib)
    board = chess.Board(ROOKS)
    gb = gameboard.GameBoard("t", chess.WHITE, retriever=retrieval.Retriever())
    monkeypatch.setattr(outcomes, "ENABLED", True)
    assert gb.look_ahead(board)["target"] is None                                     # the target switch is off
    monkeypatch.setattr(targets, "ENABLED", True)
    found = gb.look_ahead(board)
    shown = found["target"]
    assert shown["move"] == "b6" and "Target: KRP-KR" in outcomes.block(found, targets.block(shown))
    row = gb.accept_target(shown, "<move>b6</move>")                                  # no answer: proposed, not kept
    assert row["target"]["accepted"] is False and gb.state["target"] is None
    row = gb.accept_target(shown, "<target>accept</target><move>b6</move>")
    assert row["target"] == dict(type=shown["type"], steps=1, move="b6", kept=False, accepted=True)
    assert gb.state["target"]["left"] == 1 and gb.state["commitments"][-1].startswith("target: KRP-KR")
    again = gb.look_ahead(board)["target"]                                            # the next move: the kept target, checked against the board
    assert again["kept"] and again["steps"] == ["advance the passed pawn"] and gb.state["target"]["stalled"] == 1
    assert gb.look_ahead(chess.Board(WON))["target"] is None or not gb.state["target"]   # reached: dropped
    assert gb.target_event == "target reached: " + shown["type"]
