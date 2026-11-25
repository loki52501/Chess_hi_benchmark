# PLAN: a Claude that learns chess patterns across games

This file is the full plan for the next version of this repo. It is written for two readers:
me (Lokesh), so I remember what I decided, and the Claude Code session that builds it.

## 1. What I am about to do (plain words)

Today the repo is a basic harness: `match.py` lets Claude play Stockfish (skill 10) one move per
`claude -p` call, `review.py` grades a finished game move by move the way chess.com does
(Great / Best / Mistake / Blunder ..., accuracy, phases), `series.py` plays many games in a row.
Claude loses almost every game, mostly by many small errors in the middlegame, and it learns nothing
between games.

I am adding a learning system on top of it:

1. **Knowledge as classes, in YAML.** Claude's chess knowledge lives in `knowledge/memory.yaml` as a
   class tree (abstract parents, children that inherit). Claude owns this structure and may reshape it.
2. **GameBoard decides.** One decision-maker class applies the knowledge in a fixed order on every
   move: scan for opportunities, veto unsafe moves, follow the plan, apply patterns, tie-break.
3. **Retrieval is separate from memory.** `knowledge/retrieval.yaml` is the policy that picks the few
   entries that matter for the current position, inside a token budget. Memory can grow; the move
   prompt cannot. Claude researches and improves the retrieval technique itself.
4. **Three phases.** Opening, middlegame and endgame each have their own knowledge, retrieval settings
   and metrics.
5. **Learning from both sides.** After every game an engine review finds Claude's own mistakes, the
   opponent's strong moves, and the opponent's mistakes Claude punished or missed. Each one updates
   the knowledge layer that failed.
6. **Replay drills.** After a loss, Claude replays from the turning point until it wins (up to 10
   attempts), writing down each time what it got wrong, what the opponent did well, what it should
   play, and the general fix.
7. **Run in the cloud.** I push this to GitHub and run the series on an AWS EC2 Linux machine.

The engine never helps Claude during play. It only grades afterwards.

## 2. Hard rules

- During a game or a drill attempt, no engine output reaches Claude and the engine never chooses,
  suggests or evaluates Claude's moves. Engine analysis is for the review, the postmortem and the
  drill analysis only.
- Do not change Stockfish's skill level or its time per move.
- Keep the existing style: small files, plain functions, settings as module constants at the top,
  comments in plain English. Keep `match.py`, `review.py`, `series.py`, `parallel.py`, `gui.py`
  working after every step. Do not touch `lichess-tauri/`.
- Must run on Linux (AWS) and Windows. No Windows-only paths; `STOCKFISH` comes from the
  environment or the PATH (already the case in `match.py`).
- No E2B. Deployment target is AWS EC2 (Section 13).
- Secrets (`ANTHROPIC_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN`, AWS keys) live in `.env` or the instance
  environment, never in the repo. `.env` stays in `.gitignore`.
- One commit per build step, tests passing after each. Do not push; I push myself.

## 3. Phases

`phase.py` decides the phase each move with python-chess only (move the logic out of `review.py`
so play and review share it):

- opening: fullmove <= 12, fewer than 2 minor pieces traded per side, neither king under direct attack
- endgame: no queens, or non-pawn material <= 13 per side
- middlegame: everything else

Log every phase transition (move number and what caused it). A trade that would change the phase is
a decision point (Section 6, step 3).

## 4. Knowledge: `knowledge/memory.yaml` (the store only)

Starting class tree. It is a starting point; Claude may change it (Section 10).

```
Concept            id, name, phase[], applies_when, how_to_use, index, stats, examples, cost_tokens
 ├─ Invariant      priority: veto     check, on_fail              (max 8, all phases)
 ├─ Opportunity    priority: scan     check, exploit              (max 4, all phases)
 ├─ Plan           priority: direct   goal, steps, abandon_if, imbalances
 ├─ Pattern        priority: advise   kind, exploit, defend, imbalances
 ├─ OpeningLine    priority: direct   moves (from my side), ideas, outcome, deviations
 └─ EndgameRef     priority: advise   material_signature, fen, principle, plan
```

The contract every leaf entry must meet, whatever its class (this is all the code enforces):

- `id`, `class`, `phase[]`
- `applies_when`: the situation described as a pattern, not as one game's squares
- `how_to_use`: what to do. Patterns carry both directions: `exploit` (the enemy is vulnerable) and
  `defend` (I am vulnerable)
- `index`: what retrieval needs to find it (`tags_required`, `tags_boost`, `imbalance_profile`,
  `move_prefix` for openings, `material_signature` for endgames)
- `stats`: `mine {used, missed_chance}`, `theirs {defended, suffered}`, `retrieved`, `cited`,
  `helped`, `retrieval_misses`, `confidence` (0..1)
