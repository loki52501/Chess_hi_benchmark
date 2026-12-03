"""Picks the few memory entries that matter for the current position, inside the phase's token budget.
Stage 1 filters, stage 2 scores, then entries are packed group by group in the phase's order."""
import functools, glob, os, re
import chess, chess.pgn
import yaml
import features, memory, neighbours, tuning

CORE = ("I01", "I08", "P144")  # the always-present general checks: they get the small core slot, not the phase budget.
                               # P144 is the user's principle (2026-11-30, worded by Claude): middlegame and endgame only
CORE_ALWAYS = True             # the core entries are in every prompt of their phases: a missing one is added outside the stage-1
                               # filter and outside the phase budget, and everything else keeps exactly the room it has without this
SOURCE_SIMILARITY = 0.8        # a stored example this close to the position (or the same position) makes its entry a source match
RARE_CAP = 20                  # a required tag counts at most this much in an entry's specificity (a tag true in 5% of positions)
ARCHIVES = ("games_skill10",)  # earlier runs next to games/: their positions count in the tag frequencies too
NEVER_CITED_AFTER = 8          # retrieved this often without one citation: the entry takes prompt space without being used

def tuned(policy, folder=None):
    """The policy with the values tuning.yaml overrides: budgets per phase and the scoring weights."""
    t = tuning.load(folder)
    out = dict(policy, budgets=dict(policy["budgets"]), weights=dict(policy["weights"]), core_slot=t["core_slot"],
               match_slots=t["match_slots"], never_cited_factor=t["never_cited_factor"])
    out["budgets"].update({k: v for k, v in t["budgets"].items() if v is not None})
    out["weights"].update({k: v for k, v in t["weights"].items() if v is not None})
    return out

def policy_path(folder=None):
    return os.path.join(folder or memory.KNOWLEDGE_DIR, "retrieval.yaml")

def load_policy(folder=None):
    with open(policy_path(folder), encoding="utf-8") as f:
        return yaml.safe_load(f)

def save_policy(policy, folder=None):
    with open(policy_path(folder), "w", encoding="utf-8") as f:
        yaml.safe_dump(policy, f, sort_keys=False, width=110)

def passes_filter(leaf, sig):
    """Stage 1: the phase matches, and at least one required tag is true (or the opening move prefix / endgame
    material signature matches). An entry with none of those in its index applies everywhere in its phases."""
    if sig["phase"] not in leaf["phase"]:
        return False
    index = leaf.get("index") or {}
    required, prefix, sigs = index.get("tags_required"), index.get("move_prefix"), index.get("material_signature")
    if not (required or prefix or sigs):
        return True
    if required and set(required) & set(sig["tags"]):
        return True
    if prefix and following(sig["move_prefix"], prefix):
        return True
    if sigs:
        a, b = sig["material_signature"].split("-")
        return sig["material_signature"] in sigs or f"{b}-{a}" in sigs
    return False

def following(played, line):   # the game so far is the start of the line (or the line is the start of the game)
    n = min(len(played), len(line))
    return n > 0 and played[:n] == line[:n]

def similarity(profile, hints):   # 0..1: how close the entry's imbalance profile is to the position's hints
    shared = [d for d in (profile or {}) if d in hints]
    if not shared:
        return 0.0
    return 1 - sum(abs(profile[d] - hints[d]) for d in shared) / (4 * len(shared))

def score(leaf, sig, policy):
    """Stage 2: tag overlap, imbalance similarity, class priority, confidence, novelty. Returns (score, matched tags)."""
    w, index, stats = policy["weights"], leaf.get("index") or {}, leaf["stats"]
    matched = sorted(set((index.get("tags_required") or []) + (index.get("tags_boost") or [])) & set(sig["tags"]))
    vector = similarity(index.get("imbalance_profile"), sig["imbalance_hints"]) if "vector" in policy["technique"] else 0.0
    near = (sig.get("neighbours") or {}).get(leaf["id"], 0.0)   # the entry of one of the nearest stored positions (neighbours.py)
    s = (neighbours.BONUS * near + w["tags"] * len(matched) + w["vector"] * vector + w["priority"] * policy["priority_values"].get(leaf["priority"], 0)
         + w["confidence"] * stats["confidence"] + w["novelty"] / (1 + stats["retrieved"]))
    if "archetype" in policy["technique"]:   # entries that mattered in this kind of position before (benchmark.py)
        import benchmark
        seen = (policy.get("archetypes") or {}).get(benchmark.archetype(sig), {}).get(leaf["id"], 0)
        s += w.get("archetype", 0) * min(1.0, seen / 3)
    if stats["retrieved"] >= NEVER_CITED_AFTER and not stats.get("cited") and leaf["id"] not in CORE:
        s *= policy.get("never_cited_factor", 1.0)   # shown often, never used: it gives way to entries that are
    return round(s, 3), matched

