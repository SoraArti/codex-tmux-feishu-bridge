#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if [[ -f .env ]]; then
  set -a
  . "$SCRIPT_DIR/.env"
  set +a
fi

RUN_ROOT="${RUN_ROOT:-$HOME/.cache/codex_tmux_watcher/run}"
LOG_ROOT="${LOG_ROOT:-$HOME/.cache/codex_tmux_watcher/logs}"

echo "bridge:"
if [[ -f "$RUN_ROOT/bridge.pid" ]]; then
  pid="$(cat "$RUN_ROOT/bridge.pid")"
  if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
    echo "  running pid=$pid"
  else
    echo "  pid file exists but process is not running"
  fi
else
  echo "  not started by start_bridge.sh"
fi

echo "watchers:"
found=0
for pid_file in "$RUN_ROOT"/watcher-*.pid; do
  [[ -e "$pid_file" ]] || continue
  found=1
  pid="$(cat "$pid_file")"
  name="$(basename "$pid_file" .pid)"
  if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
    echo "  $name running pid=$pid"
  else
    echo "  $name pid file exists but process is not running"
  fi
done
if [[ "$found" -eq 0 ]]; then
  echo "  no watcher pid files"
fi

echo "logs:"
echo "  $LOG_ROOT"
