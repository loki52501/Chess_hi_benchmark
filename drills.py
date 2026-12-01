"""Puzzle drills after a lost game. From the turning point Claude plays ONE continuous game as a move-by-move puzzle
(puzzle.py): on each move it must find a good move and say why, with claims that code checks; the engine ranks the move
and a judge checks the reasoning; a rejected try gets the refutation and a graded hint on the same position, and after
three failures the answer is revealed. When the puzzle ends, one learning call turns the VERIFIED lessons (the
positions where Claude was wrong or needed hints) into knowledge: an example or a reword of an existing entry where
one covers the idea, a new entry only otherwise, written as an idea and not as a move order, at low confidence.
Then every drill is TESTED (transfer.py): 8 positions without hints, half from the puzzle and half new ones like the
lessons. More than half right = learned (the entries' confidence is raised). Otherwise the failures are diagnosed, the
knowledge is fixed for their causes, the failed positions are drilled as mini puzzles and a new set is tested, up to 3
tests; a drill that is still not learned goes to the retry queue."""
import copy, glob, json, os, re, shutil
import chess, chess.engine, chess.pgn
import yaml
import assess, examples, features, learn, match, memory, puzzle, retrieval, review, transfer, triggers, tuning

MAX_CHANGES = None           # knowledge changes per learning call: None = no limit (set a number to cap them)
RELATED_MAX = 12             # existing entries shown in the learning prompt (the drill's own are always shown)
LOW_CONFIDENCE, LEARNED_CONFIDENCE = 0.3, 0.6
RETRY_AFTER_GAMES = 5        # a drill that was not learned is tried again this many games after the game it last ran in
MAX_RETRIES = 2              # ... at most this often; then it is parked: kept in the record, never run again
current_game = None          # the game whose drills are running (set by run_due); None = the drill's own game
FINISHED = ("learned", "not learned", "tested", "solved", "unsolved")   # tested: a set drill waiting for its delayed retests;
                                                                        # the last two: drills finished before the transfer gate existed
FORMATS = ("puzzle", "set")  # puzzle: a 20-move continuation from the turning point (earlier drills); set: a few positions with one idea
FORMAT = "set"               # the format of a new drill and of every new round of an old one
SET_EXTRA = (2, 4)           # a set drill = the turning point plus this many positions with the same idea (fewest, most)
SAME_IDEA = 0.5              # ... each at least this similar to the turning point (tags, material, pawns) - less only to reach the fewest
MAX_LESSONS = 2              # lessons a set drill stores
ERRORS = ("Inaccuracy", "Mistake", "Miss", "Blunder")   # a logged position has an idea to find if Claude went wrong there
TIMEOUT = 600
FIELDS = ("my_mistake", "opponent_good_move", "what_i_should_play", "general_fix", "changed_since_last_attempt")
COUNTERS = ("steps", "correct_moves", "revealed_moves", "first_try_correct", "hints_used", "claims_verified", "claims_refuted")
progress = None              # set by series.py: called with the drill after every puzzle step (for games/status.json)

def folder():
    return match.games_file("drills")

def drill_path(drill):
    return os.path.join(folder(), f"drill_{drill['game']}_{drill['move']}.yaml")

def save(drill):
    os.makedirs(folder(), exist_ok=True)
    with open(drill_path(drill), "w", encoding="utf-8") as f:
        yaml.safe_dump(drill, f, sort_keys=False, allow_unicode=True, width=110)

def blank_counters():
    return dict(steps=0, correct_moves=0, revealed_moves=0, first_try_correct=0, hints_used={1: 0, 2: 0, 3: 0},
                claims_verified=0, claims_refuted=0)

def new_drill(game_i, summary):   # None when there is no turning point to drill from
    tp = summary.get("turning_point")
    if not tp:
        return None
    color = "white" if " " in tp["fen"] and tp["fen"].split()[1] == "w" else "black"
    return dict(game=game_i, move=tp["move_number"], fen=tp["fen"], phase=tp["phase"], win=tp["win_before"], color=color,
                played=tp["san"], best=tp["best_san"], format=FORMAT, status="open", round=1, result=None, ended=None,
                **blank_counters(), learned=False, gated=False, analyses=[], changes=[], transfer=[], tests_run=0, rounds=[])

def converted(drill):
    """A drill file from the full-game replay format becomes a fresh puzzle drill from the same turning point; the old
    file is kept as drill_<g>_<m>_old.yaml. Its memory changes stay listed, so a later win still raises their confidence."""
    if drill.get("format") in FORMATS:
        return drill
    old = drill_path(drill)
    if os.path.exists(old):
        os.replace(old, old[:-len(".yaml")] + "_old.yaml")
    tp = dict(move_number=drill["move"], fen=drill["fen"], phase=drill["phase"], win_before=drill["win"], san=drill["played"],
              best_san=drill["best"])
    fresh = new_drill(drill["game"], dict(turning_point=tp))
    fresh["changes"] = list(drill.get("changes") or [])
    fresh["converted_from"] = f"replay drill with {len(drill.get('attempts') or [])} attempts ({drill.get('status')})"
    save(fresh)
    return fresh

# --- the set: the turning point and a few positions with the same idea ------------------------------------------------

