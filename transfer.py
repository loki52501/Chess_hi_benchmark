"""The transfer test gate: every puzzle drill ends with a test of what it taught, and with another drill if the test
fails. The test is 8 positions with NO hints and NO feedback: up to 4 from the puzzle itself where Claude needed help
(recall) and the rest new positions from other games that look like the lessons (transfer). Each is answered from the
normal game prompt, so it tests memory, and scored like a puzzle step. More than half right = learned. Otherwise each
failure is diagnosed into one cause, one learning call fixes the knowledge for those causes, Claude works the failed
positions as one-step mini puzzles, and a NEW set is tested - up to MAX_CYCLES tests."""
import glob, json, os, re
import chess
import yaml
import examples, features, gameboard, learn, guard, match, memory, phase as phases, puzzle, retrieval

TEST_POSITIONS = 8           # positions per test
MAX_RECALL = 4               # ... of which at most this many come from the puzzle itself
MAX_OPENING = 2              # ... and at most this many are opening positions (judged without the engine ranking)
PASS_ABOVE = 0.5             # the gate passes when MORE than this share of the tested positions pass
MAX_CYCLES = 3               # tests per round; after the last failed one the drill is "not learned"
PER_SOURCE = 2               # transfer positions taken from one game at most (so the set is not one game's moves)
PER_ATTEMPT = 1              # ... and from one replay-drill attempt or puzzle (they all start from the same position)
NEAR_DUPLICATE = 0.85        # a candidate this similar to a picked or drilled position is the same test again: skipped
FAIR_WIN = (20, 80)          # a transfer position should still be a game: Claude's win% there (from the review) inside this range
DECIDED = (15, 90)           # flagged as unfair after the test: the engine's best move leaves Claude outside this range ...
NO_CLEAR_BEST = 2            # ... or the engine's top 5 moves are all within this many win% (nothing to find)
NOT_COUNTED = "no clear best move"   # such a position is still asked and logged, but never counts for or against the gate
INDEX_FREEZE = 2             # after this many recorded retrieval misses an entry's index is no longer reworded: more
                             # rewording only widens it; a full tag match is the reserved slot's job (retrieval.pack)
NEAR = 0.8                   # a new position at least this similar to a drilled one is NEAR transfer; less is FAR transfer
MAX_NEAR = 2                 # near-transfer positions per test of a set drill
RETEST_MIN = 2               # a delayed retest asks at least this many of the drill's positions (at most MAX_RECALL)
RETEST_AFTER = (3, 10)       # a set drill's positions are asked again this many games after the drill
POOL_ARCHIVES = ("games_skill10",)   # earlier runs kept next to games/: their reviewed positions stay in the transfer pool
TIMEOUT = 600
CAUSES = ("not_retrieved", "not_applied", "applied_wrong", "no_lesson", "calculation")
CALCULATION_CLAIMS = ("material_gain", "check", "mate", "threat_mate", "opponent_best_reply")
FIXES = {
    "not_retrieved": "the entry exists but was not shown: reword that entry with a better index (fields: {index: {tags_required: [...], "
                     "tags_boost: [...]}}) using the tags that are true in this position. A retrieval_miss is recorded for it by code.",
    "not_applied": "the entry was shown but not used: reword its how_to_use into a short check done before every move (\"before "
                   "moving, list ...; if ..., then ...\"), and add this position to it with add_example.",
    "applied_wrong": "the entry was used but the position was misread: reword its applies_when / how_to_use so that misreading is "
                     "ruled out, and add this position to it with add_example.",
    "no_lesson": "no entry covers the idea: add one (an idea, not a move order; index tags required; a real class).",
    "calculation": "the idea was right but the line was miscalculated: add_example to the entry that covers it, with the refuting "
                   "line in the note. No new entry.",
}
NEEDS = {"not_retrieved": ("reword",), "not_applied": ("reword", "add_example"), "applied_wrong": ("reword", "add_example"),
         "no_lesson": ("add",), "calculation": ("add_example",)}

INSTRUCTIONS = """TEST POSITION. One answer, no hints and no second try: play the move you would play in a game and say why. In addition
to the format above, add:
<reason>why this move is best: the concrete idea, the threat it makes or stops, and the opponent's best reply and what
happens then</reason>
<claims>
- line: "exd6 Nxc6"            # moves in SAN from the CURRENT position, your move first
  expect: queen_attacked       # one claim type from the list below
  target: black queen          # what the claim needs: a piece, a number, a win% or a move
</claims>
Give 1-3 claims that make your reason testable. Claim types:
material_gain N | piece_attacked <piece> | queen_attacked | piece_undefended <piece> | check | mate | threat_mate |
win_at_least P | opponent_best_reply SAN (line ends on my move) | stops_threat SAN (line: my move only)."""

# --- files ---------------------------------------------------------------------------------------------------------

def test_path(drill, cycle, drills_dir):
    return os.path.join(drills_dir, f"transfer_{drill['game']}_{drill['move']}_{cycle}.jsonl")

def read_rows(path):
    return [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()] if os.path.exists(path) else []

def write_rows(path, rows):
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)

def epd(fen):
    return chess.Board(fen).epd()

def puzzle_rows(drill, drills_dir):   # every row of this drill's puzzle file, all rounds
    return read_rows(os.path.join(drills_dir, f"puzzle_{drill['game']}_{drill['move']}.jsonl"))

def seen_fens(drill, drills_dir):   # the positions of this drill's puzzle and earlier tests, as FENs (for the near-duplicate filter)
    fens = {r["fen"] for r in puzzle_rows(drill, drills_dir) if r.get("fen") and (r.get("accepted") or r.get("revealed"))}
    for path in glob.glob(os.path.join(drills_dir, f"transfer_{drill['game']}_{drill['move']}_*.jsonl")):
        fens |= {r["fen"] for r in read_rows(path)}
    return sorted(fens)

def seen_positions(drill, drills_dir):
    """Positions a new transfer set may not use: everything from this drill's puzzle and from its earlier tests."""
    seen = {epd(r["fen"]) for r in puzzle_rows(drill, drills_dir) if r.get("fen")} | {epd(drill["fen"])}
    for path in glob.glob(os.path.join(drills_dir, f"transfer_{drill['game']}_{drill['move']}_*.jsonl")):
        seen |= {epd(r["fen"]) for r in read_rows(path)}
    return seen

