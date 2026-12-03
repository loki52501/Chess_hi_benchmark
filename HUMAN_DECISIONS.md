# Human decisions

Every instruction the user gave that changed how the chess series was built or run, in order, with the reason
for each and the path it took from the user's keyboard to the code. Status questions and requests for PGNs,
logs, reports and explanations are left out.

Quotes are copied from the session transcripts as typed, typos included. Times are UTC.

Sources: the two session transcripts (monitoring and orchestrator), `games/series_checkpoint.json`,
`reports/REPORT.md`, `reports/GAMES_53_55.md`.

---

## 1. How an instruction travelled

Two Claude Code sessions worked on this project, and the user typed almost everything into one of them.

| Session | What it did | Who typed into it |
|---|---|---|
| **Monitoring session** (named `chess-hi-benchmark-8d`, then `-02`, `-16`, `-dc`; the name changed each time it restarted) | Read the game files and logs, answered the user's questions, analysed results, proposed changes, wrote the reports and made the git commits. | The user, for nearly every instruction in this file. |
| **Orchestrator session** | Ran the series (`series.py`), made the code and knowledge changes, ran the tests, stopped and restarted games, and reported back. | The user only at the start and for a handful of direct messages. |

### The path changed three times

**Stage 1, 25–26 November: copy and paste.** The user gave an instruction in the monitoring session. That
session wrote a full prompt for the change, and the user pasted it into the orchestrator session by hand. Five
changes arrived this way: the restart for the removed learning caps, the merge of contradicting entries, the
puzzle drills, the transfer test, and the four-part change of 26 November (examples in the prompt, assessor,
safety check, control games). The first two code fixes (the drill prompt format and the removal of the caps)
were edited by the monitoring session itself; the orchestrator only restarted the series.

**Stage 2, 26–27 November: relayed, then confirmed by hand.** On 26 November the user asked the monitoring
session "Could you prompt this on the other Claude session". From then on the monitoring session sent its
briefs straight to the orchestrator as session-to-session messages. The orchestrator did not act on a relayed
message as if the user had typed it, so the first two waited until the user typed "gp ahead" (26 Nov 08:22)
and "go ahead" (27 Nov 01:49) in the orchestrator session.

**Stage 3, from 27 November: standing authorisation.** The user removed that step with two messages typed to
the orchestrator: "you do the changes also after changes monitor the improvements, if it's not that good, or
if it's not improving make your proposal and send it to the other claude session, and if it replies with on
how to proceed with it, you have to follow it" (03:39) and "no for everything you can follow it, because i'm
the one giving instruction from it's backend" (04:08). After that every relayed brief was acted on directly.
94 briefs were relayed in total.

### What a relayed brief contained

The user's instruction was usually one sentence. The monitoring session turned it into a brief with four parts:

1. **An opening line saying whose decision it was.** For example "USER DECISION:", "User request, their
   words:", or "GO from the user:". Briefs that were the monitoring session's own decisions said so instead:
   "(from the user's monitoring session; the user may override)".
2. **The user's words, quoted**, from 30 November on.
3. **The design details the user had not specified.** These were the monitoring session's, not the user's.
   Section 10 lists the main ones.
4. **The standing rules**: back up first, run the full test suite, check that prompts are unchanged where they
   should be, change nothing else, do not commit.

### What the orchestrator did with a brief

- Stopped the series cleanly (between games, or after the move in progress), took a backup, applied the
  change, ran the full suite and the prompt comparison, restarted, and sent back the diff and the first results.
- When a brief left something open or looked wrong, it sent a question or a proposal back before acting. The
  monitoring session answered, sometimes after asking the user, and marked its own answers "the user may
  override".
- When the orchestrator departed from a brief it said so in its report. Two examples: it would not use
  `claim_draw=True` for the draw rules because that ends a game on a repetition nobody has played yet, and it
  played game 53 with the safety check off because the series had switched it off earlier.

### How to read the "Why" lines

The user rarely stated a reason in so many words, so each entry says which kind of reason it is:

