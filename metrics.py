"""Metrics per game and over time, from the files the series leaves in the games folder.
Written to games/metrics.csv (one row per game) and printed as a summary. python metrics.py [games folder]"""
import csv, glob, json, os, re, statistics, sys
import yaml
import chess.pgn
import guard, match, review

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
    row.update(progress(summary, mine, moves))
    return row

def progress(summary, mine, moves):
    """The main measure of progress, per game: Mistakes and Blunders, win% lost per move, how well Claude's own eval
    tracked the engine, what the safety check did, and whether the examples shown were followed. Also which phase of the
    experiment the game belongs to (2 = played with the safety check) and whether it was a control game (no memory)."""
    ms = list(moves.values())
    changed = [r for r in mine if r.get("first_move")]
    shown = [m for m in ms if m.get("examples")]
    followed = [m for m in shown if any(x.get("right") == m.get("san") for x in m.get("example_moves") or [])]
    repeated = [m for m in shown if any(x.get("played") == m.get("san") and x.get("right") != m.get("san") for x in m.get("example_moves") or [])]
    return dict(stockfish_elo=summary.get("stockfish_elo"),
                phase="ladder" if summary.get("stockfish_elo") else summary.get("phase") or (2 if summary.get("safety_check") == "on" else 1), control=summary.get("memory") == "off",
                safety_on=summary.get("safety_check") == "on", safety_asked=sum(bool(m.get("safety_asked")) for m in ms),
                mistakes=sum(r["cls"] == "Mistake" for r in mine), blunders=sum(r["cls"] == "Blunder" for r in mine),
                win_lost_per_move=round(statistics.mean(r["loss"] for r in mine), 2) if mine else None,
                eval_correlation=(summary.get("calibration") or {}).get("correlation"),
                safety_checked=sum(1 for m in ms if m.get("safety_forcing")), safety_changed=sum(bool(m.get("safety_changed")) for m in ms),
                safety_better=sum(bool(r.get("safety_better")) for r in changed), safety_worse=sum(r.get("safety_better") is False for r in changed),
                veto_fired=sum(bool(m.get("veto_fired")) for m in ms), veto_changed=sum(bool(m.get("veto_changed")) for m in ms),
                veto_better=sum(bool(r.get("veto_better")) for r in mine), veto_worse=sum(r.get("veto_better") is False for r in mine),
                proof_on=any("proof_fired" in m for m in ms), proof_fired=sum(bool(m.get("proof_fired")) for m in ms),
                proof_changed=sum(bool(m.get("proof_changed")) for m in ms), proof_held=sum(bool(m.get("proof_changed")) and bool(m.get("proof_held")) for m in ms),
                proof_second_round=sum(m.get("proof_rounds") == 2 for m in ms),
                proof_better=sum(bool(r.get("proof_better")) for r in mine), proof_worse=proof_worse_count(mine),
                proof_gain=round(sum(r.get("proof_gain") or 0 for r in mine), 2),
                proof_seconds=round(statistics.mean(m["proof_seconds"] for m in ms if m.get("proof_seconds") is not None), 3) if any(m.get("proof_seconds") is not None for m in ms) else None,
                **{f"lesson_{o}": sum(c.get("outcome") == o for m in ms for c in m.get("lesson_checks") or []) for o in guard.OUTCOMES},
                examples_shown=len(shown), examples_followed=len(followed), examples_repeated_refuted=len(repeated),
                crowded_moves=sum(bool(m.get("crowded")) for m in ms))

def phase_name(phase):
    return f"phase {phase}" if isinstance(phase, int) else f"the {phase}"

def later_phases(rows):   # the phases from 2 on that have games, oldest first; the ladder is the latest
    found = {r.get("phase") or 1 for r in rows} - {1}
    return sorted(p for p in found if isinstance(p, int)) + sorted(p for p in found if not isinstance(p, int))

def safety_verdict(rows, phase, needed=3):
    """Should the safety check be turned off? After `needed` memory games of this phase played with it, yes if the
    review rated more of its changes worse than better. Returns the reason, or None to keep it."""
    played = [r for r in rows if r.get("phase") == phase and not r.get("control") and r.get("safety_on")]
    better, worse = sum(r["safety_better"] for r in played), sum(r["safety_worse"] for r in played)
    if len(played) >= needed and worse > better:
        return (f"safety check turned off: in {phase_name(phase)}'s first {len(played)} memory games its changes were rated "
                f"{better} better and {worse} worse by the review")
    return None

