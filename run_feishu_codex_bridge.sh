#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

BRIDGE_HOST="${BRIDGE_HOST:-127.0.0.1}"
BRIDGE_PORT="${BRIDGE_PORT:-28790}"
BRIDGE_STATE_FILE="${BRIDGE_STATE_FILE:-$HOME/.cache/codex_tmux_watcher/bridge_state.json}"
FEISHU_WEBHOOK_URL="${FEISHU_WEBHOOK_URL:-}"
FEISHU_WEBHOOK_TIMEOUT="${FEISHU_WEBHOOK_TIMEOUT:-3.0}"
FEISHU_APP_ID="${FEISHU_APP_ID:-}"
FEISHU_APP_SECRET="${FEISHU_APP_SECRET:-}"
FEISHU_POLL_CHAT_ID="${FEISHU_POLL_CHAT_ID:-}"
FEISHU_POLL_INTERVAL="${FEISHU_POLL_INTERVAL:-3.0}"
FEISHU_API_TIMEOUT="${FEISHU_API_TIMEOUT:-15.0}"

exec python "$SCRIPT_DIR/feishu_codex_bridge.py" \
  --host "$BRIDGE_HOST" \
  --port "$BRIDGE_PORT" \
  --state-file "$BRIDGE_STATE_FILE" \
  --feishu-webhook-url "$FEISHU_WEBHOOK_URL" \
  --webhook-timeout "$FEISHU_WEBHOOK_TIMEOUT" \
  --feishu-app-id "$FEISHU_APP_ID" \
  --feishu-app-secret "$FEISHU_APP_SECRET" \
  --feishu-poll-chat-id "$FEISHU_POLL_CHAT_ID" \
  --feishu-poll-interval "$FEISHU_POLL_INTERVAL" \
  --feishu-api-timeout "$FEISHU_API_TIMEOUT"
