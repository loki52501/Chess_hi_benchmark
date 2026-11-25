"""The retrieval benchmark and research task. The postmortem labels positions with the entries that mattered
(games/benchmark.jsonl); this measures how well a retrieval technique finds them inside the budget, compares
variants, writes the winner into retrieval.yaml and the comparison into RETRIEVAL.md."""
import copy, json, os, statistics, time
import chess
import features, match, memory, retrieval

RESEARCH_EVERY = 10          # run the comparison once 10 games exist, then every 10 games
RETUNE_EVERY = 5             # retune the weights this often
MIN_EXAMPLES = 5             # fewer labelled positions than this: nothing to measure yet
WEIGHT_GRID = (0.0, 1.0, 2.0, 3.0, 4.0)
REPORT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "RETRIEVAL.md")

def path():
    return match.games_file("benchmark.jsonl")

def add_examples(examples):   # [{game, fen, color, relevant: [ids], item}] appended by the postmortem
    with open(path(), "a", encoding="utf-8") as f:
        f.writelines(json.dumps(e) + "\n" for e in examples if e.get("relevant"))

def load():
    return [json.loads(l) for l in open(path(), encoding="utf-8") if l.strip()] if os.path.exists(path()) else []

def archetype(sig):   # a coarse position type: phase, castling sides, queens on/off, who has more material
    balance = sig["imbalance_hints"].get("material", 0)
    return "|".join([sig["phase"], f"{sig['castling']['mine']}-{sig['castling']['theirs']}",
                     "queens_off" if "queens_off" in sig["tags"] else "queens_on",
                     "up" if balance > 0 else "down" if balance < 0 else "level"])

def signature(example):
    board = chess.Board(example["fen"])
    return features.signature(board, chess.WHITE if example.get("color", "white") == "white" else chess.BLACK)

def archetype_counts(examples):   # archetype -> entry id -> how often it was relevant there
    counts = {}
    for e in examples:
        a = archetype(signature(e))
        for x in e["relevant"]:
            counts.setdefault(a, {})[x] = counts.setdefault(a, {}).get(x, 0) + 1
    return counts

def evaluate(examples, policy, mem):
    """Per phase and overall: recall@budget, precision, miss rate, tokens packed, latency (ms)."""
    r = retrieval.Retriever(copy.deepcopy(mem), policy)
    per = {}
    for e in examples:
        sig = signature(e)
        r.last = None   # no cache between unrelated positions
        start = time.perf_counter()
        result = r.retrieve(sig)
        ms = (time.perf_counter() - start) * 1000
        packed = {l["id"] for l in result["packed"]}
        relevant = set(e["relevant"])
        hit = packed & relevant
        row = per.setdefault(sig["phase"], dict(recall=[], precision=[], miss=[], tokens=[], ms=[]))
        row["recall"].append(len(hit) / len(relevant))
        row["precision"].append(len(hit) / len(packed) if packed else 0.0)
        row["miss"].append(0 if hit else 1)
        row["tokens"].append(result["tokens"])
        row["ms"].append(ms)
    mean = lambda xs: round(statistics.mean(xs), 3) if xs else None
    table = {ph: {k: mean(v) for k, v in row.items()} | {"n": len(row["recall"])} for ph, row in per.items()}
    every = [x for row in per.values() for x in row["recall"]]
    table["all"] = dict(recall=mean(every), precision=mean([x for row in per.values() for x in row["precision"]]),
                        miss=mean([x for row in per.values() for x in row["miss"]]), tokens=mean([x for row in per.values() for x in row["tokens"]]),
                        ms=mean([x for row in per.values() for x in row["ms"]]), n=len(every))
    return table

def learned_weights(examples, policy, mem):   # coordinate search over the weights for the best overall recall
    best = copy.deepcopy(policy)
    best_recall = evaluate(examples, best, mem)["all"]["recall"] or 0
    for _ in range(2):   # two passes over the weights
        for name in list(best["weights"]):
            for value in WEIGHT_GRID:
                trial = copy.deepcopy(best)
                trial["weights"][name] = value
                recall = evaluate(examples, trial, mem)["all"]["recall"] or 0
                if recall > best_recall + 1e-9:
                    best, best_recall = trial, recall
    return best

def variants(examples, policy, mem):   # name -> policy
    tags = dict(copy.deepcopy(policy), technique="tags")
    vector = dict(copy.deepcopy(policy), technique="tags+vector")
    learned = dict(learned_weights(examples, vector, mem), technique="tags+vector+learned")
    archetypes = dict(copy.deepcopy(learned), technique="tags+vector+archetype", archetypes=archetype_counts(examples))
    archetypes["weights"] = dict(archetypes["weights"], archetype=archetypes["weights"].get("archetype", 2.0))
    return {"tags only": tags, "tags + vector": vector, "tags + vector + learned weights": learned,
            "tags + vector + archetype memory (Claude's idea)": archetypes}

def split(examples):   # every 4th example held out, so learned weights are not judged on what they were fit to
    return [e for k, e in enumerate(examples) if k % 4], [e for k, e in enumerate(examples) if not k % 4]

def research(mem=None, policy=None, folder=None, write=True):
    """Compare the variants, keep the winner (held-out recall, then precision) in retrieval.yaml, write RETRIEVAL.md."""
    examples = load()
    if len(examples) < MIN_EXAMPLES:
        return None
    mem = mem or memory.load(folder)
    policy = policy or retrieval.load_policy(folder)
    train, held = split(examples)
    results = {}
    for name, v in variants(train, policy, mem).items():
        results[name] = dict(policy=v, table=evaluate(held or train, v, mem))
    winner = max(results, key=lambda n: (results[n]["table"]["all"]["recall"] or 0, results[n]["table"]["all"]["precision"] or 0))
    if write:
        retrieval.save_policy(results[winner]["policy"], folder)
        write_report(results, winner, len(examples))
    return winner, results

def write_report(results, winner, n):
    lines = ["# Retrieval research", "",
             f"{n} labelled positions from the postmortems (games/benchmark.jsonl); every 4th one held out for scoring.",
             f"Winner, now in knowledge/retrieval.yaml: **{winner}**.", "",
             "| variant | phase | recall@budget | precision | miss rate | tokens packed | latency ms | n |",
             "|---|---|---|---|---|---|---|---|"]
    for name, res in results.items():
        for ph, row in res["table"].items():
            lines.append(f"| {name} | {ph} | {row['recall']} | {row['precision']} | {row['miss']} | {row['tokens']} | {row['ms']} | {row['n']} |")
    lines += ["", "Variants: tags only (stage-2 score without the imbalance vector); tags + vector (the starting technique); "
              "learned weights (coordinate search on the training positions); archetype memory (my own idea: positions are "
              "grouped by phase, castling sides, queens on/off and material balance, and entries that mattered in the same "
              "archetype before get a bonus)."]
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

def retune(folder=None):   # every RETUNE_EVERY games: learned weights for the current technique, kept if recall improves
    examples = load()
    if len(examples) < MIN_EXAMPLES:
        return None
    mem, policy = memory.load(folder), retrieval.load_policy(folder)
    before = evaluate(examples, policy, mem)["all"]["recall"] or 0
    tuned = learned_weights(examples, policy, mem)
    after = evaluate(examples, tuned, mem)["all"]["recall"] or 0
    if after > before:
        retrieval.save_policy(tuned, folder)
    return before, after