def same_idea(drill, games_dir, drills_dir):
    """The drill's positions: the turning point, then SET_EXTRA logged positions with the same idea, found by code -
    positions of the same phase where Claude went wrong (the reviews of this run and the archived ones), ranked by
    similarity to the turning point (tags, material, pawns). Never the same position twice or a near-duplicate."""
    start = examples.describe(drill["fen"])
    found, seen = [], {transfer.epd(drill["fen"])}
    folders = [games_dir] + [os.path.join(os.path.dirname(os.path.abspath(games_dir)), a) for a in transfer.POOL_ARCHIVES]
    for d in folders:
        for path in sorted(glob.glob(os.path.join(d, "review_*.jsonl")) + glob.glob(os.path.join(d, "drills", "review_*.jsonl"))):
            source = ("" if d == games_dir else os.path.basename(d) + " ") + "game " + os.path.basename(path)[len("review_"):-len(".jsonl")]
            for r in transfer.read_rows(path):
                if r.get("player") != "Claude" or r.get("cls") not in ERRORS or not r.get("fen_before"):
                    continue
                here = examples.describe(r["fen_before"])
                if here is None or here["phase"] != start["phase"] or transfer.epd(r["fen_before"]) in seen:
                    continue
                seen.add(transfer.epd(r["fen_before"]))
                shared = sorted(set(here["tags"]) & set(start["tags"]))
                found.append(dict(score=examples.similarity(start, here), shared=shared, here=here, source=source, ply=r["ply"], fen=r["fen_before"],
                                  best=r.get("best_san")))
    found.sort(key=lambda c: (-c["score"], c["source"], c["ply"]))
    chosen, taken, per_source = [], [start], {}
    for c in found:
        if len(chosen) >= SET_EXTRA[1] or (c["score"] < SAME_IDEA and len(chosen) >= SET_EXTRA[0]):
            break
        if any(transfer.too_similar(c["here"], t) for t in taken) or per_source.get(c["source"], 0) >= transfer.PER_SOURCE:
            continue   # the same test again, or a third position from one game (a set is not one game's moves)
        per_source[c["source"]] = per_source.get(c["source"], 0) + 1
        taken.append(c["here"])
        chosen.append(dict(source=c["source"], ply=c["ply"], fen=c["fen"], best=c["best"],
                           how=f"similarity {c['score']} to the turning point; shares " + (", ".join(c["shared"][:4]) or "no tags")))
    first = dict(source=f"game {drill['game']}", ply=None, fen=drill["fen"], best=drill.get("best"), how="the turning point")
    return [dict(p, n=k) for k, p in enumerate([first] + chosen, 1)]

def pick_lessons(lessons):
    """The lessons a set drill stores, at most MAX_LESSONS: the turning point's first, then the hardest (a reveal, then
    the most failed tries)."""
    order = sorted(lessons, key=lambda l: (l.get("set") != 1, l["how"] != "revealed", -len(l["tried"]), l.get("set") or 0))
    return order[:MAX_LESSONS]

STORED_RULES = """

THIS DRILL STORES {n} LESSON(S): {items}. For each one:
- exactly the knowledge changes it needs under its item (D1 for LESSON 1, D2 for LESSON 2): an add_example or a reword
  of the entry that covers it, or an add when none does. Code stores the position, the right move and the bad move with
  its refutation under that entry, so the entry is shown whenever this position or one like it comes up.
- one line in a <lessons> block, after </knowledge>:
<lessons>
- {{item: D1, trigger: "what in the position must make me think of this lesson", feature: "what tells this position apart from a similar-looking one where the idea does not apply"}}
</lessons>"""

def parse_stored(reply):   # the <lessons> block: {item: {trigger, feature}}
    block = re.search(r"<lessons>(.*?)</lessons>", reply or "", re.S)
    try:
        rows = (yaml.safe_load(block.group(1)) or []) if block else []
    except yaml.YAMLError:
        rows = []
    return {str(r.get("item")): dict(trigger=str(r.get("trigger") or "").strip(), feature=str(r.get("feature") or "").strip())
            for r in rows if isinstance(r, dict)} if isinstance(rows, list) else {}

def stored_problems(stored, changes, lessons):
    problems = []
    for k, _ in enumerate(lessons, 1):
        item = f"D{k}"
        if not (stored.get(item) or {}).get("trigger") or not (stored.get(item) or {}).get("feature"):
            problems.append(f"LESSON {k}: the <lessons> block needs a line for item {item} with a trigger and a feature")
        if not any(isinstance(c, dict) and str(c.get("item")) == item and c.get("op") in ("add", "reword", "add_example") for c in changes or []):
            problems.append(f"LESSON {k}: it needs a knowledge change with item: {item} (add_example or reword of the entry that covers it, or add)")
    return problems

def store_lessons(drill, lessons, stored, changes, mem, new):
    """Link every lesson's position to its entry at the moment the lesson is stored (by code): the position, the right
    move, the bad move with its refutation, and the trigger and distinguishing feature Claude gave. The entry of a
    lesson is the one its item's change names (an add: the entry it created). The drill's other positions that needed
    help are linked to the first lesson's entry. Returns (the stored lessons for the drill record, log lines)."""
    added = [e["id"] for e in memory.entries(new) if e["id"] not in {x["id"] for x in memory.entries(mem)}]
    adds = iter(added)
    entry_of = {}
    for c in changes:   # in order: the n-th add made the n-th new entry
        target = next(adds, None) if c.get("op") == "add" else c.get("id")
        if target and c.get("op") in ("add", "reword", "add_example"):
            entry_of.setdefault(str(c.get("item")), target)
    def link(entry_id, l, note):
        e = memory.find(new, entry_id)
        bad = next((t for t in l["tried"] if t["move"]), None)
        fields = dict(played=bad["move"] if bad else None, right=l["answer"],
                      punishment=(bad["punishment"] or "").split(": win%")[0] if bad else None)
        ex = next((x for x in e["examples"] if isinstance(x, dict) and x.get("fen") and examples.same_position(x["fen"], l["fen"])), None)
        if ex is None:
            ex = dict(game=drill["game"], move=l["move_number"], fen=l["fen"], side="mine", note=note[:examples.TEXT * 2])
            e["examples"].append(ex)
        for k, v in fields.items():
            if v and k not in ex:
                ex[k] = v
        ex["lesson"] = True   # retrieval gives this entry a reserved place first at this very position
        return fields
    out, lines = [], []
    for k, l in enumerate(lessons, 1):
        item, entry_id = f"D{k}", entry_of.get(f"D{k}")
        if not entry_id or memory.find(new, entry_id) is None:
            continue
        s = stored.get(item) or {}
        fields = link(entry_id, l, f"Trigger: {s.get('trigger')}. Distinguishing feature: {s.get('feature')}. Idea: {l['correct_idea'] or '-'}")
        out.append(dict(item=item, entry=entry_id, fen=l["fen"], trigger=s.get("trigger"), feature=s.get("feature"), right=fields["right"],
                        bad=fields["played"], refutation=fields["punishment"]))
        lines.append(f"lesson {item} stored under {entry_id} with its position")
    return out, lines