def trigger_value(leaf, sig):   # the entry's trigger_code here: True / False, or None without one (or without the position's facts)
    if not leaf.get("trigger_code") or sig.get("predicates") is None:
        return None
    import triggers
    return triggers.evaluate(leaf["trigger_code"], sig["predicates"])

def trigger_allows(leaf, sig):
    """An entry whose trigger_code is false here is left out of the ranking, so it takes no reserved place and no budget.
    Never the always-present general checks, and never at a position stored with the entry (its own example)."""
    import triggers
    if not triggers.ENABLED or leaf["id"] in CORE or trigger_value(leaf, sig) is not False:
        return True
    return source_match(leaf, sig) == "exact"

def trigger_values(leaves, sig):   # {id: value} for every stage-1 candidate that has a trigger_code (logged per move)
    return {l["id"]: trigger_value(l, sig) for l in leaves
            if l.get("trigger_code") and trigger_value(l, sig) is not None and (passes_filter(l, sig) or source_match(l, sig))}

def group(leaf, order):   # the first name in the phase's order that appears in the entry's class chain
    return next((name for name in order if name in leaf["class_chain"]), None)

def rank(leaves, sig, policy):   # [(score, leaf, matched)] for entries passing stage 1 (or learned from this position), best first
    scored = [(*score(l, sig, policy), l) for l in leaves
              if (passes_filter(l, sig) or source_match(l, sig) or l["id"] in (sig.get("neighbours") or {})) and trigger_allows(l, sig)]
    return [(s, l, m) for s, m, l in sorted(scored, key=lambda x: (-x[0], x[2]["id"]))]

def full_matches(ranked, sig, order=None):
    """Entries outside the core whose required tags are ALL true in this position, best score first: [(rank, leaf)].
    These are the entries written for exactly this kind of position (rank counts from 1 in the whole ranking)."""
    tags = set(sig.get("tags") or [])
    return [(k, leaf) for k, (s, leaf, m) in enumerate(ranked, 1)
            if leaf["id"] not in CORE and (leaf.get("index") or {}).get("tags_required")
            and set(leaf["index"]["tags_required"]) <= tags and (order is None or group(leaf, order))]

@functools.lru_cache(maxsize=256)
def described(fen):
    import examples   # here, not at the top: examples imports match
    return examples.describe(fen)

def source_match(leaf, sig):
    """Was this entry learned from this position? "exact" if one of its stored examples is this very position,
    "similar" if one is at least SOURCE_SIMILARITY like it (same phase and side to move), else False. Needs sig['fen']."""
    fen = sig.get("fen")
    if not fen or sig["phase"] not in leaf["phase"] or not leaf.get("examples"):
        return False
    import examples
    here, found = None, False
    for ex in leaf["examples"]:
        if not isinstance(ex, dict) or not ex.get("fen"):
            continue
        if examples.same_position(ex["fen"], fen):
            return "exact"
        if ex.get("tags") is None or not ex.get("pawns") or not ex.get("material"):
            continue
        here = here or described(fen)
        if (here and ex.get("phase") == here["phase"] and ex.get("mover") == here["mover"]
                and examples.likeness(here, ex) >= neighbours.threshold(SOURCE_SIMILARITY)):
            found = "similar"
    return found

def lesson_here(leaf, sig):
    """Was a drill lesson stored under this entry with this very position (an example marked lesson)? Needs sig['fen']."""
    fen = sig.get("fen")
    if not fen or sig["phase"] not in leaf["phase"]:
        return False
    import examples
    return any(isinstance(ex, dict) and ex.get("lesson") and ex.get("fen") and examples.same_position(ex["fen"], fen)
               for ex in leaf.get("examples") or [])

