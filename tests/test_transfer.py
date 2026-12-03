"""transfer.py: the test gate after a puzzle drill - picking the set, scoring, diagnosing failures, the knowledge fix,
the mini puzzle, the cycle limit and resuming. The engine and Claude are scripted (fakes.py)."""
import json, os
import chess, pytest, yaml
import drills, features, learn, match, memory, puzzle, retrieval, transfer
from fakes import FakeAnalyst, FakeClaude, after, claude_reply, judge_reply, legal_moves, prompt_fen, sure_claim

MID = "r1bq1rk1/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQ1RK1 w - - 0 20"   # a middlegame, White to move

def middlegames(n, skip=0):   # n different middlegame positions with White to move (two plies on from MID)
    found, base = [], chess.Board(MID)
    for first in sorted(base.legal_moves, key=base.san):
        b = base.copy()
        b.push(first)
        for reply in sorted(b.legal_moves, key=b.san)[:3]:
            c = b.copy()
            c.push(reply)
            found.append(c.fen())
    return found[skip:skip + n]

@pytest.fixture(autouse=True)
def distinct_positions(request, monkeypatch):
    """The test pools are small variations of one position; except in the test of the near-duplicate filter itself,
    they count as different positions and replay-drill attempts are not limited to one each."""
    if "near_duplicate" not in request.node.name:
        monkeypatch.setattr(transfer, "too_similar", lambda a, b: False)
        monkeypatch.setattr(transfer, "PER_ATTEMPT", transfer.PER_SOURCE)

@pytest.fixture
def run(tmp_path, monkeypatch):   # games/ and games/drills/ with match pointed at games/
    games, here = tmp_path / "games", tmp_path / "games" / "drills"
    here.mkdir(parents=True)
    monkeypatch.setattr(match, "GAMES_DIR", str(games))
    monkeypatch.setattr(match, "CLAUDE_COLOR", chess.WHITE)
    monkeypatch.setattr(match, "print", lambda *a, **k: None, raising=False)
    return games, here

def review_file(folder, name, fens, first_ply=41):   # a reviewed game: Claude's positions with the engine's best move
    with open(folder / f"review_{name}.jsonl", "w") as f:
        for k, fen in enumerate(fens):
            f.write(json.dumps(dict(ply=first_ply + 2 * k, player="Claude", fen_before=fen, best_san="Kh1", phase="middlegame")) + "\n")
            f.write(json.dumps(dict(ply=first_ply + 2 * k + 1, player="Stockfish", fen_before=fen, best_san="x", phase="middlegame")) + "\n")

def puzzle_file(here, drill, steps):   # steps: [(fen, failed tries, revealed)] as the puzzle would have logged them
    rows = []
    for k, (fen, failed, revealed) in enumerate(steps):
        common = dict(round=1, ply=2 * k + 1, move_number=20 + k, fen=fen, phase="middlegame", best_move="Kh1", claim_results=[], move="Kh1",
                      reason="r", rank=1, win=50.0, best_win=50.0, verdict="good", what_was_wrong="", correct_idea="the king is safer", hint="h",
                      hint_level=1, punishment="after 20. Kh1: win% 50 -> 50", top3=[dict(san="Kh1", win=50.0, line="20. Kh1")], retrieved=["I01"])
        rows += [dict(common, kind="try", **{"try": t}, accepted=False, revealed=False, verdict="wrong", move="h3") for t in range(1, failed + 1)]
        rows.append(dict(common, kind="reveal", **{"try": 4}, accepted=False, revealed=True) if revealed
                    else dict(common, kind="try", **{"try": failed + 1}, accepted=True, revealed=False))
    with open(here / f"puzzle_{drill['game']}_{drill['move']}.jsonl", "w") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)

def a_drill(here, changes=(), steps=None):
    fens = middlegames(6)
    d = dict(drills.new_drill(5, dict(turning_point=dict(move_number=20, fen=MID, phase="middlegame", win_before=50, san="h3", best_san="Bg5"))),
             changes=[dict(attempt=1, id=x, op="change") for x in changes], result="*", learned=True, outcome="unfinished")
    puzzle_file(here, d, steps if steps is not None else [(fens[0], 2, False), (fens[1], 0, False), (fens[2], 3, True), (fens[3], 1, False),
                                                           (fens[4], 1, False), (fens[5], 3, True)])
    return d

# --- picking the set --------------------------------------------------------------------------------------------------