# --- picking the set ------------------------------------------------------------------------------------------------

def candidates(drill, games_dir, drills_dir):
    """Claude-to-move positions from every reviewed game and drill game of this run and from the other drills' puzzles,
    each with the engine's best move stored: {source, ply, fen, best}."""
    found = []
    for path in sorted(glob.glob(os.path.join(games_dir, "review_*.jsonl")) + glob.glob(os.path.join(drills_dir, "review_*.jsonl"))):
        source = os.path.basename(path)[len("review_"):-len(".jsonl")]
        for r in read_rows(path):
            if r.get("player") == "Claude" and r.get("fen_before"):
                found.append(dict(source=f"game {source}", ply=r["ply"], fen=r["fen_before"], best=r.get("best_san"), win=r.get("win_before")))
    for name in POOL_ARCHIVES:   # an earlier run's games: other positions of the same kind, never this drill's own
        old = os.path.join(os.path.dirname(os.path.abspath(games_dir)), name)
        for path in sorted(glob.glob(os.path.join(old, "review_*.jsonl"))):
            source = os.path.basename(path)[len("review_"):-len(".jsonl")]
            for r in read_rows(path):
                if r.get("player") == "Claude" and r.get("fen_before"):
                    found.append(dict(source=f"{name} game {source}", ply=r["ply"], fen=r["fen_before"], best=r.get("best_san"), win=r.get("win_before")))
    own = f"puzzle_{drill['game']}_{drill['move']}.jsonl"
    for path in sorted(glob.glob(os.path.join(drills_dir, "puzzle_*.jsonl"))):
        if os.path.basename(path) == own:
            continue
        source = os.path.basename(path)[:-len(".jsonl")]
        for r in read_rows(path):
            if r.get("kind") in ("try", "reveal") and r.get("fen") and r.get("best_move"):
                found.append(dict(source=source, ply=r["ply"], fen=r["fen"], best=r["best_move"], win=r.get("best_win")))
    return found

def lesson_entries(drill, mem):   # the entries this drill added or changed that still exist
    ids = list(dict.fromkeys(c["id"] for c in drill.get("changes") or []))
    return [e for x in ids if (e := memory.find(mem, x))]

def position_tags(fen):
    board = chess.Board(fen)
    return set(features.tags(board, board.turn)), phases.phase(board), board

def pick_recall(drill, drills_dir, last_failed=None, limit=MAX_RECALL):
    """Up to `limit` positions Claude has drilled: after a failed test, the positions it failed there; otherwise the
    puzzle positions where it needed hints or a reveal, the worst first."""
    if last_failed is not None:
        return [dict(kind="recall", source=r["source"], ply=r.get("ply"), fen=r["fen"], best=r.get("best_move"),
                     how="failed in the previous test") for r in last_failed][:limit]
    rows = [r for r in puzzle_rows(drill, drills_dir) if r.get("round", 1) == drill.get("round", 1) and not r.get("mini")
            and r.get("kind") in ("try", "reveal")]
    worst = []
    for ply in sorted({r["ply"] for r in rows}):
        here = [r for r in rows if r["ply"] == ply]
        failed = [r for r in here if r["kind"] == "try" and not r["accepted"]]
        if failed:
            revealed = any(r.get("revealed") for r in here)
            worst.append((-int(revealed), -len(failed), ply, here[-1], revealed, len(failed)))
    return [dict(kind="recall", source=f"puzzle_{drill['game']}_{drill['move']}", ply=ply, fen=end["fen"], best=end.get("best_move"),
                 how=f"puzzle position that needed {'a reveal' if revealed else str(n) + ' hint(s)'}")
            for _, _, ply, end, revealed, n in sorted(worst, key=lambda x: x[:3])][:limit]

def recall_positions(drill, drills_dir, limit=MAX_RECALL):
    """A set drill's own positions for a test: those where Claude needed a hint or a reveal, the worst first, then the
    others until there are RETEST_MIN - at most `limit`."""
    rows = [r for r in puzzle_rows(drill, drills_dir) if r.get("round", 1) == drill.get("round", 1) and not r.get("mini")
            and r.get("kind") in ("try", "reveal")]
    ranked = []
    for pos in drill.get("positions") or []:
        here = [r for r in rows if r.get("set") == pos["n"]]
        if not here:
            continue
        failed, revealed = sum(r["kind"] == "try" and not r["accepted"] for r in here), any(r.get("revealed") for r in here)
        how = f"drill position that needed {'a reveal' if revealed else str(failed) + ' hint(s)'}" if failed else "drill position found on the first try"
        ranked.append((not failed, -int(revealed), -failed, pos["n"], dict(kind="recall", distance="exact", source=pos["source"], ply=pos.get("ply"),
                                                                           fen=pos["fen"], best=here[-1].get("best_move"), how=how)))
    ranked.sort(key=lambda x: x[:4])
    hard = [p for easy, *_, p in ranked if not easy]
    return (hard + [p for easy, *_, p in ranked if easy][:max(0, RETEST_MIN - len(hard))])[:limit]

def distance(fen, drilled):
    """How far a test position is from the drilled ones: (exact | near | far, the highest similarity)."""
    here = examples.describe(fen)
    if any(examples.same_position(fen, f) for f in drilled):
        return "exact", 1.0
    best = max((examples.similarity(here, d) for d in (examples.describe(f) for f in drilled) if d), default=0.0)
    return ("near" if best >= NEAR else "far"), best