- **Why (your words):** the reason is in the instruction itself.
- **Why (context):** the instruction gave no reason; this is what had just been reported to the user when they
  gave it. It is the situation the decision answered, not a quote.

---

## 2. Ground rules for the two sessions

| When | Your words | Typed in | Why | What it set |
|---|---|---|---|---|
| 25 Nov 12:13 | "you are just a orchestrator , so don't touch the code or do anything untill i tell you to do, your job for now is running the chess rsi smoothly" | Orchestrator | **Your words:** the job is to run the series, not change it. | The orchestrator runs and monitors; code and knowledge change only on instruction. |
| 26 Nov 01:38 | "also monitor the other claude session which is chess rsi orchestration" | Monitoring | **Context:** changes were being handed to the orchestrator as pasted prompts, and their effect had to be checked. | The monitoring session watches the orchestrator as well as the games. |
| 27 Nov 03:39 | "you do the changes also after changes monitor the improvements [...] make your proposal and send it to the other claude session, and if it replies with on how to proceed with it, you have to follow it" | Orchestrator | **Your words:** a change should be measured, and a flat result should produce a proposal instead of waiting for you. | The orchestrator changes, measures, proposes, and follows the monitoring session's reply. |
| 27 Nov 04:08 | "no for everything you can follow it, because i'm the one giving instruction from it's backend" | Orchestrator | **Your words:** the monitoring session's messages are your instructions. | Relayed briefs no longer wait for a typed "go ahead". |

---

## 3. Drills and learning (25–26 November)

**Fix the drill prompt so drill lessons reach memory** (25 Nov 20:11)
- Your words: "Yeah go ahead and make that change"
- Why (context): every memory change proposed during drills had been rejected as malformed, because the drill
  prompt never told Claude the expected format. About 7 hours of drills had changed nothing in memory.
- How it travelled: the monitoring session edited the drill prompt itself. You then typed to the orchestrator
  (20:34): "could you stop the current run, and restart the whole thing again as there is some changes that was
  needed to make".
- What changed: the drill analysis prompt states the format; the series was restarted on the fixed code.

**Do not change how the best drill attempt is picked** (25 Nov 20:53)
- Your words: "Not now"
- Why (context): a different tiebreak for lost attempts had been offered; you chose to look at progress first.
- How it travelled: it stayed in the monitoring session. Nothing was sent.

**Remove the caps on how much Claude may learn** (25 Nov 22:56)
- Your words: "i don't want a limit to learn, like 3 changes per drill" and "and also the postmortem after eah
  hange, no 6 ghanges"
- Why (your words): no limit on learning.
- How it travelled: the monitoring session edited the two caps and their tests itself. You asked it for "a
  claude prompt to restart hte game" and pasted that prompt into the orchestrator at 01:18. The prompt told the
  orchestrator to resume the current run, keep everything learned, and confirm the new code was the code running.
- What changed: the 3-per-drill and 6-per-postmortem caps were removed.
- What followed: one drill added about 8 overlapping, partly contradictory entries on one theme.

**Do not restart just to fix a counting bug** (26 Nov 02:54)
- Your words: "no, i don't want it to restart, it's fine"
- Why (context): the fix needed another restart and the drill would probably have finished by then anyway.
- How it travelled: nothing was sent.

**Merge contradicting entries, using the game context** (26 Nov 03:00)
- Your words: "merge contradicting entries, by understanding the context of the game, so there will be board
  position, what was happening, to give a good reason. okay for the 2nd one, and 3rd is also good, so give me a
  claude code prompt for it"
- Why (your words): a merged entry should carry the position and what was happening, so its reason is a good one.
- How it travelled: the monitoring session wrote the prompt and you pasted it into the orchestrator at 03:01.
  It named the entries to merge and told the orchestrator not to stop the series. At 03:24 you typed to the
  orchestrator: "restart after you finish making changes and resume from where it left off".
- What changed: the overlapping entries were merged with their positions and narrowed to the positions they
  fit; the drill prompt now prefers rewording or adding an example over adding a new entry.

