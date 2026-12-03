"""The postmortem: after every game, learn from both sides. The engine review (review.py) finds Claude's own mistakes,
Stockfish's strong moves and Stockfish's mistakes Claude punished or missed; Claude gives each one root cause and
updates only the layer of knowledge that failed. Code checks every change against the memory contract."""
import copy, json, os, re
import chess, chess.pgn
import yaml
import benchmark, features, match, memory, outcomes, review, triggers

MAX_CHANGES = None           # content changes per game (reword, add, add_example, add_class): None = no limit
MAX_MY_ITEMS = 8             # Claude's own mistakes sent, worst first
MAX_THEIR_GOOD = 3           # Stockfish Great moves sent
MAX_PROMPT_TOKENS = 12000    # the postmortem prompt stays under this
REWORD_AFTER = 2             # an entry may be reworded only after failing this often (theirs.suffered + mine.missed_chance)
CONFIDENCE_STEP = 0.05
TIMEOUT = 600
MAX_GOOD = 3                 # Claude's key good decisions per game that are reinforced and stored as positive examples
GOOD_GAP = 5.0               # a Best move is a KEY move when the next-best move was at least this many win% worse
GOOD_CONFIDENCE_CAP = 0.9    # reinforcement never lifts an entry's confidence above this
OWN, THEIRS = ("M", "S"), ("G", "X", "P", "C")   # item labels: my mistakes, missed slides | their good moves, missed / punished blunders
KIND = {"M": "my_blunder", "S": "missed_slide", "G": "their_good_move", "X": "their_blunder_missed", "P": "their_blunder_punished",
        "C": "their_conversion"}
MAX_KEPT = 2                 # positions per won game stored as positive examples because Claude kept or raised its win% from there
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
                              tags=position_tags(s["fen_start"]),
                              my_trends=s["trends"], my_whys=s["whys"])
    if outcomes.LEARN:   # the opponent's top conversion: Claude writes what the plan was, in its own words
        segment = conversion_item(rows, summary, moves)
        if segment:
            found["C1"] = segment
    return found

def result_for_claude(rows, summary):
    mine = next((r["side"] for r in rows if r["player"] == "Claude"), None)
    res = (summary or {}).get("result")
    if res == "1/2-1/2":
        return "drawn"
    if res in ("1-0", "0-1") and mine:
        return "won" if (res == "1-0") == (mine == "white") else "lost"
    return None

def conversion_item(rows, summary, moves):
    """The opponent's biggest conversion segment of the game (outcomes.segments) as a postmortem item: where it started,
    the move that changed the position and what it reached, and the moves played."""
    rows = [dict(r) for r in rows]
    if not rows:
        return None
    rows[-1]["result_for_claude"] = result_for_claude(rows, summary)
    found = outcomes.segments(rows)
    if not found:
        return None
    s = found[0]
    first, last, t = rows[s["first"]], rows[s["last"]], rows[s["transition"]]
    reached = outcomes.after(t)
    return dict(kind="their_conversion", moves=f"{review.move_number(first)}-{review.move_number(last)}",
                stockfish_win_from=first["win_before"], stockfish_win_to=last["win_after"],
                played=" ".join(f"{review.move_number(r)}{r['san']}" for r in rows[s["first"]:s["last"] + 1]),
                fen=first["fen_before"], tags=position_tags(first["fen_before"], mine=False),
                transition=dict(move=f"{review.move_number(t)}{t['san']}", what=s["kind"], fen_before=t["fen_before"],
                                fen_reached=reached.fen() if reached is not None else None),
                task="say what Stockfish's plan was over these moves and store it as an idea you can use yourself from the winning side")

