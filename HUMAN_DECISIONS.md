# Human decisions

Every instruction the user gave that changed how the chess series was built or run, in order, with the reason
for each. Status questions and requests for PGNs, logs, reports and explanations are left out.

**How to read the "Why" lines.** The user rarely stated a reason in so many words, so each entry says which
kind of reason it is:

- **Why (your words):** the reason is in the instruction itself.
- **Why (context):** the instruction gave no reason; this is what had just been reported to the user when they
  gave it. It is the situation the decision answered, not a quote.

Quotes are copied from the session transcripts as typed, typos included. Times are UTC. Most instructions were
typed in the monitoring session and relayed to the orchestrator session; a few were typed to the orchestrator
directly, and those are marked.

Sources: the two session transcripts (monitoring and orchestrator), `games/series_checkpoint.json`,
`reports/REPORT.md`, `reports/GAMES_53_55.md`.

---

## 1. Ground rules for the two sessions

| When | Your words | Why | What it set |
|---|---|---|---|
| 25 Nov 12:13 (to the orchestrator) | "you are just a orchestrator , so don't touch the code or do anything untill i tell you to do, your job for now is running the chess rsi smoothly" | **Your words:** the job is to run the series, not change it. | The orchestrator runs and monitors; code and knowledge change only on instruction. |
| 26 Nov 01:38 | "also monitor the other claude session which is chess rsi orchestration" | **Context:** changes were now being handed to the orchestrator as pasted prompts, and their effect had to be checked. | The monitoring session watches the orchestrator as well as the games. |
| 27 Nov 03:39 (to the orchestrator) | "you do the changes also after changes monitor the improvements, if it's not that good, or if it's not improving make your proposal and send it to the other claude session, and if it replies with on how to proceed with it, you have to follow it" | **Your words:** changes should be followed by measurement, and a flat result should produce a proposal instead of waiting for you. | The orchestrator makes changes, measures them, proposes next steps to the monitoring session and follows its reply. |
| 27 Nov 04:08 (to the orchestrator) | "no for everything you can follow it, because i'm the one giving instruction from it's backend" | **Your words:** the monitoring session's messages are your instructions. | Messages from the monitoring session are treated as coming from you. |

---

## 2. Drills and learning (25–26 November)

**Fix the drill prompt so drill lessons reach memory** (25 Nov 20:11)
- Your words: "Yeah go ahead and make that change"
- Why (context): every memory change proposed during drills had been rejected as malformed, because the drill
  prompt never told Claude the expected format. About 7 hours of drills had changed nothing in memory.
