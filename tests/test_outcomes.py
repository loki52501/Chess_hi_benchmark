"""Batch C3: outcome labels on logged positions, the opponent's conversion segments, and the one-move lookahead."""
import json
import chess, pytest
import examples, gameboard, learn, match, memory, neighbours, outcomes, retrieval

@pytest.fixture(autouse=True)
def folders(monkeypatch, tmp_path):
    (tmp_path / "games" / "drills").mkdir(parents=True)
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path / "games"))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(match, "log_file", lambda *a, **k: None)
    outcomes._index.clear()
    return tmp_path / "games"

SANS = "e4 e5 Nf3 Nc6 Bc4 Bc5 c3 Nf6 d3 d6 O-O O-O Re1 a6 Bb3 Ba7 h3 h6 Nbd2 Re8 Nf1 Be6 Bc2 d5".split()

def game(claude="white", wins=None, classes=None, sans=SANS):
    """Review rows of a game: wins = Claude's win% after every ply (default 50); classes = {ply: cls}."""
    board, rows = chess.Board(), []
    wins = wins or {}
    w = 50.0
    for ply, san in enumerate(sans, 1):
        side = "white" if ply % 2 else "black"
        mine = side == claude
        new = wins.get(ply, w)
        pov = (lambda x: x) if mine else (lambda x: round(100 - x, 2))
        rows.append(dict(ply=ply, side=side, player="Claude" if mine else "Stockfish", fen_before=board.fen(), san=san, win_before=pov(w),
                         win_after=pov(new), loss=max(0.0, pov(w) - pov(new)), cls=(classes or {}).get(ply, "Best"), phase="opening"))
        board.push_san(san)
        w = new
    return rows

def test_a_position_is_labelled_by_what_happened_next():
    rows = game(wins={9: 60, 11: 62, 13: 64, 15: 66, 17: 68})
    assert outcomes.game_label(rows, 8, "won") == "converted"                       # kept, in a won game
    assert outcomes.game_label(rows, 8, "drawn") == "held" and outcomes.game_label(rows, 8, "lost") == "held"
    high = game(wins={1: 72, 9: 75})
    assert outcomes.game_label(high, 0, "drawn") == "converted"                     # kept at 70+ even without the win
    down = game(wins={9: 60, 11: 58, 13: 50, 15: 45})
    assert outcomes.game_label(down, 8, "won") == "lost"                            # more than 5 lower eight plies on
    slip = game(wins={9: 60, 11: 45}, classes={11: "Mistake"})
    assert outcomes.game_label(slip, 8, "won") == "erred"                           # a mistake two plies later
    late = game(wins={9: 60}, classes={15: "Blunder"})
    assert outcomes.game_label(late, 8, "won") != "erred"                           # six plies later: not "within 4"
    last = game()
    assert outcomes.game_label(last, len(last) - 2, "won") == "converted" and outcomes.game_label(last, len(last) - 2, "lost") == "lost"

def squeeze():   # Claude (White) slowly squeezed: Stockfish gains on moves 5, 6, 7 and 8
    return game(wins={10: 44, 12: 38, 14: 31, 16: 24})

def test_the_opponents_conversion_segments_are_found_with_their_transition_move():
    rows = squeeze()
    found = outcomes.segments(rows)
    assert len(found) == 1 and (rows[found[0]["first"]]["ply"], rows[found[0]["last"]]["ply"]) == (10, 24) and found[0]["gain"] == 26.0
    assert rows[found[0]["transition"]]["san"] == "d6" and found[0]["kind"] == "a pawn break"
    assert outcomes.segments(game(wins={10: 44, 12: 38})) == []                     # +12 only
    assert outcomes.segments(game(wins={10: 44, 12: 38, 14: 31, 16: 30})) == []     # +20 but not decisive, and the game was not lost
    lost = game(wins={10: 44, 12: 38, 14: 31, 16: 30})
    lost[-1]["result_for_claude"] = "lost"
    assert len(outcomes.segments(lost)) == 1
    blunder = game(wins={10: 44, 12: 38, 13: 20, 14: 18, 16: 10}, classes={13: "Blunder"})
    assert all(rows[s["first"]]["ply"] > 13 or rows[s["last"]]["ply"] < 13 for s in outcomes.segments(blunder))   # never across Claude's blunder
    trade = "e4 d5 exd5 Qxd5 Nc3 Qa5 d4 c6 Nf3 Bg4 Be2 e6 O-O Nf6".split()
    rows = game(sans=trade, wins={4: 40, 6: 32, 8: 25, 10: 22, 12: 20, 14: 15})
    s = outcomes.segments(rows)[0]
    assert rows[s["transition"]]["san"] == "Qxd5" and s["kind"] == "a trade"

