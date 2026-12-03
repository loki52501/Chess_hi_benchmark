"""The transfer assessor: after a drill's transfer gate ends (learned or not), one fresh Claude call reads EVERYTHING
the drill produced - every puzzle step, the learning call's changes, every transfer test with what was retrieved and
shown, the earlier assessments and what happened after them, the control-game comparison and the retrieval quality -
and says, lesson by lesson, whether the learning transferred, why not where it did not, and what to change.
Its changes are of three kinds: knowledge (applied at once through the usual checks), tuning (values in
knowledge/tuning.yaml, inside fixed bounds, reverted automatically if the next drills score lower) and code (written
to games/assessments/proposal_<g>_<m>.md for a person to review; the running series never applies it).
LOCKED: the scoring itself - the move check, the gate threshold, the judge's rules, review.py, the position picker,
the control-game setup and the tests - cannot be changed from here."""
import datetime, glob, json, os, re
import yaml
import examples, learn, match, memory, puzzle, transfer, tuning

TIMEOUT, EFFORT = 900, "medium"   # "high" took ~15 minutes and ~130k output tokens per call on the first live drill
CUT = 240                    # characters kept of each reason, note and hint in the record
NEVER_CITED_AFTER = 8        # entries retrieved this often and never cited get their index reviewed
KNOWLEDGE_OPS = ("add", "reword", "add_example", "retrieval_miss")
LOCKED = ("review.py", "tests/", "MOVE_MARGIN", "OPENING_BLUNDER", "PASS_ABOVE", "TEST_POSITIONS", "MAX_CYCLES", "pick_transfer", "pick_set",
          "pick_recall", "too_similar", "check_move", "judge_prompt", "OK_VERDICTS", "is_control", "CONTROL_", "control_comparison")

def folder(games_dir=None):
    return os.path.join(games_dir or match.GAMES_DIR, "assessments")

def path(drill, games_dir=None):
    return os.path.join(folder(games_dir), f"assessment_{drill['game']}_{drill['move']}.yaml")

def cut(text, n=CUT):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n] + "..."

# --- the record the assessor reads ---------------------------------------------------------------------------------------

def puzzle_record(rows):
    rows = [r for r in rows if not r.get("mini") and r.get("kind") in ("try", "reveal")]
    out = []
    for k, ply in enumerate(sorted({r["ply"] for r in rows}), 1):
        here = [r for r in rows if r["ply"] == ply]
        end = here[-1]
        out.append(f"Step {k} (move {end['move_number']}, {end['phase']}) {end['fen']} - entries shown: {', '.join(end.get('retrieved') or []) or '-'}"
                   + (f"; examples shown: {', '.join(end.get('examples') or [])}" if end.get("examples") else ""))
        for r in here:
            if r["kind"] == "reveal":
                out.append(f"  REVEALED {r['move']}; restated reason judged {r['verdict']}")
                continue
            claims = "; ".join(f"{puzzle.show_claim(c)}={'ok' if c['ok'] else 'REFUTED'}" for c in r.get("claim_results") or [])
            compared = f"rank {r['rank']}" if r.get("rank") else "not in top 5"
            out.append(f"  try {r['try']}: {r['move']} ({compared}, win% {r['win']} vs best {r.get('best_win')}) -> judge {r['verdict']}, "
                       f"{'ACCEPTED' if r['accepted'] else 'rejected'}"
                       + (f" [safety check changed {r['first_move']} to {r['move']}]" if r.get("safety_changed") else "")
                       + f". Reason: {cut(r.get('reason'))}. Claims: {claims or '-'}."
                       + (f" Judge's note: {cut(r.get('what_was_wrong'))}." if r.get("what_was_wrong") else "")
                       + (f" Hint {r['hint_level']}: {cut(r.get('hint'), 140)}" if r.get("hint") and not r["accepted"] else ""))
        top = "; ".join(f"{t['san']} {t['win']}%" for t in end.get("top3") or [])
        out.append(f"  played: {end['move']} ({'revealed' if end.get('revealed') else 'found on try ' + str(end['try'])}); engine top 3: {top or '-'}")
    return "\n".join(out) or "(no puzzle rows)"