def link_others(drill, lessons, picked, new):
    """The drill's other positions that needed help go under the first stored lesson's entry as examples."""
    first = (drill.get("stored_lessons") or [{}])[0].get("entry")
    e = memory.find(new, first) if first else None
    lines = []
    for l in lessons:
        if e is None or l in picked or any(isinstance(x, dict) and x.get("fen") and examples.same_position(x["fen"], l["fen"]) for x in e["examples"]):
            continue
        bad = next((t for t in l["tried"] if t["move"]), None)
        ex = dict(game=drill["game"], move=l["move_number"], fen=l["fen"], side="mine", note=(l["correct_idea"] or "a position with the same idea")[:examples.TEXT * 2],
                  right=l["answer"])
        if bad:
            ex.update(played=bad["move"], punishment=(bad["punishment"] or "").split(": win%")[0])
        e["examples"].append(ex)
        lines.append(f"set position {l.get('set')} linked to {first}")
    return lines

# --- the learning call (after the puzzle) --------------------------------------------------------------------------

def parse_analysis(reply):
    found = {f: (m.group(1).strip() if (m := re.search(rf"<{f}>(.*?)</{f}>", reply or "", re.S)) else "") for f in FIELDS}
    block = re.search(r"<knowledge>(.*?)</knowledge>", reply or "", re.S)
    try:
        changes = (yaml.safe_load(block.group(1)) or []) if block else []
    except yaml.YAMLError:
        changes = None
    return found, changes if isinstance(changes, list) else None

def own_ids(drill, mem):
    """The entries this drill added itself (it may reword them freely): its recorded adds, and for drill files written
    before changes carried an op, the ids memory's changelog says this drill added. An entry the drill only gave an
    example to is not its own."""
    ids = {c["id"] for c in drill["changes"] if c.get("op") == "add"}
    head = f"drill {drill['game']}/{drill['move']} attempt "
    for line in mem.get("changelog") or []:
        if str(line.get("change", "")).startswith(head):
            ids |= set(re.findall(r"added (\w+) \(", line["change"]))
    return {x for x in ids & {c["id"] for c in drill["changes"]} if memory.find(mem, x)}

def related_entries(drill, mem):
    """The entries that already speak about this kind of position: everything this drill added (marked *), then the
    entries of the same phase with an index tag that is true in the drill position."""
    sig = dict(features.signature(chess.Board(drill["fen"])), phase=drill["phase"])
    own = own_ids(drill, mem)
    found = []
    for leaf in memory.leaves(mem, drill["phase"]):
        index = leaf.get("index") or {}
        matched = set((index.get("tags_required") or []) + (index.get("tags_boost") or [])) & set(sig["tags"])
        if leaf["id"] in own:
            found.append((0, 0, leaf))
        elif matched and retrieval.passes_filter(leaf, sig):
            found.append((1, -len(matched), leaf))
    found.sort(key=lambda x: (x[0], x[1], x[2]["id"]))
    mine = [x for x in found if x[0] == 0]
    return [leaf for _, _, leaf in mine + [x for x in found if x[0] == 1][:max(0, RELATED_MAX - len(mine))]], own, sig["tags"]

def related_block(drill, mem):
    leaves, own, tags = related_entries(drill, mem)
    text = lambda v: "; ".join(f"{k}: {memory.text(x)}" for k, x in v.items()) if isinstance(v, dict) else memory.text(v)
    lines = [f"[{l['id']}]{'*' if l['id'] in own else ''} {l.get('name', l['id'])} ({l['class']}) - when: {text(l['applies_when'])} "
             f"- do: {text(l['how_to_use'])}" for l in leaves]
    return "\n".join(lines) or "(none)", tags

def lessons_block(lessons):
    out = []
    for n, l in enumerate(lessons, 1):
        tried = "\n".join(f"  - tried {t['move'] or '(no legal move)'} ({t['compared']}; judge: {t['verdict']}). Punishment: {t['punishment'] or '-'}. "
                           f"What was wrong: {t['what_was_wrong'] or '-'}" + "".join(f"\n      claim {c}" for c in t["claims"])
                          for t in l["tried"])
        out.append(f"LESSON {n} (move {l['move_number']}, {l['phase']}) - position: {l['fen']}\n{tried}\n"
                   f"  The answer: {l['answer']} ({l['how']}). Why it works (judge, from the engine lines): {l['correct_idea'] or '-'}\n"
                   "  Engine's top moves: " + "; ".join(l["top3"]) + "\n"
                   "  Verified by code: " + "; ".join(l["verified_claims"]))
    return "\n\n".join(out)