def test_positions_are_stored_from_the_learners_side_and_the_opponents_conversion_twice():
    out = outcomes.from_game(squeeze(), {3: dict(cited=["P02", "I01"])}, 7, "games")
    own = [p for p in out if p["source"] == "own"]
    assert all(p["mover"] == "black" for p in out)                                  # always the position after the learner's move
    assert {p["label"] for p in own} <= {"held", "lost", "erred", "converted"} and own[0]["entries"] == ["P02"] and own[0]["game"] == 7
    theirs = [p for p in out if p["label"] == "opponent_converted"]
    technique = [p for p in out if p["label"] == "technique_from_opponent"]
    assert theirs and all(p["source"] == "opponent" and "Stockfish converted from here by a pawn break" == p["reason"] for p in theirs)
    assert technique and technique[0]["reason"] == "Stockfish won from a position like this by a pawn break"
    first = chess.Board()
    for san in SANS[:10]:                                                           # after Stockfish's first move of the segment, mirrored
        first.push_san(san)
    assert technique[0]["key"] == " ".join(first.mirror().fen().split()[:4])
    black = outcomes.from_game(game(claude="black"), {}, 8, "games")                # Claude as Black: stored mirrored
    b = chess.Board()
    b.push_san("e4"); b.push_san("e5")
    assert black[0]["key"] == " ".join(b.mirror().fen().split()[:4]) and black[0]["mover"] == "black"

def test_puzzle_and_test_answers_label_the_position_they_led_to(folders):
    rows = [dict(kind="try", fen=chess.Board().fen(), move="e4", win=52.0, best_win=53.0, source="game 6", cited=["P02", "I08"]),
            dict(kind="try", fen=chess.Board().fen(), move="g4", win=38.0, best_win=53.0, source="game 6"),
            dict(kind="reveal", fen=chess.Board().fen(), move="d4", win=53.0, best_win=53.0), dict(kind="try", fen=chess.Board().fen(), move=None)]
    path = folders / "drills" / "transfer_6_20_1.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    found = outcomes.from_tests(str(path), "games")
    assert [(p["label"], p["game"], p["entries"]) for p in found] == [("held", 6, ["P02"]), ("lost", 6, [])]
    (folders / "review_7.jsonl").write_text("\n".join(json.dumps(r) for r in squeeze()) + "\n")
    (folders / "review_7.json").write_text(json.dumps(dict(result="0-1")))
    index = outcomes.labelled()
    assert {p["label"] for p in index} >= {"held", "lost", "opponent_converted", "technique_from_opponent"} and outcomes.labelled() is index

def stored(board, label, n=1, source="own", game=3, **more):   # a labelled position: where this board's side to move just was the opponent
    d = outcomes.described(board)
    return [{**d, **dict(label=label, win=60.0, source=source, game=game, ply=20, run="games", entries=["P02"], reason=""), **more} for _ in range(n)]

QUEEN = "4k3/8/8/8/8/8/3Q4/4K3 w - - 0 1"

def after(fen, san, me=chess.WHITE):
    b = chess.Board(fen)
    b.push_san(san)
    return outcomes.canonical(b, me)

