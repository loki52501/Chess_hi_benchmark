# Games 53–55: memory games at 2620–2720, effort schemes, and the stop

Model `claude-opus-5-5` via `claude -p`, memory and RSI on, no engine at play time. Stockfish at 1.0 s per move.
Grading: `review.py`, Stockfish depth 18 (games 53, 54); game 55 was stopped before its review, so its move notes
come from a separate Stockfish check at depth 18–22. Win% = 50 + 50·(2/(1+e^(−0.00368·cp)) − 1).

## 1. Summary

| Game | Claude | Stockfish | Effort scheme | Result | Accuracy | M + B + Miss | Eval MAE | Cost | Thinking |
|---|---|---|---|---|---|---|---|---|---|
| 53 | Black | 2720 | max every move | **½–½, threefold repetition (85 moves)** | 92.8 | 2 M, 2 Miss | 0.77 | $143.88 | 18.5 h |
| 54 | Black | 2620 | Claude chooses (it chose medium) | **0–1, Claude resigned at move 38** | 89.0 | 2 M | 1.19 | $2.62 | 0.2 h |
| 55 | White | 2620 | consult (medium + max) | **Stopped at move 23 by the user**, about −1.4 | – | – | – | $13.26 | 1.7 h |

- **Game 53 is the first non-loss against 2720 in the series** and the best-calibrated game so far: MAE 0.77
  against 1.39 in game 52 and 1.59 across all memory games. Twice Claude had a winning position after a 1-second
  Stockfish error and did not find the winning move.
- **Game 54 shows what happens when Claude picks its own effort.** It chose medium on every move, spent 55 times
  less than in game 53 and lost in 38 moves. It played two Mistakes in a row (24...Qc5, 25...Qxc4), traded into
  a lost ending, and resigned with a correct explanation.
- **Game 55 tested the consult scheme.** Medium was "sure" on all 14 of its moves, including the two that cost
  the advantage (13.f4, 14.Be2). The only check-triggered consultation stopped a bigger mistake (15.Qxf4,
  −3.3). From move 16 the material rule played every move at max: the engine's top move 4 times in 7, no
  further Mistakes, still about 1.4 pawns down when the user stopped the game.

Series record after these games: memory 13 W / 3 D / 28 L (44 finished games), control 0 / 0 / 10. Game 55 is
unfinished and not counted.

## 2. Game 53: Black vs Stockfish 2720, memory on, effort max

```
1. e4 e5 2. d4 exd4 3. Qxd4 Nc6 4. Qe3 Nf6 5. Bd2 Bb4 6. a3 Bxd2+ 7. Nxd2 O-O 8. Ne2 d5 9. exd5 Nxd5 10. Qc5 Re8 11. O-O-O Bg4 12. Nf3 Be6 13. Nc3 Qe7 14. Qxe7 Ncxe7 15. Nxd5 Nxd5 16. Nd4 Bg4 17. Bb5 Bxd1 18. Bxe8 Bg4 19. h3 Rxe8 20. hxg4 Re4 21. Nb3 Rxg4 22. g3 h6 23. Rd1 Nf6 24. Rd8+ Kh7 25. Rc8 Nd5 26. Rd8 Rg5 27. Nc5 Nf6 28. Nd3 g6 29. Rb8 Rb5 30. c4 Rb6 31. Ra8 a6 32. Rc8 Rc6 33. b3 Kg7 34. Rb8 b5 35. Nb4 Rb6 36. Rxb6 cxb6 37. c5 bxc5 38. Nxa6 Ne4 39. Nc7 Nd6 40. a4 bxa4 41. bxa4 Nb7 42. Ne8+ Kf8 43. Nf6 h5 44. Kc2 Ke7 45. Ne4 Kd7 46. a5 Nxa5 47. Nxc5+ Kd6 48. Na6 Nc6 49. Kd3 Ne5+ 50. Ke3 Nc6 51. Ke2 f6 52. Kd3 Ne5+ 53. Ke3 Nc6 54. Kd2 g5 55. Kd3 f5 56. Ke2 Ke5 57. Nc5 f4 58. Kf3 Nd4+ 59. Kg2 f3+ 60. Kf1 h4 61. gxh4 gxh4 62. Kg1 Kf4 63. Nd3+ Kg4 64. Kh2 Nb3 65. Kh1 Nd2 66. Nc5 h3 67. Kg1 Nf1 68. Kh1 Kf4 69. Nd3+ Ke4 70. Ne1 Kf4 71. Nd3+ Kf5 72. Ne1 Ke4 73. Nc2 Kd3 74. Nb4+ Ke2 75. Kg1 h2+ 76. Kh1 Kxf2 77. Nc2 Kg3 78. Ne3 Kf2 79. Nc2 Ne3 80. Nd4 Kg3 81. Nxf3 Nf1 82. Ng5 Ne3 83. Nf3 Nf1 84. Ng5 Ne3 85. Nf3 1/2-1/2
```