def kept_positions(rows, moves, summary, skip=()):
    """Positive examples from a won game: Claude's cited moves (Best, Great or Excellent, no recapture) after which its win%
    was kept or raised over the next outcomes.HORIZON plies. The biggest rise first, at most MAX_KEPT; same shape as
    good_decisions."""
    if result_for_claude(rows, summary) != "won":
        return []
    found = []
    for k, r in enumerate(rows):
        m = moves.get(r["ply"]) or {}
        if r["player"] != "Claude" or r["cls"] not in ("Best", "Great", "Excellent") or not m.get("cited") or r.get("recapture") or r["ply"] in skip:
            continue
        later = [x for x in rows[k + 1:] if x["player"] == "Claude" and x["ply"] - r["ply"] <= outcomes.HORIZON]
        if not later or later[-1]["win_after"] < r["win_before"] or any(x["cls"] in ("Mistake", "Blunder") for x in later):
            continue
        rise = round(later[-1]["win_after"] - r["win_before"], 1)
        found.append(dict(ply=r["ply"], move_number=(r["ply"] + 1) // 2, san=r["san"], cls=r["cls"], fen=r["fen_before"], win_before=r["win_before"],
                          win_after=r["win_after"], gap=rise, cited=list(m["cited"]), why=m.get("why"), line=r.get("best_pv_san"),
                          note=f"{(r['ply'] + 1) // 2}.{r['san']} worked: win% went from {r['win_before']} to {later[-1]['win_after']} over the next "
                               f"{len(later)} moves of a won game"))
    return sorted(found, key=lambda g: (-g["gap"], g["ply"]))[:MAX_KEPT]

def context(r, moves, kind=None):   # one move with what was around it (local context only)
    c = dict(move=f"{review.move_number(r)}{r['san']}", player=r["player"], cls=r["cls"], phase=r["phase"], fen=r["fen_before"],
             best=r["best_san"], best_line=r["best_pv_san"], win_before=r["win_before"], win_after=r["win_after"],
             loss=r["loss"])
    if kind:
        c = dict(kind=kind, **c)
        c["tags"] = position_tags(r["fen_before"], mine=r["player"] == "Claude")
        if triggers.ENABLED:   # the other names a trigger_code may use that are true here
            c["also_true"] = sorted(set(triggers.facts(chess.Board(r["fen_before"]), chess.Board(r["fen_before"]).turn if r["player"] == "Claude" else not chess.Board(r["fen_before"]).turn, c["tags"])) - set(c["tags"]))
    if kind == "my_blunder":   # the teaching data: what punished the move played, and what the engine considered
        if r.get("line_after"):
            c["punishment"] = f"after {r['line_after']}: win% {r['win_before']} -> {r['win_after']}"
        if r.get("top3"):
            c["top3"] = [f"{t['san']} (win% {t['win']}): {t['line']}" for t in r["top3"]]
    m = moves.get(r["ply"]) if r["player"] == "Claude" else None
    if m:
        c.update(my_eval=m.get("self_eval"), my_why=m.get("why"), retrieved=m.get("retrieved") or [], cited=m.get("cited") or [],
                 plan=m.get("plan"))
    return c

def position_tags(fen, mine=True):   # features.py tags from Claude's side ([] if the FEN does not parse)
    try:
        board = chess.Board(fen)
    except ValueError:
        return []
    return features.tags(board, board.turn if mine else not board.turn)

def touched(mem, found):   # the memory entries the items touch: retrieved or cited at those moves
    ids = set()
    for item in found.values():
        for c in [item] + item.get("my_previous_moves", []) + ([item["my_reply"]] if "my_reply" in item else []):
            ids |= set(c.get("retrieved") or []) | set(c.get("cited") or [])
    return [e for e in memory.entries(mem) if e["id"] in ids]

# --- stats (always) -------------------------------------------------------------------------------------------

# --- what went right ---------------------------------------------------------------------------------------------