def test_recall_takes_the_worst_puzzle_positions_first(run):
    games, here = run
    d, fens = a_drill(here), middlegames(6)
    recall = transfer.pick_recall(d, str(here))
    assert [p["fen"] for p in recall] == [fens[2], fens[5], fens[0], fens[3]]            # the two reveals, then by hints; never the first-try one
    assert recall[0]["how"] == "puzzle position that needed a reveal" and recall[2]["how"] == "puzzle position that needed 2 hint(s)"
    assert all(p["kind"] == "recall" for p in recall) and fens[1] not in [p["fen"] for p in transfer.pick_recall(d, str(here), limit=99)]

PASSER = ["8/8/4k3/8/3P4/3K4/8/8 w - - 0 50", "8/8/4k3/8/3P4/2K5/8/8 w - - 0 50", "8/8/5k2/8/3P4/3K4/8/8 w - - 0 50"]     # my passed pawn
BLOCKED = ["8/3p4/4k3/8/3P4/3K4/8/8 w - - 0 50", "8/3p4/4k3/8/3P4/2K5/8/8 w - - 0 50", "8/3p4/5k2/8/3P4/3K4/8/8 w - - 0 50",
           "8/3p4/5k2/8/3P4/2K5/8/8 w - - 0 50"]

def test_transfer_positions_prefer_the_lessons_tags_exclude_the_puzzle_and_fill_when_short(run):
    games, here = run
    d = a_drill(here, changes=["P10"], steps=[(PASSER[0], 1, False)])                   # P10: push a passed pawn (tag my_passed_pawn, endgame)
    review_file(games, "7", BLOCKED[:2] + PASSER)                                       # PASSER[0] is the puzzle's own position
    review_file(here, "drill_2_14_3", BLOCKED[2:])
    pool = transfer.candidates(d, str(games), str(here))
    assert len(pool) == 7 and {c["source"] for c in pool} == {"game 7", "game drill_2_14_3"} and all(c["best"] == "Kh1" for c in pool)
    mem = memory.load()
    picked = transfer.pick_transfer(d, mem, pool, transfer.seen_positions(d, str(here)), 4)
    assert [p["fen"] for p in picked[:2]] == PASSER[1:]                                 # the tag matches first; the puzzle position never
    assert picked[0]["how"] == "index tags my_passed_pawn of P10, phase endgame" and PASSER[0] not in [p["fen"] for p in picked]
    assert [p["how"].split(":")[0] for p in picked[2:]] == ["fill", "fill"] and len(picked) == 4      # then filled with the most similar
    assert sorted(p["source"] for p in picked) == ["game 7", "game 7", "game drill_2_14_3", "game drill_2_14_3"]   # at most 2 per game
    assert len(transfer.pick_transfer(d, mem, pool[:3], set(), 4)) <= 3                 # a small pool gives a smaller set, never a repeat

def test_the_set_is_recall_plus_new_positions_with_few_openings(run):
    games, here = run
    d = a_drill(here)
    review_file(games, "7", middlegames(4, skip=10))
    review_file(games, "8", middlegames(4, skip=20) + [chess.STARTING_FEN])
    start = chess.Board()
    openings = [after(start, m).fen() for m in ("e4", "d4", "c4")]
    review_file(games, "9", [after(f, "--").fen() if False else f for f in []])
    with open(games / "review_9.jsonl", "w") as f:                                       # three opening positions with Black (Claude) to move
        f.writelines(json.dumps(dict(ply=2, player="Claude", fen_before=fen, best_san="e5", phase="opening")) + "\n" for fen in openings)
    chosen = transfer.pick_set(d, memory.load(), str(games), str(here))
    assert [p["kind"] for p in chosen] == ["recall"] * 4 + ["transfer"] * 4 and [p["n"] for p in chosen] == list(range(1, 9))
    phases = [transfer.position_tags(p["fen"])[1] for p in chosen]
    assert phases.count("opening") <= transfer.MAX_OPENING
    assert not {transfer.epd(p["fen"]) for p in chosen if p["kind"] == "transfer"} & {transfer.epd(f) for f in middlegames(6)}

# --- one position: scoring and diagnosis ---------------------------------------------------------------------------------

def position(fen, n=1, kind="transfer"):
    return dict(n=n, kind=kind, source="game 7", ply=41, fen=fen, best="Kh1", how="test")

def answer(monkeypatch, claims, verdict="good", cover="none", move=None, cited="I01"):
    def player(prompt):
        san = move or legal_moves(prompt)[0]
        return claude_reply(san, claims=claims(prompt_fen(prompt), san)).replace("<cited>I01</cited>", f"<cited>{cited}</cited>")
    fake = FakeClaude(player=player, judge=lambda p: judge_reply(verdict, wrong="the reason misreads the position")
                      + f"<covering_entry>{cover}</covering_entry>")
    monkeypatch.setattr(match, "ask_claude", fake)
    return fake

