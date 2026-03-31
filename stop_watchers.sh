#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

set -a
[[ -f "$SCRIPT_DIR/.env" ]] && . "$SCRIPT_DIR/.env"
set +a

RUN_ROOT="${RUN_ROOT:-$HOME/.cache/codex_tmux_watcher/run}"

for pid_file in "$RUN_ROOT"/watcher-*.pid; do
  [[ -e "$pid_file" ]] || continue
  pid="$(cat "$pid_file")"
  name="$(basename "$pid_file" .pid)"
  if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
    kill "$pid"
    echo "stopped ${name}: pid=$pid"
  else
    echo "${name} not running"
  fi
  rm -f "$pid_file"
done
