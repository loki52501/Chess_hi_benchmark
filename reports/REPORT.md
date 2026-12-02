# Claude vs Stockfish: final report

Model: `claude-opus-5-5` via `claude -p`, no tools, no engine at play time. Opponent: Stockfish at 1.0 s per move,
strength set by Elo. Series: 51 ladder games (start 1320, +100 per win, a control game every 5th game), one
replay (51r), two stopped attempts at 2720 and one final control game (52). Data: `games/` (not committed):
`series_checkpoint.json`, `review_N.json(l)`, `moves_N.jsonl`, `claude_N.log`, `lessons_N.*`.

## 1. Results

| Mode | Games | W | D | L | Accuracy | M+B / game | Bad moves / move | Eval MAE |
|---|---|---|---|---|---|---|---|---|
| Memory + RSI | 42 | 13 | 2 | 27 | 92.58 | 2.10 | 4.81% | 1.59 |
| Control (1–51) | 9 | 0 | 0 | 9 | 92.42 | 3.11 | 4.48% | 1.53 |
| Control incl. game 52 | 10 | 0 | 0 | 10 | 92.37 | 3.0 | – | – |

Matched by Stockfish level:

| Level | Memory score | Control score |
|---|---|---|
| 1620–2120 | 7 / 13 (6 W, 2 D) | 0 / 4 |
| 2420–2520 | 2 / 10 | 0 / 3 |
| 2620 | 0 / 13 | 0 / 2 |

Control games averaged 69 moves against 57 for memory games. That length difference explains most of the gap in
mistakes per game: per move, the error rates are the same.

Ladder: 1320 → 2320 by game 23; wins at 2420 (game 27) and 2520 (game 36); none in 15 games at 2620.

## 2. What memory and RSI do, and what they don't

**They change results.** 13 wins against 0. At matched levels, controls would be expected to win about 3 of 9;
the chance of 0 by luck is about 4%.

**They don't change average move quality.** Accuracy, the per-move error rate and evaluation error are the same in
both modes. Moves where Claude followed a lesson had the same bad-move rate as moves where it didn't (5.05% vs
5.04%, 1,187 and 893 moves).

**Where the benefit comes from.** Avoiding specific errors Claude has made before in recognisable situations, and
converting won positions. Learning is tied to positions and patterns, not general strength.

**Ceiling.** At 2620 memory games scored 0 of 13.

## 3. Without memory: examples

**Game 40 (control, Black vs 2620), 14...Rae8?** Two pawns up, win chance 73% earlier in the game. The rook move to
e8 is attacked by both White rooks and defended once: 15.Rxe8 Rxe8 16.Rxe8+ wins a rook. Win chance 59% → 10%.
Claude's reason: "two extra pawns; rook trades defuse White's activity". In memory games, the always-on rule I08
(count attackers and defenders) asks for exactly this count.

**Game 30 (control, Black vs 2520), 40...Kf7??** A level rook endgame. Kf7 allows 41.Rg7+ and the a7 rook falls.
Win chance 50% → 7%. Claude's reason: "Kf7 gains tempo, blunts White's rook play".

**Game 45 (control, White vs 2620), 59.g7?** 58 moves of near-equal play at 96.8% accuracy, then a pawn push that
lost the pawn: 50% → 19%. Lost after 134 moves.

Pattern: every control game turned on one or two moves whose reason sounded confident and skipped the opponent's
forcing reply. High accuracy did not save any of them.

## 4. With memory and RSI: examples

