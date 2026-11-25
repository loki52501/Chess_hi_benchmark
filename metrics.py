"""Metrics per game and over time, from the files the series leaves in the games folder.
Written to games/metrics.csv (one row per game) and printed as a summary. python metrics.py [games folder]"""
import csv, glob, json, os, re, statistics, sys
import yaml
import chess.pgn
import match, review

PER_40 = 40

def game_numbers(games_dir):
    return sorted(int(m.group(1)) for f in os.listdir(games_dir) if (m := re.fullmatch(r"review_(\d+)\.json", f)))

def jsonl(path):
    return [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()] if os.path.exists(path) else []

def per_40(count, moves):
    return round(count * PER_40 / moves, 2) if moves else None

def game_row(games_dir, i):
    summary = json.load(open(f"{games_dir}/review_{i}.json", encoding="utf-8"))
    rows = jsonl(f"{games_dir}/review_{i}.jsonl")
    moves = {m["ply"]: m for m in jsonl(f"{games_dir}/moves_{i}.jsonl")}
    color = "white" if (summary.get("white") or "").startswith("Claude") else "black"   # from the PGN headers
    me = summary["sides"][color]
    mine = [r for r in rows if r["player"] == "Claude"]
    row = dict(game=i, color=color, result=summary["result"],
               outcome=match.outcome(summary["result"], chess.WHITE if color == "white" else chess.BLACK),
               moves=me["moves"], accuracy=me["accuracy"], great=me["counts"].get("Great", 0), miss=me["counts"].get("Miss", 0))
    for ph in review.PHASES:
        rs = [r for r in mine if r["phase"] == ph]
        row[f"acc_{ph}"] = me["accuracy_by_phase"].get(ph)
        for cls in ("Blunder", "Mistake", "Inaccuracy"):
            row[f"{cls.lower()}s_per40_{ph}"] = per_40(sum(r["cls"] == cls for r in rs), len(rs))
        ms = [moves[r["ply"]] for r in rs if r["ply"] in moves]
        for key in ("tokens_in", "tokens_out", "cost", "seconds"):
            values = [m.get(key) or 0 for m in ms]
            row[f"{key}_per_move_{ph}"] = round(statistics.mean(values), 4) if values else None
    for name, seg in (me.get("segments") or {}).items():
        row[f"acc_moves_{name}"] = seg["accuracy"]
    opp = summary.get("opponent_mistakes") or []
    row.update(opponent_mistakes_punished=sum(m["punished"] for m in opp), opponent_mistakes_missed=sum(not m["punished"] for m in opp))
    cal = summary.get("calibration") or {}
    row.update(calibration_mae=cal.get("mae"), calibration_corr=cal.get("correlation"), missed_slides=len(cal.get("missed_slides") or []))
    post = json.load(open(f"{games_dir}/postmortem_{i}.json", encoding="utf-8")) if os.path.exists(f"{games_dir}/postmortem_{i}.json") else {}
    causes = [x.get("root_cause") for x in post.get("items") or []]
    row.update(invariant_breaks=causes.count("invariant_broken"), retrieval_misses=causes.count("retrieval_miss"),
               plan_switches=sum(1 for a, b in zip(list(moves.values()), list(moves.values())[1:]) if a.get("plan") != b.get("plan")))
    row.update(retrieval(games_dir, i, rows, moves))
    row.update(drill_stats(games_dir, i))
    return row

def retrieval(games_dir, i, rows, moves):
    """Per phase: did the entries the postmortem called relevant get retrieved at that move (recall, precision)?"""
    examples = [e for e in jsonl(f"{games_dir}/benchmark.jsonl") if e.get("game") == i]
    by_fen = {r["fen_before"]: r for r in rows if r["player"] == "Claude"}
    out = {}
    for ph in review.PHASES:
        recalls, precisions = [], []
        for e in examples:
            r = by_fen.get(e["fen"])
            if not r or r["phase"] != ph or r["ply"] not in moves:
                continue
            got, want = set(moves[r["ply"]].get("retrieved") or []), set(e["relevant"])
            recalls.append(len(got & want) / len(want))
            precisions.append(len(got & want) / len(got) if got else 0.0)
        out[f"retrieval_recall_{ph}"] = round(statistics.mean(recalls), 3) if recalls else None
        out[f"retrieval_precision_{ph}"] = round(statistics.mean(precisions), 3) if precisions else None
    return out

