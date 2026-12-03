# Chess_hi_benchmark

Claude (`claude-opus-5-5`) plays Stockfish one move at a time through `claude -p`, with no tools and no engine
during play. Between games it reviews its own games, writes lessons into a memory, and drills the positions it
lost. This loop is the recursive self-improvement (RSI) part. The benchmark asks one question: **does carrying
lessons from game to game make Claude win more?**

- Full results and worked examples: [`reports/REPORT.md`](reports/REPORT.md)
- How a move is made in detail: [`PIPELINE.md`](PIPELINE.md); retrieval research: [`RETRIEVAL.md`](RETRIEVAL.md)
- Visual reports: [`reports/memory_vs_control.html`](reports/memory_vs_control.html), [`reports/series_report.html`](reports/series_report.html)

## System design

One game is a loop of single `claude -p` calls against Stockfish. Between games, Stockfish reviews the game and
Claude rewrites its own memory, which the next game reads. The engine is used only as the opponent and after
the game; Claude never sees engine output while it plays.

```mermaid
flowchart TB
    subgraph PEOPLE["Who decides"]
        U["User"]
        MON["Monitoring session<br/>reads results, proposes, relays the user's decisions"]
        ORC["Orchestrator session<br/>runs the series, changes code, tests, restarts"]
        U -->|types instructions| MON
        MON -->|relayed brief| ORC
        ORC -->|diffs, results, questions| MON
    end

    subgraph SERIES["series.py: the loop over games"]
        CK[("games/series_checkpoint.json<br/>level, colour, memory or control, result")]
        LAD["Rating ladder<br/>+100 Elo after a win"]
    end

    subgraph PLAY["Play: one move at a time (match.py, gameboard.py)"]
        F["features.py<br/>board facts by python-chess:<br/>phase, material, about 43 tags"]
        R["retrieval.py + triggers.py<br/>filter, score, pack lessons<br/>into the phase budget"]
        P["gameboard.py<br/>prompt: board, legal moves, game state,<br/>code checks, lessons, answer format"]
        C["claude -p<br/>one call, no tools, no engine"]
        G["guard.py veto + proof.py (D1)<br/>may send the move back once<br/>with a fact named"]
        SF["Stockfish<br/>opponent at the ladder's Elo, 1 s per move"]
        F --> R --> P --> C --> G
        G -->|Claude's move| SF
        SF -->|reply| F
    end

    subgraph LEARN["After the game: learning (the RSI loop)"]
        RV["review.py<br/>Stockfish rates every move,<br/>finds the turning point"]
        PM["learn.py postmortem<br/>Claude writes or edits lessons"]
        DR["drills.py + puzzle.py<br/>puzzle from the turning point,<br/>judge checks the reason"]
        TR["transfer.py<br/>test on new positions,<br/>retests 3 and 10 games later"]
        AS["assess.py + tuning.py<br/>assessor adjusts knowledge and tuning"]
        MT["Every 5 games: refactor.py, benchmark.py<br/>reshape the class tree, retune retrieval"]
        RV --> PM --> DR --> TR --> AS
        AS --> MT
    end

    MEM[("knowledge/memory.yaml<br/>lessons, examples, trigger rules,<br/>refuted moves")]
    LOGS[("games/<br/>PGN, moves_i.jsonl, lessons_i,<br/>review_i.json")]

    ORC -->|start, stop, resume| SERIES
    SERIES -->|next game: level, colour,<br/>memory on or off| PLAY
    PLAY -->|finished game| LOGS
    LOGS --> RV
    MEM -->|read at every move<br/>off in control games| R
    MEM -->|refuted moves| G
    PM -->|new and edited entries| MEM
    AS -->|fixes| MEM
    MT -->|structure, weights| MEM
    RV -->|result| LAD
    LAD --> CK
    LOGS -->|metrics.py: memory against control| MON
```

- **Play** is engine-free on Claude's side: `features.py`, `triggers.py`, `guard.py` and `proof.py` use only
  python-chess, and code supplies facts, never advice.
- **Memory** is the only link between games and between calls, because every `claude -p` call starts fresh.
- **Control games** (every 5th) run the same play loop with memory off, which is what the headline comparison
  measures.
- **People:** the user's instructions reach the code through the two sessions at the top;
  [`HUMAN_DECISIONS.md`](HUMAN_DECISIONS.md) lists each one and how it travelled.

## Headline results (games 1–51)

| | Memory + RSI | Control (memory off) |
|---|---|---|
| Games | 42 | 9 |
| Wins / draws / losses | **13 / 2 / 27** | **0 / 0 / 9** |
| Score vs Stockfish 1620–2120 | 54% (13 games) | 0 of 4 |
| Score vs Stockfish 2420–2520 | 20% (10 games) | 0 of 3 |
| Score vs Stockfish 2620 | 0 of 13 | 0 of 2 |
| Accuracy | 92.6 | 92.4 |
| Mistakes + blunders per game | 2.1 | 3.1 |
| Bad moves per move (Mistake, Blunder, Miss) | 4.8% | 4.5% |
| Eval error, mean absolute (pawns) | 1.59 | 1.53 |

