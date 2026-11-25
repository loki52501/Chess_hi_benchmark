# PIPELINE: how Claude plays, reviews, learns and drills

Claude plays Stockfish (skill 10, 0.1 s per move) one move per `claude -p` call. Its chess knowledge lives in
`knowledge/` as a class tree in YAML; for every move a retrieval policy picks the few entries that fit the position,
and a decision maker (GameBoard) applies them in a fixed order. After every game an engine review grades every move,
a postmortem updates only the knowledge layer that failed, and after a loss Claude replays the turning point until it
wins. **The engine never helps during play**: it grades afterwards (review, postmortem, drill analysis, transfer test).

## Architecture

```
                     knowledge/memory.yaml   (classes + entries: what Claude knows)
                     knowledge/retrieval.yaml (policy: how entries are picked)
                               |                         ^            ^
                 features.py --+--> retrieval.py         |            |
                 (tags, signature)  (filter, score, pack)|            |
                               |                         |            |
  series.py ---> match.py ---> gameboard.py ---> claude -p            |
   (loop,         (game,        (state, code checks,      |            |
    checkpoint,    PGN, logs)    prompt, reply parsing)   |            |
    STOP, status)      |                                  |            |
                       v                                  |            |
                  review.py (Stockfish depth 18) ----> learn.py (postmortem) --> memory.yaml
                       |                                  |
                       +-------> drills.py (turning point replays, transfer test) --+
                       |
                  benchmark.py (retrieval research, retune) / refactor.py (class tree) / metrics.py
```

| file | job |
|---|---|
| `match.py` | one game: Stockfish, the Claude CLI call, logs, PGN, resume, `games/STOP`; `PROTOCOL` = `full` or `basic` |
| `phase.py` | opening / middlegame / endgame with python-chess only, phase transitions and their causes |
| `features.py` | the position signature: phase, material signature (`KRP-KP`), castling sides, 43 tags, imbalance hints |
| `memory.py` | loads `memory.yaml`, fills defaults, checks the contract (fails loudly), flattens inheritance |
| `retrieval.py` | stage 1 filter, stage 2 score, budget-aware packing, cache, per-move log |
| `gameboard.py` | the decision maker: per-game state, code checks, the move prompt, reply parsing |
| `review.py` | chess.com-style classes per move, accuracy, phases, segments, turning point, opponent mistakes |
| `learn.py` | the postmortem: items from both sides, one root cause each, validated knowledge changes, openings |
| `drills.py` | replays from the turning point, drill analyses, transfer test, the drill queue |
| `benchmark.py` | labelled positions, recall@budget etc., the retrieval research task, retuning |
| `refactor.py` | every 5 games Claude may reshape its class tree; rolled back if retrieval gets worse |
| `series.py` | the run loop with checkpoints, `status.json`, S3 sync |
| `metrics.py`, `experiment.py` | metrics per game and over time; baseline vs knowledge vs full |
| `memory_tool.py` | `tree`, `diff`, `rollback`, `validate` |
| `gui.py`, `parallel.py` | watch a game on a board; several games at once |

## How one move flows

1. **Phase and signature** (`features.signature`): phase with its reason (a change is logged as `[phase]`), material
   signature, castling sides, tags such as `opposite_castling`, `king_exposed`, `enemy_passer_6th`,
   `knight_forkable_majors`, `last_move_loosened`, and imbalance hints (material, passed pawns, open lines, king
   attackers, mobility).
2. **Retrieval** (`retrieval.Retriever.retrieve`):
   - stage 1: the entry's phase matches, and at least one `tags_required` tag is true (or the opening `move_prefix`
     matches, or the endgame `material_signature` matches); entries without any of these apply everywhere in their phases
   - stage 2: `tags x matched tags + vector x imbalance similarity + priority + confidence + novelty`
     (weights in `retrieval.yaml`)
   - packing inside the phase budget (opening 600, middlegame 1200, endgame 1000 tokens), group by group:
     invariants, opportunities, the opening line / plan, endgame references, patterns
   - a cache reuses the last pick when the tags are the same and the hints barely moved, but always re-runs
     invariants and opportunities
   - the top 10 scores and what was packed go to `claude_<i>.log` (`[retrieval]`)
