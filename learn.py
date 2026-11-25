"""The postmortem: after every game, learn from both sides. The engine review (review.py) finds Claude's own mistakes,
Stockfish's strong moves and Stockfish's mistakes Claude punished or missed; Claude gives each one root cause and
updates only the layer of knowledge that failed. Code checks every change against the memory contract."""
import copy, json, os, re
import chess, chess.pgn
import yaml
import benchmark, match, memory, review

MAX_CHANGES = 6              # content changes per game (reword, add, add_example, add_class)
MAX_MY_ITEMS = 8             # Claude's own mistakes sent, worst first
MAX_THEIR_GOOD = 3           # Stockfish Great moves sent
MAX_PROMPT_TOKENS = 12000    # the postmortem prompt stays under this
REWORD_AFTER = 2             # an entry may be reworded only after failing this often (theirs.suffered + mine.missed_chance)
CONFIDENCE_STEP = 0.05
TIMEOUT = 600
OWN, THEIRS = ("M", "S"), ("G", "X", "P")   # item labels: my mistakes, missed slides | their good moves, missed / punished blunders
KIND = {"M": "my_blunder", "S": "missed_slide", "G": "their_good_move", "X": "their_blunder_missed", "P": "their_blunder_punished"}
ROOT_CAUSES = ("invariant_broken", "opportunity_missed", "imbalance_misjudged", "plan_wrong", "plan_execution", "pattern_missed",
               "transition_error", "opening_deviation", "endgame_technique", "retrieval_miss")
CONTENT_OPS = ("reword", "add", "add_example", "add_class")
EFFECTS = {"used": ("mine", "used", +1), "missed_chance": ("mine", "missed_chance", -1),
           "defended": ("theirs", "defended", +1), "suffered": ("theirs", "suffered", -1)}
ID_PREFIX = {"Invariant": "I", "Opportunity": "O", "OpeningPrinciple": "OP", "Plan": "P", "Pattern": "PT", "OpeningLine": "OL",
             "EndgameRef": "E"}

def log(text):
    match.log(text)

# --- items from the review ------------------------------------------------------------------------------------

def items(rows, summary, moves):
    """{label: item} - everything worth learning from, each with its local context. moves: ply -> moves_<i>.jsonl line."""
    found, mine = {}, [r for r in rows if r["player"] == "Claude"]
    bad = sorted((r for r in mine if r["cls"] in review.WORSE_THAN_GOOD), key=lambda r: -r["loss"])[:MAX_MY_ITEMS]
    for n, r in enumerate(bad, 1):
        found[f"M{n}"] = context(r, moves, kind="my_blunder")
    greats = sorted(((k, r) for k, r in enumerate(rows) if r["player"] == "Stockfish" and r["cls"] == "Great" and not r.get("recapture")),
                    key=lambda kr: -(kr[1].get("multipv_gap") or 0))[:MAX_THEIR_GOOD]
    for n, (k, r) in enumerate(greats, 1):
        item = context(r, moves, kind="their_good_move")
        item["my_previous_moves"] = [context(rows[j], moves) for j in (k - 3, k - 1) if j >= 0 and rows[j]["player"] == "Claude"]
        found[f"G{n}"] = item
    missed = [m for m in summary.get("opponent_mistakes") or [] if not m["punished"]]
    punished = [m for m in summary.get("opponent_mistakes") or [] if m["punished"]]
    by_ply = {r["ply"]: r for r in rows}
    for label, group in (("X", missed), ("P", punished)):
        for n, m in enumerate(group, 1):
            reply = by_ply.get(m["ply"] + 1)
            item = context(by_ply[m["ply"]], moves, kind=KIND[label])
            if reply:
                item["my_reply"] = context(reply, moves)
            found[f"{label}{n}"] = item
    for n, s in enumerate((summary.get("calibration") or {}).get("missed_slides") or [], 1):
        found[f"S{n}"] = dict(kind="missed_slide", moves=f"{s['from_move']}-{s['to_move']}", win_drop=s["win_drop"],
                              fen_start=s["fen_start"], fen_end=s["fen_end"], best_line_at_start=s["best_pv_start"],
                              my_trends=s["trends"], my_whys=s["whys"])
    return found

