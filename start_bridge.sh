#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if [[ ! -f .env ]]; then
  echo "missing .env, run ./install.sh first" >&2
  exit 1
fi

set -a
. "$SCRIPT_DIR/.env"
set +a

mkdir -p "${LOG_ROOT}"
mkdir -p "${RUN_ROOT}"

PID_FILE="${RUN_ROOT}/bridge.pid"
LOG_FILE="${LOG_ROOT}/bridge.log"

if [[ -f "$PID_FILE" ]]; then
  old_pid="$(cat "$PID_FILE")"
  if [[ -n "$old_pid" ]] && kill -0 "$old_pid" 2>/dev/null; then
    echo "bridge already running: pid=$old_pid"
    exit 0
  fi
fi

nohup "$SCRIPT_DIR/run_feishu_codex_bridge.sh" >>"$LOG_FILE" 2>&1 &
pid=$!
echo "$pid" >"$PID_FILE"
echo "bridge started: pid=$pid log=$LOG_FILE"