def analysis_prompt(drill, lessons, mem_folder=None):
    mem = memory.load(mem_folder)
    related, tags = related_block(drill, mem)
    return (f"PUZZLE DRILL REVIEW: you lost game {drill['game']}. From the turning point (move {drill['move']}, {drill['phase']}, you were "
            f"at {drill['win']} win% as {drill['color']}; you had played {drill['played']}, the engine preferred {drill['best']}) you replayed "
            f"the game as a puzzle, move by move.\nPosition at the start: {drill['fen']}\n"
            f"Result: {drill.get('result') or '*'} ({drill.get('ended') or 'in progress'}); {puzzle.progress_line(drill)}, "
            f"{drill['first_try_correct']} accepted on the first try, claims {drill['claims_verified']} verified / {drill['claims_refuted']} refuted.\n\n"
            "THE VERIFIED LESSONS: the positions where your move or your reasoning was wrong, with the refutation, the engine's "
            "moves and the claims that code verified. Only these may go into memory.\n\n" + lessons_block(lessons) + "\n\n"
            "MEMORY ENTRIES THAT ALREADY COVER THIS KIND OF POSITION (* = added by this drill):\n" + related + "\n\n"
            "Write your drill analysis, each part short:\n"
            "<my_mistake>which moves or reasons went wrong and what I believed when I chose them</my_mistake>\n"
            "<opponent_good_move>what the opponent did well and what the idea was</opponent_good_move>\n"
            "<what_i_should_play>the moves and plan for this position, with reasons (concrete moves are fine here)</what_i_should_play>\n"
            "<general_fix>how to play this KIND of position, as an idea that applies to other games: no moves, no move numbers, "
            "no squares</general_fix>\n"
            "<changed_since_last_attempt>what I will do differently next time</changed_since_last_attempt>\n"
            "Then, optionally, " + (f"up to {MAX_CHANGES}" if MAX_CHANGES is not None else "as many")
            + " memory changes as the verified lessons carry, as a YAML list "
            "between <knowledge> and </knowledge>.\n" + KNOWLEDGE_RULES + "\nUse exactly this format:\n" + KNOWLEDGE_FORMAT.format(
                classes=", ".join(c for c in mem.get("classes") or {} if c != "Concept"), causes=", ".join(learn.ROOT_CAUSES),
                fen=lessons[0]["fen"] if lessons else drill["fen"], move=lessons[0]["move_number"] if lessons else drill["move"],
                here=", ".join(tags) or "(none)", tags=", ".join(features.TAGS))
            + ("\n" + triggers.prompt_rules([l["fen"] for l in lessons]) if triggers.ENABLED else ""))

KNOWLEDGE_RULES = """RULES FOR MEMORY CHANGES
1. Look at the entries above first. If one already covers the idea, change THAT entry: add_example (the position and
   what happened), or reword it and say why. An entry marked * is this drill's own and may be reworded freely, so
   correct your earlier rule instead of writing a second one that overlaps or contradicts it.
2. Add a new entry only for an idea none of the entries covers, and only from a lesson above.
3. STORE THE IDEA, NOT THE MOVE ORDER. Describe the pattern so it applies in other games, for example "when a break
   opens a line on an x-rayed queen, follow up with a forcing capture by the masking piece". The fields applies_when,
   how_to_use, goal, steps, check, on_fail, exploit and defend contain no moves (Nf5, exd6, O-O), no move numbers
   ("at move 14", "14.Nxc6", "...Qb6+") and no squares; such an entry is rejected.
4. The concrete moves of this game go ONLY into an example: its fen is the lesson's position, and its note gives the
   verified reason and the claim result (moves are allowed in the note).
5. Every new entry needs an index: tags_required lists the tags that are true where it applies, so it is retrieved
   only there. An entry without an index, or with class Concept, is rejected."""

KNOWLEDGE_FORMAT = """<knowledge>
- op: add_example              # preferred: attach a lesson's position to an EXISTING entry; example is a mapping
  item: D1
  root_cause: plan_wrong       # one of: {causes}
  id: O03                      # the existing entry's id, from the entries shown above
  example: {{move: {move}, fen: "{fen}", side: mine, note: the verified reason and the claim result in one or two sentences}}
- op: reword                   # an entry marked * above, or one that has already failed 2+ times
  item: D1
  root_cause: plan_execution
  id: P05
  reason: which lesson showed the old wording was wrong, in one sentence
  fields: {{how_to_use: the idea in general words}}
- op: add                      # only for an idea no entry covers; the fields go UNDER entry:, and entry needs a class
  item: D1
  root_cause: pattern_missed
  entry:
    class: Plan                # one of: {classes}
    name: short name
    phase: [middlegame]        # a non-empty list from: opening, middlegame, endgame
    applies_when: the kind of position, as an idea - no moves, move numbers or squares
    how_to_use: what to do and what NOT to do, as an idea - no moves, move numbers or squares
    index:                     # required. Tags true in the drill position: {here}
      tags_required: [pawn_storm_toward_my_king]   # at least one; the entry is retrieved only where one of them is true
      tags_boost: [king_exposed]                   # optional extras
      # only these tags exist: {tags}
    # Plan entries may add goal, steps (a list) and abandon_if. A Pattern entry (Pin, BackRank, DoubleAttack, ...)
    # needs how_to_use as a mapping: {{exploit: ..., defend: ...}}
</knowledge>
side is mine or theirs. Leave the block out if no change is worth it."""

def learning_problems(found, changes, lessons):
    """What code can check about the learning answer before it touches memory."""
    problems = []
    if changes is None:
        return ["the <knowledge> block is not a YAML list"]
    order = memory.move_order(found.get("general_fix")) + sorted(set(memory.SQUARE.findall(found.get("general_fix") or "")))
    if order:
        problems.append(f"general_fix names concrete moves or squares ({', '.join(order)}); write the idea so it applies to other games")
    hard = [l for l in lessons if l.get("how") in ("revealed", "found on try 3")]   # a reveal, or both hints
    if hard and not any(isinstance(c, dict) and c.get("op") in ("add", "reword") for c in changes):
        problems.append(f"{len(hard)} lesson(s) needed a reveal or both hints: such a lesson must leave a rule-level change (an add, or a "
                        "reword of the entry that covers it) that states the idea in general words - an example alone is never shown "
                        "in the recall test of its own position")
    fens = {l["fen"] for l in lessons}
    for c in changes:
        if isinstance(c, dict) and c.get("op") == "add_example":
            ex = c.get("example") if isinstance(c.get("example"), dict) else {}
            if ex.get("fen") not in fens:
                problems.append(f"add_example {c.get('id')}: the example's fen must be the position of one of the lessons")
            if not str(ex.get("note") or "").strip():
                problems.append(f"add_example {c.get('id')}: the example needs a note with the verified reason and claim result")
    return problems