def good_decisions(rows, moves):
    """Claude's key moves that worked: rated Best or Great by the review, with an entry cited for them, and a real
    choice (Great, or a Best move at least GOOD_GAP win% better than the next one; no forced recaptures). The clearest
    first, at most MAX_GOOD: [{ply, move_number, san, cls, fen, win_before, win_after, gap, cited, why, line}]."""
    found = []
    for r in rows:
        m = moves.get(r["ply"]) or {}
        gap = r.get("multipv_gap") or 0
        if (r["player"] == "Claude" and r["cls"] in ("Best", "Great") and m.get("cited") and not r.get("recapture")
                and (r["cls"] == "Great" or gap >= GOOD_GAP)):
            found.append(dict(ply=r["ply"], move_number=(r["ply"] + 1) // 2, san=r["san"], cls=r["cls"], fen=r["fen_before"],
                              win_before=r["win_before"], win_after=r["win_after"], gap=gap, cited=list(m["cited"]),
                              why=m.get("why"), line=r.get("best_pv_san")))
    return sorted(found, key=lambda g: (-g["gap"], g["ply"]))[:MAX_GOOD]

def reinforce(mem, good, i):
    """What went right is learned by code, not by a call: each cited entry of a key good move gains CONFIDENCE_STEP (never
    above GOOD_CONFIDENCE_CAP, never lowered), and the position is stored on the first cited entry as a positive
    example - the move that worked. Returns the log lines."""
    lines = []
    for g in good:
        entries = [e for x in g["cited"][:2] if (e := memory.find(mem, x))]
        for e in entries:
            if e["stats"]["confidence"] < GOOD_CONFIDENCE_CAP:
                e["stats"]["confidence"] = round(min(GOOD_CONFIDENCE_CAP, e["stats"]["confidence"] + CONFIDENCE_STEP), 3)
        if not entries:
            continue
        first = entries[0]
        first.setdefault("examples", [])
        if isinstance(first["examples"], list) and not any(isinstance(x, dict) and x.get("fen") == g["fen"] for x in first["examples"]):
            first["examples"].append(dict(
                game=i, move=g["move_number"], fen=g["fen"], side="mine", right=g["san"], right_win=g["win_after"],
                note=g.get("note") or f"{g['move_number']}.{g['san']} worked ({g['cls']}: win% {g['win_after']}, {g['gap']} better than the next-best move)",
                reason=(f"{g['why']}. " if g.get("why") else "") + (f"engine line: {g['line']}" if g.get("line") else "")))
            lines.append(f"good decision {g['move_number']}.{g['san']} ({g['cls']}, +{g['gap']}): confidence up for "
                         f"{', '.join(e['id'] for e in entries)}; positive example on {first['id']}")
    return lines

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

def index_problems(entry):
    """An added or reworded entry must say where it applies, in tags features.py produces: without tags_required
    (or a move prefix / material signature) retrieval treats it as relevant in every position of its phases."""
    index = entry.get("index")
    if not isinstance(index, dict) or not any(index.get(k) for k in ("tags_required", "move_prefix", "material_signature")):
        return ["index is missing: give index: {tags_required: [...]} with the tags that are true where the entry applies "
                "(tags_boost for helpful extras), chosen from: " + ", ".join(features.TAGS)]
    lists = {k: index.get(k) or [] for k in ("tags_required", "tags_boost")}
    if not all(isinstance(v, list) for v in lists.values()):
        return ["index.tags_required and index.tags_boost must be lists of tags"]
    unknown = sorted({str(t) for v in lists.values() for t in v} - set(features.TAGS))
    if not unknown:
        return []
    import triggers
    only_code = [t for t in unknown if t in triggers.vocabulary()]   # names that exist for trigger_code but are not tags
    return [f"index uses tags that do not exist ({', '.join(unknown)})"
            + (f" - {', '.join(only_code)} can be used in trigger_code only, not in index tags" if only_code else "")
            + "; use only: " + ", ".join(features.TAGS)]

def rarest(tags, freq=None, most=2):
    """The 1-2 rarest of these tags over the logged positions: one if it is true in under 10% of them, else two."""
    import retrieval
    order = sorted(tags, key=lambda t: (retrieval.frequency(t, freq), t))
    return order[:1] if order and retrieval.frequency(order[0], freq) < 0.1 else order[:most]

