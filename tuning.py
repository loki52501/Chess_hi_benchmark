"""knowledge/tuning.yaml: the few values the transfer assessor may change (and nothing else). Code reads every one of
them through value(); every change is checked against fixed bounds, logged with the drill that caused it, and
reverted automatically if the next two drills' first transfer scores are lower than the two before it."""
import copy, datetime, os
import yaml
import memory

SAFETY_PROMPT = """SAFETY CHECK. You chose {move}. After it, the opponent has these forcing moves (found by code, no engine):
{forcing}
For each one, say what you play in reply and whether you lose material. If {move} loses material or allows a
decisive attack, change it. Answer with:
<check>one short line per forcing move: my reply, and whether I lose material</check>
<move>{move}, or a better move from the legal moves list</move>"""

DEFAULTS = dict(
    budgets=dict(opening=None, middlegame=None, endgame=None),   # tokens of retrieved entries per prompt; None = retrieval.yaml's value
    example_budget=320,            # tokens for the similar examples shown with a move prompt
    example_min_similarity=0.6,    # an example is shown only if its position is at least this similar (0..1)
    examples_shown=2,              # similar examples per prompt, at most
    core_slot=300,                 # tokens kept aside for the always-present general entries, outside the phase budget
    match_slots=2,                 # places in the prompt kept for entries learned from this position or whose required tags ALL match
    never_cited_factor=0.5,        # the score of an entry retrieved 8+ times and never cited is multiplied by this
    weights=dict(tags=None, vector=None, priority=None, confidence=None, novelty=None),   # retrieval scoring; None = retrieval.yaml's
    prompts=dict(safety_check=SAFETY_PROMPT),   # tunable prompt sections
)
BOUNDS = dict(budgets=(300, 2000), example_budget=(0, 600), example_min_similarity=(0.2, 0.95), examples_shown=(0, 3),
              core_slot=(0, 600), weights=(0.0, 5.0), match_slots=(0, 2), never_cited_factor=(0.1, 1.0))
PROMPT_NEEDS = dict(safety_check=("{move}", "{forcing}", "<move>", "<check>"))   # what a tunable prompt text must still contain
PROMPT_MAX_CHARS = 1500
WHOLE = ("budgets", "example_budget", "examples_shown", "core_slot", "match_slots")   # whole numbers
REVERT_AFTER = 2               # drills watched after a change (and before it, as the baseline)

def path(folder=None):
    return os.path.join(folder or memory.KNOWLEDGE_DIR, "tuning.yaml")