def context(r, moves, kind=None):   # one move with what was around it (local context only)
    c = dict(move=f"{review.move_number(r)}{r['san']}", player=r["player"], cls=r["cls"], phase=r["phase"], fen=r["fen_before"],
             best=r["best_san"], best_line=r["best_pv_san"], win_before=r["win_before"], win_after=r["win_after"],
             loss=r["loss"])
    if kind:
        c = dict(kind=kind, **c)
    m = moves.get(r["ply"]) if r["player"] == "Claude" else None
    if m:
        c.update(my_eval=m.get("self_eval"), my_why=m.get("why"), retrieved=m.get("retrieved") or [], cited=m.get("cited") or [],
                 plan=m.get("plan"))
    return c

def touched(mem, found):   # the memory entries the items touch: retrieved or cited at those moves
    ids = set()
    for item in found.values():
        for c in [item] + item.get("my_previous_moves", []) + ([item["my_reply"]] if "my_reply" in item else []):
            ids |= set(c.get("retrieved") or []) | set(c.get("cited") or [])
    return [e for e in memory.entries(mem) if e["id"] in ids]

# --- stats (always) -------------------------------------------------------------------------------------------

def update_usage_stats(mem, rows, moves):   # retrieved / cited / helped from what happened on each Claude move
    cls = {r["ply"]: r["cls"] for r in rows}
    for ply, m in moves.items():
        good = cls.get(ply) in review.GOOD_OR_BETTER
        for x in m.get("retrieved") or []:
            if (e := memory.find(mem, x)):
                e["stats"]["retrieved"] += 1
        for x in m.get("cited") or []:
            if (e := memory.find(mem, x)):
                e["stats"]["cited"] += 1
                e["stats"]["helped"] += good

def apply_effects(mem, answer):   # each item's entries: used / missed_chance / defended / suffered, and confidence
    notes = []
    for item in answer.get("items") or []:
        effect = EFFECTS.get(item.get("effect"))
        for x in item.get("entries") or []:
            e = memory.find(mem, x)
            if e and effect:
                side, key, sign = effect
                e["stats"][side][key] += 1
                e["stats"]["confidence"] = round(max(0.0, min(1.0, e["stats"]["confidence"] + sign * CONFIDENCE_STEP)), 3)
                notes.append(f"{x}: {item['effect']} ({item.get('item')}, {item.get('root_cause')})")
    return notes

# --- the opening repertoire -------------------------------------------------------------------------------------

def opening_record(game, rows, color):
    """Claude's own opening this game: the SAN moves while the phase was the opening, my moves, the win% at its end."""
    opening = [r for r in rows if r["phase"] == "opening"]
    if not opening:
        return None
    sans = [r["san"] for r in opening]
    mine = [r for r in opening if r["player"] == "Claude"]
    if not mine:
        return None
    return dict(line=sans, my_moves=[r["san"] for r in mine], outcome=mine[-1]["win_after"],
                side="white" if color == chess.WHITE else "black")

def deviation(line, played):   # first ply where the game left a stored line, or None
    for k, (a, b) in enumerate(zip(line, played)):
        if a != b:
            return k
    return None

def record_opening(mem, rec, notes, i):
    """Add the opening as an OpeningLine, or update the stored line it followed: confidence up when it went well,
    a 'deviate here' note with Claude's fix when it went badly."""
    if not rec:
        return None
    same_side = [e for e in mem["opening"] if e["class"] == "OpeningLine" and e.get("side") == rec["side"]]
    stored = max(same_side, key=lambda e: len(os.path.commonprefix([e["index"].get("move_prefix") or [], rec["line"]])), default=None)
    shared = len(os.path.commonprefix([stored["index"].get("move_prefix") or [], rec["line"]])) if stored else 0
    good = rec["outcome"] >= 50
    if stored and shared >= 4:   # the same line (at least 2 moves each)
        s = stored["stats"]
        s["confidence"] = round(max(0.0, min(1.0, s["confidence"] + (CONFIDENCE_STEP if good else -CONFIDENCE_STEP))), 3)
        stored["outcome"] = f"game {i}: win% {rec['outcome']} after the opening"
        k = deviation(stored["index"]["move_prefix"], rec["line"])
        if not good:
            where = f"ply {k + 1}" if k is not None else "after the stored moves"
            stored.setdefault("deviations", []).append(f"game {i}: deviate here ({where}): {notes.get('deviations') or 'no fix given'}")
        if notes.get("ideas"):
            stored["ideas"] = notes["ideas"]
        return f"updated {stored['id']} (confidence {s['confidence']})"
    entry = dict(id=next_id(mem, "OpeningLine"), name=f"my opening as {rec['side']}", phase=["opening"],
                 applies_when="the moves so far follow this stored line (see moves)",
                 how_to_use="follow the line while the opponent stays in it; at a deviation note, play the stored fix",
                 moves=rec["my_moves"], ideas=notes.get("ideas") or "", outcome=f"game {i}: win% {rec['outcome']} after the opening",
                 deviations=[] if good else [f"game {i}: {notes.get('deviations') or 'went badly, no fix given'}"],
                 side=rec["side"], index={"move_prefix": rec["line"]}, stats=dict(memory.default_stats(), confidence=0.5 if good else 0.3))
    entry["class"] = "OpeningLine"
    mem["opening"].append(entry)
    return f"added {entry['id']} ({len(rec['line'])} plies, win% {rec['outcome']})"