- Highest Stockfish level beaten: **2520** (game 36). The ladder ended at 2620.
- If control games won as often as memory games at the same level, the chance that all 9 fail to win is about 4%.
- **Reading:** memory and RSI changed *results*, not average move quality. Claude avoided a few specific, repeated
  errors and converted won positions, but each move was played just as accurately with or without memory. Neither
  mode won at 2620.
- **Replay of game 51** from move 30 (+4.3 for Claude), with lessons written from game 51's own errors in memory:
  the original was lost, the replay was **won by checkmate**, with 0 mistakes in 27 moves (endgame accuracy 74.8 → 96.6).
- **Final test game (game 52):** control (no memory), effort max, Claude Black vs Stockfish 2720. **Lost 1-0, Claude
  resigned at move 66** (option offered from move 61). Accuracy 91.9, 2 Mistakes, 8 Inaccuracies, 0 Blunders; level by
  the engine until 37...Qf6, then a lost queen ending against an a-pawn. Eval correlation 0.91 but the size understated
  (−0.7 to −2.1 while the engine went to −8). Cost $87.80, 12.1 h, 4.3M output tokens. Series total: control 0/0/10.
- **Games 53–55** ([`reports/GAMES_53_55.md`](reports/GAMES_53_55.md)): memory + max effort **drew with Stockfish
  2720** (game 53, threefold repetition, eval MAE 0.77, $143.88). Self-chosen effort (medium) lost to 2620 in 38 moves
  (game 54, $2.62). A medium-plus-max "consult" scheme was a pawn down by move 15 in game 55, which the user stopped
  at move 23. Series record: memory 13 / 3 / 28 (44 games).

## Evaluation metrics

All grading happens after the game with Stockfish at depth 18 (`review.py`). No engine is used at play time.

| Metric | Definition |
|---|---|
| Win% | `50 + 50·(2/(1+e^(−0.00368·cp)) − 1)`, from the mover's side |
| Move class | from the win% the move loses: Inaccuracy 5–10, Mistake 10–20, Blunder 20+; a Miss is a missed winning chance; Best/Great/Excellent/Good below 5 |
| Accuracy | chess.com-style accuracy from per-move win% loss, overall, by phase and per 10-move segment |
| M+B per game | Mistakes + Blunders by Claude in a game |
| Bad-move rate | (Mistakes + Blunders + Misses) / Claude moves; corrects for game length |
| Score | win 1, draw ½, loss 0, compared at the same Stockfish level |
| Calibration | Claude states an eval (pawns, own side) every move; MAE and correlation against the engine, plus "missed slides" where its eval stayed flat while the engine's fell |
| Turning point | the move where the game's win% fell the most for good |
| Lesson use | per move: retrieved, cited, trigger true/false, followed / rejected (from the lesson check while it was on) |
| Drill transfer | after a drill, a test on 8 related positions with no hints; "learned" means it passes |
| Cost | output tokens, seconds and dollars per move, by phase and per game |

## How a move is made

1. `features.py` reads the board with python-chess: phase, material signature (`KRRNP-KRRBP`), castling, about 43
   yes/no tags (`piece_undefended`, `king_exposed`, …), imbalance hints.
2. `retrieval.py` picks lessons from `knowledge/memory.yaml` (289 entries): stage 1 filter, stage 2 score, packed
   into a phase budget (opening 600, middlegame 1200, endgame 1000 tokens).
3. `gameboard.py` builds the prompt: board, FEN, legal moves, game state (plan, commitments, watchlist, its own last
   evaluations), code checks (loose pieces, opponent opportunities), the lessons, and the answer format
   (`<scan> <veto> <plan> <candidates> <assessment> <reason> <move>`).
4. One `claude -p` call at the set effort, no tools.
5. The veto list and D1 (`proof.py`, a 1+3 s quiescence search over captures and checks) can send the move back
   once with a fact named.
6. After the game: review, postmortem (`learn.py` writes or edits entries), drills on the turning point
   (`drills.py`, `puzzle.py`, `transfer.py`), and retests of older lessons.

Control games (every 5th game) use the same harness with `match.MEMORY = False`: no lessons, no examples, no veto,
no lookahead. D1 stays on.

## Retrieval techniques and how they changed