def load(folder=None):   # the stored values over the defaults; a missing file is just the defaults
    data = {}
    if os.path.exists(path(folder)):
        with open(path(folder), encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    values = copy.deepcopy(DEFAULTS)
    for key, default in DEFAULTS.items():
        if isinstance(default, dict):
            values[key].update({k: v for k, v in (data.get(key) or {}).items() if k in default})
        elif key in data:
            values[key] = data[key]
    values["changelog"] = list(data.get("changelog") or [])
    values["watch"] = list(data.get("watch") or [])
    return values

def save(values, folder=None):
    os.makedirs(folder or memory.KNOWLEDGE_DIR, exist_ok=True)
    with open(path(folder), "w", encoding="utf-8") as f:
        yaml.safe_dump(values, f, sort_keys=False, allow_unicode=True, width=110)

def value(key, sub=None, folder=None):   # value("example_budget"), value("budgets", "middlegame"), value("prompts", "safety_check")
    v = load(folder)[key]
    return v[sub] if sub is not None else v

def problem(key, sub, new):
    """Why a change is not allowed (None = fine). Only the keys in DEFAULTS exist; everything else is locked."""
    if key not in DEFAULTS:
        return f"{key!r} is not a tunable value (tunable: {', '.join(DEFAULTS)}); scoring, the gate, the judge, the picker and the control games are locked"
    if key == "prompts":
        if sub not in PROMPT_NEEDS:
            return f"prompt section {sub!r} is not tunable (tunable: {', '.join(PROMPT_NEEDS)})"
        if not isinstance(new, str) or not new.strip() or len(new) > PROMPT_MAX_CHARS:
            return f"the prompt text must be a string of at most {PROMPT_MAX_CHARS} characters"
        missing = [n for n in PROMPT_NEEDS[sub] if n not in new]
        return f"the prompt text must still contain {', '.join(missing)}" if missing else None
    if key == "budgets" and sub not in DEFAULTS["budgets"]:
        return "budgets needs a phase: opening, middlegame or endgame"
    if key == "weights" and sub not in DEFAULTS["weights"]:
        return "weights needs a name: " + ", ".join(DEFAULTS["weights"])
    if key not in ("budgets", "weights") and sub is not None:
        return f"{key} has no sub-key"
    lo, hi = BOUNDS[key]
    if isinstance(new, bool) or not isinstance(new, (int, float)) or not lo <= new <= hi:
        return f"{key} must be a number from {lo} to {hi}"
    if key in WHOLE and int(new) != new:
        return f"{key} must be a whole number"
    return None

def apply(key, sub, new, why, drill, baseline, folder=None):
    """Set one value (checked against the bounds), log it, and start watching the next drills. baseline: the first
    transfer scores of the drills before the change. Returns (ok, message)."""
    bad = problem(key, sub, new)
    if bad:
        return False, bad
    values = load(folder)
    old = values[key][sub] if sub is not None else values[key]
    if key in WHOLE:
        new = int(new)
    elif key != "prompts":
        new = float(new)
    if sub is not None:
        values[key][sub] = new
    else:
        values[key] = new
    name = f"{key}.{sub}" if sub is not None else key
    entry = dict(date=f"{datetime.date.today()}", drill=drill, key=name, old=old, new=new, why=why)
    values["changelog"].append(entry)
    values["watch"].append(dict(key=key, sub=sub, old=old, new=new, drill=drill, baseline=list(baseline)[-REVERT_AFTER:], after=[]))
    save(values, folder)
    return True, f"{name}: {short(old)} -> {short(new)}"

def short(v):
    return (v[:40] + "...") if isinstance(v, str) and len(v) > 43 else v

def note_drill_score(first_score, drill, folder=None):
    """Called with every drill's first transfer score. A watched change whose next REVERT_AFTER drills average lower than
    the REVERT_AFTER before it is reverted, and that is logged. Returns the log lines of any reverts."""
    values = load(folder)
    if not values["watch"] or first_score is None:
        return []
    lines, keep = [], []
    for w in values["watch"]:
        if w["drill"] == drill:   # the drill that caused the change does not judge it
            keep.append(w)
            continue
        w["after"].append(first_score)
        if len(w["after"]) < REVERT_AFTER:
            keep.append(w)
            continue
        mean = lambda xs: sum(xs) / len(xs)
        name = f"{w['key']}.{w['sub']}" if w["sub"] is not None else w["key"]
        if w["baseline"] and mean(w["after"]) < mean(w["baseline"]):
            current = values[w["key"]][w["sub"]] if w["sub"] is not None else values[w["key"]]
            if current == w["new"]:   # still the value this change set
                if w["sub"] is not None:
                    values[w["key"]][w["sub"]] = w["old"]
                else:
                    values[w["key"]] = w["old"]
            line = (f"reverted {name} to {short(w['old'])}: first transfer scores fell from {round(mean(w['baseline']), 3)} "
                    f"(before the change from drill {w['drill']}) to {round(mean(w['after']), 3)}")
            values["changelog"].append(dict(date=f"{datetime.date.today()}", drill=drill, key=name, old=w["new"], new=w["old"], why=line))
            lines.append(line)
        else:
            values["changelog"].append(dict(date=f"{datetime.date.today()}", drill=drill, key=name, old=w["new"], new=w["new"],
                                            why=f"kept: first transfer scores {w['baseline']} before, {w['after']} after"))
    values["watch"] = keep
    save(values, folder)
    return lines