def fit_index(entry, tag_sets, freq=None):
    """Make the entry's index true where the entry was learned: tags_required keeps only the tags that are true in
    EVERY position the entry covers (tag_sets, worked out by code); the others move to tags_boost. If none is left,
    the 1-2 rarest tags those positions share (of the first position if they share none) are required instead.
    Returns a log line when the index changed, else None. An index without tags (an opening line, an endgame
    signature) is left alone."""
    index, sets = entry.get("index"), [set(s) for s in tag_sets or []]
    if not isinstance(index, dict) or not sets:
        return None
    required = list(index.get("tags_required") or [])
    if not required and (index.get("move_prefix") or index.get("material_signature")):
        return None
    common = set.intersection(*sets)
    keep = [t for t in required if t in common] or rarest(common or sets[0], freq)
    if not keep or keep == required:
        return None
    dropped = [t for t in required if t not in keep]
    boost = [t for t in index.get("tags_boost") or [] if t not in keep]
    index["tags_required"], index["tags_boost"] = keep, boost + [t for t in dropped if t not in boost]
    return (f"index of {entry.get('id') or entry.get('name')} fitted to its position: tags_required {required or '[]'} -> {keep}"
            + (f" ({', '.join(dropped)} not true there: now a boost)" if dropped else ""))

SIDES_RULE = ("the game had both kinds of items: at least one change must come from my own mistakes (M/S) "
              "and one from the opponent's moves (G/X/P)")