def pick_near(drill, pool, exclude, n=MAX_NEAR, taken=()):
    """Up to n new positions at least NEAR similar to a drilled one (same phase and side to move in the description),
    the most similar first; never one of the excluded positions, and no two with the same pawns and material."""
    drilled = [d for d in (examples.describe(p["fen"]) for p in drill.get("positions") or []) if d]
    scored, seen = [], set(exclude)
    for c in pool:
        try:
            board = chess.Board(c["fen"])
        except ValueError:
            continue
        if board.epd() in seen or board.is_game_over():
            continue
        seen.add(board.epd())
        here = examples.describe(c["fen"])
        best = max((examples.similarity(here, d) for d in drilled if d["phase"] == here["phase"]), default=0.0)
        if best >= NEAR and (c.get("win") is None or FAIR_WIN[0] <= c["win"] <= FAIR_WIN[1]):
            scored.append((-best, c["source"], c["ply"], c, here))
    chosen, kept = [], [d for d in (examples.describe(f) for f in taken) if d]
    for best, _, _, c, here in sorted(scored, key=lambda x: x[:3]):
        if len(chosen) >= n:
            break
        if any(here["pawns"] == k["pawns"] and here["material"] == k["material"] for k in kept):
            continue
        kept.append(here)
        chosen.append(dict(kind="transfer", distance="near", source=c["source"], ply=c["ply"], fen=c["fen"], best=c.get("best"),
                           how=f"near: similarity {-best} to a drilled position" + (f"; win% {c['win']} in its game" if c.get("win") is not None else "")))
    return chosen

def pick_set_drill(drill, mem, games_dir, drills_dir):
    """The one test of a set drill: its own positions (exact recall), up to MAX_NEAR near-transfer positions, and
    far-transfer positions like the lessons up to TEST_POSITIONS. Every position carries its distance."""
    recall = recall_positions(drill, drills_dir)
    exclude = seen_positions(drill, drills_dir) | {epd(p["fen"]) for p in drill.get("positions") or []}
    pool = candidates(drill, games_dir, drills_dir)
    near = pick_near(drill, pool, exclude)
    opening = sum(phases.phase(chess.Board(p["fen"])) == "opening" for p in recall + near)
    far = pick_transfer(drill, mem, pool, exclude | {epd(p["fen"]) for p in near}, TEST_POSITIONS - len(recall) - len(near), recall,
                        max(0, MAX_OPENING - opening), avoid=seen_fens(drill, drills_dir) + [p["fen"] for p in near])
    drilled = [p["fen"] for p in drill.get("positions") or []]
    far = [dict(p, distance=distance(p["fen"], drilled)[0]) for p in far]
    return [dict(p, n=k) for k, p in enumerate(recall + near + far, 1)]

def too_similar(a, b):   # the same test again: same pawn structure and material, or nearly the same position
    return (a["pawns"] == b["pawns"] and a["material"] == b["material"]) or examples.similarity(a, b) >= NEAR_DUPLICATE

def pick_transfer(drill, mem, pool, exclude, n, recall=(), opening_left=MAX_OPENING, avoid=()):
    """n new positions like the lessons: first those in a lesson entry's phase where one of its index tags is true (most
    tags first), then - when there are not enough - those sharing the most tags with the drilled positions."""
    entries = lesson_entries(drill, mem)
    want = {t for e in entries for key in ("tags_required", "tags_boost") for t in (e["index"].get(key) or [])}
    entry_phases = {p for e in entries for p in e["phase"]}
    drilled = set()
    for fen in [drill["fen"]] + [p["fen"] for p in recall]:
        drilled |= position_tags(fen)[0]
    scored, seen = [], set(exclude)
    for c in pool:
        try:
            tags, ph, board = position_tags(c["fen"])
        except ValueError:
            continue
        if board.epd() in seen or board.is_game_over():
            continue
        seen.add(board.epd())
        matched = sorted(tags & want)
        fair = c.get("win") is None or FAIR_WIN[0] <= c["win"] <= FAIR_WIN[1]   # an already decided position tests nothing
        scored.append(dict(c, kind="transfer", phase=ph, matched=matched, shared=len(tags & drilled), fair=fair,
                           primary=bool(matched) and ph in entry_phases))
    order = sorted(scored, key=lambda c: (not c["fair"], not c["primary"], -len(c["matched"]) if c["primary"] else -c["shared"],
                                          -c["shared"], c["source"], c["ply"]))
    chosen, per_source = [], {}
    taken = [d for d in (examples.describe(f) for f in list(avoid) + [p["fen"] for p in recall] + [drill["fen"]]) if d]   # already drilled or picked
    names = ", ".join(e["id"] for e in entries) or "no entries"
    for c in order:
        if len(chosen) >= n:
            break
        if c["phase"] == "opening":
            if opening_left <= 0:
                continue
        if per_source.get(c["source"], 0) >= (PER_ATTEMPT if c["source"].startswith(("game drill_", "puzzle_")) else PER_SOURCE):
            continue
        here = examples.describe(c["fen"])
        if any(too_similar(here, t) for t in taken):
            continue   # the same test again
        taken.append(here)
        if c["phase"] == "opening":
            opening_left -= 1
        per_source[c["source"]] = per_source.get(c["source"], 0) + 1
        how = (f"index tags {', '.join(c['matched'])} of {names}, phase {c['phase']}" if c["primary"]
               else f"fill: shares {c['shared']} tags with the drilled positions")
        how += (f"; win% {c['win']} in its game" if c.get("win") is not None else "") + ("" if c["fair"] else " (outside the fair range: last resort)")
        chosen.append(dict(kind="transfer", source=c["source"], ply=c["ply"], fen=c["fen"], best=c.get("best"), how=how))
    return chosen

def pick_set(drill, mem, games_dir, drills_dir, last_failed=None):
    if drill.get("format") == "set":
        return pick_set_drill(drill, mem, games_dir, drills_dir)
    recall, opening = [], 0
    for p in pick_recall(drill, drills_dir, last_failed, limit=10 ** 6):
        is_opening = phases.phase(chess.Board(p["fen"])) == "opening"
        if len(recall) < MAX_RECALL and not (is_opening and opening >= MAX_OPENING):
            recall.append(p)
            opening += is_opening
    exclude = seen_positions(drill, drills_dir)
    new = pick_transfer(drill, mem, candidates(drill, games_dir, drills_dir), exclude, TEST_POSITIONS - len(recall), recall,
                        MAX_OPENING - opening, avoid=seen_fens(drill, drills_dir))
    return [dict(p, n=k) for k, p in enumerate(recall + new, 1)]

# --- one test position ------------------------------------------------------------------------------------------------

def memory_list(mem, ph):   # what the judge picks the covering entry from
    return "\n".join(f"[{e['id']}] {e.get('name', e['id'])}: {memory.text(e['applies_when'])[:160]}"
                     for e in memory.entries(mem) if ph in e["phase"] and e["class"] != "OpeningLine")