def test_a_test_position_is_scored_like_a_puzzle_step_from_the_normal_game_prompt(run, monkeypatch):
    d, fen = a_drill(run[1]), middlegames(1, skip=30)[0]
    fake = answer(monkeypatch, lambda f, san: [sure_claim(f, san)], cover="I01")
    row = transfer.test_position(d, position(fen), FakeAnalyst())
    assert row["passed"] and row["cause"] is None and row["verdict"] == "good" and row["move_pass"] and row["covering_entry"] == "I01"
    assert row["cited"] == ["I01"] and "I01" in row["retrieved"] and row["kind"] == "transfer" and row["how"] == "test" and row["tags"]
    asked = fake.tests[0]
    assert "KNOWLEDGE for this position" in asked and "TEST POSITION" in asked and "no hints" in asked     # memory, not the drill talk
    assert "WAS NOT ACCEPTED" not in asked and "PUZZLE DRILL" not in asked and len(fake.tests) == 1 and len(fake.judged) == 1
    assert "THE STUDENT'S MEMORY ENTRIES" in fake.judged[0] and "[I01] no undefended pieces" in fake.judged[0]

def test_a_partly_verdict_passes_with_its_note_and_only_wrong_fails_a_good_move(run, monkeypatch):
    d, fen = a_drill(run[1]), middlegames(1, skip=30)[0]
    answer(monkeypatch, lambda f, san: [(san, "win_at_least 99")], verdict="partly", cover="I01")       # no verified claim either
    row = transfer.test_position(d, position(fen), FakeAnalyst())
    assert row["passed"] and row["verdict"] == "partly" and row["cause"] is None and not row["claim_results"][0]["ok"]
    assert row["what_was_wrong"] == "the reason misreads the position"                 # the note is logged with the pass
    answer(monkeypatch, lambda f, san: [sure_claim(f, san)], verdict="wrong", cover="I01")
    row = transfer.test_position(d, position(fen), FakeAnalyst())
    assert not row["passed"] and row["move_pass"] and row["cause"] == "applied_wrong"
    one = [dict(n=1, kind="transfer", passed=True, verdict="partly", cause=None), dict(n=2, kind="transfer", passed=False, cause="no_lesson")]
    assert transfer.score(one)["causes"] == {"no_lesson": 1}                           # a partly pass gets no cause and no fix

@pytest.mark.parametrize("cause, verdict, cover, cited, claims, scripted_bad", [
    ("no_lesson", "wrong", "none", "I01", "sure", False),            # the judge finds no entry for the idea
    ("not_retrieved", "wrong", "E01", "I01", "sure", False),         # an entry covers it, but it was not in the prompt
    ("not_applied", "wrong", "I02", "I01", "sure", False),           # it was in the prompt, but not cited
    ("not_applied", "wrong", "I01", "I01", "sure", True),            # cited, and the move still failed the move check
    ("applied_wrong", "wrong", "I01", "I01", "sure", False),         # cited, the move is fine, the idea misreads the position
    ("calculation", "wrong", "I01", "I01", "check", False),          # the move was right, the line the reason depends on was refuted
    ("calculation", "partly", "I01", "I01", "check", True),          # the idea was right, the move failed on a miscalculated line
])
def test_each_failure_gets_exactly_one_cause(run, monkeypatch, cause, verdict, cover, cited, claims, scripted_bad):
    d, fen = a_drill(run[1]), middlegames(1, skip=30)[0]
    a = FakeAnalyst()
    if scripted_bad:   # the first legal move is clearly worse than the engine's five
        board = chess.Board(fen)
        best = sorted(board.san(m) for m in board.legal_moves)
        a.set(board, [(100, x) for x in best[1:6]])
        a.set(after(board, best[0]), [(300, sorted(after(board, best[0]).san(m) for m in after(board, best[0]).legal_moves)[0])])
    answer(monkeypatch, (lambda f, san: [sure_claim(f, san)]) if claims == "sure" else (lambda f, san: [(san, "check")]),
           verdict=verdict, cover=cover, cited=cited)
    row = transfer.test_position(d, position(fen), a)
    assert not row["passed"] and row["cause"] == cause and row["cause"] in transfer.CAUSES

def test_score_passes_at_five_of_eight_and_fails_at_four(run):
    rows = lambda ok: [dict(kind="recall" if k < 4 else "transfer", passed=k in ok, cause=None if k in ok else "no_lesson") for k in range(8)]
    five, four = transfer.score(rows({0, 1, 2, 4, 5})), transfer.score(rows({0, 1, 4, 5}))
    assert five["passed_gate"] and (five["passed"], five["tested"], five["recall"], five["transfer"]) == (5, 8, "3/4", "2/4")
    assert not four["passed_gate"] and four["score"] == 0.5 and four["causes"] == {"no_lesson": 4}        # 50% is not more than 50%
    assert not transfer.score([])["passed_gate"]
    assert transfer.progress_line(dict(transfer=[five])) == "transfer cycle 1: 5/8 (recall 3/4, transfer 2/4)"