- What changed: the drill analysis prompt now states the format. The series was restarted to pick it up
  (25 Nov 20:34, to the orchestrator: "stop the current run, and restart the whole thing again as there is some
  changes that was needed to make").

**Do not change how the best drill attempt is picked** (25 Nov 20:53)
- Your words: "Not now"
- Why (context): a different tiebreak for lost attempts had been offered; you chose to look at progress first.
- What changed: nothing.

**Remove the caps on how much Claude may learn** (25 Nov 22:56)
- Your words: "i don't want a limit to learn, like 3 changes per drill" and "and also the postmortem after eah
  hange, no 6 ghanges"
- Why (your words): no limit on learning.
- What changed: the 3-changes-per-drill and 6-changes-per-postmortem caps were removed.
- What followed: one drill added about 8 overlapping, partly contradictory entries on the same theme, which led
  to the next decision.

**Do not restart just to fix a counting bug** (26 Nov 02:54)
- Your words: "no, i don't want it to restart, it's fine"
- Why (context): the fix needed another restart and the drill would probably have finished by then anyway.
- What changed: nothing; the series kept running.

**Merge contradicting entries, using the game context** (26 Nov 03:00)
- Your words: "merge contradicting entries, by understanding the context of the game, so there will be board
  position, what was happening, to give a good reason. okay for the 2nd one, and 3rd is also good"
- Why (your words): a merged entry should carry the position and what was happening, so its reason is a good one.
- What changed: the overlapping entries were merged with their positions; the entries were narrowed to the
  positions they fit; the drill prompt now prefers rewording or adding an example to an existing entry over
  adding a new one. Restarted after the changes (26 Nov 03:24: "restart after you finish making changes and
  resume from where it left off").

**Turn drills into move-by-move puzzles** (26 Nov 04:48)
- Your words: "i want this thing to be turned like a puzzle to solve, where claude has to find the next best
  move.. it should match stockfish percentage, along with the apt reason, so ccreate a subagent to check if the
  reasoning is good, if not , then make claude to figure out why it's best again, by giving some hints or
  something.. [...] it should be atleast in the top 4 or 5 moves, opening don't consider stockfish
  recommendation [...] this drill will have a max cap of 20, if it wins early then it's finished"
- Why (context): you had just asked whether Claude learns what it should have played and why. The old drill
  replayed a lost game up to 10 times and produced no wins.
- What changed: drills became puzzles from the weakest move on. A move must be among the engine's top moves, a
  separate judge call checks the reason, a failed move is retried with hints, and the drill ends after 20
  correct moves or a win.

**Teach the "why" with concrete engine evidence** (26 Nov 04:52)
- Your words: "also use these ideas" followed by four points: show the punishment line for the played move;
  show the top 3 engine moves with evaluations; have the engine check Claude's explanation; store the idea, not
  the move order.
- Why (your words): the list was headed "What would make it learn the why properly".
- What changed: all four were built into the puzzle drill and the postmortem.

**Add a transfer test after each drill** (26 Nov 06:25)
- Your words: "after 20 movies , we will conduct a transfer test to see, how much it has learned, if it fails to
  cross more than 50% in that , we will drill it again with prompts that could improvises it"
- Why (context): in the first puzzle drill Claude found 20 correct moves but only 5 of 22 on the first try, and
  in the next game it broke the same basic rules again. Nothing showed whether it had learned.
- What changed: every drill ends with a test on new positions using only memory; under 50% means another drill
  cycle.

**Keep the transfer test as it is** (26 Nov 06:59)
- Your words: "i don't need the extra thing, whatever is there is already good"
- Why (your words): what was there was already good; you wanted to know whether it was going in the right
  direction.
- What changed: two proposed fairness tweaks to the test were not made.

**Loosen the judge on reasons** (26 Nov 07:56)
- Your words: "Don't be too strict on reason"
- Why (context): most failures were the reason, not the move. Claude often played the best move and failed only
  on details of its explanation.
- What changed: a move that passes the move check is accepted when the judge says "good" or "partly"; only
  "wrong" rejects it. Memory still takes only lessons with an engine-verified claim.

**Show stored examples, add an assessor, a safety check and control games** (26 Nov 10:50 and 10:53)
- Your words: "so, that one, and how all drills move have to given to the transfer claude agent to make
  assessment on how well the claude has transfered the learning, and make changes in the code if it didn't do a
  good job" and, on the control games, "sure put that to in the prompt"
- Why (context): recall of a drill's own positions was 0–1 of 4 in every test. Each move is a fresh Claude
  call, so memory is the only link, and the stored examples were never shown in the prompt. Control games were
  proposed as the only way to show whether memory helps at all.
- What changed: similar stored examples are shown in the move prompt; a transfer assessor reviews every drill's
  record and changes knowledge or tuning (code changes stay proposals); a pre-move safety check lists the
  opponent's checks and captures; every 5th game is played without memory as a control.

**Tune after game 10 whatever the comparison says** (26 Nov 21:46)
- Your words: "After the 10th game if the normal claude has no difference with this then orchestrator has to
  implement the change, same even if the harness is working , just see which parts needed to be tuned"
- Why (context): a lesson Claude had solved in its drill was never put into its prompt in the transfer tests,
  so it repeated the mistake.
- What changed: after game 10 the control comparison was reported and the assessor's proposals and tuning were
  applied ("phase 3").

---

## 3. The rating ladder (27 November)

**Start at a low rating and climb by 100 per win** (27 Nov 05:43)
- Your words: "how about we start from 1000 rating, if it wins against that then increase by 100 and continue,
  no matter, whether it wins or losses, it needs to learn from what it did right and what it did wrong"
- Why (context): 0 wins in 11 games against Stockfish skill level 10. Why (your words): it has to learn from
  wins as well as losses.
- What changed: the skill-10 run was archived and a new series started on a ladder from Elo 1320 (the lowest
  the engine supports) with 1.0 s per Stockfish move, up 100 after each win. Control games stayed and never move the ladder.

**Apply the drill-learning improvements** (27 Nov 11:10)
- Your words: "Sure send it to orchestrator"
- Why (context): wins were coming at 1320–1420 but drills still did not pass their tests (0 of 2 learned); the
  wins came from Claude's own play.
- What changed: the proposed drill changes were applied between games, one or two at a time so each could be
  measured, including delayed retests as the measure of real retention.

---

## 4. Retrieval (28 November)

**Rule-based triggers over a neural retriever** (28 Nov 00:47)
- Your words: "yeah go with your recommendation" (after asking whether "a machine learning algorithm or neural
  network algorithm" would make retrieval easier)
- Why (context): the recommendation was to add code-checked trigger rules and position matching first, test
  them offline, and consider a learned ranker only once enough data was logged.
- What changed: batch C. C1 (a lesson is shown only when its trigger rule is true on the board) went live; C2
  and C3 were built but failed their offline tests and stayed off.

**Steer toward positions Claude knows how to win** (28 Nov 01:05 and 01:12)
- Your words: "claude should be able to figure out how to change the board position that is how to make moves
  that will result in a board position where it knows how to win" and "it needs to figure out moves to go to a
  board position , where it knows how to win the game that kind of"
- Why (context): Claude had just lost a game through a late blunder after reaching a playable position.
- What changed: a target planner was built (hints toward stored won positions). It did not pass its offline
  tests and was never switched on.

**Learn from how the opponent wins** (28 Nov 01:07)
- Your words: "also look at how opponent wins also ,"
- Why (context): added while the outcome-based retrieval was being designed.
- What changed: the postmortem also stores Stockfish's winning technique. It went live after game 23.

**A move must hold against every reply** (28 Nov 02:01)
- Your words: "it needs to find a move no matter what move opponent makes, claude can defend it"
- Why (context): added to the same design discussion; the losses were coming from missed forcing replies.
- What changed: D1, the move proof. Code checks the chosen move against every reply and asks Claude again only
  about a threat it has proven. It went live a few games later, on its own, so its effect could be measured.

**Primitives for when Claude has an edge** (28 Nov 07:58)
- Your words: "there should be primitives, like when it has a edge, it needs to think in attacking mindset,
  like that,"
- Why (context): in game 24 at move 20 Claude had the better position and played a passive move.
- What changed: edge facts (code-computed facts for positions where Claude is ahead) were taken up as an
  offline experiment. The same discussion found that Claude rated its own good positions at least a pawn too low in most games, which
  became the calibration work.

**Run the offline experiments, and re-learn the games whose lessons were lost** (28 Nov 09:28 and 10:01)
- Your words: "Yeah" (twice)
- Why (context): first, two rating-improvement experiments were offered to run offline behind D1. Second, a bug
  had thrown away the lessons of games 15, 16, 21, 22 and 26.
- What changed: the experiments were queued offline, and re-learning the five games was approved for once the
  fix was live.

---

## 5. Playing strength (29 November)

**Work on calculation, lesson use and calibration** (29 Nov 03:52)
- Your words: "implement the alculating forcing lines, lessons that actually fire and get acted on and finally
  calibration"
- Why (context): you had asked what was making it play badly and turned down an agent-swarm design ("no, i
  want to understand more, on how claude can improve it's game"). These were the top three items in the ranking
  you were shown; most of the 37 logged errors were calculation errors.
- What changed: a forcing-line check, mandatory lesson checks in the prompt, and an evaluation-sign fix with
  calibration feedback were built and tested in turn.

**Look for checkmates in the endgame** (29 Nov 04:27)
- Your words: "at the end game kind of , it needs to look for checkmates"
- Why (your words, 04:28 and 04:41): "there was a checkmate move this match on move 24" and "there was a edge
  at move 24 for claude but it kind of dismissed and did a wrong move of pushing the rook".
- What changed: the position was checked and there was no mate on move 24 (White's rook guarded the back rank).
  No separate mate search was added; the endgame errors were covered by the forcing-line test.

**Play game 50 with memory** (29 Nov 11:01)
- Your words: "Make 50th game with memory"
- Why (context): game 50 was scheduled as a no-memory control and was the last game of the series.
- What changed: game 50's checkpoint row was set to a memory game. No code changed.

**One more game with a large thinking allowance** (29 Nov 19:51)
- Your words: "Put token cap at 500k , its not neccessary to fill up the whole thing, and play 1 more game"
- Why (your words): a high ceiling, without needing to use all of it.
- What changed: game 51 was added at effort max with the output cap at the model's maximum of 128,000 tokens
  per call (500k is above what one call can produce) and a 30-minute limit per move.
- What followed: the same kind of errors as at normal effort, at 10–20 times the cost.

---

## 6. Prompt limits, logging, and your own lesson (30 November)

**Remove the limits from the move prompt** (30 Nov 04:22)
- Your words: "take this out, i don't wnt this stay under 600 tokens\", and the two mandatory lesson checks., i
  dont want any limitation"
- Why (your words): no limitation on how Claude answers.
- What changed: the "stay under 600 tokens" line and the mandatory lesson checks were removed from the move
  prompt.

**Log every lesson of a game** (30 Nov 04:24)
- Your words: "i want it to log every lesson related ot the game"
- Why (context): you were reading how one move had been produced and wanted to see every lesson involved.
- What changed: `games/lessons_<i>.txt` and `.jsonl` per game: each lesson shown or crowded out, its trigger
  result, whether Claude cited it, and the lessons the game created.

**A lesson of your own: not greedy, endgame in mind** (30 Nov 04:30)
- Your words: "the lesson should not be greedy on getting pieces, should have endgame in mind, where claude can
  win"
- Why (context): in game 51 Claude had a winning position and lost it with passive, material-guarding moves.
- What changed: entry P144 was added to memory from your sentence and shown on every move where it applies.
  It is recorded in memory as a user entry.

**Claude must say why it plays each move** (30 Nov 04:32)
- Your words: "claude should explicitly mention why it makes certain moves" and "also log every claude move,
  like have a reason tag before it's final answer"
- Why (your words): to see how Claude thinks through each move.
- What changed: a `<reason>` tag before `<move>` in the answer format, saved for every move in
  `moves_<i>.jsonl`.

**Replay game 51 from move 30** (30 Nov 04:35)
- Your words: "also after all that restart the game from move 30, the last game checkpoint,"
- Why (context): move 30 was the last point where Claude was winning (about +4.3 by the engine).
- What changed: replay `51r` from move 30 with the new prompt and P144.
- What followed: Claude won it, 56.Rh7#, with no errors in 27 moves. It is not a clean test of P144 because the
  lessons learned from game 51 itself were also in memory.

---

## 7. Game 52 and its restarts (30 November – 1 December)

**A fresh game at 2720** (30 Nov 08:21)
- Your words: "after this game start a fresh game with elo 2720 got it"
- Why (context): the replay was about to be won.
- What changed: game 52 was added at Elo 2720, overriding the ladder's 2620, with Claude as Black.

**Effort high, not max** (30 Nov 08:24)
- Your words: "keep effort as high this time, not max"
- Why (context): the estimate for another max-effort game was about $55 and 7–8 hours.
- What changed: game 52 started at effort high.

**Stop, switch to max, start again** (30 Nov 09:04)
- Your words: "stop the game , and put the effort into max, and play from start with claude as black"
- Why (context): at high effort Claude rated the position 0.0 on every move while the engine had it about −2.3,
  after the mistake 13...e4.
- What changed: the attempt was archived at move 36 (`games/aborted_52/`), nothing was learned from it, and
  game 52 restarted at max.

**Stop** (30 Nov 10:16)
- Your words: "stop"
- Why: none given. The max-effort attempt was at move 15, about level, at $9.41.
- What changed: archived (`games/aborted_52b/`); the series stayed stopped.

**Reports, a README, a push, and one final test game without memory** (1 Dec 00:07)
- Your words: "create detailed report save it and create a readme.md file with clear evaluation metrics,
  retreival techniques change, and other implements we did mid game and how it improved overall game for claude
  and push it to the remote repo, and do one final test game with claude effort high and no memory", then
  "effort max not high"
- Why (context): you had just read the comparison of memory against no memory and its conclusion that judging
  the position is the weakest link in both modes.
- What changed: `README.md` and `reports/REPORT.md` were written and committed on branch `series-results`. Game
  52 was played as a no-memory control at effort max, with an engine review only and no learning.

**Fast mode** (1 Dec 00:20, to the orchestrator)
- Your words: "use fast mode for claude to play"
- Why (context): max-effort moves were averaging about 9 minutes.
- What changed: nothing. The setting was accepted but the account did not deliver fast output, so it was not
  applied.

**No more timeouts** (1 Dec 07:18)
- Your words: "no timeouts anymore"
- Why (context): the first attempt at move 45 had been cut off at the 30-minute limit, and the retry played a
  move about 1.1 pawns worse than the best one.
- What changed: the per-move time limit was removed from move 48 on.

**Let Claude resign** (1 Dec 11:07)
- Your words: "if claude knows it's losing resign the game"
- Why (context): at 05:39 you had said "i think stockfish is winning this game"; the engine had White at about
  +4.5 while Claude rated itself −0.9 to −1.8.
- What changed: from move 61 Claude may answer `resign`. The decision is its own; no engine or eval rule is
  consulted.
- What followed: it declined at move 64 and resigned at move 66 with a correct explanation.

---

## 8. Games 53–55 (1–2 December)

**One more game, with memory** (1 Dec 12:49)
- Your words: "Play another game with memory on, in black with max effort"
- Why (context): game 52 had just been lost without memory; this is the same opponent and colour with memory on.
- What changed: game 53, Black against 2720, memory on, effort max, resign option from move 1.

**Let Claude offer a draw** (2 Dec 00:19)
- Your words: "Add a draw option too, if Claude thinks the game is draw"
- Why (context): the engine rated the knight ending +0.2, effectively a draw.
- What changed: from move 64 Claude may offer a draw, at most once in 5 moves. Stockfish accepts when its own
  search puts its side at +0.30 pawns or less.

**Standard draw rules** (2 Dec, relayed)
- Your choice: of three options offered, standard rules.
- Why (context): the play loop was found to end a game only on fivefold repetition or the 75-move rule.
- What changed: from move 65 of game 53 the game ends by itself on threefold repetition or the 50-move rule.
- What followed: game 53 ended ½–½ by threefold repetition at move 85, the first non-loss against 2720.

**Drill, then five more games** (2 Dec 04:13)
- Your words: "after this game do the drill and play the next 5 matches like we played before"
- Why (context): game 53 was heading for a draw, the best result at this level.
- What changed: learning was switched back on after game 53 and games 54–58 were scheduled.

**Effort by opponent level** (2 Dec 04:18)
- Your words: "use max in middle and end game against 2620 , but from 2720, from the beginning it's amx"
- Why (context): added to the plan for games 54–58.
- What changed: superseded within two hours by the next three instructions.

**Premoves** (2 Dec 06:14)
- Your words: "if claude predicts i have to play these moves for these respnses then implement it in the game
  rather than calling laude again"
- Why (your words): avoid a new Claude call when it has already said what it will play. Moves were taking
  30–60 minutes each.
- What changed: Claude may list up to 3 predicted reply pairs; a prediction is played without a new call if it
  is still legal and safe.

**Lower the effort** (2 Dec 06:19)
- Your words: "let's put effor to medium in the next game if claude wins against 2720, then it plays another
  game with 2720 with this changed setting", then "don't use max, use high, change"
- Why (context): game 53 had cost about $130 by then.
- What changed: superseded a minute later by the next instruction.

**Let Claude choose its effort and model** (2 Dec 06:20)
- Your words: "claude can decide when to use effort max medium or high, or if it has to change model like
  sonnet, opus"
- Why (your words): the choice should be Claude's.
- What changed: game 54 was played with Claude choosing per move.
- What followed: it chose medium on every move, spent $2.62, and resigned at move 38 against 2620.

**Force max when the opponent is ahead in material** (2 Dec 08:50)
- Your words: "let claude pick max, when opponent is pieces majority"
- Why (context): in game 54 Claude never asked for more effort because it rated a dangerous position as level.
- What changed: a material rule plays the move at max when the opponent is ahead by a point or more.

**The consult scheme, and game 55 as a memory game** (2 Dec 08:55 and 08:56)
- Your words: "stop the ongoing game, and start from first with max will be used when pieces are up, or like a
  consultation medium might consult max with some moves in the middle game, and moves where the medium is not
  sure" and "let game 55 be a memory game"
- Why (context): self-chosen effort had just lost game 54 cheaply.
- What changed: medium plays by default and consults max on captures, when it says it is not sure, and under
  the material rule. Game 55 was set to a memory game.
- What followed: medium said it was sure on all 14 of its moves, including the two that lost the advantage.

**Stop, and report** (2 Dec 11:39 and 11:40)
- Your words: "okay stop now" and "generate a detailed report and push it off to the github remote repo"
- Why: none given. Game 55 was at move 20, about −1.8 for Claude, at $9.48.
- What changed: game 55 was stopped after 22...Qd7 and is resumable. `reports/GAMES_53_55.md` was written and
  committed as `d59d262`.

---

## 9. Decisions still open

These were put to the user and have no answer on record:

- Whether Claude should rewrite the entries P06, P41, P93 and I08.
- The remaining fixed limits in the answer template ("2–3 candidate moves", "only the imbalances that
  changed") and the "think briefly" line after a timeout.
- Whether to resume game 55 and play games 56–58.
- Fast mode, which needs enabling on the account before it can be used.
