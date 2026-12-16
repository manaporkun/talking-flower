#!/usr/bin/env bash
# Cleanup script — rotate logs, clean old sessions and temp audio files
# Run via cron: 0 4 * * * $HOME/talking-flower/scripts/cleanup.sh

set -euo pipefail

WORKSPACE="$HOME/.picoclaw/workspace"
VOICE_DIR="$HOME/talking-flower/voice-assistant"
LOG="/tmp/talking-flower-cleanup.log"

echo "$(date): Running cleanup..." >> "$LOG"

# Clean temp audio files (written to CWD by voice_assistant.py).
# WAV temps appear when mpg123 is missing and play_audio_file falls back to ffmpeg + aplay.
if [ -d "$VOICE_DIR" ]; then
    find "$VOICE_DIR" -maxdepth 1 -name "response_*.mp3" -mmin +60 -delete 2>/dev/null
    find "$VOICE_DIR" -maxdepth 1 -name "response_*.wav" -mmin +60 -delete 2>/dev/null
    find "$VOICE_DIR" -maxdepth 1 -name "speak_tmp.mp3" -mmin +60 -delete 2>/dev/null
    find "$VOICE_DIR" -maxdepth 1 -name "speak_tmp.wav" -mmin +60 -delete 2>/dev/null
    find "$VOICE_DIR" -maxdepth 1 -name "last_input.wav" -mmin +60 -delete 2>/dev/null
fi

# Rotate gateway log if over 10MB
GW_LOG="/tmp/picoclaw-gw.log"
if [ -f "$GW_LOG" ] && [ "$(stat -f%z "$GW_LOG" 2>/dev/null || stat -c%s "$GW_LOG" 2>/dev/null)" -gt 10485760 ]; then
    mv "$GW_LOG" "${GW_LOG}.old"
    echo "$(date): Rotated gateway log." >> "$LOG"
fi

# Clean old voice sessions (keep last 5)
SESSION_DIR="$WORKSPACE/sessions"
if [ -d "$SESSION_DIR" ]; then
    find "$SESSION_DIR" -maxdepth 1 -type f -name "voice*.jsonl" -printf '%T@ %p\0' \
        | LC_ALL=C sort -z -rn \
        | tail -z -n +6 \
        | while IFS= read -r -d '' entry; do
            f="${entry#* }"
            rm -f "$f" "${f%.jsonl}.meta.json"
            echo "$(date): Cleaned old session: $f" >> "$LOG"
        done
fi

echo "$(date): Cleanup done." >> "$LOG"
