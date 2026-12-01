"""Claude's chess knowledge: knowledge/memory.yaml, a class tree plus entries.
This module loads it, fills in defaults, checks the contract (and fails loudly), flattens inheritance and saves it."""
import copy, datetime, os, re, shutil
import yaml

KNOWLEDGE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "knowledge")   # experiment.py points this elsewhere
PHASES = ("opening", "middlegame", "endgame")
SECTIONS = ("invariants", "opportunities", "opening", "middlegame", "endgame")   # the sections that hold entries
MAX_DEPTH = 4                    # Concept -> Pattern -> DoubleAttack -> KnightFork
INDEX_KEYS = ("tags_required", "tags_boost", "imbalance_profile", "move_prefix", "material_signature")
IMBALANCES = ("king_safety", "material", "pawn_structure", "piece_activity", "space", "open_lines", "passed_pawns", "initiative")
SQUARE = re.compile(r"(?<![a-zA-Z])[a-h][1-8](?![0-9])")   # e4 (only allowed in examples)
# An entry is an IDEA, not a move order: its rule fields name no moves and no move numbers (those belong in examples).
EXAMPLE_KEYS = {"game", "move", "fen", "side", "note",                                   # what Claude writes
                "mover", "phase", "tags", "material", "pawns",                              # the position, computed by examples.py
                "played", "played_win", "punishment", "right", "right_win", "reason",
                "lesson"}   # lesson: True = a drill lesson was stored with this position (drills.store_lessons)       # the teaching fields, from the run's files
RULE_FIELDS = ("applies_when", "how_to_use", "goal", "steps", "check", "on_fail", "exploit", "defend")
SAN_MOVE = re.compile(r"(?<![A-Za-z0-9])(?:[KQRBN][a-h]?[1-8]?x?[a-h][1-8]|[a-h]x[a-h][1-8](?:=[QRBN])?|[a-h][18]=[QRBN]|O-O(?:-O)?|0-0(?:-0)?)"
                      r"[+#]?(?![A-Za-z0-9])")                                    # Nf5, Bxc6+, exd6, e8=Q, O-O
MOVE_NUMBER = re.compile(r"\bmoves?\s+\d+\b|\b\d{1,3}\.(?:\.\.)?\s?(?=[KQRBNa-hO0])(?:[KQRBN]?[a-h]?x?[a-h][1-8]|O-O|0-0)"
                         r"|\.\.\.\s?(?:[KQRBN]?[a-h]?x?[a-h][1-8]|O-O|0-0)", re.I)   # "at move 14", "14.Nxc6", "...Qb6+"

def move_order(value):   # the concrete moves and move numbers found in a rule field's text ([] = it is an idea)
    s = text(value)
    return sorted(set(m.group(0).strip() for rx in (SAN_MOVE, MOVE_NUMBER) for m in rx.finditer(s)))

class KnowledgeError(ValueError):
    """memory.yaml does not meet the contract."""

def path(folder=None):
    return os.path.join(folder or KNOWLEDGE_DIR, "memory.yaml")

def default_stats():
    return dict(mine=dict(used=0, missed_chance=0), theirs=dict(defended=0, suffered=0), retrieved=0, cited=0,
                helped=0, retrieval_misses=0, confidence=0.5)

def entries(memory):   # every entry of every section, in file order
    return [e for s in SECTIONS for e in memory.get(s) or []]

def find(memory, entry_id):
    return next((e for e in entries(memory) if e.get("id") == entry_id), None)

def chain(classes, name):   # [name, parent, ..., "Concept"]; raises on unknown classes and cycles
    found = []
    while name is not None:
        if name in found:
            raise KnowledgeError(f"class cycle: {' -> '.join(found + [name])}")
        if name not in classes:
            raise KnowledgeError(f"unknown class {name!r}" + (f" (parent of {found[-1]})" if found else ""))
        found.append(name)
        name = classes[name].get("parent")
    return found

def safe_chain(classes, name):   # chain() for checks that must report problems, not raise ([] if broken)
    try:
        return chain(classes, name)
    except KnowledgeError:
        return []