def test_position(drill, pos, analyst, mem_folder=None):
    """Ask once, from the normal game prompt (GameBoard and retrieved knowledge - no drill conversation), and score it
    like a puzzle step: the move check AND a judge verdict that is not 'wrong'. A 'partly' pass keeps the judge's note
    in its row (what_was_wrong) and gets no knowledge fix: only failed positions are diagnosed."""
    board = chess.Board(pos["fen"])
    me = board.turn
    gb = gameboard.GameBoard(f"transfer_{drill['game']}_{drill['move']}", me, retriever=retrieval.Retriever(folder=mem_folder))
    sig = features.signature(board, me)
    gb.state["phase"] = sig["phase"]
    result, similar = gb.knowledge(board, sig, exclude_exact=True)   # never an example from this very position: that is the answer
    shown = [l["id"] for l in result["packed"]]
    prompt = gb.prompt(board, sig, result["packed"], similar, result.get("slot") or ()) + "\n\n" + INSTRUCTIONS
    match.log(f"\n--- Transfer test {drill['game']}/{drill['move']}, position {pos['n']} ({pos['kind']}, {sig['phase']}) ---")
    san, reply = puzzle.ask_move(prompt, board, gameboard.EFFORT[sig["phase"]])
    row = dict(n=pos["n"], kind=pos["kind"], distance=pos.get("distance"), source=pos["source"], ply=pos.get("ply"), how=pos["how"], fen=pos["fen"], phase=sig["phase"],
               tags=sig["tags"], retrieved=shown, examples=examples.label(similar), example_shown=bool(similar),
               crowded=result.get("crowded") or [], missed_matches=result.get("missed_matches") or [],
               slot=result.get("slot") or [], slot_source=result.get("slot_source") or {}, slot_lesson=result.get("slot_lesson") or [], trigger_code=result.get("trigger_code") or {},
                            neighbours=[f"{n['id']}@g{n['game']}m{n['move']}:{n['score']}" for n in result.get("neighbours") or []], evicted=result.get("evicted") or [])
    if san is None:
        return dict(row, move=None, reason="", claims=[], claim_results=[], rank=None, win=None, best_move=pos.get("best"), best_win=None,
                    move_pass=False, verdict="wrong", correct_idea="", what_was_wrong="no legal move in the answer", cited=[],
                    covering_entry=None, top3=[], passed=False, cause="no_answer")
    row["lesson_checks"] = guard.checks(board, reply, result.get("slot"), san, analyst, result.get("trigger_code"))
    san, reply, vetoed, bad = puzzle.veto_checked(board, san, reply, gb.retriever.memory, analyst, name_right=False)   # a refuted move goes back once, with the refutation only: naming the move that worked would test lookup, not learning
    san, reply, checked = puzzle.safety_checked(board, san, reply, avoid=bad)
    row.update(checked, **vetoed)
    move = board.parse_san(san)
    reason, claims = puzzle.tag(reply, "reason"), puzzle.parse_claims(puzzle.tag(reply, "claims"))
    chk = puzzle.check_move(analyst, board, move)
    results = puzzle.check_claims(analyst, board, me, claims, move)
    mem = gb.retriever.memory
    row["played_refuted_example"] = any(x.get("played") == san and x.get("right") != san for x in similar)
    row["followed_example"] = any(x.get("right") == san for x in similar)
    judged = puzzle.ask_judge(board, me, san, reason, results, chk, puzzle.MAX_TRIES, memory_list=memory_list(mem, sig["phase"]))
    parsed = gameboard.parse_reply(reply)
    cited = [x for x in dict.fromkeys(gameboard.IDS.findall(parsed.get("cited", "") + " " + parsed.get("patterns", ""))) if x in shown]
    cover = next((x for x in gameboard.IDS.findall(judged.get("covering") or "") if memory.find(mem, x)), None)
    passed = chk["passed"] and judged["verdict"] in puzzle.OK_VERDICTS   # as in the puzzle: only a wrong idea fails a good move
    row.update(move=san, reason=reason, claims=claims, claim_results=results, rank=chk["rank"], win=chk["win"], best_move=chk["best_san"],
               best_win=chk["best_win"], move_pass=chk["passed"], verdict=judged["verdict"], correct_idea=judged["correct_idea"],
               what_was_wrong=judged["what_was_wrong"], cited=cited, covering_entry=cover, top3=chk["top"][:puzzle.SHOWN], passed=passed)
    cover_entry = memory.find(mem, cover) if cover else None
    if cover_entry is not None and cover not in shown:   # so the assessor sees exactly which tag did not match
        row["cover_index"] = dict(index=cover_entry.get("index") or {}, phase=cover_entry["phase"], position_tags=sig["tags"])
    row["cause"] = None if passed else diagnose(row)
    if row["cause"] == "not_applied":   # ignored, rejected, trigger_misread or followed_wrong (from the lesson check)
        row["not_applied_kind"] = guard.not_applied_kind(row)
    row["unfair"] = unfair(chk)
    match.log(f">> transfer position {pos['n']} ({pos['kind']}): {san} - {'PASS' if passed else 'FAIL (' + row['cause'] + ')'} "
              f"(move {'passes' if chk['passed'] else 'fails'}, win% {chk['win']} vs {chk['best_win']}; judge: {judged['verdict']}; "
              f"covering entry: {cover or 'none'})")
    return row

def unfair(chk):
    """Why a position was a poor test, seen only once the engine has looked at it (None = a fair test)."""
    if not DECIDED[0] <= chk["best_win"] <= DECIDED[1]:
        return f"decided position: win% {chk['best_win']} even with the best move"
    top = chk["top"]
    if chk["phase"] != "opening" and len(top) >= puzzle.TOP and top[0]["win"] - top[-1]["win"] < NO_CLEAR_BEST:
        return f"{NOT_COUNTED}: the engine's top {puzzle.TOP} are within {round(top[0]['win'] - top[-1]['win'], 1)} win%"
    return None

