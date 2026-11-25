import os, sys, time, collections
from concurrent.futures import ProcessPoolExecutor, as_completed
import match   # same settings as match.py: CLAUDE_MODEL, STOCKFISH_SKILL, ...

TOTAL_GAMES = 50
PARALLEL = 4   # games running at the same time. Each one needs ~0.4 GB RAM (Claude Code + Stockfish + Python)

def run_one(i):   # runs in its own process, so every game has its own log files and Stockfish
    sys.stdout = open(os.devnull, "w")   # games printing at once is unreadable - everything is in the logs
    start = time.time()
    try:
        return i, match.play_game(i=i), time.time() - start
    except Exception as e:   # one broken game shouldn't stop the others
        return i, f"error: {e}", time.time() - start

def main():
    first = match.next_game_number()   # reserve numbers up front, so two games never share one
    numbers = range(first, first + TOTAL_GAMES)
    print(f"Playing games {first}..{first + TOTAL_GAMES - 1}, {PARALLEL} at a time - {match.players()}")
    results = collections.Counter()
    with ProcessPoolExecutor(max_workers=PARALLEL) as pool:
        for done, job in enumerate(as_completed(pool.submit(run_one, i) for i in numbers), 1):
            i, result, seconds = job.result()
            results[match.outcome(result)] += 1
            print(f"[{done}/{TOTAL_GAMES}] game {i}: {result}  ({seconds / 60:.1f} min)")
    summary = (f"{match.players()}, games {first}..{first + TOTAL_GAMES - 1}\n"
               f"Claude wins: {results['win']}   draws: {results['draw']}   losses: {results['loss']}\n"
               + "".join(f"other: {r} x{n}\n" for r, n in results.items() if r not in ("win", "draw", "loss")))
    print("\n" + summary)
    with open(match.games_file(f"summary_{first}-{first + TOTAL_GAMES - 1}.txt"), "w", encoding="utf-8") as f:
        f.write(summary)

if __name__ == "__main__":   # needed on Windows: worker processes re-import this file
    main()