- `examples`: `[{game, move, fen, side}]`. Exact squares are allowed only here.
- every class has a parent chain ending at `Concept`, at most 4 levels deep

Sections of the file: `schema_version`, `changelog`, `classes`, `invariants`, `opportunities`,
`imbalances`, `opening`, `middlegame`, `endgame`.

`imbalances` is the position model, 8 dimensions scored -2..+2 for each side: king_safety, material,
pawn_structure, piece_activity, space, open_lines, passed_pawns, initiative. Each has a definition,
scoring guidance, and up to 3 calibration examples per phase.

Seeding (general chess knowledge only, nothing game-specific):

- about 6 to 8 invariants (no undefended pieces, enemy forcing moves answered, king not opened
  without a reason, trade only when the imbalances favour me, enemy passed pawns under control ...)
- 2 to 3 opportunities (a piece left loose by the last move, a removed defender, a newly exposed king)
- about 12 plans (opposite-side castling attack, central break, minority attack, play against an
  isolated pawn, use an open file, convert material by trading pieces, activate the king in a rook
  endgame, blockade a passed pawn, fortress when down material ...)
- a handful of patterns with parents (DoubleAttack -> KnightFork, Pin, BackRank, Overload ...)
- about 10 endgame references (Lucena, Philidor, opposition, the square, outside passer, rook behind
  passer, wrong bishop + rook pawn, K+P key squares). Check every FEN with python-chess.
- **no opening lines.** Only general opening principles (develop, centre, castle, do not move a piece
  twice without a reason, do not lose material early). Claude builds its own repertoire (Section 9).

Validate `memory.yaml` against a schema on load and fail loudly on bad structure.

## 5. Retrieval: `knowledge/retrieval.yaml` (the policy only) and `retrieval.py`

`features.py` computes a position signature with python-chess: phase, material signature, castling
sides, structural tags (opposite_castling, king_exposed, enemy_passer_6th, open_file_to_my_king,
piece_undefended, knight_forkable_majors, pawn_storm_toward_my_king ...) and what it can of the
imbalance vector (material, passed pawns, open files, king attackers, mobility) as hints.

Starting technique:

1. Stage 1, hard filter: phase match plus at least one required tag (or a move-prefix match in the
   opening, a material-signature match in the endgame).
2. Stage 2, ranked score: tag overlap, imbalance similarity, class priority, confidence, novelty.
3. Budget-aware packing by priority, per phase:
   - opening: 600 tokens, order invariant failures, opportunities, opening line, patterns
   - middlegame: 1200 tokens, order invariant failures, opportunities, active plan, patterns
   - endgame: 1000 tokens, order invariant failures, opportunities, active plan, endgame refs, patterns
4. Cache: reuse the last retrieval when the tags are the same and the imbalance vector barely moved
   (always re-run invariants and opportunities).
5. Feedback: retune the weights every 5 games from cited/helped stats and retrieval misses.

`retrieval.py` reads both YAML files, flattens inheritance (each leaf gets its parents' fields, the
prompt only sees resolved leaves), packs within budget, and logs the top 10 scores and what was
packed for every move.

**Retrieval research task (Claude improves on the starting technique, with evidence).** Once 10
games exist, and again every 10 games: build a labelled benchmark from the postmortems (position ->
relevant entries); measure recall@budget, precision, retrieval-miss rate, tokens packed and latency
per phase; compare at least 3 variants (tags only, tags + vector, tags + vector + learned weights,
plus one idea of Claude's own such as position archetypes, or Claude naming the position type in a
few tokens first); put the winner in `retrieval.yaml` and write `RETRIEVAL.md` with the table.

## 6. GameBoard: the decision maker (`gameboard.py`)

GameBoard owns the per-game state and applies the knowledge in this order every move:

1. **Opportunity scan.** Did the opponent's last move loosen a piece, remove a defender or expose
   the king? Code computes what it can and passes it as hints.
2. **Invariant veto.** Code checks what it can (pieces left hanging by a candidate, unanswered
   checks), Claude checks the rest. A failing candidate is rejected.
3. **Transition check.** If a candidate trades into a different phase, Claude compares the
   imbalances after the trade with the current ones.
4. **Plan direction.** Keep, switch or abandon the active plan (switch when it has stalled 6+ moves
   or its `abandon_if` is true).
5. **Patterns.** `exploit` for my chances, `defend` against the opponent's.
6. **Tie-break.** Prefer the candidate that improves my imbalance vector most.

Per-game state, `games/state_<i>.yaml`, updated from Claude's reply each move: move, phase,
imbalances (me, them), active plan (id, since move, progress), commitments, watchlist (the opponent's
threats and ideas), the last 5 self-assessments (eval, trend, why), phase history.

## 7. Move prompt and reply

