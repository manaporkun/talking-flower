#!/usr/bin/env bash
# Start the Talking Flower voice assistant
# Optionally starts PicoClaw gateway first if not already running
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
PICOCLAW_BIN="${PICOCLAW_BIN:-$HOME/picoclaw}"

# Start gateway if not running
if ! pgrep -f "picoclaw gateway" > /dev/null 2>&1; then
    echo "Starting PicoClaw gateway..."
    nohup "$PICOCLAW_BIN" gateway > /tmp/picoclaw-gw.log 2>&1 &
    sleep 2
    GATEWAY_PIDS="$(pgrep -f "picoclaw gateway" || true)"
    if [ -z "$GATEWAY_PIDS" ]; then
        echo "Error: PicoClaw gateway failed to start. Check /tmp/picoclaw-gw.log" >&2
        exit 1
    fi
    GATEWAY_PIDS="${GATEWAY_PIDS//$'\n'/ }"
    echo "Gateway started (PID: $GATEWAY_PIDS)"
else
    echo "PicoClaw gateway already running."
fi

# Start voice assistant
cd "$PROJECT_DIR/voice-assistant"
exec .venv/bin/python3 voice_assistant.py