def diagnose(row):
    """Exactly one cause for a failed test position, by code:
    calculation    the idea was right (the judge did not say 'wrong') but a claimed line was refuted on the board
    no_lesson      no memory entry covers the idea of the engine's best move
    not_retrieved  an entry covers it, but it was not in the prompt
    not_applied    it was in the prompt but not cited, or cited and the move still failed the move check
    applied_wrong  it was cited and the move was fine, but the reason misread the position"""
    refuted = [c for c in row.get("claim_results") or [] if not c["ok"] and not c.get("technical") and c["expect"] in CALCULATION_CLAIMS]
    cover = row.get("covering_entry")
    if row.get("played_refuted_example"):   # a similar example showed this very move being refuted, and it was played again
        return "not_applied"
    if refuted and (row.get("verdict") != "wrong" or row.get("move_pass")):   # a sound move or idea, a line that does not work
        return "calculation"
    if not cover:
        return "no_lesson"
    if cover not in (row.get("retrieved") or []):
        return "not_retrieved"
    if cover not in (row.get("cited") or []) or not row.get("move_pass"):
        return "not_applied"
    return "applied_wrong"

# --- scoring ----------------------------------------------------------------------------------------------------------

def counted(r):   # False for a position with nothing to find: it must not decide a drill's pass or fail
    return not str(r.get("unfair") or "").startswith(NOT_COUNTED)

def index_frozen(entry):
    return bool(entry) and entry["stats"].get("retrieval_misses", 0) >= INDEX_FREEZE

def score(rows):
    """The test's score over the positions that count (see counted); the others are listed in not_counted."""
    skipped, flagged = [r["n"] for r in rows if not counted(r)], [r["n"] for r in rows if r.get("unfair")]
    rows = [r for r in rows if counted(r)]
    part = lambda kind: [r for r in rows if r["kind"] == kind]
    frac = lambda rs: f"{sum(r['passed'] for r in rs)}/{len(rs)}"
    passed = sum(r["passed"] for r in rows)
    causes, split, checks = {}, {}, {}
    decided = lambda r: str(r.get("unfair") or "").startswith("decided position")   # the best move still loses: its own line
    for r in rows:
        if not r["passed"]:
            cause = "decided_position" if decided(r) else r["cause"]
            causes[cause] = causes.get(cause, 0) + 1
        if r.get("not_applied_kind") and not decided(r):
            split[r["not_applied_kind"]] = split.get(r["not_applied_kind"], 0) + 1
        for c in r.get("lesson_checks") or []:
            checks[c["outcome"]] = checks.get(c["outcome"], 0) + 1
    return dict(tested=len(rows), passed=passed, score=round(passed / len(rows), 3) if rows else 0.0, recall=frac(part("recall")),
                transfer=frac(part("transfer")), causes=causes, not_applied_split=split,
                by_distance={d: frac([r for r in rows if r.get("distance") == d]) for d in ("exact", "near", "far") if any(r.get("distance") == d for r in rows)}, lesson_checks=checks,
                veto_fired=sum(bool(r.get("veto_fired")) for r in rows), veto_changed=sum(bool(r.get("veto_changed")) for r in rows),
                veto_listed=sum(bool(r.get("veto_listed")) for r in rows), veto_to_refuted=sum(bool(r.get("veto_to_refuted")) for r in rows),
                lesson_place=sum(bool(r.get("slot_lesson")) for r in rows), passed_gate=bool(rows) and passed / len(rows) > PASS_ABOVE,
                unfair=flagged, not_counted=skipped, **retrieval_quality(rows))

def retrieval_quality(rows):
    """Retrieval in a test: coverage = of the failed positions with a covering entry, how often it was in the prompt;
    example_shown = failed positions where a similar example was in the prompt; crowded = positions where the budget
    cut an entry while a lower-scoring one of another group fit."""
    failed = [r for r in rows if not r["passed"] and r.get("covering_entry")]
    covered = sum(r["covering_entry"] in (r.get("retrieved") or []) for r in failed)
    recall = [r for r in rows if r.get("kind") == "recall" and r.get("covering_entry")]   # passed or not: was the lesson in the prompt?
    return dict(coverage=f"{covered}/{len(failed)}",
                recall_cover=f"{sum(r['covering_entry'] in (r.get('retrieved') or []) for r in recall)}/{len(recall)}", example_shown=sum(bool(r.get("example_shown")) for r in rows if not r["passed"]),
                examples_shown=sum(bool(r.get("example_shown")) for r in rows), crowded=sum(bool(r.get("crowded")) for r in rows))

def progress_line(drill):   # "transfer cycle 2: 5/8 (recall 3/4, transfer 2/4)"
    cycles = drill.get("transfer") if isinstance(drill.get("transfer"), list) else []
    if not cycles:
        return None
    c = cycles[-1]
    return f"transfer cycle {len(cycles)}: {c.get('passed', 0)}/{c.get('tested', 0)} (recall {c.get('recall', '0/0')}, transfer {c.get('transfer', '0/0')})"

# --- the fix: one learning call for the failures -------------------------------------------------------------------------

def entry_text(e):
    how = e["how_to_use"]
    how = "; ".join(f"{k}: {memory.text(v)}" for k, v in how.items()) if isinstance(how, dict) else memory.text(how)
    return f"[{e['id']}] {e.get('name', e['id'])} ({e['class']}) - when: {memory.text(e['applies_when'])} - do: {how} - index: {e.get('index') or {}}"