**Game 51 and replay 51r.** Game 51 (White vs 2620, effort max) reached +4.3 before move 30, then 30.Kg1, 31.fxe3,
34.Rc3, 35.Ra2?? (blunder, 50% → 23%) and 36.Nf3 lost it; mated on move 47. The RSI loop wrote P141 ("when enemy
rooks invade my second rank, counterattack with my rook instead of guarding pawns") and drills on move 35 added P142
and P143. Replayed from move 30 with those lessons (plus P144, the reason tag and no length limit), Claude played
30.Rc3 (engine best), 35.Rc7+ (the check it missed), won a piece with the fork 41.f3 and mated on move 56:
17 Best, 1 Great, 7 Excellent, 2 Good, no Inaccuracy, Mistake or Blunder. Its move-30 reason cited game 51
itself, so this measures learning in one position, not general strength.

**Game 51, 32.Ne1.** Retrieval packed PT62 ("guard g2 twice with an idle piece") and P41; Claude's lesson check said
"follow" for both and it played the engine's best move.

**Wins above 2400.** Both came with memory: game 27 vs 2420 (96.1%, no mistakes) and game 36 vs 2520 as Black
(mate with 38...Qxg2#).

**Drills.** After game 51, retests of earlier positions passed 2 of 4 (games 41 and 48 marked learned); the drill
on 51/35 transferred to 5 of 7 related positions.

## 5. Where memory hurt

**Game 51, 35.Ra2.** I08's "count every unit, pawns included" led to guarding b2. Claude dismissed 35.Rc7+ with
"e3 hangs", but the engine rates that line 0.00; Ra2 lost 3.5 pawns. In the replay at move 34 the same reflex
(34.Rd1, "the only move that guards d4") cost 0.7 pawn while the engine's best gave material back (34.Rxc4).

**Retrieval crowding.** At game 51 move 35 the top-ranked entry (P130) and helpful ones (PT62, P34, P60) were
crowded out by reserved "learned here" slots.

**Stopped game 52, first attempt (effort high, memory on, Black vs 2720).** 13...e4 cited P144 and still handed
White d4 and a protected passed pawn on c6 (1.9-pawn swing). Claude rated the position 0.0 for 23 moves while the
engine went to −5.4 (MAE 1.74, correlation −0.33); stopped at move 36 after 35...R8d7 dropped a rook.

## 6. Mid-series changes and their effect

| Change | Measured effect | Kept? |
|---|---|---|
| D1 threat check | 18 fires: 5 better, 1 worse | Yes |
| Eval-sign line | Black evals read correctly from game 45 | Yes |
| Ask-twice | 3 fixes, 2 harms, 1 good move made a Mistake | Reverted |
| Line check | 1 fixed, 2 worse of 77 positions | No |
| I08 reword | Newly loose pieces on errors 17% → 28% | No |
| I03 in core | 0 better, 2 worse | No |
| E2 calibration feedback | ~0.2 pawn shift against ~2-pawn bias | No |
| Lesson check | No change in error rate when followed | Removed 2026-11-30 |
| No length limit, `<reason>` tag, P144 | Replay 51r won; stopped 52 (high) lost its way | Live |
| Effort max | Game 51: $55, 7.35 h, lost; 51r: $24 for 27 moves, won; stopped 52b: 15 moves, no errors, −0.4 | Per game |

Lesson from the testing itself: two identical asks of the same position differ by 5+ win-chance points on 3–5 of
24 error positions, and error positions improve on any re-ask (regression to the mean). A change only counts if it
beats a plain re-ask. Most prompt and knowledge changes did not.

## 7. Cost by effort

| Setting | Example | Per move |
|---|---|---|
| Normal (low / medium / high by phase) | game 49 | about $0.15, 1–2 min |
| High everywhere | stopped game 52 | $0.06 opening, $0.10–0.26 middlegame |
| Max everywhere | game 51 | $1.17 average, up to 159k tokens and 25 min; one 30-min timeout |

## 8. Conclusions

1. Memory and RSI made the difference between 13 wins and none, mainly up to 2520.
2. They work through specific, position-tied learning (game 51 → replay 51r), not general strength.
3. Without memory the failure is the single unchecked move. With memory that failure is rarer but not gone, and some
   rules over-correct (I08 → passive pawn-guarding).
4. The weak point in both modes is judging the position: about 1.6 pawns of evaluation error either way. That is the
   best next target.

## 9. Final test game

Game 52: control (no memory), effort max, Claude Black vs Stockfish 2720. **1-0, Black resigns (move 66).**

- Engine review: accuracy 91.9 (opening 98.4, middlegame 91.4, endgame 89.8); 29 Best, 1 Great, 8 Inaccuracies,
  2 Mistakes (26...Qc5, 37...Qf6), 0 Blunders. Stockfish 93.2.
- Turning point 37...Qf6 (win% 50 → 33): White's 37.Kd2 was a Miss and Claude did not punish it (37...Qd5+). White's
  queenside majority made a passed a-pawn; 56...Qd6 let it reach a6 and 62...Qd3 ended the checks.
- Calibration: MAE 1.39, correlation 0.91. Direction right, size wrong: Claude said −0.7 to −2.1 while the engine went
  to about −8. At move 64 it declined to resign ("a perpetual is a realistic outcome"); at move 66 it resigned with a
  correct line (a7 and a8=Q, no perpetual once the king reaches h2). Engine at the resignation: +9.4 for White.
- Cost: $87.80, 12.1 h of thinking, 4.3M output tokens, 66 calls; one earlier call timed out at 1,800 s (move 45),
  after which the timeout was removed.
- Comparison at the same level (one game each, not a measurement): memory + high effort (stopped game 52) was −5.4 by
  move 36; memory + max (stopped 52b) −0.4 at move 15; no memory + max (this game) level to move 37, lost at 66.

Final series record: memory 13 W / 2 D / 27 L (42 games), control 0 W / 0 D / 10 L (10 games).

## 10. Games 53–55 (after the final test game)

Full write-up with PGNs: [`GAMES_53_55.md`](GAMES_53_55.md).

| Game | Claude | Stockfish | Effort | Result | Accuracy | Eval MAE | Cost |
|---|---|---|---|---|---|---|---|
| 53 | Black, memory | 2720 | max every move | ½–½ threefold (85 moves) | 92.8 | 0.77 | $143.88 |
| 54 | Black, memory | 2620 | Claude chose (medium) | 0–1, resigned move 38 | 89.0 | 1.19 | $2.62 |
| 55 | White, memory | 2620 | consult (medium + max) | stopped by the user at move 23, about −1.4 | – | – | $13.26 |

- Game 53 is the first non-loss against 2720. Claude twice reached winning knight endings after 1-second Stockfish
  errors and missed the win both times (60...Ne2, 79...Ng3+).
- Game 54: given free choice, Claude chose medium throughout and lost after two Mistakes in a row (24...Qc5,
  25...Qxc4), which traded queens into a lost a-pawn ending.
- Game 55: medium marked all 14 of its answers "sure", including 13.f4 and 14.Be2, which lost the +1.4 advantage. The
  capture trigger made max override 15.Qxf4 (−3.3) with 15.h4 (−1.7). Forced max from move 16 held the position but
  did not recover it.
- Conclusion: mechanical triggers (a capture, a material imbalance) work. Claude's own choice of effort and its
  self-reported certainty do not.

Series record now: memory 13 W / 3 D / 28 L (44 finished games), control 0 / 0 / 10. Game 55 is unfinished.
