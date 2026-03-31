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
mkdir -p "${STATE_ROOT}"

BRIDGE_URL="http://${BRIDGE_HOST}:${BRIDGE_PORT}/codex-event"

IFS=',' read -r -a sessions <<<"${WATCH_SESSIONS}"

for raw_session in "${sessions[@]}"; do
  session="$(echo "$raw_session" | xargs)"
  [[ -z "$session" ]] && continue

  pid_file="${RUN_ROOT}/watcher-${session}.pid"
  log_file="${LOG_ROOT}/watcher-${session}.log"
  state_file="${STATE_ROOT}/state_${session}.json"

  if [[ -f "$pid_file" ]]; then
    old_pid="$(cat "$pid_file")"
    if [[ -n "$old_pid" ]] && kill -0 "$old_pid" 2>/dev/null; then
      echo "watcher already running for ${session}: pid=$old_pid"
      continue
    fi
  fi

  nohup python "$SCRIPT_DIR/codex_tmux_watcher.py" \
    --webhook-url "$BRIDGE_URL" \
    --state-file "$state_file" \
    --interval "${WATCHER_INTERVAL}" \
    --body-chars "${WATCHER_BODY_CHARS}" \
    --body-lines "${WATCHER_BODY_LINES}" \
    --capture-history-lines "${WATCHER_CAPTURE_HISTORY_LINES}" \
    --ui-tail-lines "${WATCHER_UI_TAIL_LINES}" \
    --min-stable-polls "${WATCHER_MIN_STABLE_POLLS}" \
    --verbose \
    --session-filter "$session" >>"$log_file" 2>&1 &
  pid=$!
  echo "$pid" >"$pid_file"
  echo "watcher started for ${session}: pid=$pid log=$log_file"
done
