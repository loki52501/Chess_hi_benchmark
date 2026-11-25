import copy, json, os, random, shutil, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # so "import drills" finds the repo files
import chess, pytest, yaml
import drills, match, memory, review

FEN = "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4"   # White (Claude) to move
SUMMARY = dict(turning_point=dict(ply=7, move_number=4, san="d3", best_san="Qxf7+", fen=FEN, win_before=60,
                                  win_after=40, phase="opening", cls="Mistake"))
ROWS = [dict(ply=7, player="Claude", side="white", san="d3", cls="Mistake", win_before=60, win_after=40, best_san="Qxf7+",
             best_pv_san="4. Qxf7#", fen_before=FEN, phase="opening")]
ANALYSIS = """<my_mistake>I played a slow move</my_mistake>
<opponent_good_move>it defended f7</opponent_good_move>
<what_i_should_play>take on f7 with mate</what_i_should_play>
<general_fix>when the queen and bishop both hit the weak pawn next to the enemy king, check for mate first</general_fix>
<changed_since_last_attempt>looking for mate</changed_since_last_attempt>
<knowledge>
- op: add
  item: D1
  root_cause: opportunity_missed
  entry:
    class: Opportunity
    name: mate on the weak f-pawn
    phase: [opening]
    applies_when: my queen and bishop both attack the pawn next to the uncastled enemy king
    how_to_use: take the pawn with the queen when it is defended only by the king
    check: "is the pawn next to the enemy king attacked twice and defended once?"
    exploit: capture it with check or mate
</knowledge>"""

@pytest.fixture
def setup(tmp_path, monkeypatch):
    knowledge = tmp_path / "knowledge"
    shutil.copytree(memory.KNOWLEDGE_DIR, knowledge)
    games = tmp_path / "games"
    games.mkdir()
    monkeypatch.setattr(match, "GAMES_DIR", str(games))
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(memory, "KNOWLEDGE_DIR", str(knowledge))
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: ANALYSIS)
    return knowledge, games

def fake_attempts(monkeypatch, outcomes, plays):
    seq = iter(outcomes)
    def play(drill, k, notes=None):
        plays.append(notes)
        return next(seq), copy.deepcopy(ROWS), dict(sides={"white": dict(player="Claude", accuracy=70.0)})
    monkeypatch.setattr(drills, "play_attempt", play)

def test_new_drill_and_parse():
    d = drills.new_drill(5, SUMMARY)
    assert d["fen"] == FEN and d["color"] == "white" and d["move"] == 4 and d["status"] == "open"
    assert drills.new_drill(5, dict(turning_point=None)) is None
    found, changes = drills.parse_analysis(ANALYSIS)
    assert found["general_fix"].startswith("when the queen") and changes[0]["op"] == "add"

def test_solved_with_transfer(setup, monkeypatch):
    knowledge, games = setup
    plays = []
    fake_attempts(monkeypatch, ["loss", "draw", "win"], plays)
    monkeypatch.setattr(drills, "transfer_test", lambda d: dict(status="passed", handled=2, positions=[]))
    d = drills.run(5, SUMMARY, rows=ROWS, mem_folder=str(knowledge))
    assert d["status"] == "solved" and [a["outcome"] for a in d["attempts"]] == ["loss", "draw", "win"]
    assert len(d["analyses"]) == 3 and d["analyses"][0]["what_i_should_play"] == "take on f7 with mate"
    assert plays[0]["commitments"] == ["take on f7 with mate"]
    added = [c["id"] for c in d["changes"]]
    assert len(added) == 1   # the same Opportunity again would make 5 (class max 4): later analyses were rejected
    m = memory.load(str(knowledge))
    assert all(memory.find(m, x)["stats"]["confidence"] == drills.LEARNED_CONFIDENCE for x in added)   # raised after transfer
    assert yaml.safe_load(open(drills.drill_path(d)))["status"] == "solved"

