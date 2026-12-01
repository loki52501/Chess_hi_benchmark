import json, os, random, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # so "import gameboard" finds the repo files
import chess, chess.pgn, pytest, yaml
import features, gameboard, match, memory, retrieval

FULL = """<scan>none</scan>
<veto>Nxe5 leaves the knight</veto>
<imbalances>king_safety me +1 them -1: castled
space me 1 them 0 - centre pawn</imbalances>
<plan>switch P05 use the open file</plan>
<patterns>PT03 defend</patterns>
<candidates>Nf3 (Nc6), d4 (exd4)</candidates>
<state>commitments: castle soon; keep e4 | watchlist: Bb4 pin; Qh4</state>
<assessment eval="+0.4" trend="same" why="equal, better development"/>
<cited>I01, P05, XX9</cited>
<move>Nf3</move>"""

def test_parse_full_reply():
    p = gameboard.parse_reply(FULL)
    assert p["move"] == "Nf3" and p["assessment"] == dict(eval=0.4, trend="same", why="equal, better development")
    assert gameboard.parse_imbalances(p["imbalances"]) == {"king_safety": (1, -1, "castled"), "space": (1, 0, "centre pawn")}
    assert gameboard.parse_notes(p["state"]) == {"commitments": ["castle soon", "keep e4"], "watchlist": ["Bb4 pin", "Qh4"]}

@pytest.mark.parametrize("reply, expected", [
    ("<move>Nf3</move>", "Nf3"), ("thinking...\nMOVE: e4", "e4"), ("<move> **d4** </move>", "d4"),
    ("<move>Qh5</move>", None), ("no move at all", None)])
def test_reply_move(reply, expected):
    assert gameboard.reply_move(reply, ["Nf3", "e4", "d4"]) == expected

def test_malformed_assessment_keeps_what_it_can():
    p = gameboard.parse_reply('<assessment eval="about even" trend="Worse" why=""/><move>e4</move>')
    assert p["assessment"] == dict(eval=None, trend="worse", why=None)

def board_after(*sans):
    b = chess.Board()
    for s in sans:
        b.push_san(s)
    return b

def test_state_update_plan_switch_keep_abandon(tmp_path, monkeypatch):
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    gb = gameboard.GameBoard(1, chess.WHITE, retriever=retrieval.Retriever())
    b = board_after("e4", "e5")
    gb.update(b, gameboard.parse_reply(FULL))
    s = gb.state
    assert s["active_plan"]["id"] == "P05" and s["active_plan"]["since_move"] == 2
    assert s["imbalances"]["me"]["king_safety"] == 1 and s["imbalances"]["them"]["king_safety"] == -1
    assert s["watchlist"] == ["Bb4 pin", "Qh4"] and s["assessments"][-1]["eval"] == 0.4
    gb.update(b, gameboard.parse_reply("<plan>keep, the file is mine</plan>"))
    assert s["active_plan"]["id"] == "P05" and "file is mine" in s["active_plan"]["progress"]
    gb.update(b, gameboard.parse_reply("<move>Nf3</move>"))          # nothing but a move: the state is kept
    assert s["active_plan"]["id"] == "P05"
    gb.update(b, gameboard.parse_reply("<plan>abandon - no longer works</plan>"))
    assert s["active_plan"] is None

def test_stalled_plan_is_flagged():
    gb = gameboard.GameBoard(1, chess.WHITE, retriever=retrieval.Retriever())
    gb.state["active_plan"] = dict(id="P05", since_move=3, progress="slow")
    b = chess.Board(); b.fullmove_number = 9
    assert "STALLED" in gb.state_block(b)
    b.fullmove_number = 6
    assert "STALLED" not in gb.state_block(b)

def test_code_checks():
    gb = gameboard.GameBoard(1, chess.WHITE, retriever=retrieval.Retriever())
    b = chess.Board("r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3")
    vetoed = " ".join(gb.vetoed(b))
    assert "Ng5" in vetoed or "Nh4" in vetoed   # a knight move that leaves it attacked and undefended
    loose = chess.Board("4k3/8/8/3n4/8/8/8/3QK3 w - - 0 30")   # the black knight is attacked and undefended
    assert "knight on d5" in " ".join(gb.opportunities(loose, features.signature(loose)))
    trade = chess.Board("3qk2r/8/8/8/8/8/8/2BQK3 w - - 0 30")
    assert any(t.startswith("Qxd8+") and "endgame" in t for t in gb.transitions(trade))

def random_positions(plies=120, seed=3):
    rng, b, out = random.Random(seed), chess.Board(), []
    while not b.is_game_over() and len(b.move_stack) < plies:
        out.append(b.copy())
        b.push(rng.choice(sorted(b.legal_moves, key=str)))
    return out

def test_prompt_stays_under_budget_for_a_60_move_game():
    gb = gameboard.GameBoard(1, chess.WHITE, retriever=retrieval.Retriever())
    gb.state["commitments"] = ["keep the knight on the outpost " * 2] * 5
    gb.state["watchlist"] = ["enemy rook lift to the third rank " * 2] * 5
    gb.state["assessments"] = [dict(move=n, eval=0.3, trend="same", why="the position is balanced but tense " * 2) for n in range(5)]
    gb.state["active_plan"] = dict(id="P05", since_move=1, progress="doubling the rooks on the open file " * 3)
    worst = 0
    for b in random_positions():
        if b.turn != chess.WHITE:
            continue
        sig = features.signature(b, chess.WHITE)
        tokens = memory.estimate_tokens(gb.prompt(b, sig, gb.retriever.retrieve(sig)["packed"]))
        worst = max(worst, tokens)
        assert tokens < gameboard.PROMPT_TOKENS, (len(b.move_stack), tokens)
    assert worst > 1000   # the prompt really carries knowledge