| Stage | Technique | Outcome |
|---|---|---|
| Start | Tags + imbalance vector score, phase budgets, fixed group order (invariants, opportunities, plan, patterns) | Baseline |
| Research (`benchmark.py`, 197 labelled positions) | Compared tags only, tags + vector, learned weights, and **archetype memory** (Claude's idea: bonus for entries that mattered in the same phase/castling/queens/material archetype) | Archetype memory adopted; recall@budget 0.44 for all variants, precision 0.264 → 0.269 |
| Tuning by the transfer assessor (`tuning.yaml`) | Bounded changes only: `core_slot` 300 → 200, `weights.tags` 3.5 → 5.0, examples budget 320 and 2 shown, 2 match slots, `never_cited_factor` 0.5 | Kept; each change logged with its drill and reason |
| Core slot | I01 (no undefended pieces) and I08 (count attackers and defenders) in every prompt (`CORE_ALWAYS`) | Kept; shown and cited on almost every error, so reading them did not prevent errors |
| Reserved "learned here" slots (`guard.py`) | Entries learned from the same or a similar position get a guaranteed place | Kept; they can push higher-ranked entries out (game 51 move 35: rank 1 P130 crowded out) |
| Code triggers (`triggers.py`) | Each entry may carry `trigger_code`; false triggers are excluded | Kept |
| Examples (`examples.py`) | Concrete positions behind a lesson shown when similar enough (≥ 0.75) | Kept |
| Neighbours, lookahead outcomes, targets, edge facts | Nearest-neighbour lookup, one-move lookahead labels, target position types, attacking-edge facts | Built and tested; switched off |
| I03 in core, I06 trigger rewrite, I08 reword | Offline tests on error positions | Not adopted (no gain beyond re-ask noise) |
| P144 in core (2026-11-30) | User's principle, worded by Claude: "steer for a winnable endgame, not for loot" | Live since the game 51 replay |
| Lesson log (`lessons.py`) | Per move: every related entry, its score, rank, shown or why not, trigger, cited | Live since 2026-11-30 |

## Changes made during the series

One change was live at a time, each with a 3-game report and a revert rule. From game 42 each was compared offline
against simply re-asking the same prompt, because a re-ask alone changes the move on 3–5 of 24 error positions.

| Change | Result | Status |
|---|---|---|
| D1 threat check (`proof.py`) | 18 fires in 16 games: 5 better, 1 worse | Kept (opening/middlegame live, endgame shadow) |
| Eval-sign line ("+ means you are better") | Fixed flipped Black evals | Kept from game 45 |
| E3 ask-twice (`twice.py`) | 3 fixes, 2 harms in 4 games | Reverted after game 43 |
| Line check | Fixed 1, worsened 2 of 77 positions | Not adopted |
| E2 calibration feedback | Eval moved ~0.2 pawn against a ~2-pawn bias | Not adopted |
| Lesson check (mandatory per lesson) | 1,373 followed; bad-move rate 5.05% followed vs 5.04% not | Removed 2026-11-30 at user request |
| 600-token answer limit | Ignored in practice at high effort (68k–159k tokens per move) | Removed 2026-11-30 |
| `<reason>` tag before `<move>` | Claude states why, what it rejected, what ending it aims for | Live from replay 51r |
| Effort max (`match.BIG_GAMES`), 128k cap, 1,800 s timeout | Game 51: $55, 7.35 h, still lost; one timeout | Per-game setting |
| No move timeout (from game 52 move 46) | Longest call afterwards 1,989 s; move 45 had timed out at 1,800 s | Live |
| Resign option (`match.RESIGN_FROM`, game 52 move 61+) | Claude declined at 61–65 ("a perpetual is realistic"), resigned at 66 with a correct line | Game 52 only |
| Safety-check resume fix (`series.py`) | A resumed game now keeps its recorded setting | Fix |
| Replay from a checkpoint (game 51r) | Won from the position lost in game 51 | Separate record, no learning |
| Resign option from move 1 (games 53+) | Game 54: resigned at 38 with a correct line | Live |
| Draw option + standard threefold / 50-move rules | Game 53 drawn by threefold repetition vs 2720 | Live |
| Premoves (up to 3 predicted reply pairs, no new call) | 7 plies in game 54, 1 in game 55 | Live |
| Effort chosen by Claude (game 54) | Chose medium throughout; lost, $2.62 | Game 54 only |
| Consult scheme: medium, max when material is unequal or on a capture / unsure / resign-draw | `<sure>` 14/14 yes (never triggered); capture trigger saved ~1.6 pawns once | Game 55 (stopped) |

## Running it

```bash
python -m venv .venv && .venv/bin/pip install python-chess pyyaml pytest   # plus Stockfish and the claude CLI
bash deploy/run.sh start          # runs series.py in the background
bash deploy/run.sh stop           # stops after the current move (creates games/STOP)
.venv/bin/python -m pytest -q     # test suite
```

Settings live in `match.py` (model, efforts, big games), `knowledge/retrieval.yaml` and `knowledge/tuning.yaml`.
Secrets go in `.env` (see `deploy/env.example`); `games/` holds generated data and is not committed.