# --- the fix ---------------------------------------------------------------------------------------------------------

def failure(cause, fen, cover="P02", n=1):
    return dict(n=n, kind="transfer", source="game 7", fen=fen, phase="middlegame", tags=["locked_center", "half_open_file_mine"], move="Kh1",
                rank=None, win=40.0, best_move="Bg5", best_win=59.0, reason="tucks the king away", verdict="wrong", passed=False, cause=cause,
                what_was_wrong="it ignores the pin", correct_idea="the pin wins time", covering_entry=cover if cause != "no_lesson" else None,
                retrieved=["I01", "P02"], cited=["I01"], top3=[dict(san="Bg5", win=59.0, line="20. Bg5 h6")],
                claim_results=[dict(line="Kh1", expect="check", arg="", ok=False, why="the enemy king is not in check", technical=False)])

REWORD_HOW = "- {{op: reword, item: T{k}, root_cause: plan_execution, id: {id}, reason: the test showed it, fields: {{how_to_use: \"before moving, list the pinned pieces; if one can be hit again, hit it first\"}}}}\n"
REWORD_INDEX = "- {{op: reword, item: T{k}, root_cause: retrieval_miss, id: {id}, reason: it was not shown, fields: {{index: {{tags_required: [locked_center], tags_boost: [half_open_file_mine]}}}}}}\n"
EXAMPLE = "- {{op: add_example, item: T{k}, root_cause: plan_execution, id: {id}, example: {{move: 20, fen: \"{fen}\", side: mine, note: \"20.Kh1 d6 lost time; 20.Bg5 pins\"}}}}\n"
ADD = ("- op: add\n  item: T{k}\n  root_cause: pattern_missed\n  entry: {{class: Pin, name: pin before the king is safe, phase: [middlegame], "
       "applies_when: a knight shields the queen from my bishop, how_to_use: {{exploit: pin it and attack it again, defend: break the pin first}}, "
       "index: {{tags_required: [enemy_piece_pinned]}}}}\n")
RIGHT = {"not_retrieved": REWORD_INDEX, "not_applied": REWORD_HOW + EXAMPLE, "applied_wrong": REWORD_HOW + EXAMPLE, "no_lesson": ADD,
         "calculation": EXAMPLE}

def fix_reply(failures, wrong="- I put the king away instead of using the pin", pick=RIGHT):
    body = "".join(pick[r["cause"]].format(k=k, id=r.get("covering_entry") or "P02", fen=r["fen"]) for k, r in enumerate(failures, 1))
    return f"<wrong_ideas>\n{wrong}\n</wrong_ideas>\n<knowledge>\n{body}</knowledge>"

@pytest.mark.parametrize("cause, expected", [
    ("not_retrieved", ["retrieval miss P02", "reworded P02", "position linked to P02"]), ("not_applied", ["reworded P02", "example for P02"]),
    ("applied_wrong", ["reworded P02", "example for P02"]), ("no_lesson", ["added PT06 (Pin)", "index of PT06 fitted"]), ("calculation", ["example for P02"]),
])
def test_each_cause_gets_its_own_fix(run, monkeypatch, cause, expected):
    d, fen = a_drill(run[1]), middlegames(1, skip=30)[0]
    f = [failure(cause, fen)]
    fake = FakeClaude(fix=fix_reply(f))
    monkeypatch.setattr(match, "ask_claude", fake)
    lines, changed, wrong = transfer.fix(d, 1, f)
    assert [any(line.startswith(e) for line in lines) for e in expected] == [True] * len(expected) and len(lines) == len(expected)
    assert wrong == ["I put the king away instead of using the pin"] and len(fake.fixed) == 1
    asked = fake.fixed[0]
    assert f"FAILURE T1 - cause: {cause}" in asked and transfer.FIXES[cause] in asked and "the pin wins time" in asked
    assert "Bg5 (win% 59.0): 20. Bg5 h6" in asked and "claim Kh1 -> check: refuted" in asked and "no moves, no move numbers and no squares" in asked
    m = memory.load()
    p02 = memory.find(m, "P02")
    if cause == "not_retrieved":      # better index tags, and the miss is counted by code
        here = transfer.tags_at(fen)     # the index is fitted to the failed position by code: every required tag is true there
        assert p02["index"]["tags_required"] and set(p02["index"]["tags_required"]) <= set(here)
        assert p02["stats"]["retrieval_misses"] == 1 and p02["examples"][-1]["fen"] == fen and p02["examples"][-1]["right"] == "Bg5"   # and linked
        sig = features.signature(chess.Board(fen))
        assert retrieval.source_match(memory.leaves(m, "middlegame")[[e["id"] for e in memory.leaves(m, "middlegame")].index("P02")], sig)
    if cause in ("not_applied", "applied_wrong"):   # a short check before every move - allowed although P02 had not failed twice
        assert p02["how_to_use"].startswith("before moving, list") and p02["stats"]["theirs"]["suffered"] + p02["stats"]["mine"]["missed_chance"] == 0
    if cause in ("not_applied", "applied_wrong", "calculation"):
        assert p02["examples"][-1]["fen"] == fen and "20.Bg5 pins" in p02["examples"][-1]["note"]
    if cause == "no_lesson":
        new = memory.find(m, "PT06")
        assert new["class"] == "Pin" and new["stats"]["confidence"] == 0.3 and changed == [dict(attempt="transfer 1", id="PT06", op="add")]
    assert "drill 5/20 transfer test 1" in m["changelog"][-1]["change"]