def lesson_tags(entry, lessons):
    """The tag lists of the lesson positions an entry covers, for learn.fit_index: the lessons stored as its examples;
    without one, the lesson whose position shares the most tags with the index the entry was given."""
    tags = {}
    for l in lessons:
        board = chess.Board(l["fen"])
        tags.setdefault(" ".join(l["fen"].split()[:4]), features.tags(board, board.turn))
    own = [" ".join(ex["fen"].split()[:4]) for ex in entry.get("examples") or [] if isinstance(ex, dict) and ex.get("fen")]
    if any(f in tags for f in own):
        return [tags[f] for f in dict.fromkeys(own) if f in tags]
    index = entry.get("index") if isinstance(entry.get("index"), dict) else {}
    want = set((index.get("tags_required") or []) + (index.get("tags_boost") or []))
    return [max(tags.values(), key=lambda t: len(want & set(t)))] if tags else []

def learn_from_puzzle(drill, lessons, mem_folder=None):
    """The one learning call after a puzzle: the drill analysis, and its knowledge changes from the verified lessons
    (re-asked once if they break the contract). Nothing is written when there is no verified lesson."""
    if not lessons:
        match.log(f"drill {drill['game']}/{drill['move']}: no verified lesson, nothing to learn")
        return None
    is_set, everything = drill.get("format") == "set", lessons
    if is_set:   # a set drill stores 1-2 lessons; the other positions that needed help become examples of the first
        lessons = pick_lessons(lessons)
    prompt = analysis_prompt(drill, lessons, mem_folder)
    if is_set:
        prompt = prompt.replace("you replayed the game as a puzzle, move by move", "you worked the turning point and positions with the same idea as puzzles")
        prompt += STORED_RULES.format(n=len(lessons), items=", ".join(f"LESSON {k} = item D{k}" for k in range(1, len(lessons) + 1)))
    stored = {}
    found, changes, problems = {}, None, []
    for tries in (1, 2):
        reply = match.ask_claude(prompt, timeout=TIMEOUT)
        match.log_file(reply)
        found, changes = parse_analysis(reply)
        problems = learning_problems(found, changes, lessons)
        if is_set and not problems:
            stored = parse_stored(reply)
            problems = stored_problems(stored, changes, lessons)
        room = MAX_CHANGES if MAX_CHANGES is not None else float("inf")
        if not problems and len([c for c in changes if c.get("op") in learn.CONTENT_OPS]) > room:
            problems = [f"too many knowledge changes (at most {room})"]
        if not problems:
            mem = memory.load(mem_folder)
            new, lines, problems = learn.apply_changes(mem, dict(items=[], changes=changes), {f"D{k}": {} for k in range(1, len(lessons) + 1)}, drill["game"],
                                                       reword_free=own_ids(drill, mem),   # it may reword what it added
                                                       covers=lambda c, entry: lesson_tags(entry, lessons), trigger_retry=tries == 1)
        if not problems:
            break
        match.log(f"[!] drill learning answer {tries} rejected:\n  - " + "\n  - ".join(problems))
        prompt += "\n\nYour answer was rejected:\n- " + "\n- ".join(problems) + "\nSend the analysis again."
    drill["analyses"].append(dict(round=drill.get("round", 1), lessons=len(lessons), accepted=not problems, **found))
    if not problems and changes:
        if is_set:
            drill["stored_lessons"], linked = store_lessons(drill, lessons, stored, changes, mem, new)
            lines = lines + linked + link_others(drill, everything, lessons, new)
            examples.enrich(new)
        added = [e["id"] for e in memory.entries(new) if e["id"] not in {x["id"] for x in memory.entries(mem)}]
        ids = added + [c["id"] for c in changes if c.get("id")]
        for x in ids:   # new drill knowledge starts at low confidence until a win transfers
            if c := memory.find(new, x):
                c["stats"]["confidence"] = min(c["stats"]["confidence"], LOW_CONFIDENCE)
        memory.save(new, mem_folder, change=f"drill {drill['game']}/{drill['move']} attempt {drill.get('round', 1)}: " + "; ".join(lines))
        drill["changes"] += [dict(attempt=drill.get("round", 1), id=x, op="add" if x in added else "change") for x in dict.fromkeys(ids)]
        match.log("drill learning: " + "; ".join(lines))
    return found

# --- confidence and the queue ---------------------------------------------------------------------------------------

def mark_lessons(mem_folder=None):
    """Lessons stored before the examples carried the mark: set lesson on the example of every stored lesson (the drill
    records say which entry and position), so retrieval gives the entry its reserved place there. Returns the ids marked."""
    mem, marked = memory.load(mem_folder), []
    for path in sorted(glob.glob(os.path.join(folder(), "drill_*.yaml"))):
        drill = yaml.safe_load(open(path, encoding="utf-8")) or {}
        for s in drill.get("stored_lessons") or []:
            e = memory.find(mem, s.get("entry"))
            for ex in (e or {}).get("examples") or []:
                if isinstance(ex, dict) and ex.get("fen") and s.get("fen") and examples.same_position(ex["fen"], s["fen"]) and not ex.get("lesson"):
                    ex["lesson"] = True
                    marked.append(e["id"])
    if marked:
        memory.save(mem, mem_folder, change="drill lessons marked on their stored positions: " + ", ".join(sorted(set(marked))))
        match.log("drill lessons marked on their stored positions: " + ", ".join(sorted(set(marked))))
    return marked