def text(value):   # all the text of a field (str, list or dict) joined, for the square check
    if isinstance(value, dict):
        return " ".join(text(v) for v in value.values())
    if isinstance(value, list):
        return " ".join(text(v) for v in value)
    return str(value or "")

def normalize(memory):   # fill defaults: stats, examples, index keys
    for e in entries(memory):
        stats = default_stats()
        for k, v in (e.get("stats") or {}).items():
            stats[k] = {**stats[k], **v} if isinstance(stats.get(k), dict) and isinstance(v, dict) else v
        e["stats"] = stats
        e.setdefault("examples", [])
        e.setdefault("index", {})
    return memory

def problems(memory):
    """Every way memory breaks the contract; [] = fine."""
    found = []
    for key in ("schema_version", "changelog", "classes", "imbalances") + SECTIONS:
        if key not in memory:
            found.append(f"missing section {key!r}")
    classes = memory.get("classes") or {}
    if "Concept" not in classes or classes["Concept"].get("parent") is not None:
        found.append("the class tree must have a root 'Concept' without a parent")
    for name in classes:
        try:
            if len(chain(classes, name)) > MAX_DEPTH:
                found.append(f"class {name} is more than {MAX_DEPTH} levels deep")
        except KnowledgeError as e:
            found.append(str(e))
    seen = set()
    for e in entries(memory):
        where = f"entry {e.get('id', '?')}"
        if not e.get("id"):
            found.append(f"an entry has no id: {text(e)[:60]!r}")
        elif e["id"] in seen:
            found.append(f"{where}: duplicate id")
        seen.add(e.get("id"))
        if e.get("class") not in classes:
            found.append(f"{where}: unknown class {e.get('class')!r}")
        if not isinstance(e.get("phase"), list) or not e["phase"] or any(p not in PHASES for p in e["phase"]):
            found.append(f"{where}: phase must be a non-empty list from {PHASES}")
        for field in ("applies_when", "how_to_use"):
            if not e.get(field):
                found.append(f"{where}: missing {field}")
        for field in RULE_FIELDS:
            if not e.get(field):
                continue
            if field in ("applies_when", "how_to_use") and SQUARE.search(text(e[field])):
                found.append(f"{where}: {field} names exact squares ({', '.join(sorted(set(SQUARE.findall(text(e[field])))))}); "
                             "describe the pattern, squares belong in examples")
            if move_order(e[field]):
                found.append(f"{where}: {field} names concrete moves or move numbers ({', '.join(move_order(e[field]))}); "
                             "store the idea so it applies in other games, and put this game's moves in an example (fen, note)")
        if e.get("class") in classes and "Pattern" in safe_chain(classes, e["class"]):
            how = e.get("how_to_use")
            if not isinstance(how, dict) or not how.get("exploit") or not how.get("defend"):
                found.append(f"{where}: a pattern's how_to_use needs both exploit and defend")
        index = e.get("index") or {}
        if not isinstance(index, dict) or set(index) - set(INDEX_KEYS):
            found.append(f"{where}: index keys must be from {INDEX_KEYS}")
        for dim in (index.get("imbalance_profile") or {}) if isinstance(index, dict) else {}:
            if dim not in IMBALANCES:
                found.append(f"{where}: unknown imbalance {dim!r}")
        for ex in e.get("examples") or []:
            if not isinstance(ex, dict) or set(ex) - EXAMPLE_KEYS:
                found.append(f"{where}: examples are {{game, move, fen, side, note}} (code adds the position and teaching fields)")
                break
    for name, cls in classes.items():   # class size limits (e.g. at most 8 invariants)
        limit = cls.get("max")
        if limit is not None:
            count = sum(1 for e in entries(memory) if e.get("class") in classes and name in safe_chain(classes, e["class"]))
            if count > limit:
                found.append(f"class {name} has {count} entries (max {limit})")
    for dim in IMBALANCES:
        if dim not in (memory.get("imbalances") or {}):
            found.append(f"imbalance {dim!r} has no definition")
    return found

