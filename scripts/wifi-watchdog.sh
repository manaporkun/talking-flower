#!/usr/bin/env bash
# WiFi watchdog — restarts wlan0 if connectivity is lost
# Run via cron: */2 * * * * $HOME/talking-flower/scripts/wifi-watchdog.sh

PING_TARGET="1.1.1.1"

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

LOG="$LOG_DIR/wifi-watchdog.log"
if [ -L "$LOG" ]; then
    echo "Refusing to write to symlink: $LOG" >&2
    exit 1
fi

log() {
    if [ -L "$LOG" ]; then
        echo "Refusing to write to symlink: $LOG" >&2
        exit 1
    fi
    echo "$(date): $*" >> "$LOG"
}

if ! ping -c 1 -W 5 "$PING_TARGET" > /dev/null 2>&1; then
    log "WiFi down, restarting wlan0..."
    sudo ip link set wlan0 down
    sleep 2
    sudo ip link set wlan0 up
    sleep 5
    if ping -c 1 -W 5 "$PING_TARGET" > /dev/null 2>&1; then
        log "WiFi restored."
    else
        log "WiFi still down after restart."
    fi
fi
