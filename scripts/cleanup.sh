#!/usr/bin/env bash
# Cleanup script — rotate logs, clean old sessions and temp audio files
# Run via cron: 0 4 * * * $HOME/talking-flower/scripts/cleanup.sh

WORKSPACE="$HOME/.picoclaw/workspace"
VOICE_DIR="$HOME/talking-flower/voice-assistant"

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

LOG="$LOG_DIR/cleanup.log"
log() {
    if [ -L "$LOG" ]; then
        echo "Refusing to write to symlink: $LOG" >&2
        exit 1
    fi
    echo "$(date): $*" >> "$LOG"
}

log "Running cleanup..."

# Clean temp audio files (written to CWD by voice_assistant.py).
# WAV temps appear when mpg123 is missing and play_audio_file falls back to ffmpeg + aplay.
find "$VOICE_DIR" -maxdepth 1 -name "response_*.mp3" -mmin +60 -delete 2>/dev/null
find "$VOICE_DIR" -maxdepth 1 -name "response_*.wav" -mmin +60 -delete 2>/dev/null
find "$VOICE_DIR" -maxdepth 1 -name "speak_tmp.mp3" -mmin +60 -delete 2>/dev/null
find "$VOICE_DIR" -maxdepth 1 -name "speak_tmp.wav" -mmin +60 -delete 2>/dev/null
find "$VOICE_DIR" -maxdepth 1 -name "last_input.wav" -mmin +60 -delete 2>/dev/null

# Rotate gateway log if over 10MB
GW_LOG="$LOG_DIR/picoclaw-gw.log"
GW_LOG_OLD="${GW_LOG}.old"
if [ -L "$GW_LOG" ] || [ -L "$GW_LOG_OLD" ]; then
    echo "Refusing to rotate symlinked gateway log path." >&2
elif [ -f "$GW_LOG" ] && [ ! -d "$GW_LOG_OLD" ] && [ "$(stat -f%z "$GW_LOG" 2>/dev/null || stat -c%s "$GW_LOG" 2>/dev/null)" -gt 10485760 ]; then
    mv "$GW_LOG" "$GW_LOG_OLD"
    log "Rotated gateway log."
fi

# Clean old voice sessions (keep last 5)
SESSION_DIR="$WORKSPACE/sessions"
if [ -d "$SESSION_DIR" ]; then
    ls -t "$SESSION_DIR"/voice*.jsonl 2>/dev/null | tail -n +6 | while read f; do
        rm -f "$f" "${f%.jsonl}.meta.json"
        log "Cleaned old session: $f"
    done
fi

log "Cleanup done."