_frequency = {}

def tag_frequency(games_dir=None):
    """{'n': positions, 'counts': {tag: positions where it is true}} over every position (side to move) of the games
    played so far, in this run and the archived ones. Worked out again only when a game file is added."""
    import match
    games_dir = os.path.abspath(games_dir or match.GAMES_DIR)
    folders = [games_dir] + [os.path.join(os.path.dirname(games_dir), a) for a in ARCHIVES]
    files = sorted(f for d in folders for f in glob.glob(os.path.join(d, "game_*.pgn")) if re.search(r"game_\d+\.pgn$", f))
    key = (games_dir, len(files))
    if key not in _frequency:
        n, counts = 0, {}
        for f in files:
            try:
                with open(f, encoding="utf-8") as pgn:
                    game = chess.pgn.read_game(pgn)
            except (OSError, ValueError):
                game = None
            if game is None:
                continue
            board = game.board()
            for move in game.mainline_moves():
                n += 1
                for t in features.tags(board, board.turn):
                    counts[t] = counts.get(t, 0) + 1
                board.push(move)
        _frequency.clear()
        _frequency[key] = dict(n=n, counts=counts)
    return _frequency[key]

def frequency(tag, freq=None):   # the share of logged positions where the tag is true (smoothed: never 0 or 1)
    freq = freq or dict(n=0, counts={})
    return (freq["counts"].get(tag, 0) + 1) / (freq["n"] + 2)

def specificity(leaf, freq=None):   # high when the entry's required tags are rare: it was written for few positions
    return round(sum(min(RARE_CAP, 1 / frequency(t, freq)) for t in (leaf.get("index") or {}).get("tags_required") or []), 3)

def slot_candidates(ranked, sig, order=None, freq=None):
    """Who may take a reserved place, best first: [(rank, leaf)]. The candidates are the full tag matches and the
    entries learned from this position (source_match), and - with the nearest-neighbour lookup on - the entries of the
    nearest stored positions, nearest first, ahead of the plain tag matches. Preferred: the entry a drill lesson was stored under with this
    very position (lesson_here), then a source match, then the more specific required
    tags (rare tags count more; the general checks of class Invariant never take a place), then the LOWER confidence (still being learned), then the score."""
    full = {leaf["id"] for _, leaf in full_matches(ranked, sig, order)}
    found = []
    for k, (s, leaf, m) in enumerate(ranked, 1):
        if leaf["id"] in CORE or "Invariant" in leaf.get("class_chain", ()) or (order is not None and not group(leaf, order)):
            continue   # the general checks come first in every prompt anyway: the places are for lessons
        source = source_match(leaf, sig)
        near = (sig.get("neighbours") or {}).get(leaf["id"], 0.0) if neighbours.VARIANT != "bonus" else 0.0
        if leaf["id"] in full or source or near:
            if neighbours.VARIANT == "fill":   # tag matches Claude has cited before keep their place; a neighbour comes before the rest
                tier = 0 if leaf["id"] in full and (leaf.get("stats") or {}).get("cited") else 1 if near else 2
                rank_near = (tier, -near if tier == 1 else 0.0)
            else:
                rank_near = (0, -near)
            found.append((not lesson_here(leaf, sig), not source, rank_near, -specificity(leaf, freq), (leaf.get("stats") or {}).get("confidence", 0.5), k, leaf))
    return [(k, leaf) for *_, k, leaf in sorted(found, key=lambda x: x[:6])]

def reserved(ranked, sig, policy, freq=None, used=0):
    """The entries that get the reserved places, inside what is left of the phase budget - except the entry of a drill
    lesson stored with this very position: it takes its place even when the budget is used up."""
    budget, order, out = policy["budgets"][sig["phase"]], policy["order"][sig["phase"]], []
    for k, leaf in slot_candidates(ranked, sig, order, freq) if policy.get("match_slots", 0) else []:
        if len(out) < policy["match_slots"] and (used + leaf["cost_tokens"] <= budget or lesson_here(leaf, sig)):
            out.append(leaf)
            used += leaf["cost_tokens"]
    return out