3. **GameBoard** (`gameboard.GameBoard.choose_move`) builds the prompt in this order: who the opponent is; the last 15
   moves, board, FEN, legal moves; the game state (active plan, flagged STALLED after 6 moves; imbalances me/them;
   commitments; watchlist; the last 5 self-assessments); code checks done with python-chess (what the opponent's last
   move left loose, candidates that leave a piece hanging, captures that change the phase); the retrieved knowledge as
   resolved leaves; a phase block; the answer format. The prompt stays under 4,000 tokens (a test replays 60 moves).
4. **Claude answers** (effort: opening low, middlegame medium, endgame high) with
   `<scan> <veto> <imbalances> <plan> <patterns> <candidates> <state> <assessment eval trend why/> <cited> <move>`.
   Only `<move>` is required (`MOVE:` still works); an illegal or missing move is asked again, up to 3 times.
5. **State update**: changed imbalances, plan keep / switch / abandon, new commitments and watchlist items, the
   assessment. Missing fields keep the previous state. Saved to `games/state_<i>.yaml`.
6. **Logs**: one line in `games/moves_<i>.jsonl` (ply, phase, retrieved, cited, self_eval, trend, why, plan, prompt
   tokens, tokens, cost, seconds); the reply and its cost in `claude_<i>.log`.

## How learning updates each layer (after every game)

1. **Review** (`review.py`, Stockfish depth 18, MultiPV 2): a class for every move of both sides (Book, Great, Best,
   Excellent, Good, Inaccuracy, Mistake, Miss, Blunder; recaptures and only moves are never Great), accuracy overall,
   per phase and per 10 moves, the turning point (Claude's last move at 45%+ before it never recovered), every
   Stockfish mistake and whether Claude punished it, calibration of Claude's own evals, missed slides.
2. **Items** (`learn.items`): `my_blunder` (M), `missed_slide` (S), `their_good_move` (G, with Claude's two previous
   moves), `their_blunder_missed` (X), `their_blunder_punished` (P), each with its local context and the entries that
   were retrieved and cited at that move.
3. **Claude's postmortem** gives each item one root cause (invariant_broken, opportunity_missed, imbalance_misjudged,
   plan_wrong, plan_execution, pattern_missed, transition_error, opening_deviation, endgame_technique, retrieval_miss)
   and updates only the failing layer:
   - **stats, always**: `retrieved / cited / helped` from `moves_<i>.jsonl`; per item `used`, `missed_chance`,
     `defended` or `suffered`, which also moves `confidence` by 0.05
   - **reword** an entry only after it failed 2+ times; **add** a child or an **example** under an existing class;
     **add a class** only if nothing fits; a **retrieval miss** changes retrieval stats, not knowledge
   - at most 6 content changes per game; when the game had both kinds of items, at least one from Claude's own
     mistakes and one from the opponent's moves
   - every change is checked against the contract (squares only in examples, patterns with exploit and defend, known
     classes, ...); a bad answer is re-asked once, then the old memory is kept
4. **Opening repertoire**: Claude's own opening becomes an `OpeningLine` (its moves, the line, the win% when the
   opening ended); the same line in a later game gains confidence when it goes well and gets a "deviate here" note with
   Claude's fix when it goes badly. Lines are retrieved by move prefix.
5. **Benchmark labels**: each item's position with the entries that mattered goes to `games/benchmark.jsonl`.
6. **Snapshot**: `games/knowledge_after_game_<i>/`, the changes with their root causes in `games/learn_<i>.log`,
   a summary in `games/postmortem_<i>.json`.

Every 5 games: **retune** (learned weights, kept only if recall improves) and the **refactor** step (Claude may create,
merge, split, rename and move classes, move entries, add fields; snapshot first; rolled back if the contract breaks or
recall@budget drops by more than 5%; a kept refactor bumps `schema_version`). Every 10 games: the **retrieval
research** compares tags only, tags + vector, learned weights and archetype memory on held-out positions, keeps the
winner in `retrieval.yaml` and writes `RETRIEVAL.md`.

## How drills work (after a lost game)

- Checkpoint: the turning point (FEN, move, win%, phase). Target: **win** from there, up to 10 attempts, each through
  the normal pipeline from the FEN. Stockfish has no seed option, so attempts differ through its own skill-level
  randomness.