def apply_changes(mem, answer, found, i, reword_free=(), covers=None, trigger_retry=False, sides_rule=True):
    """Apply Claude's changes to a copy of memory. Returns (new memory, log lines, problems).
    reword_free: ids that may be reworded without having failed REWORD_AFTER times (a drill's own entries).
    covers(change, entry) -> the tag lists of the positions the entry covers: an added entry's index, and a reworded
    one, is then fitted to them by code (fit_index)."""
    freq = None
    if covers:
        import retrieval
        freq = retrieval.tag_frequency()
    new, lines, problems = copy.deepcopy(mem), [], []
    for item in answer.get("items") or []:
        if item.get("item") not in found:
            problems.append(f"item {item.get('item')!r} is not one of {', '.join(found)}")
        if item.get("root_cause") not in ROOT_CAUSES:
            problems.append(f"item {item.get('item')}: root_cause must be one of {', '.join(ROOT_CAUSES)}")
    changes = answer.get("changes") or []
    content = [c for c in changes if c.get("op") in CONTENT_OPS]
    if MAX_CHANGES is not None and len(content) > MAX_CHANGES:
        problems.append(f"{len(content)} content changes (max {MAX_CHANGES})")
    sides = {own_or_theirs(label) for label in found}
    if {"own", "theirs"} <= sides and content and not {"own", "theirs"} <= {own_or_theirs(c.get("item")) for c in content}:
        if sides_rule:
            problems.append(SIDES_RULE)
        else:   # the postmortem keeps the answer and records that the check failed
            lines.append(f"check failed (answer kept): {SIDES_RULE}")
    for c in changes:
        op, why = c.get("op"), f"[{c.get('item')}, {c.get('root_cause')}]"
        try:
            if op in ("retrieval_miss", "reword", "add_example") and memory.find(new, c["id"]) is None:
                problems.append(f"{op} {c['id']}: there is no entry with that id (it may have been merged into another "
                                "entry); use an id from the entries shown")   # e.g. an id merged away since the game
                continue
            if op == "retrieval_miss":   # the right entry existed but wasn't shown: retrieval stats, not knowledge
                memory.find(new, c["id"])["stats"]["retrieval_misses"] += 1
                lines.append(f"retrieval miss {c['id']} {why}")
            elif op == "reword":
                e = memory.find(new, c["id"])
                s = e["stats"]
                if c["id"] not in reword_free and s["theirs"]["suffered"] + s["mine"]["missed_chance"] < REWORD_AFTER:
                    problems.append(f"reword {c['id']}: it has failed {s['theirs']['suffered'] + s['mine']['missed_chance']} times "
                                    f"(rewording needs {REWORD_AFTER}+); add an example or a child instead")
                    continue
                fields = {k: v for k, v in (c.get("fields") or {}).items() if k not in ("id", "class", "stats")}
                e.update(fields)
                if "index" in fields:   # a reword may sharpen the index, never empty it or invent tags
                    bad_index = index_problems(e)
                    problems += [f"reword {c['id']}: {p}" for p in bad_index]
                    fitted = fit_index(e, covers(c, e), freq) if covers and not bad_index else None
                lines.append(f"reworded {c['id']} {why}: {', '.join(fields)}" + (f" - {c['reason']}" if c.get("reason") else ""))
                if "index" in fields and fitted:
                    lines.append(fitted)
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
                given = entry.pop("example", None)   # an add may carry its first example: it belongs in examples, with the game
                entry["examples"] = [dict(x, game=x.get("game", i)) for x in list(entry.get("examples") or []) + ([given] if given else [])
                                     if isinstance(x, dict)]
                entry.setdefault("index", {})
                if entry["class"] not in new["classes"]:
                    problems.append(f"add: unknown class {entry['class']!r}")
                    continue
                if entry["class"] == "Concept":   # the root is not a place to file knowledge
                    problems.append("add: class Concept is the root of the tree; file the entry under a real class ("
                                    + ", ".join(n for n in new["classes"] if n != "Concept") + ")")
                    continue
                bad_index = index_problems(entry)
                if bad_index:
                    problems += [f"add {entry.get('name', '')!r}: {p}" for p in bad_index]
                    continue
                fitted = fit_index(entry, covers(c, entry), freq) if covers else None
                new[section_for(new, entry["class"], entry.get("phase") or [])].append(entry)
                c["new_id"] = entry["id"]   # so the benchmark can label the item with the entry it produced
                lines.append(f"added {entry['id']} ({entry['class']}) {why}: {entry.get('name', '')}"
                             + (f" - new class {c['name']} under {c['parent']}" if op == "add_class" else ""))
                if fitted:
                    lines.append(fitted)
            elif op != "stats_only":
                problems.append(f"unknown op {op!r}")
        except (KeyError, TypeError, AttributeError) as e:
            problems.append(f"{op} {c.get('id', '')}: malformed ("
                            + (f"missing key {e}" if isinstance(e, KeyError) else f"{type(e).__name__}: {e}") + ")")
    import triggers
    before = {e["id"]: e.get("trigger_code") for e in memory.entries(mem)}   # trigger_retry (a first attempt): a rejected expression this
    fresh = [e["id"] for e in memory.entries(new) if e.get("trigger_code") and e.get("trigger_code") != before.get(e["id"])]   # answer wrote is asked for again once
    dropped, again = triggers.check_all(new, memory.entries(new), ask_again=fresh if trigger_retry else ())
    lines += dropped                                                          # otherwise it is dropped and logged; the entry stays
    problems += again
    memory.normalize(new)
    problems += memory.problems(new)
    return new, lines, problems

def describe_change(c):   # a change in a few words, for the log of what was dropped
    entry = c.get("entry") if isinstance(c.get("entry"), dict) else {}
    what = c.get("id") or entry.get("name") or c.get("name") or ""
    return f"{c.get('op')} {what!r} [{c.get('item')}]".replace("  ", " ")

