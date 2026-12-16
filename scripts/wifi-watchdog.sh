#!/usr/bin/env bash
# WiFi watchdog — restarts wlan0 if connectivity is lost
# Run via cron: */2 * * * * $HOME/talking-flower/scripts/wifi-watchdog.sh

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PING_TARGET="${PING_TARGET:-1.1.1.1}"
LOG="${WIFI_WATCHDOG_LOG:-/tmp/wifi-watchdog.log}"
STATE_FILE="${WIFI_WATCHDOG_STATE_FILE:-/tmp/wifi-watchdog-down}"
ERRORS_DIR="${ERRORS_DIR:-$SCRIPT_DIR/../voice-assistant/sounds/errors}"
OUTPUT_DEVICE_HINT="${OUTPUT_DEVICE_HINT:-USB}"
PING_BIN="${PING_BIN:-ping}"
APLAY_BIN="${APLAY_BIN:-aplay}"
IP_CMD="${IP_CMD:-sudo ip}"
SLEEP_DOWN="${WIFI_WATCHDOG_SLEEP_DOWN:-2}"
SLEEP_UP="${WIFI_WATCHDOG_SLEEP_UP:-5}"

resolve_output_device() {
    if [ -n "${OUTPUT_DEVICE:-}" ]; then
        echo "$OUTPUT_DEVICE"
        return
    fi
    if command -v "$APLAY_BIN" > /dev/null 2>&1; then
        local line card dev
        line="$("$APLAY_BIN" -l 2>/dev/null | grep -i "card .*${OUTPUT_DEVICE_HINT}" | head -n 1 || true)"
        if [ -n "$line" ]; then
            card="$(echo "$line" | sed -n 's/.*card \([0-9][0-9]*\):.*/\1/p')"
            dev="$(echo "$line" | sed -n 's/.*device \([0-9][0-9]*\):.*/\1/p')"
            if [ -n "$card" ] && [ -n "$dev" ]; then
                echo "plughw:${card},${dev}"
                return
            fi
        fi
    fi
    echo "default"
}

play_error_wav() {
    local name="$1"
    local wav="$ERRORS_DIR/${name}.wav"
    if [ -f "$wav" ] && command -v "$APLAY_BIN" > /dev/null 2>&1; then
        local out_dev
        out_dev="$(resolve_output_device)"
        "$APLAY_BIN" -D "$out_dev" "$wav" > /dev/null 2>&1 || true
    fi
}

if "$PING_BIN" -c 1 -W 5 "$PING_TARGET" > /dev/null 2>&1; then
    if [ -f "$STATE_FILE" ]; then
        rm -f "$STATE_FILE"
        echo "$(date): WiFi restored." >> "$LOG"
        play_error_wav "wifi_restored"
    fi
    exit 0
fi

if [ ! -f "$STATE_FILE" ]; then
    date +%s > "$STATE_FILE"
    play_error_wav "network_error"
fi

echo "$(date): WiFi down, restarting wlan0..." >> "$LOG"
$IP_CMD link set wlan0 down
sleep "$SLEEP_DOWN"
$IP_CMD link set wlan0 up
sleep "$SLEEP_UP"

if "$PING_BIN" -c 1 -W 5 "$PING_TARGET" > /dev/null 2>&1; then
    rm -f "$STATE_FILE"
    echo "$(date): WiFi restored." >> "$LOG"
    play_error_wav "wifi_restored"
else
    echo "$(date): WiFi still down after restart." >> "$LOG"
fi