**Engine review (Claude):** accuracy 92.8 (opening 91.4, endgame 92.9); 32 Best, 6 Great, 27 Excellent, 6 Good,
8 Inaccuracies, 2 Mistakes, 2 Misses, 0 Blunders. Stockfish: 92.9, with 2 Mistakes, 1 Miss and 1 Blunder.

| Move | Played | Best | Win% (Black) | What happened |
|---|---|---|---|---|
| 11 | ...Bg4 | ...Ne5 | 50.3 → 35.9 | Mistake; White won the exchange after 17.Bb5 Bxd1 18.Bxe8 |
| 22 | ...h6 | ...Nf6 | 64.3 → 52.9 | Mistake after White's 22.g3 Inaccuracy |
| 60 | ...h4 | ...Ne2 | 84.8 → 54.3 | **Miss**: 58.Kf3? had given Black a winning knight ending |
| 79 | ...Ne3 | ...Ng3+ | 92.3 → 51.1 | **Miss**: after 73.Nc2? Black was winning again |

**Draw handling.** The standard threefold and 50-move rules and a draw option went live mid-game. At move 71
Claude avoided a repetition because it still saw winning chances. At 84–85, after the second Miss, it let the
repetition happen, and the game ended by threefold repetition.

**Calibration:** MAE 0.77, correlation 0.66 over 84 evaluations. That is the best of the series: game 52 had 1.39,
and the memory average is 1.59.

**Cost:** $143.88, 18.5 h of thinking, 7.0M output tokens over 84 max calls. This is the most expensive game of
the series. It cost 1.6 times game 52 (also max, also 2720) for a better result.

**Learning step:** it added P145–P148 and opening line OL51 and reworded P105, P137, PT15, P75, I01 and P142.
The drill on 53/11 (the ...Bg4 position) ran afterwards.

## 3. Game 54: Black vs Stockfish 2620, Claude chooses its effort

```
1. Nf3 d5 2. d4 Nf6 3. Bf4 e6 4. h3 c5 5. e3 Nc6 6. Nc3 Bd6 7. Bxd6 Qxd6 8. Be2 O-O 9. a3 a6 10. dxc5 Qxc5 11. O-O b5 12. Re1 Bb7 13. Na2 Rac8 14. a4 b4 15. c3 bxc3 16. Qb3 cxb2 17. Qxb2 Na5 18. Rec1 Qd6 19. Bf1 Bc6 20. Qc3 Nc4 21. Qb3 Na5 22. Qb6 Nc4 23. Bxc4 dxc4 24. Qxa6 Qc5 25. Qxc4 Qxc4 26. Rxc4 Bd5 27. Rxc8 Rxc8 28. Nc1 Rc4 29. Ne5 Rc2 30. a5 Ne4 31. f3 Nd2 32. a6 Kf8 33. e4 Ba8 34. Ne2 Nxf3+ 35. gxf3 Rxe2 36. Rc1 Bd5 37. exd5 Rxe5 38. a7 1-0
```

**Engine review (Claude):** accuracy 89.0 (opening 96.7, middlegame 85.5, endgame 85.2); 10 Best, 11 Excellent,
8 Good, 5 Inaccuracies, 2 Mistakes, 0 Blunders.

