#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

set -a
[[ -f "$SCRIPT_DIR/.env" ]] && . "$SCRIPT_DIR/.env"
set +a

RUN_ROOT="${RUN_ROOT:-$HOME/.cache/codex_tmux_watcher/run}"
PID_FILE="${RUN_ROOT}/bridge.pid"

if [[ ! -f "$PID_FILE" ]]; then
  echo "bridge pid file not found"
  exit 0
fi

pid="$(cat "$PID_FILE")"
if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
  kill "$pid"
  echo "bridge stopped: pid=$pid"
else
  echo "bridge not running"
fi
rm -f "$PID_FILE"