def proof_worse_count(rows):
    """The move-proof changes the review rated worse: only those whose win% fell (proof_gain < 0). A change that left
    the win% where it was (0.0 -> 0.0 in a lost position, say) is neither better nor worse."""
    return sum("proof_better" in r and (r.get("proof_gain") or 0) < 0 for r in rows)

PROOF_GAMES = 5   # memory games with the move proof after which it is judged

def proof_verdict(rows, needed=PROOF_GAMES):
    """Should the move proof (proof.py) be turned off? Judged once it has played `needed` memory games, on those games:
    yes if the review rated more of its changes worse than better, or the mean win% change of its changes is negative.
    Returns the reason, or None to keep it."""
    played = [r for r in rows if not r.get("control") and r.get("proof_on")][:needed]
    if len(played) < needed:
        return None
    better, worse = sum(r.get("proof_better") or 0 for r in played), sum(r.get("proof_worse") or 0 for r in played)
    changed, gain = sum(r.get("proof_changed") or 0 for r in played), sum(r.get("proof_gain") or 0 for r in played)
    mean = round(gain / changed, 2) if changed else 0.0
    if worse > better or mean < 0:
        return (f"move proof turned off: in its first {len(played)} memory games its {changed} changes were rated {better} better and {worse} worse "
                f"by the review, mean win% change {mean}")
    return None

def ladder(rows):
    """The rating ladder, from the games that have a Stockfish Elo: the level of every game, the results at each level,
    the highest level beaten, and a performance rating = the average opponent rating + 400 * (wins - losses) / games
    (the usual linear estimate; with only wins or only losses it is a bound, not a rating). Control games (no memory)
    are listed in the path but rated separately. None when no game has a level."""
    played = [r for r in rows if r.get("stockfish_elo")]
    if not played:
        return None
    def rating(rs):
        if not rs:
            return None
        wins, losses = sum(r["outcome"] == "win" for r in rs), sum(r["outcome"] == "loss" for r in rs)
        return round(statistics.mean(r["stockfish_elo"] for r in rs) + 400 * (wins - losses) / len(rs))
    levels = {}
    for r in played:
        at = levels.setdefault(r["stockfish_elo"], dict(games=0, wins=0, draws=0, losses=0))
        at["games"] += 1
        at[{"win": "wins", "draw": "draws", "loss": "losses"}[r["outcome"]]] += 1
    memory_games, control = [r for r in played if not r.get("control")], [r for r in played if r.get("control")]
    beaten = [r["stockfish_elo"] for r in played if r["outcome"] == "win"]
    path = [dict(game=r["game"], elo=r["stockfish_elo"], outcome=r["outcome"], control=bool(r.get("control"))) for r in played]
    text = ("Rating ladder\n  path: " + ", ".join(f"{p['game']}{'c' if p['control'] else ''}: {p['elo']} {p['outcome']}" for p in path)
            + "\n  by level: " + "; ".join(f"{elo}: {v['games']} games, {v['wins']} W / {v['draws']} D / {v['losses']} L" for elo, v in sorted(levels.items()))
            + f"\n  highest level beaten: {max(beaten) if beaten else 'none yet'}; performance rating {rating(memory_games)} over "
              f"{len(memory_games)} memory games" + (f", {rating(control)} over {len(control)} control games" if control else "")
            + (" (only losses so far: an upper bound)" if memory_games and all(r["outcome"] == "loss" for r in memory_games) else "")
            + (" (only wins so far: a lower bound)" if memory_games and all(r["outcome"] == "win" for r in memory_games) else ""))
    return dict(path=path, levels=levels, highest_beaten=max(beaten) if beaten else None, performance=rating(memory_games),
                performance_control=rating(control), text=text)