def fix_prompt(drill, cycle, failures, mem):
    blocks, involved = [], []
    for k, r in enumerate(failures, 1):
        cover = memory.find(mem, r["covering_entry"]) if r.get("covering_entry") else None
        involved += [x for x in [r.get("covering_entry")] + list(r.get("cited") or []) if x]
        claims = "".join(f"\n    claim {puzzle.show_claim(c)}: {'verified' if c['ok'] else 'refuted'} - {c['why']}" for c in r.get("claim_results") or [])
        top3 = "; ".join(f"{t['san']} (win% {t['win']}): {t['line']}" for t in r.get("top3") or [])
        blocks.append(
            f"FAILURE T{k} - cause: {r['cause']} - covering entry: {r.get('covering_entry') or 'none'}\n"
            f"  position ({r['phase']}; tags true here: {', '.join(r.get('tags') or []) or '-'}): {r['fen']}\n"
            f"  you played {r['move']} ({'rank ' + str(r['rank']) if r['rank'] else 'not in the top 5'}, win% {r['win']} against {r['best_win']} for the best)\n"
            f"  your reason: {r['reason'] or '-'}{claims}\n"
            f"  judge ({r['verdict']}): {r['what_was_wrong'] or '-'}\n  the correct idea: {r['correct_idea'] or '-'}\n"
            f"  engine's top moves: {top3}\n  entries shown to you: {', '.join(r.get('retrieved') or []) or '-'}; cited by you: {', '.join(r.get('cited') or []) or '-'}\n"
            f"  REQUIRED FIX: {FIXES[r['cause']]}")
    entries = [e for x in dict.fromkeys(involved) if (e := memory.find(mem, x))]
    return (f"TRANSFER TEST REVIEW: drill {drill['game']}/{drill['move']}, test {cycle}. With no hints you passed too few of the test "
            f"positions. Each failure below has ONE diagnosed cause, and each cause has one kind of fix.\n\n" + "\n\n".join(blocks)
            + "\n\nTHE ENTRIES INVOLVED:\n" + ("\n".join(entry_text(e) for e in entries) or "(none)") + "\n\n"
            "Answer with two blocks.\n"
            "<wrong_ideas>\none line per failure: the idea you got wrong, in general words that apply to other games - no moves, "
            "no move numbers, no squares\n</wrong_ideas>\n"
            "<knowledge>\na YAML list: for EVERY failure the changes its REQUIRED FIX names, each with item: T<n>\n"
            "- {op: reword, item: T1, root_cause: plan_execution, id: P05, reason: what the test showed, fields: {how_to_use: ...}}\n"
            "- {op: reword, item: T2, root_cause: retrieval_miss, id: P07, reason: ..., fields: {index: {tags_required: [...], tags_boost: [...]}}}\n"
            "- {op: add_example, item: T1, root_cause: plan_execution, id: P05, example: {move: 23, fen: \"the failure's position\", side: mine, "
            "note: what happened, with the refuting line}}\n"
            "- op: add\n  item: T3\n  root_cause: pattern_missed\n  entry: {class: Pin, name: ..., phase: [middlegame], applies_when: ..., "
            "how_to_use: {exploit: ..., defend: ...}, index: {tags_required: [...]}}\n</knowledge>\n"
            "Rules: an entry stores the IDEA, not the move order - applies_when, how_to_use, goal, steps, check, on_fail, exploit and "
            "defend contain no moves, no move numbers and no squares; this game's moves go only into an example's note. A reword here "
            "does not need earlier failures: the failed test is the evidence. Root causes: " + ", ".join(learn.ROOT_CAUSES)
            + ". Index tags that exist: " + ", ".join(features.TAGS) + ".")

def fix_problems(failures, changes, wrong, frozen=()):
    """Does the answer carry the fix each cause requires? frozen: ids whose index may no longer be reworded."""
    if changes is None:
        return ["the <knowledge> block is not a YAML list"]
    problems = [f"{c.get('id')}: its index is frozen (already reworded {INDEX_FREEZE} times without the entry being retrieved); "
                "leave the index as it is" for c in changes
                if isinstance(c, dict) and c.get("op") == "reword" and c.get("id") in frozen and "index" in (c.get("fields") or {})]
    bad = [line for line in wrong if memory.move_order(line) or memory.SQUARE.search(line)]
    if bad:
        problems.append("wrong_ideas must be general: no moves or squares (" + "; ".join(b[:60] for b in bad) + ")")
    for k, r in enumerate(failures, 1):
        mine = [c for c in changes if isinstance(c, dict) and str(c.get("item")) == f"T{k}"]
        ops = [c.get("op") for c in mine]
        for need in NEEDS[r["cause"]]:
            if need not in ops:
                problems.append(f"T{k} ({r['cause']}) needs a {need}: {FIXES[r['cause']]}")
        if r["cause"] == "calculation" and "add" in ops:
            problems.append(f"T{k} (calculation): no new entry - add the refuting line as an example to the entry that covers the idea")
        if r["cause"] == "not_retrieved" and not any(c.get("op") == "reword" and "index" in (c.get("fields") or {}) for c in mine):
            problems.append(f"T{k} (not_retrieved): the reword must change the entry's index")
        for c in mine:
            if c.get("op") == "add_example":
                ex = c.get("example") if isinstance(c.get("example"), dict) else {}
                if ex.get("fen") != r["fen"]:
                    problems.append(f"T{k}: the example's fen must be this failure's position")
                if not str(ex.get("note") or "").strip():
                    problems.append(f"T{k}: the example needs a note")
    return problems

def tags_at(fen):   # the tags code finds in a position, for the side to move
    board = chess.Board(fen)
    return features.tags(board, board.turn)

def link_positions(drill, cycle, failures, mem_folder=None):
    """A failed position whose covering entry was not in the prompt is stored under that entry as an example (by code:
    the position, the move played, the engine's move, the judge's idea). Retrieval then knows the entry was learned
    from this position (retrieval.source_match) and keeps a reserved place for it there, whatever its index says.
    Returns the log lines."""
    mem, lines = memory.load(mem_folder), []
    for r in failures:
        e = memory.find(mem, r.get("covering_entry")) if r.get("cause") == "not_retrieved" else None
        if e is None or any(isinstance(x, dict) and x.get("fen") and examples.same_position(x["fen"], r["fen"]) for x in e["examples"]):
            continue
        note = str(r.get("correct_idea") or "").strip() or "the entry covers the best move here, but it was not in the prompt"
        ex = dict(fen=r["fen"], game=drill["game"], note=note[:examples.TEXT * 2])
        ex.update({k: v for k, v in (("played", r.get("move")), ("right", r.get("best_move"))) if v})
        e["examples"].append(ex)
        lines.append(f"position linked to {e['id']} (not retrieved there)")
    if lines:
        examples.enrich(mem)
        memory.save(mem, mem_folder, change=f"drill {drill['game']}/{drill['move']} transfer test {cycle}: " + "; ".join(lines))
        match.log(f"transfer fix {cycle}: " + "; ".join(lines))
    return lines