def apply_valid(mem, answer, found, i):
    """The postmortem's last resort: the answer's valid parts are kept and only the invalid ones are dropped, each with
    its reason. An item with an unknown label or root cause is dropped; then the changes are taken one by one, in the
    answer's order, and a change is kept only if the answer so far plus that change is valid as a whole (so a change
    that breaks a rule of the whole memory, like a class with too many entries, is the one dropped). A change that
    names a dropped or unknown item is dropped. Returns (new memory, log lines, the kept answer, dropped lines)."""
    dropped, items = [], []
    for item in answer.get("items") or []:
        if not isinstance(item, dict) or item.get("item") not in found:
            label = item.get("item") if isinstance(item, dict) else item
            dropped.append(f"dropped item {label}: it is not one of {', '.join(found)}")
        elif item.get("root_cause") not in ROOT_CAUSES:
            dropped.append(f"dropped item {item.get('item')}: root_cause {item.get('root_cause')!r} is not one of the listed causes")
        else:
            items.append(item)
    kept = []
    for c in answer.get("changes") or []:
        if not isinstance(c, dict):
            dropped.append(f"dropped change {c!r}: not a mapping")
            continue
        if c.get("op") in CONTENT_OPS and c.get("item") not in found:
            dropped.append(f"dropped change {describe_change(c)}: its item is not one of {', '.join(found)}")
            continue
        try:
            _, _, problems = apply_changes(mem, dict(answer, items=items, changes=copy.deepcopy(kept) + [copy.deepcopy(c)]), found, i, sides_rule=False)
        except Exception as e:   # a change so malformed that it breaks the code is dropped like any other
            problems = [f"{type(e).__name__}: {e}"]
        if problems:
            dropped.append(f"dropped change {describe_change(c)}: " + "; ".join(p[:300] for p in problems))
        else:
            kept.append(c)
    final = dict(answer, items=items, changes=kept)
    new, lines, problems = apply_changes(mem, final, found, i, sides_rule=False)
    if problems:   # cannot happen: the kept changes were valid together
        return mem, [], dict(answer, items=[], changes=[]), dropped + [f"dropped everything: {'; '.join(problems)}"]
    return new, lines, final, dropped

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

def good_block(good):
    if not good:
        return ""
    return ("GOOD DECISIONS (your key moves the review rated Best or Great, with the entries you cited; code has already raised those "
            "entries' confidence and stored each position as a positive example - do not reword an entry for a move listed here, "
            "and use these to see what is working):\n"
            + "\n".join(f"- move {g['move_number']} {g['san']} ({g['cls']}): win% {g['win_before']} -> {g['win_after']}, {g['gap']} win% better "
                         f"than the next-best move; cited {', '.join(g['cited'])}; your reason: {g.get('why') or '-'}" for g in good) + "\n\n")

PROMPT_EXAMPLES = 3                                               # examples shown per entry in the learning prompt: the most recent
COMPUTED_FIELDS = ("tags", "material", "pawns", "mover", "phase", "lesson")   # what code adds to an example for the similarity search

def for_prompt(entries):
    """The touched entries as the learning prompt shows them: at most PROMPT_EXAMPLES examples each (the most recent),
    without the position fields code computed. An entry says how many older examples it has. Memory is not changed."""
    out = []
    for e in entries:
        e = copy.deepcopy(e)
        examples = [x for x in e.get("examples") or []]
        if len(examples) > PROMPT_EXAMPLES:
            e["older_examples_not_shown"] = len(examples) - PROMPT_EXAMPLES
        e["examples"] = [{k: v for k, v in x.items() if k not in COMPUTED_FIELDS} if isinstance(x, dict) else x for x in examples[-PROMPT_EXAMPLES:]]
        out.append(e)
    return out

EVAL_FEEDBACK = False        # the learning prompt gets a block of measured numbers about Claude's own evaluations in the game
EVAL_GAP = 1.0               # pawns: an evaluation this far from the review's counts as a gap
EVAL_SHOWN = 5               # the biggest gaps listed
EVAL_CLAMP = 5.0             # the review's value is cut to +-5 pawns, like the calibration in review.py