- Before the first attempt and after each failed one Claude writes `<my_mistake> <opponent_good_move>
  <what_i_should_play> <general_fix> <changed_since_last_attempt>` with the engine review of the failed attempt. The
  plan and the opponent's idea seed the next attempt's commitments and watchlist.
- The general fix enters `memory.yaml` through the same contract (at most 3 changes per drill) at confidence 0.3.
- On a win: a transfer test on 3 positions from other games with the same phase and material signature (10 Claude
  moves each; handled = not lost and the win% held within 10). 2 of 3 handled -> confidence 0.6. Otherwise it stays low
  and the drill is queued again.
- No win in 10 attempts: unsolved; the best attempt and every analysis are kept, and the drill goes to
  `games/drills/queue.yaml` for 5 games later. Drill results never count in the series score.

## Files

| file | format |
|---|---|
| `knowledge/memory.yaml` | `schema_version`, `changelog`, `classes` (parent, priority, max, fields, defaults), `imbalances` (8 dimensions), `invariants`, `opportunities`, `opening`, `middlegame`, `endgame` (entries: id, class, name, phase[], applies_when, how_to_use, index{tags_required, tags_boost, imbalance_profile, move_prefix, material_signature}, stats{mine, theirs, retrieved, cited, helped, retrieval_misses, confidence}, examples[], plus class fields) |
| `knowledge/retrieval.yaml` | technique, budgets, order, weights, priority values, cache, tuning (and archetype counts once researched) |
| `games/game_<i>.pgn/.log`, `claude_<i>.log` | the game, its move list, every prompt and answer with `[retrieval]`, `[phase]`, `[budget]` lines |
| `games/moves_<i>.jsonl` | one line per Claude move (see step 6 above) |
| `games/state_<i>.yaml` | the GameBoard state |
| `games/review_<i>.jsonl/.json`, `game_<i>_annotated.pgn` | the review per move / per side, the annotated game |
| `games/learn_<i>.log`, `postmortem_<i>.json`, `knowledge_after_game_<i>/` | the postmortem |
| `games/benchmark.jsonl` | `{game, item, fen, color, relevant: [ids]}` |
| `games/drills/drill_<game>_<move>.yaml`, `queue.yaml` | a drill (attempts, analyses, changes, transfer), the retry queue |
| `games/series_checkpoint.json`, `status.json`, `metrics.csv` | series progress, the live status, metrics per game |

## Run, stop, resume

```bash
python match.py                          # one game (PROTOCOL=full by default; PROTOCOL=basic for the plain prompt)
python gui.py                            # one game on a board
python review.py 3                       # review game 3
python series.py                         # 50 games with learning and drills
python series.py --games 10 --no-drills  # 10 games without drills
python series.py --drills-only           # only the queued drills
python metrics.py                        # metrics.csv and the summary
python experiment.py --games 10          # baseline vs knowledge vs full, each in games_<config>/
python memory_tool.py tree               # Claude's class tree with stats (also: diff, rollback, validate)
python -m pytest                         # the tests (no Claude or network needed; Stockfish tests skip without it)
```

Stop: create `games/STOP` (or `bash deploy/run.sh stop`, or Ctrl+C); the series stops between moves. Resume: run the
same command again; `games/series_checkpoint.json` records every step, so it continues the game in progress or the
postmortem / drill that was interrupted. On AWS see `deploy/README.md`.

## Claude's current class tree

Seeded with general chess knowledge only (41 entries, no opening lines); Claude reshapes it as it learns
(`python memory_tool.py tree` prints the live version with every entry and its stats):

```
Concept
  EndgameRef [advise]          10 entries (Lucena, Philidor, opposition, the square, outside passer, ...)
  Invariant [veto]              7 entries (max 8)
  OpeningLine [direct]          0 entries - Claude builds its own repertoire
  Opportunity [scan]            3 entries (max 4)
  Pattern [advise]
    BackRank                    1 entry
    DoubleAttack                1 entry
      KnightFork                1 entry
    Overload                    1 entry
    Pin                         1 entry
  Plan [direct]                12 entries
    OpeningPrinciple            4 entries
```