**Turn drills into move-by-move puzzles** (26 Nov 04:48)
- Your words: "i want this thing to be turned like a puzzle to solve, where claude has to find the next best
  move.. it should match stockfish percentage, along with the apt reason, so ccreate a subagent to check if the
  reasoning is good, if not , then make claude to figure out why it's best again, by giving some hints or
  something.. [...] it should be atleast in the top 4 or 5 moves, opening don't consider stockfish
  recommendation [...] this drill will have a max cap of 20, if it wins early then it's finished"
- Why (context): you had just asked whether Claude learns what it should have played and why. The old drill
  replayed a lost game up to 10 times and produced no wins.

**Teach the "why" with concrete engine evidence** (26 Nov 04:52)
- Your words: "also use these ideas" followed by four points: show the punishment line for the played move;
  show the top 3 engine moves with evaluations; have the engine check Claude's explanation; store the idea, not
  the move order.
- Why (your words): the list was headed "What would make it learn the why properly".
- How both travelled: you asked for "the full prompt, the prior and the current". The monitoring session
  merged the puzzle design and the four ideas into one prompt, and you pasted it into the orchestrator at 04:53.
- What changed: drills became puzzles from the weakest move on. A move must be among the engine's top moves, a
  separate judge call checks the reason, a failed move is retried with hints, and the drill ends after 20
  correct moves or a win. Claude's reasons become claims that code checks, and only verified lessons reach memory.

**Add a transfer test after each drill** (26 Nov 06:25)
- Your words: "after 20 movies , we will conduct a transfer test to see, how much it has learned, if it fails to
  cross more than 50% in that , we will drill it again with prompts that could improvises it"
- Why (context): in the first puzzle drill Claude found 20 correct moves but only 5 of 22 on the first try, and
  in the next game it broke the same basic rules again. Nothing showed whether it had learned.
- How it travelled: prompt written by the monitoring session, pasted into the orchestrator at 06:26.
- What changed: every drill ends with a test on new positions using only memory; under 50% means another cycle.

**Keep the transfer test as it is** (26 Nov 06:59)
- Your words: "i don't need the extra thing, whatever is there is already good"
- Why (your words): what was there was already good.
- How it travelled: nothing was sent; two proposed tweaks were dropped.

**Loosen the judge on reasons** (26 Nov 07:56)
- Your words: "Don't be too strict on reason", then "Could you prompt this on the other Claude session"
- Why (context): most failures were the reason, not the move. Claude often played the best move and failed only
  on details of its explanation.
- How it travelled: this was the first brief sent session to session (07:59, "Request from the user (relayed
  from the monitoring session ...)"). The orchestrator held it until you typed "gp ahead" there at 08:22.
- What changed: a move that passes the move check is accepted when the judge says "good" or "partly"; only
  "wrong" rejects it. Memory still takes only lessons with a verified claim.

**Show stored examples, add an assessor, a safety check and control games** (26 Nov 10:50 and 10:53)
- Your words: "so, that one, and how all drills move have to given to the transfer claude agent to make
  assessment on how well the claude has transfered the learning, and make changes in the code if it didn't do a
  good job" and, on the control games, "sure put that to in the prompt, and give me the final one"
- Why (context): recall of a drill's own positions was 0–1 of 4 in every test. Each move is a fresh Claude
  call, so memory is the only link, and stored examples were never shown in the prompt. Control games were
  proposed as the only way to show whether memory helps at all.
- How it travelled: one four-part prompt, pasted into the orchestrator at 10:54.
- What changed: similar stored examples are shown in the move prompt; a transfer assessor reviews every drill
  and changes knowledge or tuning (code changes stay proposals); a pre-move safety check lists the opponent's
  checks and captures; every 5th game is a no-memory control.

**Tune after game 10 whatever the comparison says** (26 Nov 21:46)
- Your words: "After the 10th game if the normal claude has no difference with this then orchestrator has to
  implement the change, same even if the harness is working , just see which parts needed to be tuned"