def validate(memory):
    bad = problems(memory)
    if bad:
        raise KnowledgeError("memory.yaml breaks the contract:\n  - " + "\n  - ".join(bad))
    return memory

def load(folder=None):
    with open(path(folder), encoding="utf-8") as f:
        memory = yaml.safe_load(f)
    return validate(normalize(memory))

def repair(memory):
    """Entries written before an add's example was filed correctly carry a stray 'example' key and an empty examples
    list: move it into examples, with the game taken from the changelog line that added the entry. Returns the ids fixed."""
    fixed = []
    for e in entries(memory):
        stray = e.get("example")
        if "example" not in e:
            continue
        del e["example"]
        if isinstance(stray, dict):
            added = next((str(c.get("change", "")) for c in reversed(memory.get("changelog") or [])   # the latest: ids get reused
                          if re.search(rf"added {re.escape(str(e.get('id')))} \(", str(c.get("change", "")))), "")
            game = re.match(r"(?:drill (\d+)/|postmortem of game (\d+))", added)
            number = int(game.group(1) or game.group(2)) if game else None
            e.setdefault("examples", []).append(dict(stray, **({} if "game" in stray or number is None else {"game": number})))
        fixed.append(e.get("id"))
    return fixed

def save(memory, folder=None, change=None):   # validates first; adds a changelog line when change is given
    fixed = repair(memory)
    if fixed:
        memory.setdefault("changelog", []).append(dict(date=f"{datetime.date.today()}", schema_version=memory.get("schema_version"),
                                                     change=f"repair: moved a stray example into examples for {', '.join(fixed)}"))
    if change:
        memory.setdefault("changelog", []).append(dict(date=f"{datetime.date.today()}", schema_version=memory.get("schema_version"),
                                                     change=change))
    validate(memory)
    os.makedirs(folder or KNOWLEDGE_DIR, exist_ok=True)
    with open(path(folder), "w", encoding="utf-8") as f:
        yaml.safe_dump(memory, f, sort_keys=False, allow_unicode=True, width=110)

def snapshot(dest, folder=None):   # copy the whole knowledge folder (memory.yaml, retrieval.yaml)
    if os.path.exists(dest):
        shutil.rmtree(dest)
    shutil.copytree(folder or KNOWLEDGE_DIR, dest)
    return dest

def resolve(memory, entry):
    """The entry with every field it inherits: class defaults from Concept down to its own class, then the entry itself.
    Adds class_chain and priority. The move prompt only ever sees resolved leaves."""
    classes = memory["classes"]
    names = list(reversed(chain(classes, entry["class"])))
    merged = {}
    for name in names:
        merged.update(copy.deepcopy(classes[name].get("defaults") or {}))
    merged.update(copy.deepcopy(entry))
    merged["class_chain"] = names
    merged["priority"] = next((classes[n]["priority"] for n in reversed(names) if classes[n].get("priority")), "advise")
    merged.setdefault("name", entry["id"])
    merged["cost_tokens"] = estimate_tokens(render(merged))
    return merged

def leaves(memory, phase=None):   # every entry resolved, optionally only those for one phase
    return [resolve(memory, e) for e in entries(memory) if phase is None or phase in e["phase"]]

def estimate_tokens(s):   # 4 characters per token
    return max(1, len(s) // 4)

def render(e):   # how an entry looks in the move prompt (compact, no stats)
    how = e.get("how_to_use")
    if isinstance(how, dict):
        how = "; ".join(f"{k}: {text(v)}" for k, v in how.items())
    extra = ""
    for field in ("check", "on_fail", "goal", "abandon_if", "principle", "plan", "ideas"):
        if e.get(field):
            extra += f" {field}: {text(e[field])}."
    if e.get("moves"):
        extra += f" moves: {' '.join(e['moves'])}."
    return f"[{e['id']}] {e.get('name', e['id'])} ({e['class']}) - when: {text(e['applies_when'])} - do: {how}.{extra}"