| Move | Played | Best | Win% (Black) | What happened |
|---|---|---|---|---|
| 24 | ...Qc5 | ...Ra8 | 50.0 → 30.8 | Mistake: let White keep the extra a-pawn with tempo |
| 25 | ...Qxc4 | ...Qa5 | 49.4 → 35.2 | Mistake (turning point): the queen trade freed White's outside a-passer. White's 25.Qxc4 was a Miss and went unpunished |

- **Effort:** Claude chose medium/Opus on 31 moves and low on 1, and 7 plies were premoves with no call.
- **Cost:** $2.62 for the whole game, against $143.88 for game 53.
- **Calibration:** MAE 1.19. In moves 18–23 Claude repeatedly called it "extra pawn kept" while its win chance
  fell by 10 points.
- **Resignation (move 38):** "after 37...Rxe5 38.a7, my rook is cut off. d5 blocks the 5th rank toward a5, my own
  e6 pawn blocks the e-file toward e8, and the king is too far from a8. Every line ends with White a queen or rook
  up … no perpetual or fortress available. The position is lost, so I resign." The engine agrees.
- **Learning step:** examples were added to I08, PT03, P144 and I05 (root causes `invariant_broken` and
  `imbalance_misjudged`), and opening line OL52. The drill on 54/25 followed.