- Why (context): a lesson Claude had solved in its drill was never put into its prompt in the transfer tests.
- How it travelled: relayed at 21:47 ("Plan from the user for after game 10 ..."). It waited for your "go
  ahead", typed to the orchestrator at 27 Nov 01:49.
- What changed: after game 10 the control comparison was reported and the assessor's proposals and tuning were
  applied ("phase 3").

---

## 4. The rating ladder (27 November)

**Start at a low rating and climb by 100 per win** (27 Nov 05:43)
- Your words: "how about we start from 1000 rating, if it wins against that then increase by 100 and continue,
  no matter, whether it wins or losses, it needs to learn from what it did right and what it did wrong"
- Why (context): 0 wins in 11 games against Stockfish skill level 10. Why (your words): it has to learn from
  wins as well as losses.
- How it travelled: relayed at 05:45 as "New run from the user ... The user chose this directly (not my
  suggestion)". The brief changed your 1000 to 1320 "since Stockfish can't go below its UCI_Elo minimum", and
  added 1 s per Stockfish move, drills after wins that contain a mistake, and a "what went right" step.
- What changed: the skill-10 run was archived and a new series started on the ladder. Control games stayed and
  never move the ladder.

**Apply the drill-learning improvements** (27 Nov 11:10)
- Your words: "Sure send it to orchestrator"
- Why (context): wins were coming at 1320–1420 but drills still did not pass their tests; the wins came from
  Claude's own play.
- How it travelled: relayed at 11:11 as "The user approved four changes to make drill learning stick", in two
  batches. The four changes were the monitoring session's proposal.
- What changed: batch A (a lesson check before the move, a veto on moves already refuted) and batch B, applied
  between games so each could be measured.

---

## 5. Retrieval (28 November)

