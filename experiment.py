"""baseline (basic prompt, no knowledge) vs +knowledge (GameBoard, retrieval, postmortem) vs full (+ drills).
Each config plays in its own games folder with its own copy of knowledge/, colours alternating.
python experiment.py [config ...] [--games N] [--summary]"""
import argparse, os, shutil, statistics, sys
import match, memory, metrics, series

GAMES_PER_CONFIG = 10
OUT_DIR = "experiments"
CONFIGS = {   # PROTOCOL for match.py, and the series flags
    "baseline": dict(protocol="basic", flags=["--no-learning", "--no-drills"]),
    "knowledge": dict(protocol="full", flags=["--no-drills"]),
    "full": dict(protocol="full", flags=[]),
}
SHOWN = ["accuracy", "acc_opening", "acc_middlegame", "acc_endgame", "blunders_per40_middlegame", "mistakes_per40_middlegame",
         "inaccuracys_per40_middlegame", "opponent_mistakes_punished", "opponent_mistakes_missed", "great", "miss",
         "calibration_mae", "retrieval_recall_middlegame", "cost_per_move_middlegame", "seconds_per_move_middlegame"]

def folder(name):
    return f"games_{name}"

def run(name, games):
    """Play one config in games_<name>/ with games_<name>/knowledge (a copy of the current knowledge/ made once)."""
    cfg, games_dir = CONFIGS[name], folder(name)
    knowledge = os.path.join(games_dir, "knowledge")
    if not os.path.exists(knowledge):
        os.makedirs(games_dir, exist_ok=True)
        shutil.copytree(memory.KNOWLEDGE_DIR, knowledge)
    saved = match.GAMES_DIR, match.PROTOCOL, memory.KNOWLEDGE_DIR
    try:
        match.GAMES_DIR, match.PROTOCOL, memory.KNOWLEDGE_DIR = games_dir, cfg["protocol"], knowledge
        series.main(["--games", str(games)] + cfg["flags"])
    finally:
        match.GAMES_DIR, match.PROTOCOL, memory.KNOWLEDGE_DIR = saved

def summarize(names):
    table = {}
    for name in names:
        rows = metrics.collect(folder(name)) if os.path.isdir(folder(name)) else []
        if rows:
            table[name] = rows
    if not table:
        print("nothing to summarize yet")
        return table
    os.makedirs(OUT_DIR, exist_ok=True)
    def stat(rows, key):
        values = [r[key] for r in rows if r.get(key) is not None]
        if not values:
            return "-"
        return f"{statistics.mean(values):.2f} ± {statistics.stdev(values) if len(values) > 1 else 0:.2f}"
    header = ["config", "games", "W/D/L"] + SHOWN
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for name, rows in table.items():
        wdl = "/".join(str(sum(r["outcome"] == o for r in rows)) for o in ("win", "draw", "loss"))
        lines.append("| " + " | ".join([name, str(len(rows)), wdl] + [stat(rows, k) for k in SHOWN]) + " |")
    text = "# Experiment summary\n\nmean ± std over games, Claude's side; colours alternate.\n\n" + "\n".join(lines) + "\n"
    with open(os.path.join(OUT_DIR, "summary.md"), "w", encoding="utf-8") as f:
        f.write(text)
    metrics.write_csv([dict(config=name, **r) for name, rows in table.items() for r in rows], os.path.join(OUT_DIR, "summary.csv"))
    print(text)
    return table

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("configs", nargs="*", default=list(CONFIGS), help=", ".join(CONFIGS))
    parser.add_argument("--games", type=int, default=GAMES_PER_CONFIG)
    parser.add_argument("--summary", action="store_true", help="only rebuild the summary from the folders")
    args = parser.parse_args(argv)
    bad = [c for c in args.configs if c not in CONFIGS]
    if bad:
        sys.exit(f"unknown config {bad}; choose from {list(CONFIGS)}")
    if not args.summary:
        for name in args.configs:
            run(name, args.games)
    return summarize(args.configs)

if __name__ == "__main__":
    main()
