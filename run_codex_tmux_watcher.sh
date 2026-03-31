#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

WEBHOOK_URL="${WEBHOOK_URL:-http://127.0.0.1:28790/codex-event}"
STATE_FILE="${STATE_FILE:-$HOME/.cache/codex_tmux_watcher/state.json}"
INTERVAL="${INTERVAL:-2}"
SESSION_FILTER="${SESSION_FILTER:-}"
PANE_FILTER="${PANE_FILTER:-}"
HOST_NAME="${HOST_NAME:-}"

ARGS=(
  "--webhook-url" "$WEBHOOK_URL"
  "--state-file" "$STATE_FILE"
  "--interval" "$INTERVAL"
  "--verbose"
)

if [[ -n "$SESSION_FILTER" ]]; then
  ARGS+=("--session-filter" "$SESSION_FILTER")
fi

if [[ -n "$PANE_FILTER" ]]; then
  ARGS+=("--pane-filter" "$PANE_FILTER")
fi

if [[ -n "$HOST_NAME" ]]; then
  ARGS+=("--host" "$HOST_NAME")
fi

exec python "$SCRIPT_DIR/codex_tmux_watcher.py" "${ARGS[@]}"