def control_comparison(rows, phase=None):
    """Control games (no memory) against memory games of one phase from 2 on - the latest by default, so each phase is
    compared with its own controls: {text, control, memory}. With fewer than 3 control games it says so."""
    phase = phase or (later_phases(rows) or [2])[-1]
    two = [r for r in rows if r.get("phase") == phase]
    groups = dict(control=[r for r in two if r.get("control")], memory=[r for r in two if not r.get("control")])
    def side(rs):
        mean = lambda key: round(statistics.mean(r[key] for r in rs if r.get(key) is not None), 2) if any(r.get(key) is not None for r in rs) else None
        return dict(games=len(rs), wins=sum(r["outcome"] == "win" for r in rs), draws=sum(r["outcome"] == "draw" for r in rs),
                    losses=sum(r["outcome"] == "loss" for r in rs), accuracy=mean("accuracy"),
                    mistakes_and_blunders_per_game=round(statistics.mean(r["mistakes"] + r["blunders"] for r in rs), 2) if rs else None,
                    win_lost_per_move=mean("win_lost_per_move"), eval_correlation=mean("eval_correlation"))
    c, m = side(groups["control"]), side(groups["memory"])
    line = lambda name, s: (f"  {name}: {s['games']} games, {s['wins']} W / {s['draws']} D / {s['losses']} L, accuracy {s['accuracy']}, "
                            f"Mistakes+Blunders per game {s['mistakes_and_blunders_per_game']}, win% lost per move {s['win_lost_per_move']}, "
                            f"eval correlation {s['eval_correlation']}")
    text = (f"Control comparison ({phase_name(phase)})\n" + line("memory games ", m) + "\n" + line("control games", c)
            + ("\n  too few games: fewer than 3 control games, so no conclusion yet" if c["games"] < 3 else ""))
    return dict(text=text, control=c, memory=m, enough=c["games"] >= 3)

def usefulness(mem):
    """Per entry: retrieved, cited, helped and cited / retrieved - the entries that take prompt space without being used."""
    import memory
    rows = [dict(id=e["id"], name=e.get("name", e["id"]), retrieved=e["stats"]["retrieved"], cited=e["stats"]["cited"], helped=e["stats"]["helped"],
                 ratio=round(e["stats"]["cited"] / e["stats"]["retrieved"], 2) if e["stats"]["retrieved"] else None) for e in memory.entries(mem)]
    return sorted(rows, key=lambda r: (-(r["retrieved"] or 0), r["id"]))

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
    # coverage: in the positions the postmortem learned from, how often an entry it called relevant was in the prompt
    seen = [(set(moves[by_fen[e["fen"]]["ply"]].get("retrieved") or []), set(e["relevant"])) for e in examples
            if e["fen"] in by_fen and by_fen[e["fen"]]["ply"] in moves]
    out["retrieval_coverage"] = f"{sum(1 for got, want in seen if got & want)}/{len(seen)}" if seen else None
    return out

