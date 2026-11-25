#!/usr/bin/env bash
# bash deploy/run.sh start [series.py options]   start the series in the background (survives logging out)
#                    stop                       ask it to stop after the current move (creates games/STOP)
#                    status                     print games/status.json and whether it is running
#                    logs                       follow the series output
set -uo pipefail
cd "$(dirname "$0")/.."
mkdir -p games
PID=games/series.pid
LOG=games/series_output.log

running() { [ -f "$PID" ] && kill -0 "$(cat "$PID")" 2>/dev/null; }

case "${1:-status}" in
  start)
    if running; then echo "already running (pid $(cat "$PID"))"; exit 0; fi
    if [ -f .env ]; then set -a; . ./.env; set +a; fi
    [ -d .venv ] && . .venv/bin/activate
    export PATH="$PATH:/usr/games"
    shift
    nohup python -u series.py "$@" >> "$LOG" 2>&1 &
    echo $! > "$PID"
    sleep 5
    if running; then echo "series started (pid $(cat "$PID")); logs: bash deploy/run.sh logs"
    else echo "series did not stay up - last lines of $LOG:"; tail -n 20 "$LOG"; exit 1; fi
    ;;
  stop)
    touch games/STOP
    echo "games/STOP created: the series stops after the current move. Start again with: bash deploy/run.sh start"
    ;;
  status)
    if running; then echo "running (pid $(cat "$PID"))"; else echo "not running"; fi
    [ -f games/status.json ] && cat games/status.json || echo "no games/status.json yet"
    ;;
  logs)
    tail -n 50 -f "$LOG"
    ;;
  *)
    echo "usage: bash deploy/run.sh start|stop|status|logs"; exit 1
    ;;
esac