def transfer_record(drill, drills_dir):
    out = []
    for c in drill.get("transfer") or []:
        if not isinstance(c, dict) or "cycle" not in c:
            continue
        out.append(f"TEST {c['cycle']}: {c.get('passed')}/{c.get('tested')} (recall {c.get('recall')}, transfer {c.get('transfer')}); causes {c.get('causes') or {}}; "
                   f"covering entry in the prompt for {c.get('coverage', '?')} of the failures; unfair positions {c.get('unfair') or []}")
        for r in transfer.read_rows(transfer.test_path(drill, c["cycle"], drills_dir)):
            out.append(f"  {r['n']}. {r['kind']} [{r['source']}, {r['how']}] {r['phase']} {r['fen']}\n"
                       f"     entries shown: {', '.join(r.get('retrieved') or []) or '-'}; cited: {', '.join(r.get('cited') or []) or '-'}; "
                       f"examples shown: {shown_examples(r)}\n"
                       f"     played {r.get('move')} ({'rank ' + str(r['rank']) if r.get('rank') else 'not in top 5'}, win% {r.get('win')} vs best "
                       f"{r.get('best_move')} {r.get('best_win')}); judge {r.get('verdict')}; {'PASS' if r['passed'] else 'FAIL, cause ' + str(r.get('cause'))}; "
                       f"covering entry {r.get('covering_entry') or 'none'}"
                       + ("; PLAYED THE MOVE A SHOWN EXAMPLE REFUTES" if r.get("played_refuted_example") else "")
                       + (f"; unfair: {r['unfair']}" if r.get("unfair") else "") + "\n"
                       f"     reason: {cut(r.get('reason'))}\n     judge's note: {cut(r.get('what_was_wrong'))}"
                       + (f"\n     NOT RETRIEVED - the entry's index {r['cover_index']['index']} (phases {r['cover_index']['phase']}) against the position's tags "
                          f"{r['cover_index']['position_tags']}" if r.get("cover_index") else ""))
        if c.get("changes"):
            out.append("  knowledge fix after this test: " + "; ".join(cut(x, 200) for x in c["changes"]))
        if c.get("mini_found") is not None:
            out.append(f"  mini puzzle on the failed positions: {c['mini_found']} found without a reveal")
    return "\n".join(out) or "(no transfer test)"

def shown_examples(r):   # a test from before examples were put into prompts has no record: that is not "none were similar"
    if "examples" not in r:
        return "(not recorded: this test ran before similar examples were shown in prompts)"
    return ", ".join(r["examples"]) or "none"

def never_cited(mem):
    return [f"[{e['id']}] {e.get('name', e['id'])}: retrieved {e['stats']['retrieved']} times, cited 0; phases {e['phase']}; index {e.get('index') or {}}"
            for e in memory.entries(mem) if e["stats"]["retrieved"] >= NEVER_CITED_AFTER and not e["stats"]["cited"]]

def first_scores(games_dir=None):   # [(drill label, first transfer score)] of every tested drill, in game order
    found = []
    for p in sorted(glob.glob(os.path.join(games_dir or match.GAMES_DIR, "drills", "drill_*.yaml"))):
        if p.endswith("_old.yaml"):
            continue
        d = yaml.safe_load(open(p, encoding="utf-8"))
        if (d.get("test_scores") or {}).get("first") is not None:
            found.append((d["game"], f"{d['game']}/{d['move']}", d["test_scores"]["first"]))
    return [(label, score) for _, label, score in sorted(found)]

def earlier_assessments(games_dir=None):
    scores = first_scores(games_dir)
    out = []
    for p in sorted(glob.glob(os.path.join(folder(games_dir), "assessment_*.yaml")), key=os.path.getmtime):
        a = yaml.safe_load(open(p, encoding="utf-8")) or {}
        labels = [l for l, _ in scores]
        since = scores[labels.index(a.get("drill")) + 1:] if a.get("drill") in labels else []
        done = "; ".join(f"{c.get('type')}: {cut(c.get('summary'), 120)} [{c.get('outcome')}]" for c in a.get("changes") or []) or "no changes"
        out.append(f"- assessment of drill {a.get('drill')} ({a.get('date')}): {done}. First transfer scores of the drills since: "
                   + (", ".join(f"{l} {s}" for l, s in since) or "none yet"))
    return "\n".join(out) or "(none yet)"