@pytest.mark.parametrize("cause, wrong_fix, why", [
    ("not_retrieved", REWORD_HOW, "the reword must change the entry's index"),
    ("not_applied", REWORD_HOW, "needs a add_example"),
    ("no_lesson", EXAMPLE, "needs a add"),
    ("calculation", ADD + EXAMPLE, "no new entry"),
    ("applied_wrong", REWORD_HOW + EXAMPLE.replace("{fen}", "8/8/8/8/8/8/8/K6k w - - 0 1"), "must be this failure's position"),
])
def test_a_fix_that_does_not_fit_the_cause_is_rejected_and_memory_is_kept(run, monkeypatch, cause, wrong_fix, why):
    d, fen = a_drill(run[1]), middlegames(1, skip=30)[0]
    f = [failure(cause, fen)]
    fake = FakeClaude(fix=fix_reply(f, pick={cause: wrong_fix}))
    monkeypatch.setattr(match, "ask_claude", fake)
    before = memory.load()
    lines, changed, wrong = transfer.fix(d, 1, f)
    assert len(fake.fixed) == 2 and why in fake.fixed[1] and changed == [] and "no valid fix" in lines[0]
    after = memory.load()
    if cause == "not_retrieved":   # the position is linked to the entry by code whatever the answer; nothing else changes
        assert memory.find(after, "P02")["examples"].pop()["fen"] == fen and after["changelog"].pop()
    assert yaml.safe_dump(after) == yaml.safe_dump(before)

def test_wrong_ideas_must_be_general(run, monkeypatch):
    d, fen = a_drill(run[1]), middlegames(1, skip=30)[0]
    f = [failure("calculation", fen)]
    monkeypatch.setattr(match, "ask_claude", FakeClaude(fix=fix_reply(f, wrong="- I should have played 20.Bg5 on g5")))
    lines, changed, wrong = transfer.fix(d, 1, f)
    assert changed == [] and wrong == []                                              # nothing with this game's moves reaches the next prompt
    assert transfer.wrong_note(["count the defenders first"]).strip().endswith("- count the defenders first") and transfer.wrong_note([]) == ""

# --- the gate: cycles, the mini puzzle, new positions, the limit, resuming --------------------------------------------------

def scripted(failing, causes_cover="none", mini_verdict="good"):
    """Claude answers every position with its first legal move and a claim that holds; the judge fails the test
    positions in `failing` (a set that may change between cycles) and accepts everything in the mini puzzle."""
    def player(prompt):
        fen = prompt_fen(prompt)
        san = legal_moves(prompt)[0]
        return claude_reply(san, claims=[sure_claim(fen, san)])
    def judge(prompt):
        if "covering_entry" not in prompt:        # a mini puzzle step
            return judge_reply(mini_verdict)
        bad = prompt_fen(prompt) in failing
        return judge_reply("wrong" if bad else "good", wrong="it ignores the threat") + f"<covering_entry>{causes_cover}</covering_entry>"
    def fix(prompt):
        fens = [l.split("): ")[1] for l in prompt.splitlines() if l.strip().startswith("position (")]
        body = "".join(ADD.format(k=k).replace("pin before the king is safe", f"pin idea {len(fake.fixed)} {k}") for k, _ in enumerate(fens, 1))
        return f"<wrong_ideas>\n- I moved before listing what the opponent threatens\n</wrong_ideas>\n<knowledge>\n{body}</knowledge>"
    fake = FakeClaude(player=player, judge=judge, fix=fix)
    return fake