def test_choose_move_with_a_fake_claude(tmp_path, monkeypatch):
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    match.claude_log = open(tmp_path / "c.log", "w", encoding="utf-8")
    monkeypatch.setattr(match, "log", lambda text: match.log_file(text))
    calls = []
    def fake(prompt, timeout=None, effort=None):
        calls.append(effort)
        match.last_call = dict(seconds=1.0, tokens_in=900, tokens_out=120, cost=0.01)
        return "<move>Qh6</move>" if len(calls) == 1 else FULL   # first answer illegal -> asked again
    monkeypatch.setattr(match, "ask_claude", fake)
    gb = gameboard.GameBoard(7, chess.WHITE, retriever=retrieval.Retriever())
    move, info = gb.choose_move(board_after("e4", "e5"))
    match.claude_log.close()
    assert move == chess.Move.from_uci("g1f3") and calls == ["low", "low"] and info["attempts"] == 2
    assert set(info["cited"]) <= set(info["retrieved"]) and "XX9" not in info["cited"]   # only ids that were shown
    assert info["self_eval"] == 0.4 and info["trend"] == "same" and info["plan"] == "P05" and info["prompt_tokens"] > 0
    assert yaml.safe_load(open(tmp_path / "state_7.yaml"))["active_plan"]["id"] == "P05"
    assert "[retrieval]" in (tmp_path / "c.log").read_text(encoding="utf-8")

@pytest.mark.skipif(not os.path.exists(match.STOCKFISH), reason="Stockfish not found")
def test_full_game_with_fake_claude(tmp_path, monkeypatch):
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    rng = random.Random(1)
    def fake(prompt, timeout=None, effort=None):   # picks a random legal move from the prompt's list
        legal = prompt.split("Legal moves: ")[1].split("\n")[0].split(", ")
        return f'<plan>keep</plan><assessment eval="0" trend="same" why="fake"/><move>{rng.choice(legal)}</move>'
    monkeypatch.setattr(match, "ask_claude", fake)
    result = match.play_game(i=1)
    assert result in ("1-0", "0-1", "1/2-1/2")
    lines = [json.loads(l) for l in open(tmp_path / "moves_1.jsonl")]
    game = chess.pgn.read_game(open(tmp_path / "game_1.pgn"))
    assert len(lines) == (len(list(game.mainline_moves())) + 1) // 2
    assert {"ply", "phase", "retrieved", "cited", "self_eval", "trend", "why", "plan", "prompt_tokens"} <= set(lines[0])
    assert (tmp_path / "state_1.yaml").exists()

def test_the_assessment_is_read_when_the_note_about_the_eval_or_other_text_follows_the_tag():
    import gameboard
    note = "(eval: in pawns, from your own side; + means you are better)"
    assert note in gameboard.ANSWER
    for tail in (" " + note, " (eval: in pawns, from my own side)", " - I am a pawn up", "\n" + note):
        reply = f'<plan>keep</plan>\n<assessment eval="-1.3" trend="worse" why="pawn down"/>{tail}\n<cited>I01</cited>\n<move>Nf3</move>'
        parsed = gameboard.parse_reply(reply)
        assert parsed["assessment"] == dict(eval=-1.3, trend="worse", why="pawn down") and parsed["cited"] == "I01"
        assert gameboard.reply_move(reply, ["Nf3", "e4"]) == "Nf3"
    inside = gameboard.parse_reply('<assessment eval="+0.5 (pawns, my side)" trend="same" why="x"/><move>e4</move>')   # the note copied INTO the value: no number is read, nothing else breaks
    assert inside["assessment"]["eval"] is None and inside["assessment"]["trend"] == "same" and inside["move"] == "e4"

def test_the_reason_for_a_move_is_asked_for_and_logged_but_not_required(monkeypatch, tmp_path):
    import retrieval
    monkeypatch.setattr(match, "GAMES_DIR", str(tmp_path))
    logged = []
    monkeypatch.setattr(match, "log_file", lambda text: logged.append(text))
    monkeypatch.setattr(match, "log", lambda *a, **k: None)
    board = chess.Board()
    answers = iter(["<reason>takes the centre; d4 was rejected as it allows the Slav; heads for an open game</reason><move>e4</move>", "<move>e4</move>"])
    prompts = []
    monkeypatch.setattr(match, "ask_claude", lambda prompt, **k: prompts.append(prompt) or next(answers))
    for want in ("takes the centre; d4 was rejected as it allows the Slav; heads for an open game", None):
        gb = gameboard.GameBoard(1, chess.WHITE, memory_on=False)
        gb.save_state = lambda: None
        move, info = gb.choose_move(board)
        assert board.san(move) == "e4" and info["reason"] == want
    assert prompts[0].rstrip().endswith("<reason>why this move: what it does, what you rejected and why, and what position or ending it heads for</reason>\n<move>SAN from the legal moves list</move>")
    assert "Only <move> is required." in prompts[0]
    assert "[reason] takes the centre; d4 was rejected as it allows the Slav; heads for an open game" in logged and "[reason] (none given)" in logged