def drill_stats(games_dir, i):
    drills = [yaml.safe_load(open(p, encoding="utf-8")) for p in glob.glob(f"{games_dir}/drills/drill_{i}_*.yaml")
              if not p.endswith("_old.yaml")]   # _old = a replay drill kept after its conversion to a puzzle drill
    solved = [d for d in drills if d.get("status") == "solved"]
    transfer = [d for d in solved if (d.get("transfer") or {}).get("status") == "passed"]
    total = lambda key: sum(d.get(key) or 0 for d in drills)
    tests = [d["test_scores"] for d in drills if (d.get("test_scores") or {}).get("first") is not None]   # the transfer gate
    mean = lambda key: round(statistics.mean(t[key] for t in tests), 3) if tests else None
    return dict(drills=len(drills), drills_solved=len(solved), drills_unsolved=sum(d.get("status") == "unsolved" for d in drills),
                drill_steps=total("steps"), drill_correct=total("correct_moves"), drill_revealed=total("revealed_moves"),
                drill_first_try=total("first_try_correct"), drill_transfer_passed=len(transfer),
                drills_learned=sum(d.get("status") == "learned" for d in drills),
                drills_not_learned=sum(d.get("status") == "not learned" for d in drills),
                drills_parked=sum(bool(d.get("parked")) for d in drills), drill_rounds=sum(d.get("round", 1) for d in drills),
                drill_first_test=mean("first"), drill_final_test=mean("final"), drill_tests=sum(t["tests"] for t in tests))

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
    if ladder(rows):
        lines.append("  " + ladder(rows)["text"].replace("\n", "\n  "))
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
                 f"{sum(r['drills_unsolved'] for r in rows)}, transfer passed {sum(r['drill_transfer_passed'] for r in rows)}; "
                 f"puzzle steps {sum(r.get('drill_steps') or 0 for r in rows)}: correct {sum(r.get('drill_correct') or 0 for r in rows)} "
                 f"({sum(r.get('drill_first_try') or 0 for r in rows)} on the first try), revealed {sum(r.get('drill_revealed') or 0 for r in rows)}")
    lines.append("  per game (the main measure): " + "; ".join(
        f"{r['game']}{'c' if r.get('control') else ''}: {r['outcome']}, acc {r['accuracy']}, M+B {r.get('mistakes', 0) + r.get('blunders', 0)}, "
        f"corr {r.get('eval_correlation')}" for r in rows))
    for ph in later_phases(rows):
        two = [r for r in rows if r.get("phase") == ph]
        lines.append(f"  safety check ({phase_name(ph)}, {len(two)} games): changed the move {sum(r['safety_changed'] for r in two)} times of "
                     f"{sum(r['safety_checked'] for r in two)} moves with a forcing reply ({sum(r.get('safety_asked') or 0 for r in two)} follow-up calls); "
                     f"better by the review {sum(r['safety_better'] for r in two)}, worse {sum(r['safety_worse'] for r in two)}")
        lines.append(f"  examples ({phase_name(ph)}): shown on {sum(r['examples_shown'] for r in two)} moves, the right move followed {sum(r['examples_followed'] for r in two)}, "
                     f"the refuted move repeated {sum(r['examples_repeated_refuted'] for r in two)}; moves with an entry crowded out {sum(r['crowded_moves'] for r in two)}")
        lines.append(f"  lesson checks ({phase_name(ph)}): " + ", ".join(f"{o} {sum(r.get('lesson_' + o) or 0 for r in two)}" for o in guard.OUTCOMES)
                     + f"; refuted-move veto fired {sum(r.get('veto_fired') or 0 for r in two)}, changed the move {sum(r.get('veto_changed') or 0 for r in two)} "
                     f"(better by the review {sum(r.get('veto_better') or 0 for r in two)}, worse {sum(r.get('veto_worse') or 0 for r in two)})")
        proved = [r for r in two if r.get("proof_on")]
        if proved:
            changed = sum(r["proof_changed"] for r in proved)
            lines.append(f"  move proof ({phase_name(ph)}, {len(proved)} games): fired {sum(r['proof_fired'] for r in proved)} times, changed the move {changed} "
                         f"({sum(r['proof_held'] for r in proved)} onto a move that holds, {sum(r['proof_second_round'] for r in proved)} second rounds); better by the review "
                         f"{sum(r['proof_better'] for r in proved)}, worse {sum(r['proof_worse'] for r in proved)}, mean win% change "
                         f"{round(sum(r['proof_gain'] for r in proved) / changed, 2) if changed else 0.0}; per game: "
                         + ", ".join(f"{r['game']}: {r['proof_fired']}" for r in proved))
        lines.append("  " + control_comparison(rows, ph)["text"].replace("\n", "\n  "))
    try:
        import memory
        used = usefulness(memory.load())
        idle = [u for u in used if u["retrieved"] >= 8 and not u["cited"]]
        lines.append("  retrieval usefulness (retrieved / cited / helped): " + ", ".join(f"{u['id']} {u['retrieved']}/{u['cited']}/{u['helped']}" for u in used[:10])
                     + (f"; retrieved 8+ times and never cited: {', '.join(u['id'] for u in idle)}" if idle else ""))
    except Exception as e:   # the summary must not fail on a broken knowledge file
        lines.append(f"  retrieval usefulness: not available ({e})")
    lines.append(f"  transfer tests: learned {sum(r.get('drills_learned') or 0 for r in rows)}, not learned "
                 f"{sum(r.get('drills_not_learned') or 0 for r in rows)} (of which parked after 2 retries: "
                 f"{', '.join(str(r['game']) for r in rows if r.get('drills_parked')) or 'none'}); first test score {mean('drill_first_test')}, final {mean('drill_final_test')}; "
                 "per game (first -> final): " + ", ".join(f"{r['game']}: {r['drill_first_test']} -> {r['drill_final_test']}"
                                                            for r in rows if r.get("drill_first_test") is not None))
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