def pool_of(games, n=40):
    review_file(games, "7", middlegames(n // 2, skip=10))
    review_file(games, "8", middlegames(n // 2, skip=10 + n // 2))
    for k in range(3, 12):       # more games, so that "2 per game" still leaves enough new positions for three tests
        review_file(games, str(10 + k), middlegames(3, skip=10 + n + 3 * k))

def gate(d, games, here, **more):
    saves = []
    return transfer.gate(d, FakeAnalyst(), str(games), str(here), save=lambda: saves.append(1), **more), saves

def test_gate_passes_with_five_of_eight_and_asks_nothing_more(run, monkeypatch):
    games, here = run
    d = a_drill(here)
    pool_of(games)
    first = transfer.pick_set(d, memory.load(), str(games), str(here))
    fake = scripted({p["fen"] for p in first[:3]})                                     # three of the eight fail
    monkeypatch.setattr(match, "ask_claude", fake)
    passed, saves = gate(d, games, here)
    c = d["transfer"][0]
    assert passed and len(d["transfer"]) == 1 and (c["passed"], c["tested"], c["recall"], c["transfer"]) == (5, 8, "1/4", "4/4")
    assert c["stage"] == "done" and c["causes"] == {"no_lesson": 3} and fake.fixed == [] and fake.moves == [] and len(fake.tests) == 8
    rows = transfer.read_rows(transfer.test_path(d, 1, str(here)))
    assert [r["n"] for r in rows] == list(range(1, 9)) and [r["passed"] for r in rows] == [False] * 3 + [True] * 5
    assert all(k in rows[0] for k in ("source", "how", "fen", "phase", "move", "reason", "claims", "claim_results", "rank", "win", "best_win",
                                      "verdict", "retrieved", "cited", "covering_entry", "cause", "cycle")) and saves

def test_a_failed_test_is_fixed_drilled_and_tested_again_on_new_positions(run, monkeypatch):
    games, here = run
    d = a_drill(here)
    pool_of(games)
    first = transfer.pick_set(d, memory.load(), str(games), str(here))
    failing = {p["fen"] for p in first[2:6]}                                           # four of eight: 50%, not enough
    fake = scripted(failing)
    monkeypatch.setattr(match, "ask_claude", fake)
    original_mini = transfer.mini_puzzle
    def mini_then_learned(*args, **kwargs):                                            # after the mini puzzle Claude has got it
        found = original_mini(*args, **kwargs)
        failing.clear()
        return found
    monkeypatch.setattr(transfer, "mini_puzzle", mini_then_learned)
    passed, _ = gate(d, games, here)
    one, two = d["transfer"]
    assert passed and (one["passed"], one["tested"], one["passed_gate"]) == (4, 8, False) and (two["passed"], two["tested"]) == (8, 8)
    # the fix: one learning call with the four failures and their cause; its changes are the drill's changes
    assert len(fake.fixed) == 1 and fake.fixed[0].count("FAILURE T") == 4 and one["causes"] == {"no_lesson": 4}
    assert sum(c.startswith("added ") for c in one["changes"]) == 4 and one["wrong_ideas"] == ["I moved before listing what the opponent threatens"]
    assert [c["op"] for c in d["changes"]] == ["add"] * 4 and one["changed_ids"] == [c["id"] for c in d["changes"]]
    # the mini puzzle: one step for each FAILED position only, with the general list and the new entries first
    mini = [r for r in transfer.puzzle_rows(d, str(here)) if r.get("mini") == 1]
    assert sorted(r["fen"] for r in mini) == sorted(failing_fens := [p["fen"] for p in first[2:6]]) and all(r["accepted"] for r in mini)
    assert len(fake.moves) == 4 and one["mini_found"] == 4
    assert all("WHAT YOU GOT WRONG IN THE TEST" in p and "I moved before listing what the opponent threatens" in p for p in fake.moves)
    assert all(set(one["changed_ids"]) <= set(r["retrieved"][:len(one["changed_ids"])]) for r in mini)      # retrieved with priority
    assert puzzle.tally(transfer.puzzle_rows(d, str(here)))["steps"] == 6             # the main puzzle's counters do not include them
    # the second test: recall = the positions failed last time, transfer = positions never used before
    again = two["positions"]
    assert [p["fen"] for p in again if p["kind"] == "recall"] == failing_fens and again[0]["how"] == "failed in the previous test"
    used = {transfer.epd(p["fen"]) for p in first} | {transfer.epd(f) for f in middlegames(6)}
    new = [p for p in again if p["kind"] == "transfer"]
    assert len(new) == 4 and not {transfer.epd(p["fen"]) for p in new} & used
    assert os.path.exists(transfer.test_path(d, 2, str(here))) and d["tests_run"] == 2

def test_three_failed_tests_end_the_gate_and_the_drill_goes_to_the_queue(run, monkeypatch):
    games, here = run
    d = a_drill(here)
    drills.save(d)
    pool_of(games)
    class Always(set):
        def __contains__(self, item):
            return True
    fake = scripted(Always())
    monkeypatch.setattr(match, "ask_claude", fake)
    out = drills.run(5, analyst=FakeAnalyst(), gate_only=True, summary=dict(turning_point=dict(move_number=20, fen=MID, phase="middlegame",
                                                                                             win_before=50, san="h3", best_san="Bg5")))
    cycles = out["transfer"]
    assert out["status"] == "not learned" and out["gated"] and [c["passed"] for c in cycles] == [0, 0, 0] and len(cycles) == transfer.MAX_CYCLES
    assert len(fake.fixed) == 3 and [("mini_found" in c) for c in cycles] == [True, True, False]   # fixed each time; no drill after the last test
    assert out["test_scores"] == dict(first=0.0, final=0.0, tests=3)
    assert drills.load_queue() == [dict(drill="drill_5_20.yaml", retry_after_game=10, why="not learned: 0/8 -> 0/8 -> 0/8", from_game=5)]
    sets = [{transfer.epd(p["fen"]) for p in c["positions"] if p["kind"] == "transfer"} for c in cycles]
    assert all(len(s) == 4 for s in sets) and not (sets[0] & sets[1]) and not (sets[1] & sets[2]) and not (sets[0] & sets[2])   # new every time
    m = memory.load()
    assert all(memory.find(m, c["id"])["stats"]["confidence"] == drills.LOW_CONFIDENCE for c in out["changes"])   # not raised

def test_a_passed_gate_raises_confidence_and_leaves_the_queue(run, monkeypatch):
    games, here = run
    d = dict(a_drill(here), changes=[dict(attempt=1, id="P02", op="change")])
    drills.save(d)
    drills.save_queue([dict(drill="drill_5_20.yaml", retry_after_game=10, why="not won")])
    pool_of(games)
    monkeypatch.setattr(match, "ask_claude", scripted(set()))
    seen = []
    monkeypatch.setattr(drills, "progress", lambda x: seen.append(transfer.progress_line(x)))
    out = drills.gate_pending(analyst=FakeAnalyst())[0]
    assert out["status"] == "learned" and out["test_scores"] == dict(first=1.0, final=1.0, tests=1) and drills.load_queue() == []
    assert memory.find(memory.load(), "P02")["stats"]["confidence"] == drills.LEARNED_CONFIDENCE
    assert seen[-1] == "transfer cycle 1: 8/8 (recall 4/4, transfer 4/4)" and "transfer cycle 1: 3/3 (recall 3/3, transfer 0/0)" in seen

def test_a_stopped_test_continues_with_the_same_positions(run, monkeypatch):
    games, here = run
    d = a_drill(here)
    pool_of(games)
    fake = scripted(set())
    monkeypatch.setattr(match, "ask_claude", fake)
    with pytest.raises(match.StopRequested):
        gate(d, games, here, should_stop=lambda: len(fake.tests) >= 3)                # games/STOP appears after three positions
    assert d["transfer"][0]["stage"] == "testing" and d["transfer"][0]["tested"] == 3
    planned = [p["fen"] for p in d["transfer"][0]["positions"]]
    d = yaml.safe_load(yaml.safe_dump(d))                                             # a new process: only what was saved
    again = scripted(set())
    monkeypatch.setattr(match, "ask_claude", again)
    passed, _ = gate(d, games, here)
    rows = transfer.read_rows(transfer.test_path(d, 1, str(here)))
    assert passed and len(again.tests) == 5 and [r["fen"] for r in rows] == planned and len(d["transfer"]) == 1 and d["tests_run"] == 1

# --- fair test positions ---------------------------------------------------------------------------------------------------

def test_decided_positions_are_a_last_resort_and_unfair_ones_are_flagged(run, monkeypatch):
    games, here = run
    d = a_drill(here)
    fens = middlegames(6, skip=10)
    with open(games / "review_7.jsonl", "w") as f:        # two lost positions first, then four playable ones
        for k, (fen, win) in enumerate(zip(fens, (3.0, 96.0, 45.0, 55.0, 30.0, 70.0))):
            f.write(json.dumps(dict(ply=41 + 2 * k, player="Claude", fen_before=fen, best_san="Kh1", win_before=win)) + "\n")
    monkeypatch.setattr(transfer, "PER_SOURCE", 9)
    pool = transfer.candidates(d, str(games), str(here))
    picked = transfer.pick_transfer(d, memory.load(), pool, set(), 4)
    assert {p["fen"] for p in picked} == set(fens[2:]) and all("in its game" in p["how"] and "last resort" not in p["how"] for p in picked)
    rest = transfer.pick_transfer(d, memory.load(), pool, set(), 6)[4:]
    assert {p["fen"] for p in rest} == set(fens[:2]) and all("last resort" in p["how"] for p in rest)   # only when nothing else is left
    board = chess.Board(fens[2])
    sans = sorted(board.san(m) for m in board.legal_moves)
    lost, flat = FakeAnalyst().set(board, [(-900, s) for s in sans[:5]]), FakeAnalyst().set(board, [(10, s) for s in sans[:5]])
    clear = FakeAnalyst().set(board, [(100, sans[0])] + [(0, s) for s in sans[1:5]])
    answer(monkeypatch, lambda f, san: [sure_claim(f, san)], cover="I01")
    assert transfer.test_position(d, position(fens[2]), lost)["unfair"].startswith("decided position")
    assert transfer.test_position(d, position(fens[2]), flat)["unfair"].startswith("no clear best move")
    assert transfer.test_position(d, position(fens[2]), clear)["unfair"] is None
    assert transfer.score([dict(n=1, kind="transfer", passed=False, cause="no_lesson", unfair="decided"), dict(n=2, kind="recall", passed=True)])["unfair"] == [1]

# --- near-duplicate positions, retrieval quality in a test -------------------------------------------------------------------

def test_near_duplicate_positions_are_skipped_and_one_is_taken_per_drill_attempt(run):
    games, here = run
    d = a_drill(here, steps=[(MID, 1, False)])
    base = chess.Board("r2q1rk1/pp2bppp/2n1bn2/3p4/3N4/2N1B1P1/PP2PPBP/R2Q1RK1 w - - 0 20")     # another structure: an isolated d-pawn
    shuffled = [after(base, a, b).fen() for a, b in (("Rc1", "Rc8"), ("Qd2", "Qd7"), ("Qa4", "Qd7"))]   # the same pawns and material three times
    other = "r4rk1/pp3ppp/2n1bn2/2p5/4P3/2N2N2/PP3PPP/R1B2RK1 w - - 0 20"                        # a different structure again
    review_file(here, "drill_2_14_5", shuffled[:2] + [other.replace("r4rk1", "1r3rk1")])          # one replay attempt: several positions
    review_file(games, "9", [shuffled[2], other])
    review_file(games, "8", [after(MID, "h3", "h6").fen(), after(MID, "a3", "a6").fen()])        # nearly the puzzle's own position
    pool = transfer.candidates(d, str(games), str(here))
    picked = transfer.pick_transfer(d, memory.load(), pool, transfer.seen_positions(d, str(here)), 8, avoid=transfer.seen_fens(d, str(here)))
    fens = [p["fen"] for p in picked]
    assert sum(f in shuffled for f in fens) == 1                                                  # the same structure and material: once
    assert sum(p["source"] == "game drill_2_14_5" for p in picked) <= 1                           # never two from one drill attempt
    only = [c for c in pool if c["source"] == "game drill_2_14_5"]                                # ... even when they are different positions
    assert len(only) == 3 and len(transfer.pick_transfer(d, memory.load(), only, set(), 8)) == 1
    assert not [f for f in fens if examples_similar(f, MID) >= transfer.NEAR_DUPLICATE]           # nothing nearly identical to a drilled position
    assert other in fens and len(fens) == len(set(fens)) <= 3
    a, b = (__import__("examples").describe(f) for f in shuffled[:2])
    assert transfer.too_similar(a, b) and not transfer.too_similar(a, __import__("examples").describe(other))

def examples_similar(a, b):
    import examples
    return examples.similarity(examples.describe(a), examples.describe(b))

def test_retrieval_quality_of_a_test():
    rows = [dict(n=1, kind="recall", passed=False, cause="not_retrieved", covering_entry="P02", retrieved=["I01"], example_shown=False, crowded=["PT03"]),
            dict(n=2, kind="recall", passed=False, cause="not_applied", covering_entry="I01", retrieved=["I01"], example_shown=True, crowded=[]),
            dict(n=3, kind="transfer", passed=False, cause="no_lesson", covering_entry=None, retrieved=["I01"], example_shown=False),
            dict(n=4, kind="transfer", passed=True, cause=None, covering_entry="I01", retrieved=["I01"], example_shown=True, crowded=[])]
    s = transfer.score(rows)
    assert s["coverage"] == "1/2" and s["example_shown"] == 1 and s["examples_shown"] == 2 and s["crowded"] == 1   # of the failures with a covering entry