# --- Claude's changes ------------------------------------------------------------------------------------------

def next_id(mem, cls):   # the prefix of the nearest class in the chain that has one (a Pin gets PT, a new class C)
    prefix = next((ID_PREFIX[c] for c in memory.chain(mem["classes"], cls) if c in ID_PREFIX), "C")
    used = [int(m.group(1)) for e in memory.entries(mem) if (m := re.fullmatch(prefix + r"(\d+)", e["id"]))]
    return f"{prefix}{max(used, default=0) + 1:02d}"

def section_for(mem, cls, phase_list):
    chain = memory.chain(mem["classes"], cls)
    if "Invariant" in chain:
        return "invariants"
    if "Opportunity" in chain:
        return "opportunities"
    return next((p for p in ("opening", "middlegame", "endgame") if p in phase_list), "middlegame")

def own_or_theirs(label):
    return "own" if str(label or "")[:1] in OWN else "theirs" if str(label or "")[:1] in THEIRS else None

def apply_changes(mem, answer, found, i):
    """Apply Claude's changes to a copy of memory. Returns (new memory, log lines, problems)."""
    new, lines, problems = copy.deepcopy(mem), [], []
    for item in answer.get("items") or []:
        if item.get("item") not in found:
            problems.append(f"item {item.get('item')!r} is not one of {', '.join(found)}")
        if item.get("root_cause") not in ROOT_CAUSES:
            problems.append(f"item {item.get('item')}: root_cause must be one of {', '.join(ROOT_CAUSES)}")
    changes = answer.get("changes") or []
    content = [c for c in changes if c.get("op") in CONTENT_OPS]
    if len(content) > MAX_CHANGES:
        problems.append(f"{len(content)} content changes (max {MAX_CHANGES})")
    sides = {own_or_theirs(label) for label in found}
    if {"own", "theirs"} <= sides and content and not {"own", "theirs"} <= {own_or_theirs(c.get("item")) for c in content}:
        problems.append("the game had both kinds of items: at least one change must come from my own mistakes (M/S) "
                        "and one from the opponent's moves (G/X/P)")
    for c in changes:
        op, why = c.get("op"), f"[{c.get('item')}, {c.get('root_cause')}]"
        try:
            if op == "retrieval_miss":   # the right entry existed but wasn't shown: retrieval stats, not knowledge
                memory.find(new, c["id"])["stats"]["retrieval_misses"] += 1
                lines.append(f"retrieval miss {c['id']} {why}")
            elif op == "reword":
                e = memory.find(new, c["id"])
                s = e["stats"]
                if s["theirs"]["suffered"] + s["mine"]["missed_chance"] < REWORD_AFTER:
                    problems.append(f"reword {c['id']}: it has failed {s['theirs']['suffered'] + s['mine']['missed_chance']} times "
                                    f"(rewording needs {REWORD_AFTER}+); add an example or a child instead")
                    continue
                e.update({k: v for k, v in (c.get("fields") or {}).items() if k not in ("id", "class", "stats")})
                lines.append(f"reworded {c['id']} {why}: {', '.join(c.get('fields') or {})}")
            elif op == "add_example":
                memory.find(new, c["id"])["examples"].append(dict(c["example"], game=i))
                lines.append(f"example for {c['id']} {why}")
            elif op in ("add", "add_class"):
                if op == "add_class":
                    name = c["name"]
                    if name in new["classes"]:
                        problems.append(f"class {name} already exists")
                        continue
                    new["classes"][name] = dict(parent=c["parent"], description=c.get("description", ""),
                                                **({"priority": c["priority"]} if c.get("priority") else {}))
                entry = dict(c["entry"])
                entry["class"] = c["name"] if op == "add_class" else entry.get("class")
                entry["id"] = next_id(new, entry["class"]) if entry["class"] in new["classes"] else "??"
                entry["stats"] = memory.default_stats()
                entry.setdefault("examples", [])
                entry.setdefault("index", {})
                if entry["class"] not in new["classes"]:
                    problems.append(f"add: unknown class {entry['class']!r}")
                    continue
                new[section_for(new, entry["class"], entry.get("phase") or [])].append(entry)
                c["new_id"] = entry["id"]   # so the benchmark can label the item with the entry it produced
                lines.append(f"added {entry['id']} ({entry['class']}) {why}: {entry.get('name', '')}"
                             + (f" - new class {c['name']} under {c['parent']}" if op == "add_class" else ""))
            elif op != "stats_only":
                problems.append(f"unknown op {op!r}")
        except (KeyError, TypeError, AttributeError) as e:
            problems.append(f"{op} {c.get('id', '')}: malformed ({e})")
    memory.normalize(new)
    problems += memory.problems(new)
    return new, lines, problems

