# Retrieval research

197 labelled positions from the postmortems (games/benchmark.jsonl); every 4th one held out for scoring.
Winner, now in knowledge/retrieval.yaml: **tags + vector + archetype memory (Claude's idea)**.

| variant | phase | recall@budget | precision | miss rate | tokens packed | latency ms | n |
|---|---|---|---|---|---|---|---|
| tags only | middlegame | 0.371 | 0.222 | 0.417 | 1212.25 | 15.28 | 24 |
| tags only | endgame | 0.49 | 0.257 | 0.375 | 1149.812 | 10.804 | 16 |
| tags only | opening | 0.533 | 0.373 | 0.4 | 879.9 | 7.441 | 10 |
| tags only | all | 0.441 | 0.264 | 0.4 | 1125.8 | 12.28 | 50 |
| tags + vector | middlegame | 0.371 | 0.222 | 0.417 | 1212.25 | 14.721 | 24 |
| tags + vector | endgame | 0.49 | 0.257 | 0.375 | 1149.125 | 10.912 | 16 |
| tags + vector | opening | 0.533 | 0.373 | 0.4 | 879.9 | 9.08 | 10 |
| tags + vector | all | 0.441 | 0.264 | 0.4 | 1125.58 | 12.374 | 50 |
| tags + vector + learned weights | middlegame | 0.371 | 0.222 | 0.417 | 1212.25 | 15.373 | 24 |
| tags + vector + learned weights | endgame | 0.49 | 0.257 | 0.375 | 1149.125 | 10.659 | 16 |
| tags + vector + learned weights | opening | 0.533 | 0.373 | 0.4 | 879.9 | 7.597 | 10 |
| tags + vector + learned weights | all | 0.441 | 0.264 | 0.4 | 1125.58 | 12.309 | 50 |
| tags + vector + archetype memory (Claude's idea) | middlegame | 0.371 | 0.222 | 0.417 | 1212.25 | 14.87 | 24 |
| tags + vector + archetype memory (Claude's idea) | endgame | 0.49 | 0.257 | 0.375 | 1150.812 | 10.914 | 16 |
| tags + vector + archetype memory (Claude's idea) | opening | 0.533 | 0.4 | 0.4 | 830.8 | 7.54 | 10 |
| tags + vector + archetype memory (Claude's idea) | all | 0.441 | 0.269 | 0.4 | 1116.3 | 12.138 | 50 |

Variants: tags only (stage-2 score without the imbalance vector); tags + vector (the starting technique); learned weights (coordinate search on the training positions); archetype memory (my own idea: positions are grouped by phase, castling sides, queens on/off and material balance, and entries that mattered in the same archetype before get a bonus).
