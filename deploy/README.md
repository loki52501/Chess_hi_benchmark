# Running the series on AWS EC2

The series plays one game at a time: Claude Code makes one `claude -p` call per move, Stockfish runs on the
instance, and after each game the review (Stockfish at depth 18), the postmortem and, after a loss, the drills run.
Nothing needs a GPU.

## Instance

- **Ubuntu Server 22.04 or 24.04 LTS**, x86-64.
- **2 vCPU / 4 GB RAM is enough** for one game at a time (e.g. `t3.medium`). Use `t3.large` (8 GB) if you also run
  `experiment.py` or `parallel.py`.
- 20 GB disk. Outbound HTTPS (port 443) for the Claude API; inbound only SSH (port 22) from your IP.
- Optional: an IAM role with `s3:ListBucket` and `s3:PutObject` on your bucket, if you want results copied to S3.

## From a fresh instance to a running series

On your own machine, push the repo to GitHub first (`git push`). Then:

```bash
ssh -i your-key.pem ubuntu@<instance-ip>

git clone https://github.com/<you>/chess_comp.git
cd chess_comp

cp deploy/env.example .env
nano .env                  # fill in ANTHROPIC_API_KEY, or CLAUDE_CODE_OAUTH_TOKEN (from `claude setup-token`)

bash deploy/aws_setup.sh   # installs everything, checks `stockfish` answers uci and `claude -p "say ok"` answers,
                           # runs the tests
bash deploy/run.sh start   # starts series.py in the background (nohup); survives logging out
```

`run.sh start` passes extra options to `series.py`, e.g. `bash deploy/run.sh start --games 20 --no-drills`.

## Checking on it, stopping, resuming

```bash
bash deploy/run.sh status   # running or not, and games/status.json: game, move, phase, colour, score so far
bash deploy/run.sh logs     # follow games/series_output.log (Ctrl+C stops following, not the series)
bash deploy/run.sh stop     # creates games/STOP: the series stops cleanly after the current move
bash deploy/run.sh start    # continues exactly where it stopped (checkpoint in games/series_checkpoint.json)
```

After a reboot, run `bash deploy/run.sh start` again; it resumes from the checkpoint.

## Getting the results back

With `S3_BUCKET` set in `.env`, `games/` and `knowledge/` are synced to `s3://<bucket>/<S3_PREFIX>/` after every
game. Pull them to your machine with:

```bash
aws s3 sync s3://<bucket>/chess_comp/games ./games
aws s3 sync s3://<bucket>/chess_comp/knowledge ./knowledge
```

Without S3, copy them over SSH:

```bash
scp -i your-key.pem -r ubuntu@<instance-ip>:chess_comp/games ./games_from_aws
scp -i your-key.pem -r ubuntu@<instance-ip>:chess_comp/knowledge ./knowledge_from_aws
```

The things worth looking at: `games/metrics.csv` (one row per game), `games/review_<i>.json`,
`games/game_<i>_annotated.pgn` (open in lichess or any chess GUI), `games/learn_<i>.log` (what Claude learned and
why), `games/drills/`, `knowledge/memory.yaml` (Claude's current knowledge) and `RETRIEVAL.md`.

## Notes

- Secrets live only in `.env` on the instance (it is in `.gitignore`). Do not bake keys into an AMI.
- A Claude subscription token (`CLAUDE_CODE_OAUTH_TOKEN`) is subject to the plan's usage limits; when a limit is hit,
  Claude Code returns an error and the move is retried, then forfeited. An API key is billed per token instead.
- If apt has no `stockfish` package, `aws_setup.sh` downloads the official `stockfish-ubuntu-x86-64-avx2` build from
  GitHub. On a CPU without AVX2, download the plain `x86-64` build instead and set `STOCKFISH=` in `.env`.