def eval_block(rows, moves, summary=None):
    """Numbers only, no advice: how Claude's own evaluations compared with the review's value of the position after its
    move (pawns, from Claude's side). '' when the game has no evaluations to compare."""
    pairs = []
    for r in rows:
        m = moves.get(r["ply"]) or {}
        if r.get("player") == "Claude" and r.get("cls") != "Book" and m.get("self_eval") is not None and r.get("cp_after") is not None:
            pairs.append(((r["ply"] + 1) // 2, float(m["self_eval"]), max(-EVAL_CLAMP, min(EVAL_CLAMP, r["cp_after"] / 100))))
    if not pairs:
        return ""
    sign = review.eval_sign([(p[1], p[2]) for p in pairs], black=any(r.get("player") == "Claude" and r["ply"] % 2 == 0 for r in rows))
    if sign == 0:   # evaluations from both sides in one game: nothing measured can be said about them
        return ""
    pairs = [(n, sign * mine, theirs) for n, mine, theirs in pairs]
    good, bad = [p for p in pairs if p[2] >= 1.0], [p for p in pairs if p[2] <= -1.0]
    low, high = [p for p in good if p[2] - p[1] >= EVAL_GAP], [p for p in bad if p[1] - p[2] >= EVAL_GAP]
    gaps = sorted((p for p in pairs if abs(p[2] - p[1]) >= EVAL_GAP), key=lambda p: (-abs(p[2] - p[1]), p[0]))[:EVAL_SHOWN]
    lines = [f"YOUR OWN EVALUATIONS IN THIS GAME, MEASURED (pawns, from your side; {len(pairs)} moves with an evaluation; the review's value is cut to +-{EVAL_CLAMP:g}):",
             f"- positions the review put at +1.0 or better: {len(good)}; your evaluation was {EVAL_GAP:g}+ pawn lower on {len(low)} of them",
             f"- positions the review put at -1.0 or worse: {len(bad)}; your evaluation was {EVAL_GAP:g}+ pawn higher on {len(high)} of them"]
    if gaps:
        lines.append("- biggest gaps: " + "; ".join(f"move {n}: you {mine:+.1f}, review {theirs:+.1f}" for n, mine, theirs in gaps))
    return "\n".join(lines) + "\n\n"

def build_prompt(found, entries, mem, summary, rec, color, good=(), evals=""):
    entries = for_prompt(entries)
    me = next((s for s in summary["sides"].values() if s["player"] == "Claude"), {})
    head = (f"You are Claude. You played {'White' if color == chess.WHITE else 'Black'} against Stockfish and the game ended "
            f"{summary.get('result')}. Your accuracy: {me.get('accuracy')} ({me.get('accuracy_by_phase')}).\n"
            f"Turning point: {summary.get('turning_point')}\n\n" + evals + good_block(good)
            + ("MISTAKES AND OTHER " if good else ""))
    tail = ("\n\nCLASS TREE:\n" + class_tree(mem) + "\n\n"
            f"YOUR OPENING THIS GAME: {rec}\n\n" + (triggers.prompt_rules() + "The names true in an item's position are its tags and also_true.\n\n" if triggers.ENABLED else "") + RULES.format(causes=", ".join(ROOT_CAUSES), tags=", ".join(features.TAGS), max=(f"At most {MAX_CHANGES} content changes (reword, add, add_example, add_class). "
                                                                  if MAX_CHANGES is not None else "Make as many content changes as the game teaches. ")))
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
3. add an example under an existing entry: if one of the entries shown above already covers the idea, use this (or a
   reword), never a second entry that says the same thing or contradicts it
4. add a child entry under an existing class - only for an idea none of the entries covers. Every added entry needs
   an index with tags_required: the tags that are true where it applies, taken from the item's tags (tags_boost for
   helpful extras). Only these tags exist: {tags}.
   An entry without an index, or filed directly under Concept, is rejected.
5. a new class - only if nothing fits
6. a retrieval_miss (the right entry existed but was not shown) changes retrieval stats, not knowledge
{max}If there are items of both kinds, at least one change
must come from your own mistakes (M, S) and one from the opponent's moves (G, X, P).
STORE THE IDEA, NOT THE MOVE ORDER. Entries describe PATTERNS that apply in other games, for example "when a break
opens a line on an x-rayed queen, follow up with a forcing capture by the masking piece". The fields applies_when,
how_to_use, goal, steps, check, on_fail, exploit and defend name no moves (Nf5, exd6, O-O), no move numbers
("at move 14", "14.Nxc6", "...Qb6+") and no exact squares; such an entry is rejected. The concrete moves of this game go
only into an example: its fen, and a note that says what happened (use the item's punishment line and top3).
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
    example: {{move: 23, fen: ..., side: theirs, note: what happened on the board and why it shows the rule}}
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

def ask_and_apply(mem, prompt, found, i):
    """The postmortem's question and what is kept of the answer: (answer, new memory, log lines, problems). Asked once;
    asked again once with the reasons if the answer has problems; if the second answer has problems too, the valid
    parts of the last answer that could be read are kept (apply_valid) and what was dropped is in the lines. problems
    is non-empty only when no answer could be read at all (then the memory is the one passed in)."""
    answer, new, change_lines, problems, parsed = None, mem, [], [], []
    for attempt in (1, 2):   # re-ask once with the errors
        reply = match.ask_claude(prompt, timeout=TIMEOUT)
        match.log_file(reply)
        answer, error = parse_answer(reply)
        if answer is None:
            problems = [error]
        else:
            parsed.append(answer)
            new, change_lines, problems = apply_changes(mem, answer, found, i, trigger_retry=attempt == 1, sides_rule=False)
        if not problems:
            return answer, new, change_lines, []
        log(f"[!] postmortem attempt {attempt} rejected:\n  - " + "\n  - ".join(problems))
        prompt += "\n\nYour previous answer was rejected:\n- " + "\n- ".join(problems) + "\nSend the corrected <postmortem> block."
    if not parsed:
        return None, mem, [], problems
    new, change_lines, answer, dropped = apply_valid(mem, parsed[-1], found, i)   # after two attempts: keep what is valid
    log(f"[!] postmortem: the valid parts of the last answer that could be read are kept ({len(answer.get('changes') or [])} changes, "
        f"{len(answer.get('items') or [])} items); dropped:\n  - " + "\n  - ".join(dropped or ["nothing"]))
    return answer, new, change_lines + dropped, []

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
        good = good_decisions(rows, moves)
        rec = opening_record(game, rows, color)
        log(f"===== Postmortem of game {i} ({summary.get('result')}): {len(found)} items: {', '.join(found) or 'none'} =====")
        answer, problems, prompt_bytes = {}, [], 0
        if found or rec:
            prompt = build_prompt(found, touched(mem, found), mem, summary, rec, color, good,
                                  eval_block(rows, moves, summary) if EVAL_FEEDBACK else "")
            prompt_bytes = len(prompt.encode("utf-8"))
            log(f"learning prompt: {prompt_bytes} bytes")
            answer, new, change_lines, problems = ask_and_apply(mem, prompt, found, i)
        if answer and not problems:
            mem = new
            lines += change_lines
            lines += [f"stats {n}" for n in apply_effects(mem, answer)]
            benchmark.add_examples(labelled(answer, found, color, i))
        elif found:
            lines.append("[!] no answer that could be read after 2 attempts - memory kept as it was (usage stats still updated)")
        lines += reinforce(mem, good, i)   # what went right: by code, after the answer's own changes are in
        if outcomes.LEARN:                 # and, from a win, the positions it kept or raised its win% from
            lines += reinforce(mem, kept_positions(rows, moves, summary, skip={g["ply"] for g in good}), i)
        import examples
        examples.enrich(mem)               # the new examples get their position data
        opening_note = record_opening(mem, rec, (answer or {}).get("opening") or {}, i)
        if opening_note:
            lines.append(f"opening: {opening_note}")
        memory.save(mem, folder, change=f"postmortem of game {i}: " + ("; ".join(l for l in lines if not l.startswith("stats")) or "stats only"))
        memory.snapshot(match.games_file(f"knowledge_after_game_{i}"), folder)
        with open(match.games_file(f"postmortem_{i}.json"), "w", encoding="utf-8") as f:   # for metrics.py
            json.dump(dict(game=i, items=(answer or {}).get("items") or [], changes=lines, accepted=bool(answer) and not problems,
                           dropped=[l for l in lines if l.startswith("dropped ")], checks_failed=[l for l in lines if l.startswith("check failed")],
                           good_decisions=good, prompt_bytes=prompt_bytes), f, indent=1)
        log("Changes:\n  " + "\n  ".join(lines or ["(stats only)"]))
        return lines
    finally:
        match.claude_log.close()