Prompt order: who the opponent is -> board, FEN, legal moves, last 15 moves -> game state ->
retrieved knowledge -> a short phase block -> the answer format.

Reply (simple tags; knowledge is YAML, but Claude's per-move reply is not, because YAML written on
the fly breaks on indentation):

```
<scan>opportunities from the opponent's last move, or none</scan>
<veto>candidates rejected by invariants, or none</veto>
<imbalances>only the dimensions that changed, me/them, one reason each</imbalances>
<plan>keep | switch Pn | abandon, with a reason</plan>
<patterns>ids used, and how (exploit or defend)</patterns>
<candidates>2-3 moves, each with the opponent's best reply</candidates>
<state>new commitments; watchlist</state>
<assessment eval="" trend="better|same|worse" why=""/>
<cited>ids used</cited>
<move>SAN</move>
```

Only `<move>` is required (same retry logic as today's `MOVE:` line; keep accepting `MOVE:` too).
If other fields are missing, keep the previous state. Write one line per Claude move to
`games/moves_<i>.jsonl` (ply, self_eval, trend, why, retrieved, cited, phase, plan); `review.py`
already reads that file.

Effort: opening low, middlegame medium, endgame high.

Context budget: the move prompt stays under 4,000 input tokens (prompt text, estimated at 4
characters per token); the reply under 600 output tokens in the middlegame and endgame, under 250 in
the opening. Log tokens per move. A test replays a 60-move game and fails if the budget is exceeded.

Keep the current plain prompt behind `PROTOCOL = "basic"` for comparison; the new one is `"full"`.

## 8. Review (`review.py`, keep and extend)

Already there: win% classifier, move classes, accuracy, phases, annotated PGN, calibration, missed
slides, recaptures never Great. Add:

- accuracy and class counts per 10-move segment as well as per phase
- the turning point: the last Claude move with win% >= 45 before the position never recovered
- opponent mistakes: each Stockfish Inaccuracy / Mistake / Blunder, and whether Claude's next move
  punished it (Best or Great) or missed it
- only-legal moves are never Great

## 9. Postmortem (`learn.py`): learning from both sides

Learning items from the review:

- `my_blunder`: Claude's Inaccuracy / Mistake / Blunder / Miss
- `their_good_move`: Stockfish's Great moves, sent with Claude's previous 2 moves
- `their_blunder_missed`: a Stockfish mistake Claude failed to punish
- `their_blunder_punished`: a Stockfish mistake Claude did punish
- `missed_slide`: the position got worse while Claude's own trend said same or better

Each item gets exactly one root cause, with its phase: invariant_broken, opportunity_missed,
imbalance_misjudged, plan_wrong, plan_execution, pattern_missed, transition_error,
opening_deviation, endgame_technique, or retrieval_miss (the right entry existed but was not shown).

Update only the layer that failed, in this order of preference:

1. stats, always (mine / theirs / confidence)
2. reword an existing entry, only if it failed 2+ times in the same circumstances
3. add a child or an example under an existing parent
4. a new top-level class, only if nothing fits
5. a retrieval miss changes retrieval stats, not knowledge

Up to 6 content changes per game. Claude chooses which matter most, but when the game had both, at
least one must come from its own mistakes and one from the opponent's moves.

Openings: after every game Claude records its own opening as an entry (the moves from its side, the
ideas, the win% when the opening ended, where it or the opponent deviated). Lines that go well gain
confidence and are retrieved by move prefix; lines that go badly get a "deviate here" note with
Claude's own fix.

The postmortem prompt contains only the flagged moves with local context and only the memory entries
they touch (under 12,000 input tokens). Claude writes YAML here; validate it against the contract,
re-ask once with the error if it fails, and keep the old memory if it fails again. Snapshot the
knowledge folder to `games/knowledge_after_game_<i>/` and log every change with its root cause in
`games/learn_<i>.log`.

## 10. Claude owns its knowledge structure

- In the postmortem Claude may add entries and examples and reword entries (content changes).
- Every 5 games a separate **refactor** step shows Claude its whole class tree with stats. It may
  create, merge, split, rename and move classes and add fields, with a written reason.
- Code applies the refactor, re-validates the contract, re-runs the retrieval benchmark, and keeps
  the refactor only if recall@budget does not drop by more than 5%. Otherwise it rolls back and logs
  why.
- `memory.yaml` carries `schema_version` and a `changelog`. Snapshot before every refactor.
- `python memory_tool.py tree | diff <a> <b> | rollback <snapshot> | validate`.

## 11. Replay drills (`drills.py`), after every lost game

- Checkpoint: the turning point from the review (FEN, move, win%, phase).
- Target: **win** from the checkpoint. Up to **10 attempts**, a different Stockfish seed each time.
  Each attempt uses the normal pipeline (retrieval, GameBoard, state) and plays to the end.
- Before the first attempt and after every failed one, Claude writes a drill analysis. For it Claude
  gets the engine review of the failed attempt (move classes, best moves, lines at the key moments):

```
<my_mistake>which moves went wrong and what I believed when I chose them</my_mistake>
<opponent_good_move>what the opponent did well and what the idea was</opponent_good_move>
<what_i_should_play>the moves and plan I should play from here, with reasons</what_i_should_play>
<general_fix>how to play this KIND of position, written so it applies to other games</general_fix>
<changed_since_last_attempt>what I am doing differently this time</changed_since_last_attempt>
```

- The `general_fix` goes into `memory.yaml` through the same contract (up to 3 changes per drill,
  counted separately from the game's 6).
- On a win: a transfer test on 3 positions from other games with a similar signature. The knowledge
  counts as learned (confidence raised) only if 2 of 3 are handled (not lost, eval held within 10
  win%). If transfer fails, the knowledge stays at low confidence and the drill is queued again.
- No win after 10 attempts: mark it unsolved, keep the best attempt and every analysis, put it in
  `drills/queue.yaml`, and retry after 5 more games.
- Drill files: `games/drills/drill_<game>_<move>.yaml`. Drill results are reported separately and
  never counted in the series win/draw/loss.

## 12. Run loop, stopping, metrics

`series.py`, for each game: play (colours alternate) -> review -> postmortem -> if lost, drill ->
retrieval tuning and refactor every 5 games -> snapshot -> next game. Keep checkpoint and resume.

- `--no-drills`, `--drills-only`, `--games N`
- a `games/STOP` file is checked between moves and stops the series cleanly (stopping it from
  outside has been hard)
- `games/status.json`, rewritten after every move: game, move, phase, colour, series score so far.
  This is how I check on a cloud run.

Metrics per game and over time (`metrics.py`, written to `games/metrics.csv` and printed): results
by colour; accuracy overall, per phase and per 10-move segment; blunders, mistakes and inaccuracies
per 40 moves per phase; opponent mistakes punished vs missed; Great and Miss counts; invariant
breaks; plan switches; calibration (self-eval vs engine); retrieval recall, precision and misses per
phase; drill attempts-to-win, solved/unsolved, transfer rate; tokens, cost and seconds per move per
phase.

`experiment.py`: baseline (basic prompt, no knowledge) vs +knowledge vs full (with drills), 10 games
each, alternating colours, each in its own games folder and its own copy of `knowledge/`.

## 13. Cloud: AWS EC2 (no E2B)

- `deploy/aws_setup.sh`: for a fresh Ubuntu EC2 instance. Installs Python, `python-chess`, `pyyaml`,
  `pytest`, Stockfish (apt, falling back to the official GitHub build), Node and the Claude Code CLI.
  Checks that `stockfish` answers `uci` and that `claude -p "say ok"` answers before finishing.
- Auth comes from `.env` (`ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN`); `deploy/env.example`
  lists the variables. Nothing secret in the repo.
- `deploy/run.sh start | stop | status | logs`: starts `series.py` under `nohup` (or tmux) so it
  survives the SSH session, `stop` creates `games/STOP`, `status` prints `games/status.json`.
- Optional: if `S3_BUCKET` is set, sync `games/` and `knowledge/` to S3 after every game, so results
  survive the instance.
- `deploy/README.md`: instance size (2 vCPU / 4 GB is enough for one game at a time), the exact
  commands from a fresh instance to a running series, and how to pull results back.

## 14. Build order (one commit per step, tests passing after each)

1. `phase.py`, review additions (Section 8)
2. `knowledge/memory.yaml` schema, class flattening, seeding, `memory_tool.py`
3. `features.py`, `knowledge/retrieval.yaml`, `retrieval.py`, token-budget tests
4. game state, `gameboard.py`, new prompt and reply parsing, `moves_<i>.jsonl`
5. `learn.py` postmortem with both-sides learning, root causes, opening repertoire
6. `drills.py`
7. refactor step and the retrieval benchmark / research task
8. `series.py` loop, STOP file, status, `metrics.py`, `experiment.py`
9. `deploy/` for AWS
10. `PIPELINE.md`: architecture, file formats, how a move flows through it, how learning updates each
    layer, how drills work, how to run, stop and resume, and Claude's current class tree

Tests must not need a live Claude or network: fake `match.ask_claude` with canned replies. Tests that
need Stockfish skip themselves when it is not installed.

## 15. When the build is done

- `python -m pytest` passes.
- A dry run with a fake Claude plays a full game through the whole loop (play, review if Stockfish is
  available, postmortem, drill) without errors.
- `PIPELINE.md` and `deploy/README.md` are written.
- Tell me what was built per step, anything skipped and why, and the exact commands to run locally
  and on AWS.
