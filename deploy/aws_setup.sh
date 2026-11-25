#!/usr/bin/env bash
# Set up a fresh Ubuntu EC2 instance (22.04 or 24.04) to run the series:
# Python + python-chess + pyyaml + pytest (in .venv), Stockfish, Node and the Claude Code CLI.
# Run from the repo:  bash deploy/aws_setup.sh   (put your keys in .env first, see deploy/env.example)
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== system packages"
sudo apt-get update -y
sudo apt-get install -y python3 python3-pip python3-venv git curl tar tmux

echo "== python packages (in .venv)"
python3 -m venv .venv
. .venv/bin/activate
pip install --upgrade pip
pip install python-chess pyyaml pytest

echo "== Stockfish"
if ! command -v stockfish >/dev/null 2>&1; then
  if ! sudo apt-get install -y stockfish; then
    echo "apt has no stockfish - downloading the official build"
    tmp=$(mktemp -d)
    curl -fsSL -o "$tmp/sf.tar" \
      https://github.com/official-stockfish/Stockfish/releases/latest/download/stockfish-ubuntu-x86-64-avx2.tar
    tar -xf "$tmp/sf.tar" -C "$tmp"
    sudo install -m 755 "$(find "$tmp" -type f -name 'stockfish-ubuntu-*' | head -1)" /usr/local/bin/stockfish
  fi
fi
export PATH="$PATH:/usr/games"   # Ubuntu's apt package puts stockfish here
SF=$(command -v stockfish)
echo "stockfish at $SF"
if ! printf 'uci\nquit\n' | timeout 20 "$SF" | grep -q uciok; then
  echo "ERROR: stockfish does not answer 'uci'" >&2; exit 1
fi
echo "stockfish answers uci"

echo "== Node and the Claude Code CLI"
if ! command -v node >/dev/null 2>&1; then
  curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -
  sudo apt-get install -y nodejs
fi
if ! command -v claude >/dev/null 2>&1; then
  sudo npm install -g @anthropic-ai/claude-code
fi

echo "== auth (.env)"
if [ -f .env ]; then set -a; . ./.env; set +a; fi
if [ -z "${ANTHROPIC_API_KEY:-}" ] && [ -z "${CLAUDE_CODE_OAUTH_TOKEN:-}" ]; then
  echo "ERROR: set ANTHROPIC_API_KEY or CLAUDE_CODE_OAUTH_TOKEN in .env (see deploy/env.example)" >&2; exit 1
fi
reply=$(timeout 120 claude -p "say ok" --tools "" --no-session-persistence --strict-mcp-config --setting-sources "" || true)
if ! echo "$reply" | grep -qi "ok"; then
  echo "ERROR: 'claude -p \"say ok\"' did not answer ok. It said: $reply" >&2; exit 1
fi
echo "claude answers: $reply"

if [ -n "${S3_BUCKET:-}" ] && ! command -v aws >/dev/null 2>&1; then
  echo "== AWS CLI (S3_BUCKET is set)"
  sudo apt-get install -y awscli || sudo snap install aws-cli --classic
fi

echo "== tests"
python -m pytest -q -p no:asyncio || { echo "ERROR: tests failed" >&2; exit 1; }
echo
echo "Ready. Start the series with:  bash deploy/run.sh start"