**Rule-based triggers over a neural retriever** (28 Nov 00:47)
- Your words: "yeah go with your recommendation" (after asking whether "a machine learning algorithm or neural
  network algorithm" would make retrieval easier)
- Why (context): the recommendation was to add code-checked trigger rules and position matching first, test
  them offline, and consider a learned ranker once enough data was logged.
- How it travelled: relayed at 00:47 as "Batch C, approved by the user". The brief added the rules: no engine
  at play time, no pretrained chess networks, the orchestrator builds machinery and writes no chess knowledge.
- What changed: C1 (a lesson is shown only when its trigger rule is true on the board) went live. C2 and the
  learned ranker failed their offline tests and stayed off.

**Steer toward positions Claude knows how to win, and learn from how the opponent wins** (28 Nov 01:05–01:12)
- Your words: "claude should be able to figure out how to change the board position that is how to make moves
  that will result in a board position where it knows how to win", "also look at how opponent wins also ,", and
  "it needs to figure out moves to go to a board position , where it knows how to win the game that kind of"
- Why (context): Claude had just lost a game through a late blunder after reaching a playable position.
- How it travelled: relayed at 01:06 as "Batch C3: retrieval that looks one move ahead, requested by the user",
  with the opponent's technique added as a postmortem step.
- What changed: C3 and a target planner were built and failed their offline tests; both stayed off. The
  postmortem additions (Stockfish's winning technique, positions that worked) went live after game 23.

**A move must hold against every reply** (28 Nov 02:01)
- Your words: "it needs to find a move no matter what move opponent makes, claude can defend it"
- Why (context): the losses were coming from missed forcing replies.
- How it travelled: relayed the same minute as "D1, requested by the user: a move should hold against every
  opponent reply, not just the expected one. Build and measure offline only."
- What changed: D1, the move proof. Code checks the chosen move against every reply and asks Claude again only
  about a threat it has proven. It went live later, on its own, in the opening and middlegame.

**Primitives for when Claude has an edge** (28 Nov 07:58)
- Your words: "there should be primitives, like when it has a edge, it needs to think in attacking mindset,
  like that,"
- Why (context): in game 24 at move 20 Claude had the better position and played a passive move.
- How it travelled: relayed at 07:59 as "New proposal from the user: primitives for having an edge and pressing
  it. Build and measure offline now". The brief turned "primitives" into code-computed board facts, with
  "nothing goes in entries".
- What changed: edge facts were measured offline and two were carried forward as candidates. The same work
  found that Claude rated its own good positions too low, which became the calibration work.

**Run the offline experiments, and re-learn the games whose lessons were lost** (28 Nov 09:28 and 10:01)
- Your words: "Yeah" (twice)
- Why (context): first, two rating-improvement experiments were offered to run offline. Second, a bug had
  thrown away the lessons of games 15, 16, 21, 22 and 26.
- How it travelled: relayed at 09:28 ("The user approved two new offline experiments": E1, high effort on
  dangerous moves, and E2) and at 10:01 ("The user approved re-learning games 15, 16, 21, 22 and 26").
- What changed: E1 showed no effect and stayed off. The five games were re-learned after the fix.

---

## 6. Playing strength (29 November)

**Work on calculation, lesson use and calibration** (29 Nov 03:52)
- Your words: "implement the alculating forcing lines, lessons that actually fire and get acted on and finally
  calibration"
- Why (context): you had asked what was making it play badly and turned down an agent-swarm design ("no, i
  want to understand more, on how claude can improve it's game"). These were the top three items in the ranking
  you were shown; most of the 37 logged errors were calculation errors.
- How it travelled: relayed the same minute as "USER DECISION: implement three improvements, one live at a
  time, each built and tested offline first, with a proposal and diff to me before going live."
- What changed: a forcing-line check was built and not adopted (its gain was only the effect of asking again);
  the lesson and calibration work led to the evaluation-sign fix going live.

**Look for checkmates in the endgame** (29 Nov 04:27)
- Your words: "at the end game kind of , it needs to look for checkmates"
- Why (your words, 04:28 and 04:41): "there was a checkmate move this match on move 24" and "there was a edge
  at move 24 for claude but it kind of dismissed and did a wrong move of pushing the rook".
- How it travelled: it stayed in the monitoring session, which checked the position: there was no mate on move
  24, because White's rook guarded the back rank. Nothing was sent.

**Play game 50 with memory** (29 Nov 11:01)
- Your words: "Make 50th game with memory"
- Why (context): game 50 was scheduled as a no-memory control and was the last game of the series.
- How it travelled: relayed the same minute as "USER DECISION, urgent, before game 50 starts ... Do it the
  least invasive way".
- What changed: game 50's checkpoint row was set to a memory game. No code changed.

**One more game with a large thinking allowance** (29 Nov 19:51)
- Your words: "Put token cap at 500k , its not neccessary to fill up the whole thing, and play 1 more game"
- Why (your words): a high ceiling, without needing to use all of it.
- How it travelled: relayed at 19:51 as "USER DECISION: play ONE more game (game 51) ... a cap of 500k tokens.
  It's a ceiling, not a target". The brief asked the orchestrator to find the real mechanism and the model's
  ceiling and to report the cost first. The orchestrator reported that one call cannot exceed 128,000 output
  tokens and proposed effort max. Your approval came back at 20:06: "GO from the user for game 51: effort max
  with the 128k output cap on every move, all phases, cost accepted."
- What changed: game 51 at effort max, 128k cap, 30-minute limit per move.
- What followed: the same kind of errors as at normal effort, at 10–20 times the cost.

---

## 7. Prompt limits, logging, and your own lesson (30 November)

**Remove the limits from the move prompt** (30 Nov 04:22)
- Your words: "take this out, i don't wnt this stay under 600 tokens\", and the two mandatory lesson checks., i
  dont want any limitation"
- Why (your words): no limitation on how Claude answers.
- How it travelled: relayed the same minute, the first brief to quote you directly: "User decision (their
  words): ...". It listed what to remove and added "Do not start any game and do not commit."
- What changed: the "stay under 600 tokens" line and the mandatory lesson-check block were removed.

**Log every lesson of a game** (30 Nov 04:24)
- Your words: "i want it to log every lesson related ot the game"
- Why (context): you were reading how one move had been produced and wanted to see every lesson involved.
- How it travelled: relayed with the change above.
- What changed: `games/lessons_<i>.txt` and `.jsonl` per game.

**A lesson of your own: not greedy, endgame in mind** (30 Nov 04:30)
- Your words: "the lesson should not be greedy on getting pieces, should have endgame in mind, where claude can
  win"
- Why (context): in game 51 Claude had a winning position and lost it with passive, material-guarding moves.
- How it travelled: the standing rule was that the orchestrator writes no chess knowledge, so it sent back
  options instead of writing an entry. Your answer was relayed at 05:23: "GO from the user: 'Go with P144'".
- What changed: entry P144 was added to memory from your sentence, marked as a user entry, and shown on every
  move where it applies. The entries it overlaps with (P06, P41, P93, I08) were left unedited.

**Claude must say why it plays each move** (30 Nov 04:32)
- Your words: "claude should explicitly mention why it makes certain moves" and "also log every claude move,
  like have a reason tag before it's final answer"
- Why (your words): to see how Claude thinks through each move.
- How it travelled: relayed with the changes above. Several of your messages at this point were blocked by a
  safety classifier in the monitoring session and had to be retyped in shorter forms.
- What changed: a `<reason>` tag before `<move>`, saved for every move in `moves_<i>.jsonl`.

**Replay game 51 from move 30** (30 Nov 04:35)
- Your words: "also after all that restart the game from move 30, the last game checkpoint,"
- Why (context): move 30 was the last point where Claude was winning (about +4.3 by the engine).
- How it travelled: included in the 05:23 brief, with the position and "the replay learns nothing into memory,
  review only".
- What followed: Claude won the replay, 56.Rh7#, with no errors in 27 moves. It is not a clean test of P144,
  because the lessons learned from game 51 itself were also in memory.

---

## 8. Game 52 and its restarts (30 November – 1 December)

**A fresh game at 2720** (30 Nov 08:21)
- Your words: "after this game start a fresh game with elo 2720 got it"
- Why (context): the replay was about to be won.
- How it travelled: relayed the same minute: "User request, their words: ... start game 52 automatically, no
  need to wait for my go." The brief set Claude's colour (Black, by the alternation) and memory on.

**Effort high, not max** (30 Nov 08:24)
- Your words: "keep effort as high this time, not max"
- Why (context): the estimate for another max-effort game was about $55 and 7–8 hours.
- How it travelled: relayed the same minute; the brief kept the 128k cap and the 30-minute limit.

**Stop, switch to max, start again** (30 Nov 09:04)
- Your words: "stop the game , and put the effort into max, and play from start with claude as black"
- Why (context): at high effort Claude rated the position 0.0 on every move while the engine had it about −2.3.
- How it travelled: relayed at 09:05, with the instruction to archive the attempt and learn nothing from it.
- What changed: archived at move 36 (`games/aborted_52/`); game 52 restarted at max.

**Stop** (30 Nov 10:16)
- Your words: "stop"
- Why: none given. The max-effort attempt was at move 15, about level, at $9.41.
- How it travelled: relayed the same minute as "User decision: 'stop' (confirmed: stop game 52)".
- What changed: archived (`games/aborted_52b/`); the series stayed stopped.

**Reports, a README, a push, and one final test game without memory** (1 Dec 00:07)
- Your words: "create detailed report save it and create a readme.md file with clear evaluation metrics,
  retreival techniques change, and other implements we did mid game and how it improved overall game for claude
  and push it to the remote repo, and do one final test game with claude effort high and no memory", then
  "effort max not high"
- Why (context): you had just read the memory against no-memory comparison.
- How it travelled: the reports and the commit were done by the monitoring session itself. Only the game was
  relayed: "User request: 'do one final test game with claude effort max and no memory'", with "engine review
  only. NO postmortem, NO drills, NO memory change".
- What changed: `README.md` and `reports/REPORT.md` were committed on `series-results`; game 52 was played as a
  control at max.

**Fast mode** (1 Dec 00:20)
- Your words: "use fast mode for claude to play"
- Why (context): max-effort moves were averaging about 9 minutes.
- How it travelled: typed directly to the orchestrator, one of the few direct instructions after the start.
- What changed: nothing. The setting was accepted but the account did not deliver fast output.

**No more timeouts** (1 Dec 07:18)
- Your words: "no timeouts anymore"
- Why (context): the first attempt at move 45 had been cut off at the 30-minute limit, and the retry played a
  move about 1.1 pawns worse than the best one.
- How it travelled: relayed at 07:19 with its own reason attached: "(after move 45 timed out at 1,800 s and
  the 'think briefly' retry played 45...Qd6, missing 45...e4)". The brief added: if one move runs over about 90
  minutes, tell the monitoring session rather than killing it.
- What changed: the per-move limit was removed from move 48 on.

**Let Claude resign** (1 Dec 11:07)
- Your words: "if claude knows it's losing resign the game"
- Why (context): at 05:39 you had said "i think stockfish is winning this game"; the engine had White at about
  +4.5 while Claude rated itself −0.9 to −1.8.
- How it travelled: relayed the same minute. The brief added: "The decision is Claude's own. Do NOT auto-resign
  from the engine eval."
- What followed: Claude declined at move 64 and resigned at move 66 with a correct explanation.

---

## 9. Games 53–55 (1–2 December)

**One more game, with memory** (1 Dec 12:49)
- Your words: "Play another game with memory on, in black with max effort"
- Why (context): game 52 had just been lost without memory; this is the same opponent and colour with memory on.
- How it travelled: relayed as "User request for game 53". The brief added the opponent (2720, "so 52 and 53
  compare control against memory directly"), the resign option from move 1, and review only afterwards.

**Let Claude offer a draw** (2 Dec 00:19)
- Your words: "Add a draw option too, if Claude thinks the game is draw"
- Why (context): the engine rated the knight ending +0.2, effectively a draw.
- How it travelled: relayed the same minute. Everything beyond your sentence was the monitoring session's
  design: the prompt wording, Stockfish accepting at +0.30 pawns or less, and one offer per 5 moves.

**Standard draw rules** (2 Dec 00:51)
- Your choice: of three options, standard rules.
- Why (context): while adding the draw option the orchestrator found that the play loop ended a game only on
  fivefold repetition or the 75-move rule, and sent three options back. The monitoring session put them to you.
- How it travelled: relayed as "The user chose (b), standard rules".
- What followed: game 53 ended ½–½ by threefold repetition at move 85, the first non-loss against 2720.

**Drill, then five more games** (2 Dec 04:13)
- Your words: "after this game do the drill and play the next 5 matches like we played before"
- Why (context): game 53 was heading for a draw, the best result at this level.
- How it travelled: relayed the same minute; the brief scheduled games 54–58 with learning back on.

**Effort by opponent level** (2 Dec 04:18)
- Your words: "use max in middle and end game against 2620 , but from 2720, from the beginning it's amx"
- How it travelled: relayed the same minute. Superseded within two hours by the next three instructions.

**Premoves** (2 Dec 06:14)
- Your words: "if claude predicts i have to play these moves for these respnses then implement it in the game
  rather than calling laude again"
- Why (your words): avoid a new Claude call when it has already said what it will play. Moves were taking
  30–60 minutes each.
- How it travelled: relayed the same minute with an example from the game ("at move 77 Claude wrote 'If he
  replies 78.Ne3, I go back with Kf2', and the harness then called Claude again"). The brief added the limits:
  at most 3 pairs, one level deep, skipped when unsafe.

**Lower the effort** (2 Dec 06:19)
- Your words: "let's put effor to medium in the next game if claude wins against 2720, then it plays another
  game with 2720 with this changed setting", then "don't use max, use high, change"
- Why (context): game 53 had cost about $130 by then.
- How it travelled: two briefs in the same minute. Both were superseded a minute later.

**Let Claude choose its effort and model** (2 Dec 06:20)
- Your words: "claude can decide when to use effort max medium or high, or if it has to change model like
  sonnet, opus"
- Why (your words): the choice should be Claude's.
- How it travelled: relayed the same minute, replacing the two before it.
- What followed: in game 54 it chose medium on every move, spent $2.62, and resigned at move 38 against 2620.

**Force max when the opponent is ahead in material** (2 Dec 08:50)
- Your words: "let claude pick max, when opponent is pieces majority"
- Why (context): in game 54 Claude never asked for more effort because it rated a dangerous position as level.
- How it travelled: relayed the same minute as a rule ("If the opponent is ahead by 1 point or more"). The
  orchestrator suggested excluding a trade in progress, and the monitoring session agreed at 08:54.

**The consult scheme, and game 55 as a memory game** (2 Dec 08:55 and 08:56)
- Your words: "stop the ongoing game, and start from first with max will be used when pieces are up, or like a
  consultation medium might consult max with some moves in the middle game, and moves where the medium is not
  sure" and "let game 55 be a memory game"
- Why (context): self-chosen effort had just lost game 54 cheaply.
- How it travelled: relayed at 08:55. The brief turned your sentence into rules: medium by default, max when
  material is uneven in either direction, a `<sure>` tag, and spot consultation on critical middlegame moves.
- What followed: medium said it was sure on all 14 of its moves, including the two that lost the advantage.

**Stop, and report** (2 Dec 11:39 and 11:40)
- Your words: "okay stop now" and "generate a detailed report and push it off to the github remote repo"
- Why: none given. Game 55 was at move 20, about −1.8 for Claude, at $9.48.
- How it travelled: the stop was relayed at 11:40 ("USER REQUEST: stop now"). The report and the commit
  (`d59d262`) were done by the monitoring session itself.
- What changed: game 55 was stopped after 22...Qd7 and is resumable.

---

## 10. Decisions the monitoring session made for you

Not every decision in the series was yours. Between your instructions, the orchestrator sent results and
questions to the monitoring session, and that session decided, usually marking its answer "(from the user's
monitoring session; the user may override)". The main ones:

| When | Decision | Basis given |
|---|---|---|
| 27 Nov | Start the ladder at 1320 instead of your 1000 | Stockfish's lowest supported rating |
| 27 Nov | Keep batch B and judge again after game 14 | Three things had changed at once, so the games could not be put on batch B |
| 28 Nov | Approve C1; keep C2, C3, the target planner and the learned ranker off | Offline benchmark numbers |
| 28 Nov | E1 (high effort on dangerous moves) stays off | No measurable effect |
| 28 Nov | I01 and I08 always shown ("core" entries) | Opening errors had happened without I01 in the prompt |
| 28 Nov | D1 live in the opening and middlegame only | The 3-game report |
| 28 Nov | Control games keep D1 on | It runs in both kinds of game, so the memory comparison stays clean |
| 29 Nov | Switch ask-twice off after game 43 | The chooser tended to pick the worse of two answers |
| 29 Nov | Approve the evaluation-sign fix | Claude's eval sign was inconsistent in Black games |
| 29 Nov | Forcing-line check and the I03 core slot not adopted | Their gain was only the effect of asking again |
| 1 Dec | Fix the safety-check resume bug | It restored the condition you had asked for |
| 2 Dec | Draw acceptance at +0.30 pawns, one offer per 5 moves | Design detail of your draw option |
| 2 Dec | Material rule skips a trade in progress | Otherwise every ordinary recapture would cost a max call |

Standing rules the monitoring session set and kept throughout: no engine at play time, code supplies facts and
never chess advice, one change live at a time, offline work only between games, back up and test before every
change, nothing committed without your request.

---

## 11. Decisions still open

These were put to the user and have no answer on record:

- Whether Claude should rewrite the entries P06, P41, P93 and I08.
- The remaining fixed limits in the answer template ("2–3 candidate moves", "only the imbalances that
  changed") and the "think briefly" line after a timeout.
- Whether to resume game 55 and play games 56–58.
- Fast mode, which needs enabling on the account before it can be used.