def test_a_move_needs_two_neighbours_and_a_score_that_stands_out(monkeypatch):
    board = chess.Board(QUEEN)
    index = stored(after(QUEEN, "Qd6"), "converted", 2) + stored(after(QUEEN, "Qh6"), "lost", 2) + stored(after(QUEEN, "Ke2"), "converted", 1)
    monkeypatch.setattr(outcomes, "labelled", lambda games_dir=None: index)
    monkeypatch.setattr(outcomes, "LOOK_OLD", 0.97)                                 # only the very position counts as near here
    found = outcomes.lookahead(board)
    assert [m["san"] for m in found["toward"]] == ["Qd6"] and [m["san"] for m in found["away"]] == ["Qh6"] and found["legal"] == board.legal_moves.count()
    good = found["toward"][0]
    assert (good["score"], good["n"], good["label"], good["source"], good["like"], good["entries"]) == (1.0, 2, "converted", "own", "game 3", ["P02"])
    assert "Ke2" not in [m["san"] for m in found["toward"]]                         # one neighbour is not evidence
    text = outcomes.block(found)
    assert "Moves toward positions you know:\n- Qd6: like game 3 (2 similar positions, from your own games; shares tags" in text
    assert "you went on to convert; entry P02 applied there" in text and "Moves toward positions that went badly:\n- Qh6:" in text
    assert memory.estimate_tokens(text) < 200
    assert outcomes.fields(found, "Qd6") == dict(lookahead=dict(toward=["Qd6"], away=["Qh6"], sources=dict(Qd6="own", Qh6="own")), lookahead_played="toward")
    assert outcomes.fields(found, "Qh6")["lookahead_played"] == "away" and outcomes.fields(found, "Ke2")["lookahead_played"] is None
    assert outcomes.fields(None) == dict(lookahead=None, lookahead_played=None)
    same = stored(after(QUEEN, "Qd6"), "converted", 2) + stored(after(QUEEN, "Qh6"), "converted", 2)   # every scored move equally good: nothing stands out
    monkeypatch.setattr(outcomes, "labelled", lambda games_dir=None: same)
    quiet = outcomes.lookahead(board)
    assert quiet["toward"] == [] and quiet["away"] == [] and outcomes.block(quiet) == "" and quiet["scored"] == 2
    monkeypatch.setattr(outcomes, "labelled", lambda games_dir=None: index)
    skipped = outcomes.lookahead(board, skip=lambda p, key: p["game"] == 3)         # the offline check: this game's positions left out
    assert skipped["scored"] == 0

def test_opponent_evidence_is_named_and_black_looks_through_the_mirror(monkeypatch):
    black = chess.Board(QUEEN).mirror()                                             # Claude is Black with the queen
    move = black.san(next(m for m in black.legal_moves if black.san(m) == "Qd3"))
    b2 = black.copy(); b2.push_san(move)
    index = (stored(outcomes.canonical(b2, chess.BLACK), "technique_from_opponent", 2, source="opponent", reason="Stockfish won from a position like this by a king walk")
             + stored(after(QUEEN, "Qh6"), "opponent_converted", 2, source="opponent", reason="Stockfish converted from here by a trade"))
    monkeypatch.setattr(outcomes, "labelled", lambda games_dir=None: index)
    monkeypatch.setattr(outcomes, "LOOK_OLD", 0.97)
    found = outcomes.lookahead(black, chess.BLACK)
    assert [m["san"] for m in found["toward"]] == ["Qd3"] and found["toward"][0]["source"] == "opponent"
    assert [m["san"] for m in found["away"]] == ["Qh3"]                             # Qh6 seen from Black's side
    text = outcomes.block(found)
    assert "from the opponent's technique" in text and "Stockfish won from a position like this by a king walk" in text and "Stockfish converted from here by a trade" in text