**Why it matters:** free choice made Claude under-spend. Medium judged the queen trade from the surface ("active
pieces, the a-pawn is a target"), the same pattern P144 already describes. This is why the user moved to a rule:
max when material is unequal, plus consultations.

## 4. Game 55: White vs Stockfish 2620, consult scheme (stopped)

```
1. e4 e6 2. d4 c5 3. Nf3 cxd4 4. Nxd4 Nc6 5. Nc3 d6 6. Be3 Bd7 7. Qd2 Nxd4 8. Bxd4 a6 9. O-O-O Nf6 10. f3 Be7 11. g4 b5 12. g5 Nh5 13. f4 Bc6 14. Be2 Nxf4 15. h4 Nxe2+ 16. Qxe2 O-O 17. Qg4 b4 18. Ne2 e5 19. Be3 Bd7 20. Qg2 Rc8 21. Kb1 Be6 22. h5 Qd7 *
```

Stopped by the user after 22...Qd7, with White to play move 23 (FEN `2r2rk1/3qbppp/p2pb3/4p1PP/1p2P3/4B3/PPP1N1Q1/1K1R3R w - - 1 23`).
The engine gives about −1.4 for White, with the line 23.Ng3 a5 24.g6 fxg6 25.hxg6 hxg6.

**The scheme:**
- Every move is first asked of medium/Opus.
- Max (128k tokens) is forced on every move while material differs by a point or more, except for an
  immediate recapture.
- Otherwise medium consults max when it is unsure (no `<sure>yes</sure>`), when it is considering resigning or a
  draw, or at a critical middlegame moment (a capture or promotion, a piece en prise, a D1 flag). That last
  trigger is capped at about 1 in 4 middlegame moves.
- Max sees medium's answer as an opinion to check.

| Move | Asked | Engine's best | Eval for White (before → after) | Note |
|---|---|---|---|---|
| 1–12 | medium | – | up to +1.4 | Good attacking Sicilian (O-O-O, g4–g5) |
| 13.f4 | medium, sure | 13.Be3 | +1.41 → −0.25 | Mistake |
| 14.Be2 | medium, sure | 14.Rg1 | +0.99 → −0.60 | Dropped the f4 pawn |
| 15.h4 | medium said Qxf4 → **max played h4** | 15.Bxg7 | −0.52 → −1.71 | Qxf4 would have been −3.34 |
| 16.Qxe2 | forced max | Qxe2 | −1.50 → −1.45 | |
| 17.Qg4 | forced max | Kb1 | −1.47 → −1.83 | Small slip |
| 18.Ne2 | forced max | Ne2 | −1.85 → −1.96 | |
| 19.Be3 | forced max | Be3 | −1.85 → −1.78 | Rejected 19.Bxe5? because of ...Qc8 |
| 20.Qg2 | forced max | Qg2 | −1.66 → −1.81 | |
| 21.Kb1 | forced max | h5 | −1.22 → −1.32 | |
| 22.h5 | forced max | h5 | −1.30 → −1.40 | |

**Scheme counts:**
- 21 moves were asked and 1 premove (4.Nxd4) was played.
- 13 moves were plain medium, 7 forced max (moves 16–22) and 1 consultation (`middlegame_critical`, a capture,
  at move 15). `not_sure` never fired.
- `<sure>yes</sure>` appeared on 14 of 14 medium answers. The recapture exception applied at moves 8 and 15. The
  cap was never reached.

**Cost:** $13.26 over 1.66 h. The 14 medium answers cost $0.85 and the 8 max answers $12.41 (5,795 s, 599k
tokens). The max call for move 23 that was cut off by the stop is in no total.

**Calibration:** Claude put moves 16–22 at −0.5 to −0.7, while the engine had −1.3 to −2.0. The size is
understated again, as in games 52 and 54.

**What it shows:**
1. **Medium cannot tell when it is unsure.** The "not sure" trigger never fired, including on the two moves that
   cost 1.7 and 1.6 pawns. A self-reported tag is not a usable trigger.
2. **The code-based triggers work.** The capture trigger is what caught 15.Qxf4, and max's override saved about
   1.6 pawns.
3. **Forced max steadies play but does not recover lost ground.** In 7 max moves the engine's top move came 4
   times and there was one Inaccuracy. The deficit stayed between 1.3 and 2.0.
4. **Cost:** max made up 94% of the spend. At about $1.55 per max move, a long game played mostly a pawn down
   would cost about $60–100.

**Stop:** at the user's request the orchestrator stopped the series process, then the in-flight move-23 call
and Stockfish. Nothing is running. Game 56 was not started, and there was no review or learning step for game 55.
`knowledge/` is identical to the state after game 54.

## 5. Changes made during these games

| Change | Where | Effect seen |
|---|---|---|
| Resign option (`RESIGN_FROM`, from move 1 in game 53) | `match.py` | Game 54: resigned at 38 with a correct line |
| Draw option (`DRAW_FROM`, offers every 5 moves, `DRAW_ACCEPT_CP = 30`) | `match.py`, `tests/test_draw.py` | Not decisive in these games |
| Standard threefold / 50-move rules (`RULE_DRAWS`) | `match.py`, `tests/test_rule_draws.py` | Game 53 ended by threefold repetition |
| Premoves: up to 3 predicted reply pairs, played without a new call if still legal and safe | `match.py`, `tests/test_premove.py` | 7 plies in game 54, 1 in game 55; skipped near a draw claim, mate, D1 or veto flags |
| Effort choice by Claude (game 54) | `match.py`, `tests/test_choice.py` | Chose medium throughout: $2.62, lost |
| Consult scheme (games 55–58) | `match.py`, `tests/test_consult.py` | See section 4 |
| Colour from the checkpoint row on resume | `series.py`, `tests/test_series.py` | Fix |
| Board display for the new options | `gameboard.py` | Display |

## 6. Conclusions

1. **Effort decides results at 2620–2720, and it is expensive.** Max on every move drew with 2720 ($144).
   Self-chosen medium lost to 2620 ($2.62). The consult scheme sits in between in cost, but in game 55 it was
   already worse by move 15, because the critical opening errors were made at medium.
2. **Claude cannot be the one to decide when to think harder.** Asked to choose its effort, it chose medium.
   Asked whether it was sure, it always said yes. The triggers that worked were mechanical ones: a capture, a
   material imbalance.
3. **Finding wins is still the weak point.** In game 53 two winning positions were missed (60...Ne2, 79...Ng3+),
   even at max.
4. **Calibration improved at max** (MAE 0.77) and stayed weak at medium (1.19). Claude still understates how bad
   its position is.
5. **What to try next, if the series resumes:** trigger max on every middlegame move with a pawn lever or a
   piece en prise for either side, not only on Claude's own captures. Drop the `<sure>` trigger, or replace it
   with a check (for example, a disagreement between two medium answers).

## 7. Resuming

Nothing runs until the user says so.
- **Continue game 55 from move 23 and play to game 58:** `bash deploy/run.sh start`.
- **Finish game 55 without learning:** `bash deploy/run.sh start --no-learning`.
- **Abandon game 55:** archive its files to `games/aborted_55/`, as was done with the aborted game 52 attempts.