def parse_answer(reply):
    block = re.search(r"<postmortem>(.*?)</postmortem>", reply or "", re.S)
    if not block:
        return None, "no <postmortem> ... </postmortem> block"
    try:
        data = yaml.safe_load(block.group(1))
    except yaml.YAMLError as e:
        return None, f"the YAML does not parse: {e}"
    return (data, None) if isinstance(data, dict) else (None, "the block must be a YAML mapping")

def labelled(answer, found, color, i):
    """Benchmark examples: each item's position with the entries that mattered there (named by Claude, or produced
    by its changes)."""
    examples = []
    for item in answer.get("items") or []:
        label = item.get("item")
        where = found.get(label) or {}
        fen = where.get("fen") or where.get("fen_start")
        relevant = list(item.get("entries") or [])
        relevant += [c.get("new_id") or c.get("id") for c in answer.get("changes") or []
                     if c.get("item") == label and (c.get("new_id") or c.get("id"))]
        if fen:
            examples.append(dict(game=i, item=label, fen=fen, color="white" if color == chess.WHITE else "black",
                                 relevant=list(dict.fromkeys(relevant))))
    return examples

# --- the prompt -------------------------------------------------------------------------------------------------

def class_tree(mem):
    return "\n".join(f"{name} (parent {c.get('parent')}){' [' + c['priority'] + ']' if c.get('priority') else ''}: {c.get('description', '')}"
                     for name, c in mem["classes"].items())

def build_prompt(found, entries, mem, summary, rec, color):
    me = next((s for s in summary["sides"].values() if s["player"] == "Claude"), {})
    head = (f"You are Claude. You played {'White' if color == chess.WHITE else 'Black'} against Stockfish and the game ended "
            f"{summary.get('result')}. Your accuracy: {me.get('accuracy')} ({me.get('accuracy_by_phase')}).\n"
            f"Turning point: {summary.get('turning_point')}\n\n")
    tail = ("\n\nCLASS TREE:\n" + class_tree(mem) + "\n\n"
            f"YOUR OPENING THIS GAME: {rec}\n\n" + RULES.format(causes=", ".join(ROOT_CAUSES), max=MAX_CHANGES))
    labels = list(found)
    while True:   # drop the least important items until the prompt fits
        body = ("ITEMS (each with its local context):\n" + yaml.safe_dump({k: found[k] for k in labels}, sort_keys=False, width=110)
                + "\nMEMORY ENTRIES THESE ITEMS TOUCH:\n" + (yaml.safe_dump(entries, sort_keys=False, width=110) if entries else "(none)\n"))
        prompt = head + body + tail
        if memory.estimate_tokens(prompt) <= MAX_PROMPT_TOKENS or len(labels) <= 2:
            return prompt
        labels.pop()