def fix(drill, cycle, failures, mem_folder=None):
    """One learning call for a failed test. Returns (log lines, changed ids with their op, the wrong ideas in general
    words). Memory is only written when the answer carries every required fix and meets the contract."""
    failures = [r for r in failures if r.get("cause") in CAUSES]
    linked = link_positions(drill, cycle, failures, mem_folder)
    mem = memory.load(mem_folder)
    frozen = {e["id"] for e in memory.entries(mem) if index_frozen(e)}
    stuck = [r for r in failures if r["cause"] == "not_retrieved" and r.get("covering_entry") in frozen]
    failures = [r for r in failures if r not in stuck]
    note = [f"index of {r['covering_entry']} frozen after {INDEX_FREEZE} rewords: a ranking problem, left to the reserved slot" for r in stuck]
    def covers(c, entry):   # the positions a change's entry covers in this test: its item's, and those the judge gave it
        rows = [r for k, r in enumerate(failures, 1) if str(c.get("item")) == f"T{k}" or (entry.get("id") and r.get("covering_entry") == entry.get("id"))]
        return [tags_at(r["fen"]) for r in rows]
    for line in dict.fromkeys(note):
        match.log(f"transfer fix {cycle}: {line}")
    if not failures:
        return list(dict.fromkeys(note)) + linked, [], []
    prompt = fix_prompt(drill, cycle, failures, mem)
    if frozen:
        prompt += "\nIndexes that are FROZEN (do not reword their index): " + ", ".join(sorted(frozen)) + "."
    lines, changed, wrong, problems = [], [], [], []
    for tries in (1, 2):
        reply = match.ask_claude(prompt, timeout=TIMEOUT)
        match.log_file(reply)
        wrong = [w.strip(" -*\t") for w in puzzle.tag(reply, "wrong_ideas").splitlines() if w.strip(" -*\t")]
        block = re.search(r"<knowledge>(.*?)</knowledge>", reply or "", re.S)
        try:
            changes = (yaml.safe_load(block.group(1)) or []) if block else []
        except yaml.YAMLError:
            changes = None
        changes = changes if isinstance(changes, list) else None
        problems = fix_problems(failures, changes, wrong, frozen)
        if not problems:
            mem = memory.load(mem_folder)
            misses = [dict(op="retrieval_miss", item=f"T{k}", root_cause="retrieval_miss", id=r["covering_entry"])
                      for k, r in enumerate(failures, 1) if r["cause"] == "not_retrieved"]   # recorded by code
            free = {x for r in failures for x in [r.get("covering_entry")] + list(r.get("cited") or []) + list(r.get("retrieved") or []) if x}
            free |= {c.get("id") for c in changes if isinstance(c, dict) and c.get("op") == "reword"}   # the failed test is the evidence
            new, lines, problems = learn.apply_changes(mem, dict(items=[], changes=misses + changes), {f"T{k}": {} for k in range(1, len(failures) + 1)},
                                                       drill["game"], reword_free=free, covers=covers)
        if not problems:
            added = [e["id"] for e in memory.entries(new) if e["id"] not in {x["id"] for x in memory.entries(mem)}]
            ids = added + [c["id"] for c in changes if c.get("id")]
            for x in added:
                memory.find(new, x)["stats"]["confidence"] = min(memory.find(new, x)["stats"]["confidence"], 0.3)
            memory.save(new, mem_folder, change=f"drill {drill['game']}/{drill['move']} transfer test {cycle}: " + "; ".join(lines))
            changed = [dict(attempt=f"transfer {cycle}", id=x, op="add" if x in added else "change") for x in dict.fromkeys(ids)]
            match.log(f"transfer fix {cycle}: " + "; ".join(lines))
            break
        match.log(f"[!] transfer fix answer {tries} rejected:\n  - " + "\n  - ".join(problems))
        prompt += "\n\nYour answer was rejected:\n- " + "\n- ".join(problems) + "\nSend both blocks again."
    if problems:
        lines, changed = ["[!] no valid fix after 2 answers - memory kept as it was"], []
        wrong = [w for w in wrong if not memory.move_order(w) and not memory.SQUARE.search(w)]
    return list(dict.fromkeys(note)) + lines + linked, changed, wrong

# --- the mini puzzle: only the failed positions, one step each ----------------------------------------------------------

def wrong_note(wrong):
    if not wrong:
        return ""
    return "\n\nWHAT YOU GOT WRONG IN THE TEST (the ideas, in general):\n" + "\n".join(f"- {w}" for w in wrong)

def mini_puzzle(drill, cycle, failures, analyst, wrong, priority, drills_dir, mem_folder=None, should_stop=lambda: False):
    """Each failed test position as ONE puzzle step (hints and reveal as in the puzzle, no continuation). Rows go to the
    drill's puzzle file marked mini=<cycle>. Returns how many were found without a reveal."""
    games = match.GAMES_DIR
    done = [r for r in puzzle_rows(drill, drills_dir) if r.get("mini") == cycle]
    found = 0
    try:
        match.GAMES_DIR = drills_dir
        for r in failures:
            rows = [x for x in done if x["fen"] == r["fen"]]
            end = next((x for x in rows if x.get("accepted") or x.get("revealed")), None)
            if end is None:
                board = chess.Board(r["fen"])
                gb = gameboard.GameBoard(f"mini_{drill['game']}_{drill['move']}", board.turn, retriever=retrieval.Retriever(folder=mem_folder))
                match.CLAUDE_COLOR, color = board.turn, match.CLAUDE_COLOR
                try:
                    _, end = puzzle.step(drill, board, gb, analyst, rows, wrong_note(wrong), should_stop,
                                         extra=dict(mini=cycle, test_n=r["n"]), priority=priority)
                finally:
                    match.CLAUDE_COLOR = color
            found += bool(end.get("accepted"))
    finally:
        match.GAMES_DIR = games
    return found

# --- the gate ---------------------------------------------------------------------------------------------------------