def prompt(drill, games_dir=None, mem_folder=None):
    import metrics   # here: metrics imports review and the run's files
    games_dir = games_dir or match.GAMES_DIR
    drills_dir = os.path.join(games_dir, "drills")
    mem = memory.load(mem_folder)
    rows = [r for r in transfer.puzzle_rows(drill, drills_dir) if r.get("round", 1) == drill.get("round", 1)]
    lessons = puzzle.lessons(rows)
    lesson_text = "\n".join(f"L{k} (move {l['move_number']}, {l['phase']}): answer {l['answer']} ({l['how']}); idea: {cut(l['correct_idea'])}"
                            for k, l in enumerate(lessons, 1)) or "(the puzzle had no position that needed help)"
    head = f"drill {drill['game']}/{drill['move']} attempt "
    learned = [cut(c["change"], 500) for c in mem.get("changelog") or [] if str(c.get("change", "")).startswith((head, f"drill {drill['game']}/{drill['move']} transfer"))]
    t = tuning.load(mem_folder)
    tunable = "; ".join([f"budgets.<phase> {tuning.BOUNDS['budgets']} now {t['budgets']}", f"example_budget {tuning.BOUNDS['example_budget']} now {t['example_budget']}",
                         f"example_min_similarity {tuning.BOUNDS['example_min_similarity']} now {t['example_min_similarity']}",
                         f"examples_shown {tuning.BOUNDS['examples_shown']} now {t['examples_shown']}", f"core_slot {tuning.BOUNDS['core_slot']} now {t['core_slot']}",
                         f"weights.<tags|vector|priority|confidence|novelty> {tuning.BOUNDS['weights']} now {t['weights']}",
                         "prompts.safety_check (the text of the safety-check follow-up; must keep {move}, {forcing}, <move>, <check>)"])
    scores = first_scores(games_dir)
    return (
        f"TRANSFER ASSESSMENT of drill {drill['game']}/{drill['move']} ({drill['phase']}, Claude as {drill['color']}; in the game Claude played "
        f"{drill['played']}, the engine preferred {drill['best']}). Status after its transfer gate: {drill.get('status')}; "
        f"{puzzle.progress_line(drill)}; {transfer.progress_line(drill) or 'no test'}.\n"
        "Every Claude call in this system is a fresh process: the ONLY link from a drill to later play is memory (entries, and the "
        "examples shown with similar positions). Your job: decide from the data below whether what this drill taught reached later "
        "positions, why not where it did not, and what to change.\n"
        "How examples work: with each move prompt the code shows up to examples_shown stored examples whose position is similar "
        "(same phase and side to move, similarity at least example_min_similarity, inside example_budget TOKENS). In a transfer test "
        "an example from the EXACT test position is never shown, by design (recall must not be reading the answer); in real games "
        "exact matches are shown. Rows marked 'not recorded' are from tests run before this existed.\n\n"
        f"=== THE PUZZLE, step by step ===\n{puzzle_record(rows)}\n\n"
        f"=== THE LESSONS FROM THE PUZZLE ===\n{lesson_text}\n\n"
        "=== WHAT THE LEARNING CALLS CHANGED IN MEMORY ===\n" + ("\n".join(f"- {x}" for x in learned) or "(nothing)") + "\n\n"
        f"=== THE TRANSFER TESTS (no hints; the normal game prompt) ===\n{transfer_record(drill, drills_dir)}\n\n"
        "=== RETRIEVAL QUALITY ===\nEntries retrieved 8+ times and never cited (is the index too broad, or are its required tags rarely "
        "true?):\n" + ("\n".join(never_cited(mem)) or "(none)") + "\n\n"
        f"=== EARLIER ASSESSMENTS, and what happened after them ===\n{earlier_assessments(games_dir)}\n"
        "First transfer scores so far: " + (", ".join(f"{l} {s}" for l, s in scores) or "none") + "\n\n"
        f"=== CONTROL GAMES (no memory) against memory games ===\n{metrics.control_comparison(metrics.collect(games_dir))['text']}\n\n"
        "ANSWER with three blocks.\n"
        "<per_lesson>\nfor each lesson L1, L2, ...: transferred | partly | not, with the test positions that show it\n</per_lesson>\n"
        "<why>\nwhy the learning did not transfer where it did not, from the data: not shown (not retrieved, no example), shown but "
        "ignored, miscalculated, the lesson itself wrong or too vague, or the test position unfair\n</why>\n"
        "<changes>\na YAML list; every change has type, evidence (which rows show the problem) and expected (the effect you expect)\n"
        "- type: knowledge        # applied at once, checked like every memory change\n"
        "  op: reword             # add | reword | add_example | retrieval_miss, in the usual format (id, fields / entry / example)\n"
        "  id: P05\n  reason: ...\n  fields: {index: {tags_required: [...]}}\n  evidence: ...\n  expected: ...\n"
        "- type: knowledge        # a NEW entry needs its fields under entry:, with a class and index tags, or it is rejected\n"
        "  op: add\n  entry: {class: Plan, name: ..., phase: [middlegame], applies_when: ..., how_to_use: ..., index: {tags_required: [a tag from the list below]}}\n"
        "  evidence: ...\n  expected: ...\n"
        "- type: tuning           # a value in knowledge/tuning.yaml, inside its bounds; reverted if the next 2 drills score lower\n"
        "  key: example_min_similarity\n  value: 0.5\n  evidence: ...\n  expected: ...\n"
        "- type: tuning\n  key: weights\n  sub: tags\n  value: 3.5\n  evidence: ...\n  expected: ...\n"
        "- type: code             # anything else: a proposal for a person to review; never applied by the running series\n"
        "  title: ...\n  description: what to change and why\n  diff: |\n    a unified diff or precise pseudo-diff\n  evidence: ...\n  expected: ...\n"
        "</changes>\n"
        f"Tunable values (bounds, current): {tunable}.\n"
        "Knowledge rules: an entry stores the IDEA, not a move order (no moves, move numbers or squares in its rule fields; concrete "
        "moves only in an example's note); a new entry needs index tags and a real class. Index tags that exist: " + ", ".join(__import__("features").TAGS) + ".\n"
        "LOCKED - a change to any of these is rejected: the move check, the gate threshold (more than 50%), the judge's rules, review.py, "
        "the transfer position picker, the control-game setup, the tests. Change how Claude learns, not how it is scored.\n"
        "Make few changes (at most 6), each one tied to rows above. An empty list is a valid answer. Be brief: think only as far as the "
        "rows require and keep the whole answer under 1500 words.")

