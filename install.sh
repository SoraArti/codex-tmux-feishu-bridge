#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if ! command -v python >/dev/null 2>&1; then
  echo "missing dependency: python" >&2
  exit 1
fi

if ! command -v tmux >/dev/null 2>&1; then
  echo "missing dependency: tmux" >&2
  exit 1
fi

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "created .env from .env.example"
else
  echo ".env already exists, keeping current values"
fi

mkdir -p "$HOME/.cache/codex_tmux_watcher"
mkdir -p "$HOME/.cache/codex_tmux_watcher/logs"
mkdir -p "$HOME/.cache/codex_tmux_watcher/run"

chmod +x \
  "$SCRIPT_DIR/install.sh" \
  "$SCRIPT_DIR/run_codex_tmux_watcher.sh" \
  "$SCRIPT_DIR/run_feishu_codex_bridge.sh" \
  "$SCRIPT_DIR/start_bridge.sh" \
  "$SCRIPT_DIR/stop_bridge.sh" \
  "$SCRIPT_DIR/start_watchers.sh" \
  "$SCRIPT_DIR/stop_watchers.sh" \
  "$SCRIPT_DIR/status.sh"

echo
echo "install complete"
echo "next:"
echo "  1. edit $SCRIPT_DIR/.env"
echo "  2. start bridge:   $SCRIPT_DIR/start_bridge.sh"
echo "  3. start watchers: $SCRIPT_DIR/start_watchers.sh"
echo "  4. check status:   $SCRIPT_DIR/status.sh"