def missed_matches(ranked, packed, sig):   # fully matching entries that are not in the prompt: [{id, rank}]
    inside = {l["id"] for l in packed}
    return [dict(id=leaf["id"], rank=k) for k, leaf in full_matches(ranked, sig) if leaf["id"] not in inside]

def pack(ranked, sig, policy, freq=None):
    """Fill the budget group by group in the phase's order (best score first within a group); skip what doesn't fit.
    The core entries go into their own slot first (policy['core_slot'] tokens) and do not use up the phase budget.
    Then policy['match_slots'] places are reserved (see slot_candidates): they are paid from the phase budget before
    the groups are filled, so a lesson written for this position is not ranked out."""
    packed, used, slot = pack_with_slot(ranked, sig, policy, freq)
    return packed, used

def pack_with_slot(ranked, sig, policy, freq=None):   # (packed, tokens used of the phase budget, the entries in the reserved places)
    budget, order = policy["budgets"][sig["phase"]], policy["order"][sig["phase"]]
    slot, core, packed, used = policy.get("core_slot", 0), [], [], 0
    for s, leaf, matched in ranked:   # a core entry too big for what is left of the slot competes for the budget like any entry
        if leaf["id"] in CORE and group(leaf, order) and sum(l["cost_tokens"] for l in core) + leaf["cost_tokens"] <= slot:
            core.append(leaf)
    first, kept = [], []
    if policy.get("match_slots", 0):   # a reserved place never pushes out a core entry: those the prompt would hold anyway are paid first
        first = [l for l in pack_with_slot(ranked, sig, dict(policy, match_slots=0), freq)[0] if l["id"] in CORE and l not in core]
        used = sum(l["cost_tokens"] for l in first)
        kept = reserved(ranked, sig, policy, freq if freq is not None else tag_frequency(), used)
        used += sum(l["cost_tokens"] for l in kept)
    for name in order:
        for s, leaf, matched in ranked:
            if leaf in core or leaf in kept or leaf in first:
                if group(leaf, order) == name:
                    packed.append(leaf)
            elif group(leaf, order) == name and used + leaf["cost_tokens"] <= budget:
                packed.append(leaf)
                used += leaf["cost_tokens"]
    return packed, used, kept

def crowded(ranked, packed, order):
    """Entries cut by the budget while a LOWER-scoring entry of another group fit (the group order, not the score, kept
    them out): [ids]."""
    inside = {l["id"] for l in packed}
    low = {}   # group -> the lowest score packed in it
    for s, leaf, _ in ranked:
        if leaf["id"] in inside:
            g = group(leaf, order)
            low[g] = min(low.get(g, s), s)
    return [leaf["id"] for s, leaf, _ in ranked if leaf["id"] not in inside and group(leaf, order)
            and any(score < s for g, score in low.items() if g != group(leaf, order))]