# --- parsing and handling the answer ----------------------------------------------------------------------------------------

def parse(reply):
    """{per_lesson, why, changes (list or None)} from the assessor's reply."""
    tag = lambda name: (m.group(1).strip() if (m := re.search(rf"<{name}>(.*?)</{name}>", reply or "", re.S)) else "")
    block = tag("changes")
    block = re.sub(r"^```(?:yaml)?\s*|\s*```$", "", block.strip())
    try:
        changes = yaml.safe_load(block) if block else []
    except yaml.YAMLError:
        changes = None
    if changes is not None and not isinstance(changes, list):
        changes = None
    return dict(per_lesson=tag("per_lesson"), why=tag("why"), changes=changes)

def summary_of(c):
    if c.get("type") == "knowledge":
        return f"{c.get('op')} {c.get('id') or (c.get('entry') or {}).get('name') or ''}".strip()
    if c.get("type") == "tuning":
        return f"{c.get('key')}{'.' + str(c['sub']) if c.get('sub') else ''} = {tuning.short(c.get('value'))}"
    return str(c.get("title") or cut(c.get("description"), 80))

def handle(drill, changes, games_dir=None, mem_folder=None):
    """Apply what may be applied, write proposals, reject the rest. Returns the changes, each with outcome and detail."""
    label = f"{drill['game']}/{drill['move']}"
    done, knowledge_lines, proposals = [], [], []
    mem = None
    baseline = [s for l, s in first_scores(games_dir)][-tuning.REVERT_AFTER:]
    for c in changes or []:
        if not isinstance(c, dict):
            done.append(dict(type="?", summary=cut(c, 80), outcome="rejected", detail="not a mapping"))
            continue
        out = dict(type=c.get("type"), summary=summary_of(c), evidence=cut(c.get("evidence"), 400), expected=cut(c.get("expected"), 300))
        kind = c.get("type")
        if kind == "knowledge":
            if c.get("op") not in KNOWLEDGE_OPS:
                out.update(outcome="rejected", detail=f"op must be one of {', '.join(KNOWLEDGE_OPS)}")
            else:
                mem = mem if mem is not None else memory.load(mem_folder)
                change = {k: v for k, v in c.items() if k not in ("type", "evidence", "expected")}
                change.setdefault("item", "A1")
                change.setdefault("root_cause", "retrieval_miss" if c["op"] == "retrieval_miss" else "plan_execution")
                import transfer
                if (c["op"] == "reword" and "index" in (c.get("fields") or {}) and transfer.index_frozen(memory.find(mem, c.get("id")))):
                    out.update(outcome="rejected", detail=f"the index of {c.get('id')} is frozen: it was reworded {transfer.INDEX_FREEZE} times "
                               "without being retrieved - a ranking problem, not an index problem")
                    done.append(out)
                    continue
                before = {e["id"] for e in memory.entries(mem)}
                new, lines, problems = learn.apply_changes(mem, dict(items=[], changes=[change]), {"A1": {}}, drill["game"],
                                                           reword_free={change.get("id")})   # the assessment is the evidence
                if problems:
                    out.update(outcome="rejected", detail="; ".join(problems)[:600])
                else:
                    for e in memory.entries(new):
                        if e["id"] not in before:
                            e["stats"]["confidence"] = min(e["stats"]["confidence"], 0.3)
                            drill.setdefault("changes", []).append(dict(attempt="assessment", id=e["id"], op="add"))
                    mem = new
                    knowledge_lines += lines
                    out.update(outcome="applied", detail="; ".join(lines))
        elif kind == "tuning":
            ok, message = tuning.apply(c.get("key"), c.get("sub"), c.get("value"), cut(c.get("evidence"), 300), label, baseline, mem_folder)
            out.update(outcome="applied" if ok else "rejected", detail=message)
        elif kind == "code":
            text = f"{c.get('title')}\n{c.get('description')}\n{c.get('diff')}"
            hit = [w for w in LOCKED if w in text]
            if hit:
                out.update(outcome="rejected", detail=f"locked: it touches {', '.join(hit)} (the scoring, the picker, the control setup or the tests)")
            else:
                proposals.append(c)
                out.update(outcome="proposed", detail=f"written to proposal_{drill['game']}_{drill['move']}.md for review; not applied")
        else:
            out.update(outcome="rejected", detail="type must be knowledge, tuning or code")
        done.append(out)
    if knowledge_lines:
        memory.save(mem, mem_folder, change=f"assessment of drill {label}: " + "; ".join(knowledge_lines))
        examples.backfill(mem_folder, games_dir)
    if proposals:
        os.makedirs(folder(games_dir), exist_ok=True)
        with open(os.path.join(folder(games_dir), f"proposal_{drill['game']}_{drill['move']}.md"), "w", encoding="utf-8") as f:
            f.write(f"# Code proposals from the assessment of drill {label}\n\nNOT APPLIED. The running series never applies these; "
                    "review them in the orchestrator session, which applies, tests and restarts.\n")
            for k, c in enumerate(proposals, 1):
                f.write(f"\n## {k}. {c.get('title') or 'proposal'}\n\n{c.get('description') or ''}\n\n**Evidence:** {c.get('evidence') or '-'}\n\n"
                        f"**Expected effect:** {c.get('expected') or '-'}\n\n```diff\n{str(c.get('diff') or '').rstrip()}\n```\n")
    return done

