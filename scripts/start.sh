#!/usr/bin/env bash
# Start the Talking Flower voice assistant
# Optionally starts PicoClaw gateway first if not already running
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
PICOCLAW_BIN="${PICOCLAW_BIN:-$HOME/picoclaw}"

umask 077
LOG_DIR="${TALKING_FLOWER_LOG_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/talking-flower}"
while [ "$LOG_DIR" != "/" ] && [ "${LOG_DIR%/}" != "$LOG_DIR" ]; do
    LOG_DIR="${LOG_DIR%/}"
done
if [ -L "$LOG_DIR" ] || { [ -e "$LOG_DIR" ] && { [ ! -d "$LOG_DIR" ] || [ ! -O "$LOG_DIR" ]; }; }; then
    echo "Refusing to use unsafe log directory: $LOG_DIR" >&2
    exit 1
fi
install -d -m 0700 "$LOG_DIR" || exit 1
if [ -L "$LOG_DIR" ] || [ ! -d "$LOG_DIR" ] || [ ! -O "$LOG_DIR" ]; then
    echo "Refusing to use unsafe log directory: $LOG_DIR" >&2
    exit 1
fi
GW_LOG="$LOG_DIR/picoclaw-gw.log"

# Start gateway if not running
if ! pgrep -f "picoclaw gateway" > /dev/null 2>&1; then
    if [ -L "$GW_LOG" ]; then
        echo "Refusing to write to symlink: $GW_LOG" >&2
        exit 1
    fi
    echo "Starting PicoClaw gateway..."
    nohup "$PICOCLAW_BIN" gateway > "$GW_LOG" 2>&1 &
    sleep 2
    echo "Gateway started (PID: $(pgrep -f 'picoclaw gateway'))"
else
    echo "PicoClaw gateway already running."
fi

# Start voice assistant
cd "$PROJECT_DIR/voice-assistant"
exec .venv/bin/python3 voice_assistant.py
