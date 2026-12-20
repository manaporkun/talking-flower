#!/usr/bin/env bash
# Start the Talking Flower voice assistant
# Optionally starts PicoClaw gateway first if not already running
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
ENV_FILE="$PROJECT_DIR/voice-assistant/.env"

if [ -z "${PICOCLAW_BIN:-}" ] && [ -f "$ENV_FILE" ]; then
    env_picoclaw_bin="$(grep -E '^[[:space:]]*PICOCLAW_BIN=' "$ENV_FILE" | tail -n 1 | cut -d'=' -f2- || true)"
    env_picoclaw_bin="${env_picoclaw_bin#"${env_picoclaw_bin%%[![:space:]]*}"}"
    case "$env_picoclaw_bin" in
        \"*\")
            env_picoclaw_bin="${env_picoclaw_bin#\"}"
            env_picoclaw_bin="${env_picoclaw_bin%\"}"
            ;;
        \'*\')
            env_picoclaw_bin="${env_picoclaw_bin#\'}"
            env_picoclaw_bin="${env_picoclaw_bin%\'}"
            ;;
        *)
            env_picoclaw_bin="${env_picoclaw_bin%%#*}"
            env_picoclaw_bin="${env_picoclaw_bin%"${env_picoclaw_bin##*[![:space:]]}"}"
            ;;
    esac
    if [ -n "$env_picoclaw_bin" ]; then
        PICOCLAW_BIN="$env_picoclaw_bin"
    fi
fi

PICOCLAW_BIN="${PICOCLAW_BIN:-$HOME/picoclaw}"
case "$PICOCLAW_BIN" in
    "~") PICOCLAW_BIN="$HOME" ;;
    "~/"*) PICOCLAW_BIN="$HOME/${PICOCLAW_BIN#\~/}" ;;
esac

# Start gateway if not running
if ! pgrep -f "picoclaw gateway" > /dev/null 2>&1; then
    echo "Starting PicoClaw gateway..."
    nohup "$PICOCLAW_BIN" gateway > /tmp/picoclaw-gw.log 2>&1 &
    sleep 2
    echo "Gateway started (PID: $(pgrep -f 'picoclaw gateway'))"
else
    echo "PicoClaw gateway already running."
fi

# Start voice assistant
cd "$PROJECT_DIR/voice-assistant"
exec .venv/bin/python3 voice_assistant.py