def summary_line(drill, done):
    count = lambda kind, outcome: sum(1 for c in done if c["type"] == kind and c["outcome"] == outcome)
    return (f"assessment {drill['game']}/{drill['move']}: {count('knowledge', 'applied')} knowledge and {count('tuning', 'applied')} tuning "
            f"changes applied, {count('code', 'proposed')} code proposals, {sum(c['outcome'] == 'rejected' for c in done)} rejected")

def run(drill, games_dir=None, mem_folder=None):
    """One assessor call for a drill whose gate has ended. Writes games/assessments/assessment_<g>_<m>.yaml and returns
    its content; drill['assessment'] gets the one-line summary."""
    games_dir = games_dir or match.GAMES_DIR
    reply, parsed = "", dict(per_lesson="", why="", changes=None)
    text = prompt(drill, games_dir, mem_folder)
    for tries in (1, 2):   # asked again once if the changes are not a YAML list
        reply = match.ask_claude(text, timeout=TIMEOUT, effort=EFFORT)
        match.log_file(reply)
        parsed = parse(reply)
        if parsed["changes"] is not None and (parsed["per_lesson"] or parsed["why"]):
            break
        text += "\n\nYour answer could not be read: send <per_lesson>, <why> and <changes> (a YAML list, possibly empty) again."
    done = handle(drill, parsed["changes"], games_dir, mem_folder) if parsed["changes"] is not None else []
    result = dict(drill=f"{drill['game']}/{drill['move']}", date=f"{datetime.datetime.now():%Y-%m-%d %H:%M}", status=drill.get("status"),
                  test_scores=drill.get("test_scores"), per_lesson=parsed["per_lesson"], why=parsed["why"], changes=done,
                  readable=parsed["changes"] is not None, summary=summary_line(drill, done))
    os.makedirs(folder(games_dir), exist_ok=True)
    with open(path(drill, games_dir), "w", encoding="utf-8") as f:
        yaml.safe_dump(result, f, sort_keys=False, allow_unicode=True, width=110)
    drill["assessment"] = result["summary"]
    match.log(result["summary"])
    return result