def test_transfer_failure_keeps_low_confidence_and_queues(setup, monkeypatch):
    knowledge, _ = setup
    fake_attempts(monkeypatch, ["win"], [])
    monkeypatch.setattr(drills, "transfer_test", lambda d: dict(status="failed", handled=1, positions=[]))
    d = drills.run(5, SUMMARY, rows=ROWS, mem_folder=str(knowledge))
    m = memory.load(str(knowledge))
    assert memory.find(m, d["changes"][0]["id"])["stats"]["confidence"] == drills.LOW_CONFIDENCE
    assert drills.load_queue()[0]["retry_after_game"] == 10

def test_unsolved_goes_to_the_queue_and_comes_back(setup, monkeypatch):
    knowledge, _ = setup
    fake_attempts(monkeypatch, ["loss"] * 3, [])
    d = drills.run(5, SUMMARY, rows=ROWS, mem_folder=str(knowledge), max_attempts=3)
    assert d["status"] == "unsolved" and d["best_attempt"] in (1, 2, 3) and len(d["analyses"]) == 3
    assert drills.due(9) == [] and drills.due(10)[0]["drill"] == "drill_5_4.yaml"
    fake_attempts(monkeypatch, ["win"], [])
    monkeypatch.setattr(drills, "transfer_test", lambda d: dict(status="pending", positions=[]))
    monkeypatch.setattr(review, "load_review", lambda i, g=None: (copy.deepcopy(ROWS), None))
    again = drills.run_due(10, mem_folder=str(knowledge))
    assert again[0]["status"] == "solved" and len(again[0]["attempts"]) == 4

def test_too_many_changes_are_rejected(setup, monkeypatch):
    knowledge, _ = setup
    four = ANALYSIS.split("<knowledge>")[0] + "<knowledge>\n" + "\n".join(
        f"- {{op: add_example, item: D1, root_cause: opportunity_missed, id: O01, example: {{move: {n}, fen: x, side: mine}}}}"
        for n in range(4)) + "\n</knowledge>"
    monkeypatch.setattr(match, "ask_claude", lambda p, timeout=None, effort=None: four)
    fake_attempts(monkeypatch, ["win"], [])
    monkeypatch.setattr(drills, "transfer_test", lambda d: dict(status="passed", positions=[]))
    d = drills.run(5, SUMMARY, rows=ROWS, mem_folder=str(knowledge))
    assert d["changes"] == [] and memory.find(memory.load(str(knowledge)), "O01")["examples"] == []

def test_similar_positions_from_other_games(setup):
    _, games = setup
    other = chess.Board(FEN)
    other.push_san("Bb3"); other.push_san("Be7")   # same material, same phase
    rows = [dict(ply=9, player="Claude", phase="opening", fen_before=other.fen(), win_before=55)]
    (games / "review_2.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    (games / "review_5.jsonl").write_text(json.dumps(dict(rows[0], fen_before=FEN)))   # the drill's own game is skipped
    found = drills.similar_positions(drills.new_drill(5, SUMMARY))
    assert [p["fen"] for p in found] == [other.fen()] and found[0]["similarity"] > 0.5

@pytest.mark.skipif(not os.path.exists(match.STOCKFISH), reason="Stockfish not found")
def test_real_attempt_from_the_checkpoint(setup, monkeypatch):
    rng = random.Random(2)
    def fake(prompt, timeout=None, effort=None):
        legal = prompt.split("Legal moves: ")[1].split("\n")[0].split(", ")
        return f"<move>{'Qxf7#' if 'Qxf7#' in legal else rng.choice(legal)}</move>"
    monkeypatch.setattr(match, "ask_claude", fake)
    monkeypatch.setattr(review, "REVIEW_DEPTH", 8)
    outcome, rows, summary = drills.play_attempt(drills.new_drill(5, SUMMARY), 1)
    assert outcome == "win" and rows[0]["san"] == "Qxf7#"
    assert os.path.exists(os.path.join(drills.folder(), "game_drill_5_4_1.pgn"))
    assert match.CLAUDE_COLOR == chess.WHITE and match.GAMES_DIR.endswith("games")   # restored afterwards