class Retriever:
    """One per game: holds the memory, the policy and the cache."""
    def __init__(self, mem=None, policy=None, folder=None):
        self.memory = mem if mem is not None else memory.load(folder)
        self.policy = policy if policy is not None else tuned(load_policy(folder), folder)   # a policy passed in is used as given
        self.leaves = memory.leaves(self.memory)
        self.last = None   # (tags, hints, phase, result) of the previous retrieval

    def cached(self, sig):
        c = self.policy.get("cache") or {}
        if not c.get("enabled") or self.last is None:
            return False
        tags, hints, ph, _ = self.last
        return (ph == sig["phase"] and tags == sig["tags"]
                and all(abs(hints.get(k, 0) - v) <= c.get("max_vector_change", 0) for k, v in sig["imbalance_hints"].items()))

    def retrieve(self, sig):
        """{packed, tokens, top, from_cache}: the entries for the prompt and the scores behind them."""
        near = []
        if neighbours.ENABLED and sig.get("fen"):   # the k nearest stored positions put their entries forward
            here = described(sig["fen"])
            near = neighbours.nearest(self.leaves, here) if here else []
            sig = dict(sig, neighbours=neighbours.put_forward(near))
        ranked = rank(self.leaves, sig, self.policy)
        if self.cached(sig):   # keep the slower-changing entries, but always re-run invariants and opportunities
            rerun = self.policy.get("always_rerun") or []
            keep = [l for l in self.last[3]["packed"] if not any(n in l["class_chain"] for n in rerun) and trigger_allows(l, sig)]
            fresh = [(s, l, m) for s, l, m in ranked if any(n in l["class_chain"] for n in rerun)
                     or (l not in keep and (source_match(l, sig) or l["id"] in (sig.get("neighbours") or {})))]   # and an entry learned from this very position or a nearest one
            pool = fresh + [(0, l, []) for l in keep]
        else:
            pool = ranked
        freq = tag_frequency()
        packed, used, kept = pack_with_slot(pool, sig, self.policy, freq)
        if CORE_ALWAYS:   # nothing else changes: the missing core entries go in front, in CORE's order
            inside = {l["id"] for l in packed}
            extra = [l for i in CORE for l in self.leaves if l["id"] == i and i not in inside and sig["phase"] in l["phase"]]
            packed, used = extra + packed, used + sum(l["cost_tokens"] for l in extra)
        result = dict(packed=packed, tokens=used, top=ranked[:self.policy.get("log_top", 10)], from_cache=pool is not ranked)
        result["ranked"] = ranked   # the whole ranking, for the lesson log (lessons.py); nothing else reads it
        inside = {l["id"] for l in packed}   # what the reserved places cost: the entries a prompt without them would hold
        result["slot"] = [l["id"] for l in kept]
        result["core_added"] = [l["id"] for l in extra] if CORE_ALWAYS else []   # logged per move
        result["slot_source"] = {l["id"]: source_match(l, sig) for l in kept if source_match(l, sig)}   # exact = lookup, similar = carried over
        result["slot_lesson"] = [l["id"] for l in kept if lesson_here(l, sig)]   # the drill lessons stored with this very position
        result["trigger_code"] = trigger_values(self.leaves, sig)
        result["neighbours"] = [{k: v for k, v in n.items() if k != "fen"} for n in near]
        result["evicted"] = [l["id"] for l in pack(pool, sig, dict(self.policy, match_slots=0), freq)[0] if l["id"] not in inside]
        result["crowded"] = crowded(ranked, result["packed"], self.policy["order"][sig["phase"]])
        result["missed_matches"] = missed_matches(ranked, result["packed"], sig)
        for leaf in packed:   # count the retrieval on the stored entry
            memory.find(self.memory, leaf["id"])["stats"]["retrieved"] += 1
        self.last = (sig["tags"], sig["imbalance_hints"], sig["phase"], result)
        return result

def log_lines(result, sig):   # what to write in claude_<i>.log for this move
    lines = [f"[retrieval] {sig['phase']} {sig['material_signature']}, tags: {', '.join(sig['tags']) or '-'}"
             + (" (cache)" if result["from_cache"] else "")]
    packed = {l["id"] for l in result["packed"]}
    for s, leaf, matched in result["top"]:
        lines.append(f"  {'PACKED' if leaf['id'] in packed else '      '} {leaf['id']:5} {s:6.2f} {leaf['cost_tokens']:4}t  "
                     f"matched: {', '.join(matched) or '-'}")
    lines.append(f"  packed {len(result['packed'])} entries, {result['tokens']} tokens"
                 + (f"; crowded out: {', '.join(result['crowded'])}" if result.get("crowded") else "")
                 + (f"; reserved place: {', '.join(result['slot'])}" + (f" (instead of {', '.join(result['evicted'])})" if result.get("evicted") else "")
                    if result.get("slot") else "")
                 + ("; full tag match but not shown: " + ", ".join(f"{x['id']} (rank {x['rank']})" for x in result["missed_matches"])
                    if result.get("missed_matches") else ""))
    if result.get("trigger_code"):   # every candidate's code-checked trigger here
        lines.append("  trigger_code: " + ", ".join(f"{i} {'true' if v else 'FALSE'}" for i, v in sorted(result["trigger_code"].items())))
    for n in result.get("neighbours") or []:   # the nearest stored positions and what each shares with this one
        lines.append(f"  neighbour {n['id']}@g{n['game']}m{n['move']} {n['score']}: {n['shares']}")
    return lines
