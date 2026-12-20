#!/usr/bin/env bash
# Start the Talking Flower voice assistant
# Optionally starts PicoClaw gateway first if not already running
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
PICOCLAW_BIN="${PICOCLAW_BIN:-$HOME/picoclaw}"

PID_DIR="${XDG_RUNTIME_DIR:-$HOME/.picoclaw}"
PID_FILE="$PID_DIR/picoclaw-gateway.pid"

is_gateway_pid() {
    local pid="$1"
    local uid
    local arg
    local -a args=()

    [[ "$pid" =~ ^[0-9]+$ ]] || return 1
    kill -0 "$pid" 2>/dev/null || return 1
    uid="$(stat -c %u "/proc/$pid" 2>/dev/null)" || return 1
    [ "$uid" = "$(id -u)" ] || return 1
    [ -r "/proc/$pid/cmdline" ] || return 1

    {
        while IFS= read -r -d '' arg; do
            args+=("$arg")
        done < "/proc/$pid/cmdline"
    } 2>/dev/null || return 1
    if [ -n "$arg" ]; then
        args+=("$arg")
    fi

    if [ "${#args[@]}" -ge 2 ] && [ "${args[0]}" = "$PICOCLAW_BIN" ] && [ "${args[1]}" = "gateway" ]; then
        return 0
    fi
    if [ "${#args[@]}" -ge 3 ] && [ "${args[1]}" = "$PICOCLAW_BIN" ] && [ "${args[2]}" = "gateway" ]; then
        return 0
    fi
    return 1
}

gateway_is_running() {
    local pid
    local escaped_bin

    if [ -f "$PID_FILE" ]; then
        pid="$(tr -d '[:space:]' < "$PID_FILE" 2>/dev/null || true)"
        if [ -n "$pid" ] && is_gateway_pid "$pid"; then
            return 0
        fi
        rm -f "$PID_FILE"
    fi

    escaped_bin="$(printf '%s' "$PICOCLAW_BIN" | sed 's/[][\.^$*+?(){}|]/\\&/g')"
    while IFS= read -r pid; do
        if [ -n "$pid" ] && is_gateway_pid "$pid"; then
            return 0
        fi
    done < <(pgrep -u "$(id -u)" -f "^${escaped_bin} gateway($|[[:space:]])" 2>/dev/null || true)

    return 1
}

# Start gateway if not running
if ! gateway_is_running; then
    echo "Starting PicoClaw gateway..."
    mkdir -p "$PID_DIR"
    chmod 700 "$PID_DIR"
    nohup "$PICOCLAW_BIN" gateway > /tmp/picoclaw-gw.log 2>&1 &
    GW_PID=$!
    rm -f "$PID_FILE"
    printf '%s\n' "$GW_PID" > "$PID_FILE"
    sleep 2
    if kill -0 "$GW_PID" 2>/dev/null; then
        echo "Gateway started (PID: $GW_PID)"
    else
        rm -f "$PID_FILE"
        echo "Error: PicoClaw gateway failed to start (PID: $GW_PID). Check /tmp/picoclaw-gw.log." >&2
        exit 1
    fi
else
    echo "PicoClaw gateway already running."
fi

# Start voice assistant
cd "$PROJECT_DIR/voice-assistant"
exec .venv/bin/python3 voice_assistant.py