def retest(drill, after, analyst, drills_dir, mem_folder=None, save=lambda: None, should_stop=lambda: False, last=False):
    """A delayed retest of a set drill: its own positions again, `after` games later, no hints. Returns the score dict
    (passed_gate = more than half right). A failed retest that is not the last one gets the fix and the mini puzzles for
    its failures. Rows go to transfer_<g>_<m>_r<after>.jsonl, so a stopped retest continues."""
    label = f"r{after}"
    path = test_path(drill, label, drills_dir)
    positions = [dict(p, n=k) for k, p in enumerate(recall_positions(drill, drills_dir), 1)]
    rows = read_rows(path)
    match.log(f"===== Retest +{after} games for drill {drill['game']}/{drill['move']}: {len(positions)} positions =====")
    for pos in positions:
        if any(r["n"] == pos["n"] for r in rows):
            continue
        if should_stop():
            raise match.StopRequested(f"games/STOP found in retest +{after}")
        rows.append(dict(test_position(drill, pos, analyst, mem_folder), cycle=label))
        write_rows(path, rows)
    result = dict(score(rows), after=after)
    failures = [r for r in rows if not r["passed"] and counted(r)]
    if failures and not result["passed_gate"] and not last:
        entry = next((t for t in drill.get("retests") or [] if t.get("after") == after), {})
        if "fixed" not in entry:
            lines, changed, wrong = fix(drill, label, failures, mem_folder)
            entry.update(fixed=lines, wrong_ideas=wrong, changed_ids=[x["id"] for x in changed])
            drill.setdefault("changes", []).extend(changed)
            save()
        result["mini_found"] = mini_puzzle(drill, label, failures, analyst, entry.get("wrong_ideas") or [], entry.get("changed_ids") or [],
                                           drills_dir, mem_folder, should_stop)
    result["not_counted"] = result["tested"] == 0   # no position that counts: neither a pass nor a fail
    match.log(f"retest +{after} for drill {drill['game']}/{drill['move']}: {result['passed']}/{result['tested']} - "
              f"{'NOT COUNTED (no position with a clear best move)' if result['not_counted'] else 'PASSED' if result['passed_gate'] else 'FAILED'}"
              + (f"; causes {result['causes']}" if result["causes"] else "")
              + (f"; veto fired {result['veto_fired']} (other refuted moves listed {result.get('veto_listed', 0)}, changed to a refuted move {result.get('veto_to_refuted', 0)})" if result.get("veto_fired") else "")
              + (f"; own lesson in a reserved place {result['lesson_place']}" if result.get("lesson_place") else ""))
    return result

def gate(drill, analyst, games_dir, drills_dir, mem_folder=None, save=lambda: None, should_stop=lambda: False, max_cycles=None, drill_last=False):
    """Test, and re-drill while the test fails, up to MAX_CYCLES tests. True = learned. Every stage is written to the
    drill (drill['transfer']: one dict per test) and to transfer_<g>_<m>_<n>.jsonl, so a stopped gate continues.
    A set drill: max_cycles=1 and drill_last=True - one test, and if it fails one fix with its mini puzzles; whether it
    was learned is decided by the delayed retests (retest)."""
    max_cycles = max_cycles or MAX_CYCLES
    if not isinstance(drill.get("transfer"), list):
        drill["transfer"] = []
    cycles = drill["transfer"]
    while True:
        if not cycles or cycles[-1]["stage"] == "done":
            if cycles and cycles[-1]["passed_gate"]:
                return True
            if len(cycles) >= max_cycles:
                return False
            last = read_rows(test_path(drill, cycles[-1]["cycle"], drills_dir)) if cycles else None
            number = drill["tests_run"] = drill.get("tests_run", 0) + 1
            positions = pick_set(drill, memory.load(mem_folder), games_dir, drills_dir,
                                 [r for r in last if not r["passed"] and counted(r)] if last is not None else None)
            cycles.append(dict(cycle=number, stage="testing", positions=positions, tested=0, passed=0, score=0.0, recall="0/0",
                               transfer="0/0", causes={}, passed_gate=False, changes=[], wrong_ideas=[]))
            match.log(f"===== Transfer test {number} for drill {drill['game']}/{drill['move']}: {len(positions)} positions "
                      f"({sum(p['kind'] == 'recall' for p in positions)} recall, {sum(p['kind'] == 'transfer' for p in positions)} transfer) =====")
            save()
        c = cycles[-1]
        path = test_path(drill, c["cycle"], drills_dir)
        if c["stage"] == "testing":
            rows = read_rows(path)
            for pos in c["positions"]:
                if any(r["n"] == pos["n"] for r in rows):
                    continue
                if should_stop():
                    raise match.StopRequested(f"games/STOP found in transfer test {c['cycle']}")
                rows.append(dict(test_position(drill, pos, analyst, mem_folder), cycle=c["cycle"]))
                write_rows(path, rows)
                c.update(score(rows))
                save()
            c.update(score(rows))
            match.log(f"transfer test {c['cycle']}: {c['passed']}/{c['tested']} (recall {c['recall']}, transfer {c['transfer']}) - "
                      f"{'PASSED' if c['passed_gate'] else 'FAILED'}" + (f"; causes {c['causes']}" if c["causes"] else "")
                      + (f"; by distance {c['by_distance']}" if c.get("by_distance") else "")
                      + (f"; not applied: {c['not_applied_split']}" if c.get("not_applied_split") else "")
                      + (f"; lesson checks {c['lesson_checks']}" if c.get("lesson_checks") else "")
                      + (f"; veto fired {c['veto_fired']}, changed {c['veto_changed']} (other refuted moves listed {c.get('veto_listed', 0)}, changed to a refuted move {c.get('veto_to_refuted', 0)})" if c.get("veto_fired") else "")
                      + (f"; own lesson in a reserved place {c['lesson_place']}" if c.get("lesson_place") else "")
                      + (f"; not counted (no clear best move): positions {c['not_counted']}" if c.get("not_counted") else ""))
            c["stage"] = "done" if c["passed_gate"] or not rows else "fixing"
            save()
            continue
        failures = [r for r in read_rows(path) if not r["passed"] and counted(r)]
        if c["stage"] == "fixing":
            lines, changed, wrong = fix(drill, c["cycle"], failures, mem_folder)
            c.update(changes=lines, wrong_ideas=wrong, changed_ids=[x["id"] for x in changed])
            drill.setdefault("changes", []).extend(changed)
            c["stage"] = "drilling" if len(cycles) < max_cycles or drill_last else "done"   # after the last test there is no further round
            save()
            continue
        if c["stage"] == "drilling":
            c["mini_found"] = mini_puzzle(drill, c["cycle"], failures, analyst, c.get("wrong_ideas") or [], c.get("changed_ids") or [],
                                          drills_dir, mem_folder, should_stop)
            c["stage"] = "done"
            save()