def set_confidence(drill, value, mem_folder=None):
    mem = memory.load(mem_folder)
    for c in drill["changes"]:
        if e := memory.find(mem, c["id"]):
            e["stats"]["confidence"] = value
    memory.save(mem, mem_folder, change=f"drill {drill['game']}/{drill['move']}: confidence {value} for "
                                        + ", ".join(c["id"] for c in drill["changes"]))

def queue_path():
    return os.path.join(folder(), "queue.yaml")

def load_queue():
    return (yaml.safe_load(open(queue_path(), encoding="utf-8")) or []) if os.path.exists(queue_path()) else []

def save_queue(queue):
    os.makedirs(folder(), exist_ok=True)
    with open(queue_path(), "w", encoding="utf-8") as f:
        yaml.safe_dump(queue, f, sort_keys=False)

def enqueue(drill, after_game, why, from_game=None):
    queue = [q for q in load_queue() if q["drill"] != os.path.basename(drill_path(drill))]
    queue.append(dict(drill=os.path.basename(drill_path(drill)), retry_after_game=after_game, why=why, from_game=from_game))
    save_queue(queue)

def retries(drill):   # how often the drill has been run again after its first round
    return drill.get("round", 1) - 1

def requeue_or_park(drill, why):
    """A drill that was not learned: back on the queue, due RETRY_AFTER_GAMES after the game it just ran in (not after
    its original game, which would make it due again at every later game) - or parked once it has had MAX_RETRIES."""
    ran_in = current_game if current_game is not None else drill["game"]
    if retries(drill) >= MAX_RETRIES:
        drill["parked"] = f"parked after {retries(drill)} retries ({why})"
        save_queue([q for q in load_queue() if q["drill"] != os.path.basename(drill_path(drill))])
        match.log(f"drill {drill['game']}/{drill['move']}: {drill['parked']} - it stays in the record and is not run again")
    else:
        enqueue(drill, ran_in + RETRY_AFTER_GAMES, why, from_game=ran_in)

def fix_queue(last_game):
    """Queue entries written before the due game was counted from the game a drill last ran in: a drill already retried
    is due RETRY_AFTER_GAMES after last_game (the last finished game), and one with MAX_RETRIES behind it is parked.
    Returns the log lines."""
    lines, keep = [], []
    for q in load_queue():
        path = os.path.join(folder(), q["drill"])
        drill = yaml.safe_load(open(path, encoding="utf-8")) if os.path.exists(path) else None
        if drill is None or q.get("from_game") is not None or retries(drill) == 0 or drill.get("status") not in FINISHED:
            keep.append(q)   # a first failure (its due game was right), a new-style entry, or a round stopped halfway
        elif retries(drill) >= MAX_RETRIES:
            drill["parked"] = f"parked after {retries(drill)} retries ({q.get('why')})"
            with open(path, "w", encoding="utf-8") as f:
                yaml.safe_dump(drill, f, sort_keys=False, allow_unicode=True, width=110)
            lines.append(f"drill {drill['game']}/{drill['move']}: {drill['parked']}")
        else:
            keep.append(dict(q, retry_after_game=last_game + RETRY_AFTER_GAMES, from_game=last_game))
            lines.append(f"drill {drill['game']}/{drill['move']}: due game {q['retry_after_game']} -> {last_game + RETRY_AFTER_GAMES} "
                         f"(retried {retries(drill)} time(s); counted from game {last_game})")
    if lines:
        save_queue(keep)
    return lines

def due(game_i):   # queued drills whose retry game has come
    return [q for q in load_queue() if q["retry_after_game"] <= game_i]

# --- one drill ------------------------------------------------------------------------------------------------------

def puzzle_files(drill):   # what a round of the puzzle leaves in games/drills/ (the jsonl keeps every round)
    name = puzzle.label(drill)
    return [os.path.join(folder(), f) for f in (f"game_{name}.pgn", f"state_{name}.yaml")]

def new_round(drill):   # a queued drill is played again as a fresh puzzle from the same turning point
    drill.setdefault("rounds", []).append(dict(round=drill.get("round", 1), status=drill["status"], result=drill.get("result"),
                                               ended=drill.get("ended"), **{k: drill.get(k) for k in COUNTERS}))
    drill["rounds"][-1]["transfer"] = [{k: v for k, v in c.items() if k != "positions"} for c in drill.get("transfer") or []
                                       if isinstance(c, dict) and "cycle" in c]
    drill.update(round=drill.get("round", 1) + 1, result=None, ended=None, learned=False, gated=False, transfer=[], format=FORMAT,
                 positions=None, retests=[], stored_lessons=[], **blank_counters())   # every new round is a set drill
    for path in puzzle_files(drill):
        if os.path.exists(path):
            os.remove(path)