RULES = """TASK. Give every item exactly ONE root cause from: {causes}.
Then update only the layer that failed, in this order of preference:
1. stats (always): for each item list the entries involved and the effect: used | missed_chance | defended | suffered
2. reword an existing entry - only if it failed 2+ times in the same circumstances
3. add a child entry or an example under an existing class
4. a new class - only if nothing fits
5. a retrieval_miss (the right entry existed but was not shown) changes retrieval stats, not knowledge
At most {max} content changes (reword, add, add_example, add_class). If there are items of both kinds, at least one change
must come from your own mistakes (M, S) and one from the opponent's moves (G, X, P).
Entries describe PATTERNS: applies_when and how_to_use name no exact squares (squares go only in examples).
A pattern's how_to_use has both exploit and defend.
Reply with YAML between <postmortem> and </postmortem>:
<postmortem>
items:
  - item: M1
    root_cause: invariant_broken
    phase: middlegame
    entries: [I01]
    effect: suffered
changes:
  - op: add
    item: M1
    root_cause: pattern_missed
    entry: {{class: Pin, name: ..., phase: [middlegame], applies_when: ..., how_to_use: {{exploit: ..., defend: ...}},
            index: {{tags_required: [my_piece_pinned]}}}}
  - op: add_example
    item: G1
    root_cause: opportunity_missed
    id: O01
    example: {{move: 23, fen: ..., side: theirs}}
  - op: reword
    item: X1
    root_cause: plan_execution
    id: P05
    fields: {{how_to_use: ...}}
  - op: retrieval_miss
    item: M2
    root_cause: retrieval_miss
    id: PT03
opening:
  ideas: what my opening was trying to do
  deviations: where it went wrong and what to play instead (empty if it went well)
</postmortem>"""

# --- the whole postmortem ----------------------------------------------------------------------------------------

def claude_color(game):
    return chess.WHITE if game.headers.get("White", "").startswith("Claude") else chess.BLACK

def learn_from_game(i, folder=None):
    """Review game i, update memory.yaml, snapshot the knowledge folder. Returns the log lines."""
    games_dir = match.GAMES_DIR
    match.claude_log = open(match.games_file(f"learn_{i}.log"), "w", encoding="utf-8")
    lines = []
    try:
        game = chess.pgn.read_game(open(match.games_file(f"game_{i}.pgn"), encoding="utf-8"))
        color = claude_color(game)
        rows, summary = review.load_review(i, games_dir)   # the series reviews first; otherwise review now
        if rows is None:
            rows, summary = review.review_game(i, games_dir, quiet=True)
        moves = review.load_claude_moves(games_dir, i)
        mem = memory.load(folder)
        update_usage_stats(mem, rows, moves)
        found = items(rows, summary, moves)
        rec = opening_record(game, rows, color)
        log(f"===== Postmortem of game {i} ({summary.get('result')}): {len(found)} items: {', '.join(found) or 'none'} =====")
        answer, problems = {}, []
        if found or rec:
            prompt = build_prompt(found, touched(mem, found), mem, summary, rec, color)
            for attempt in (1, 2):   # re-ask once with the errors
                reply = match.ask_claude(prompt, timeout=TIMEOUT)
                match.log_file(reply)
                answer, error = parse_answer(reply)
                if answer is None:
                    problems = [error]
                else:
                    new, change_lines, problems = apply_changes(mem, answer, found, i)
                if not problems:
                    break
                log(f"[!] postmortem attempt {attempt} rejected:\n  - " + "\n  - ".join(problems))
                prompt += "\n\nYour previous answer was rejected:\n- " + "\n- ".join(problems) + "\nSend the corrected <postmortem> block."
        if answer and not problems:
            mem = new
            lines += change_lines
            lines += [f"stats {n}" for n in apply_effects(mem, answer)]
            benchmark.add_examples(labelled(answer, found, color, i))
        elif found:
            lines.append("[!] no valid changes after 2 attempts - memory kept as it was (usage stats still updated)")
        opening_note = record_opening(mem, rec, (answer or {}).get("opening") or {}, i)
        if opening_note:
            lines.append(f"opening: {opening_note}")
        memory.save(mem, folder, change=f"postmortem of game {i}: " + ("; ".join(l for l in lines if not l.startswith("stats")) or "stats only"))
        memory.snapshot(match.games_file(f"knowledge_after_game_{i}"), folder)
        with open(match.games_file(f"postmortem_{i}.json"), "w", encoding="utf-8") as f:   # for metrics.py
            json.dump(dict(game=i, items=(answer or {}).get("items") or [], changes=lines, accepted=bool(answer) and not problems), f, indent=1)
        log("Changes:\n  " + "\n  ".join(lines or ["(stats only)"]))
        return lines
    finally:
        match.claude_log.close()
