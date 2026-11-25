"""Picks the few memory entries that matter for the current position, inside the phase's token budget.
Stage 1 filters, stage 2 scores, then entries are packed group by group in the phase's order."""
import os
import yaml
import memory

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
    s = (w["tags"] * len(matched) + w["vector"] * vector + w["priority"] * policy["priority_values"].get(leaf["priority"], 0)
         + w["confidence"] * stats["confidence"] + w["novelty"] / (1 + stats["retrieved"]))
    if "archetype" in policy["technique"]:   # entries that mattered in this kind of position before (benchmark.py)
        import benchmark
        seen = (policy.get("archetypes") or {}).get(benchmark.archetype(sig), {}).get(leaf["id"], 0)
        s += w.get("archetype", 0) * min(1.0, seen / 3)
    return round(s, 3), matched

def group(leaf, order):   # the first name in the phase's order that appears in the entry's class chain
    return next((name for name in order if name in leaf["class_chain"]), None)

def rank(leaves, sig, policy):   # [(score, leaf, matched)] for entries passing stage 1, best first
    scored = [(*score(l, sig, policy), l) for l in leaves if passes_filter(l, sig)]
    return [(s, l, m) for s, m, l in sorted(scored, key=lambda x: (-x[0], x[2]["id"]))]

def pack(ranked, sig, policy):
    """Fill the budget group by group in the phase's order (best score first within a group); skip what doesn't fit."""
    budget, order = policy["budgets"][sig["phase"]], policy["order"][sig["phase"]]
    packed, used = [], 0
    for name in order:
        for s, leaf, matched in ranked:
            if group(leaf, order) == name and used + leaf["cost_tokens"] <= budget:
                packed.append(leaf)
                used += leaf["cost_tokens"]
    return packed, used

class Retriever:
    """One per game: holds the memory, the policy and the cache."""
    def __init__(self, mem=None, policy=None, folder=None):
        self.memory = mem if mem is not None else memory.load(folder)
        self.policy = policy if policy is not None else load_policy(folder)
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
        ranked = rank(self.leaves, sig, self.policy)
        if self.cached(sig):   # keep the slower-changing entries, but always re-run invariants and opportunities
            rerun = self.policy.get("always_rerun") or []
            keep = [l for l in self.last[3]["packed"] if not any(n in l["class_chain"] for n in rerun)]
            fresh = [(s, l, m) for s, l, m in ranked if any(n in l["class_chain"] for n in rerun)]
            packed, used = pack(fresh + [(0, l, []) for l in keep], sig, self.policy)
            result = dict(packed=packed, tokens=used, top=ranked[:self.policy.get("log_top", 10)], from_cache=True)
        else:
            packed, used = pack(ranked, sig, self.policy)
            result = dict(packed=packed, tokens=used, top=ranked[:self.policy.get("log_top", 10)], from_cache=False)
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
    lines.append(f"  packed {len(result['packed'])} entries, {result['tokens']} tokens")
    return lines