def log_lessons(drill, lessons):   # every lesson goes to the puzzle file with whether it may be saved
    for l in lessons:
        with open(os.path.join(folder(), f"puzzle_{drill['game']}_{drill['move']}.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(dict(kind="lesson", round=drill.get("round", 1), saved=l["verified"], **l)) + "\n")

def run(game_i, summary=None, rows=None, mem_folder=None, existing=None, analyst=None, gate_only=False):
    """Drill the turning point of lost game game_i as a puzzle (or continue / retry an existing drill dict), learn from
    its verified lessons, then run the transfer gate. Returns the drill dict. gate_only: a drill that finished before
    it was tested gets its test now, without replaying the puzzle. rows is accepted for older callers and not used."""
    drill = existing or new_drill(game_i, summary)
    if drill is None:
        return None
    if existing is None and os.path.exists(drill_path(drill)):   # a drill stopped halfway continues from its files
        drill = yaml.safe_load(open(drill_path(drill), encoding="utf-8"))
    old_format = drill.get("format") not in FORMATS
    drill = converted(drill)
    if drill["status"] in FINISHED and not old_format:
        if existing is None and not (gate_only and not drill.get("gated")):
            return drill
        if existing is not None:
            new_round(drill)   # from the retry queue: a fresh puzzle, then the test again
    drill["status"] = "open"
    save(drill)
    games, color, here = match.GAMES_DIR, match.CLAUDE_COLOR, folder()
    stop_file = match.games_file("STOP")   # games/STOP, also while GAMES_DIR points at the drills folder
    should_stop = lambda: os.path.exists(stop_file)
    match.claude_log = open(os.path.join(games, f"drill_{drill['game']}_{drill['move']}.log"), "a", encoding="utf-8")
    own_analyst = analyst is None
    def on_step(d=drill):   # also called from inside the puzzle, where match.GAMES_DIR is the drills folder
        inside, match.GAMES_DIR = match.GAMES_DIR, games
        try:
            save(d)
            if progress:
                progress(d)
        finally:
            match.GAMES_DIR = inside
    try:
        if drill.get("result") is None or not drill.get("gated"):
            analyst = analyst or puzzle.Analyst()
        if drill.get("result") is None:   # the puzzle itself (skipped when only the learning or the test was left)
            try:
                match.GAMES_DIR = here
                match.CLAUDE_COLOR = chess.WHITE if drill["color"] == "white" else chess.BLACK
                if drill["format"] == "set":
                    if not drill.get("positions"):
                        drill["positions"] = same_idea(drill, games, here)
                        on_step()
                    result, why = puzzle.play_set(drill, analyst, should_stop=should_stop, on_step=on_step)
                else:
                    result, why = puzzle.play(drill, analyst, should_stop=should_stop, on_step=on_step)
                drill.update(puzzle.tally(puzzle.load_rows(drill)))
                outcome = match.outcome(result) if result != "*" else "unfinished"
            finally:
                match.GAMES_DIR, match.CLAUDE_COLOR = games, color
            drill.update(result=result, ended=dict(win="won", loss="lost", draw="drawn").get(outcome)
                         or (f"{len(drill['positions'])} positions worked" if why == "set" else
                             f"{puzzle.MAX_CORRECT_MOVES} correct moves found" if why == "cap" else f"{puzzle.MAX_STEPS} puzzle steps reached"),
                         outcome=outcome)
            save(drill)
            match.log(f"drill {drill['game']}/{drill['move']}: {drill['outcome']} - {puzzle.progress_line(drill)}")
            if outcome == "win":
                won = os.path.join(here, f"game_{puzzle.label(drill)}.pgn")
                if os.path.exists(won):
                    shutil.copyfile(won, os.path.join(here, f"best_drill_{drill['game']}_{drill['move']}.pgn"))
        if not drill.get("learned"):   # one learning call, from the verified lessons only
            match.GAMES_DIR = here
            try:
                found = puzzle.lessons(puzzle.load_rows(drill))
            finally:
                match.GAMES_DIR = games
            log_lessons(drill, found)
            learn_from_puzzle(drill, [l for l in found if l["verified"]], mem_folder)
            drill["lessons"] = dict(verified=sum(l["verified"] for l in found), not_saved=sum(not l["verified"] for l in found))
            drill["learned"] = True
            save(drill)
        if not drill.get("gated"):     # the transfer gate: every drill ends with a test of what it taught
            is_set = drill["format"] == "set"
            passed = transfer.gate(drill, analyst, games, here, mem_folder, save=on_step, should_stop=should_stop,
                                   **(dict(max_cycles=1, drill_last=True) if is_set else {}))
            drill["gated"] = True
            cycles = drill["transfer"]
            drill["test_scores"] = dict(first=cycles[0]["score"] if cycles else None, final=cycles[-1]["score"] if cycles else None,
                                        tests=len(cycles))
            if is_set:   # the immediate result is recorded; learned is decided by the delayed retests (run_retests)
                ran_in = current_game if current_game is not None else drill["game"]
                drill["status"] = "tested"
                drill["immediate"] = dict(passed=bool(passed), score=cycles[-1]["score"] if cycles else None,
                                          by_distance=cycles[-1].get("by_distance") if cycles else None)
                drill["retests"] = [dict(after=n, due_game=ran_in + n, done=False) for n in transfer.RETEST_AFTER]
                save_queue([q for q in load_queue() if q["drill"] != os.path.basename(drill_path(drill))])
                match.log(f"drill {drill['game']}/{drill['move']}: immediate test {'passed' if passed else 'failed'}; retests due after games "
                          + ", ".join(str(t["due_game"]) for t in drill["retests"]))
            elif passed:   # learned: its entries count as learned knowledge, and it leaves the retry queue
                drill["status"] = "learned"
                set_confidence(drill, LEARNED_CONFIDENCE, mem_folder)
                save_queue([q for q in load_queue() if q["drill"] != os.path.basename(drill_path(drill))])
            else:        # stays at low confidence; drilled again later
                drill["status"] = "not learned"
                requeue_or_park(drill, f"not learned: {' -> '.join(str(c['passed']) + '/' + str(c['tested']) for c in cycles) or 'no test positions'}")
            match.log(f"drill {drill['game']}/{drill['move']}: {drill['status']} ({transfer.progress_line(drill) or 'no test positions'})")
            for line in tuning.note_drill_score(drill["test_scores"]["first"], f"{drill['game']}/{drill['move']}", mem_folder):
                match.log(f"tuning: {line}")   # a tuning change that made the next drills worse is taken back
        elif drill["status"] == "open":   # everything was done already
            drill["status"] = "learned" if (drill.get("transfer") or [{}])[-1].get("passed_gate") else "not learned"
        save(drill)
        examples.backfill(mem_folder, games)   # the examples this drill added get their position data and teaching fields
        if not os.path.exists(assess.path(drill, games)):   # the assessor: did the learning transfer, why not, what to change
            assess.run(drill, games, mem_folder)
            on_step()
        save(drill)
        return drill
    finally:
        match.claude_log.close()
        if own_analyst and analyst is not None:
            analyst.close()

def assess_pending(mem_folder=None):
    """Drills whose gate ended before the assessor existed (or stopped before it ran) are assessed from their stored
    records. Nothing is replayed or re-tested. Returns the drills assessed."""
    done = []
    for path in sorted(glob.glob(os.path.join(folder(), "drill_*.yaml"))):
        if path.endswith("_old.yaml"):
            continue
        drill = yaml.safe_load(open(path, encoding="utf-8"))
        if drill.get("format") in FORMATS and drill.get("gated") and drill.get("status") in FINISHED and not os.path.exists(assess.path(drill)):
            match.claude_log = open(match.games_file(f"drill_{drill['game']}_{drill['move']}.log"), "a", encoding="utf-8")
            try:
                assess.run(drill, match.GAMES_DIR, mem_folder)
            finally:
                match.claude_log.close()
            save(drill)
            if progress:
                progress(drill)
            done.append(drill)
    return done

def gate_pending(mem_folder=None, analyst=None):
    """Puzzle drills that finished (and learned) without a transfer test - from before the gate existed, or stopped in
    the middle of their test - get it now. Returns the drills tested."""
    done = []
    for path in sorted(glob.glob(os.path.join(folder(), "drill_*.yaml"))):
        if path.endswith("_old.yaml"):
            continue
        drill = yaml.safe_load(open(path, encoding="utf-8"))
        if drill.get("format") in FORMATS and drill.get("result") is not None and drill.get("learned") and not drill.get("gated"):
            match.log(f"drill {drill['game']}/{drill['move']} has not been tested yet: running its transfer test")
            done.append(run(drill["game"], mem_folder=mem_folder, analyst=analyst, gate_only=True,
                            summary=dict(turning_point=dict(move_number=drill["move"], fen=drill["fen"], phase=drill["phase"],
                                                            win_before=drill["win"], san=drill["played"], best_san=drill["best"]))))
    return done

def run_retests(game_i, mem_folder=None, analyst=None):
    """The delayed retests that are due at game_i: a set drill's own positions again, RETEST_AFTER games after the
    drill, as a small test without hints. A drill is LEARNED when it passes a delayed retest (its entries' confidence
    is raised); the later retest is still run and recorded. Failing the last one = not learned (retry queue, as
    before). Returns the drills retested."""
    global current_game
    done = []
    games, here = match.GAMES_DIR, folder()
    stop_file = match.games_file("STOP")
    should_stop = lambda: os.path.exists(stop_file)
    own_analyst = analyst is None
    mark_lessons(mem_folder)
    try:
        for path in sorted(glob.glob(os.path.join(here, "drill_*.yaml"))):
            if path.endswith("_old.yaml"):
                continue
            drill = yaml.safe_load(open(path, encoding="utf-8"))
            pending = [t for t in drill.get("retests") or [] if not t.get("done") and t["due_game"] <= game_i]
            if drill.get("format") != "set" or not drill.get("gated") or drill.get("parked") or not pending:
                continue
            analyst = analyst or puzzle.Analyst()
            match.claude_log = open(os.path.join(games, f"drill_{drill['game']}_{drill['move']}.log"), "a", encoding="utf-8")
            def on_step(d=drill):
                inside, match.GAMES_DIR = match.GAMES_DIR, games
                try:
                    save(d)
                    if progress:
                        progress(d)
                finally:
                    match.GAMES_DIR = inside
            try:
                current_game = game_i
                for t in pending:
                    last = t is drill["retests"][-1]
                    result = transfer.retest(drill, t["after"], analyst, here, mem_folder, save=on_step, should_stop=should_stop, last=last)
                    empty = bool(result.get("not_counted"))   # no position counted: neither a pass nor a fail (passed = None)
                    t.update(done=True, game=game_i, passed=None if empty else result["passed_gate"],
                             score="not counted" if empty else f"{result['passed']}/{result['tested']}",
                             causes=result["causes"], veto_fired=result.get("veto_fired", 0))
                    decided = [x for x in drill["retests"] if x.get("done") and x.get("passed") is not None]
                    if empty and not (last and decided):   # the earlier retests decide if this was the last one; with none, nothing is decided
                        pass
                    elif result["passed_gate"] and drill["status"] != "learned":
                        drill["status"] = "learned"
                        drill["learned_after"] = t["after"]
                        set_confidence(drill, LEARNED_CONFIDENCE, mem_folder)
                    elif last and drill["status"] != "learned":
                        drill["status"] = "not learned"
                        requeue_or_park(drill, "not learned: failed the delayed retests " + ", ".join(str(x.get("score")) for x in drill["retests"]))
                    match.log(f"drill {drill['game']}/{drill['move']}: retest +{t['after']} {t['score']} "
                              f"{'not counted' if t['passed'] is None else 'passed' if t['passed'] else 'failed'} - {drill['status']}")
                    save(drill)
                examples.backfill(mem_folder, games)
                done.append(drill)
            finally:
                current_game = None
                match.claude_log.close()
    finally:
        if own_analyst and analyst is not None:
            analyst.close()
    return done

def run_due(game_i, mem_folder=None, analyst=None):   # retry the queued drills whose time has come
    global current_game
    done = []
    for q in due(game_i):
        current_game = game_i
        drill = yaml.safe_load(open(os.path.join(folder(), q["drill"]), encoding="utf-8"))
        save_queue([x for x in load_queue() if x["drill"] != q["drill"]])
        try:
            done.append(run(drill["game"], existing=drill, mem_folder=mem_folder, analyst=analyst))
        except BaseException:   # stopped halfway (games/STOP, Ctrl+C, a crash): back on the queue, to continue this round
            save_queue([x for x in load_queue() if x["drill"] != q["drill"]] + [q])
            raise
        finally:
            current_game = None
    return done