def test_a_trade_into_a_known_endgame_names_its_technique():
    before = chess.Board("4k3/8/8/3r4/8/8/3R1P2/4K3 w - - 0 1")
    nxt = before.copy(); nxt.push_san("Rxd5")
    leaves = [dict(id="E01", index=dict(material_signature=["KRP-K"])), dict(id="E02", index=dict(material_signature=["KQ-K"])), dict(id="P02", index={})]
    assert outcomes.techniques(leaves, before, nxt, chess.WHITE) == ["E01"]
    quiet = before.copy(); quiet.push_san("Ke2")
    assert outcomes.techniques(leaves, before, quiet, chess.WHITE) == []            # no change of material: nothing new to name

def test_the_move_prompt_gets_the_section_only_when_the_lookahead_is_on(monkeypatch):
    board = chess.Board(QUEEN)
    index = stored(after(QUEEN, "Qd6"), "converted", 2) + stored(after(QUEEN, "Qh6"), "lost", 2)
    monkeypatch.setattr(outcomes, "labelled", lambda games_dir=None: index)
    monkeypatch.setattr(outcomes, "LOOK_OLD", 0.97)
    gb = gameboard.GameBoard("t", chess.WHITE, retriever=retrieval.Retriever())
    assert gb.look_ahead(board) is None                                             # off
    monkeypatch.setattr(outcomes, "ENABLED", True)
    found = gb.look_ahead(board)
    assert [m["san"] for m in found["toward"]] == ["Qd6"]
    import features
    sig = features.signature(board)
    assert "WHERE YOUR MOVES LEAD" in gb.prompt(board, sig, [], ahead=outcomes.block(found)) and "WHERE YOUR MOVES LEAD" not in gb.prompt(board, sig, [])
    gb.memory_on = False
    assert gb.look_ahead(board) is None                                             # a control game gets no hint
    gb.memory_on = True
    monkeypatch.setattr(outcomes, "lookahead", lambda *a, **k: 1 / 0)
    assert gb.look_ahead(board) is None                                             # a failure never costs the move

def test_the_postmortem_gets_the_top_conversion_and_wins_give_positive_examples(monkeypatch):
    rows = squeeze()
    item = learn.conversion_item(rows, dict(result="0-1"), {})
    assert item["kind"] == "their_conversion" and item["moves"].startswith("5") and item["transition"]["what"] == "a pawn break"
    assert item["transition"]["fen_reached"] and (item["stockfish_win_from"], item["stockfish_win_to"]) == (50.0, 76.0)
    assert learn.conversion_item(game(), dict(result="1-0"), {}) is None
    assert "C1" not in learn.items(rows, dict(result="0-1"), {})                    # off: the postmortem is as before
    monkeypatch.setattr(outcomes, "ENABLED", True)
    assert "C1" not in learn.items(rows, dict(result="0-1"), {})                    # the lookahead switch is not the postmortem's
    monkeypatch.setattr(outcomes, "LEARN", True)
    assert learn.items(rows, dict(result="0-1"), {})["C1"]["kind"] == "their_conversion" and learn.own_or_theirs("C1") == "theirs"
    won = game(wins={9: 58, 11: 62, 13: 66, 15: 70, 17: 75})
    moves = {9: dict(cited=["P02"], why="more space"), 11: dict(cited=["P03"]), 21: dict(cited=["P02"])}
    kept = learn.kept_positions(won, moves, dict(result="1-0"))
    assert [g["ply"] for g in kept] == [9, 11] and kept[0]["gap"] == 25.0 and "over the next 4 moves of a won game" in kept[0]["note"]
    assert learn.kept_positions(won, moves, dict(result="1/2-1/2")) == [] and [g["ply"] for g in learn.kept_positions(won, moves, dict(result="1-0"), skip={9})] == [11, 21]
    mem = memory.load()
    lines = learn.reinforce(mem, kept, 5)
    ex = memory.find(mem, "P02")["examples"][-1]
    assert ex["right"] == won[8]["san"] and ex["note"] == kept[0]["note"] and len(lines) == 2
    memory.validate(mem)