def drill_stats(games_dir, i):
    drills = [yaml.safe_load(open(p, encoding="utf-8")) for p in glob.glob(f"{games_dir}/drills/drill_{i}_*.yaml")]
    solved = [d for d in drills if d.get("status") == "solved"]
    transfer = [d for d in solved if (d.get("transfer") or {}).get("status") == "passed"]
    return dict(drills=len(drills), drills_solved=len(solved), drills_unsolved=sum(d.get("status") == "unsolved" for d in drills),
                drill_attempts_to_win=statistics.mean(len(d["attempts"]) for d in solved) if solved else None,
                drill_transfer_passed=len(transfer))

def collect(games_dir=None):
    games_dir = games_dir or match.GAMES_DIR
    return [game_row(games_dir, i) for i in game_numbers(games_dir)] if os.path.isdir(games_dir) else []

def write_csv(rows, path):
    keys = list(dict.fromkeys(k for r in rows for k in r))
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=keys)
        writer.writeheader()
        writer.writerows(rows)

def summary(rows):   # the over-time view: results by colour and the averages that matter
    mean = lambda key: round(statistics.mean(v for r in rows if (v := r.get(key)) is not None), 2) \
        if any(r.get(key) is not None for r in rows) else None
    lines = [f"{len(rows)} games"]
    for color in ("white", "black"):
        rs = [r for r in rows if r["color"] == color]
        lines.append(f"  as {color}: {sum(r['outcome'] == 'win' for r in rs)} W / {sum(r['outcome'] == 'draw' for r in rs)} D / "
                     f"{sum(r['outcome'] == 'loss' for r in rs)} L")
    lines.append(f"  accuracy {mean('accuracy')} (opening {mean('acc_opening')}, middlegame {mean('acc_middlegame')}, endgame {mean('acc_endgame')})")
    for ph in review.PHASES:
        lines.append(f"  {ph} per 40 moves: blunders {mean(f'blunders_per40_{ph}')}, mistakes {mean(f'mistakes_per40_{ph}')}, "
                     f"inaccuracies {mean(f'inaccuracys_per40_{ph}')}; retrieval recall {mean(f'retrieval_recall_{ph}')}, "
                     f"cost/move {mean(f'cost_per_move_{ph}')}, s/move {mean(f'seconds_per_move_{ph}')}")
    lines.append(f"  opponent mistakes punished {sum(r['opponent_mistakes_punished'] for r in rows)}, missed "
                 f"{sum(r['opponent_mistakes_missed'] for r in rows)}; Great {sum(r['great'] for r in rows)}, Miss {sum(r['miss'] for r in rows)}")
    lines.append(f"  invariant breaks {sum(r['invariant_breaks'] for r in rows)}, plan switches {sum(r['plan_switches'] for r in rows)}, "
                 f"calibration MAE {mean('calibration_mae')}, retrieval misses {sum(r['retrieval_misses'] for r in rows)}")
    lines.append(f"  drills {sum(r['drills'] for r in rows)}: solved {sum(r['drills_solved'] for r in rows)}, unsolved "
                 f"{sum(r['drills_unsolved'] for r in rows)}, attempts to win {mean('drill_attempts_to_win')}, transfer passed "
                 f"{sum(r['drill_transfer_passed'] for r in rows)}")
    return "\n".join(lines)

def main(args):
    games_dir = args[0] if args else match.GAMES_DIR
    rows = collect(games_dir)
    if not rows:
        print(f"no reviewed games in {games_dir}")
        return rows
    write_csv(rows, os.path.join(games_dir, "metrics.csv"))
    print(summary(rows))
    return rows

if __name__ == "__main__":
    main(sys.argv[1:])
