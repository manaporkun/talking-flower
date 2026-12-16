#!/usr/bin/env bash
# Cleanup script — rotate logs, clean old sessions and temp audio files
# Run via cron: 0 4 * * * $HOME/talking-flower/scripts/cleanup.sh

WORKSPACE="$HOME/.picoclaw/workspace"
VOICE_DIR="$HOME/talking-flower/voice-assistant"
LOG="/tmp/talking-flower-cleanup.log"

echo "$(date): Running cleanup..." >> "$LOG"

# Clean temp audio files (written to CWD by voice_assistant.py).
# WAV temps appear when mpg123 is missing and play_audio_file falls back to ffmpeg + aplay.
find "$VOICE_DIR" -maxdepth 1 -name "response_*.mp3" -mmin +60 -delete 2>/dev/null
find "$VOICE_DIR" -maxdepth 1 -name "response_*.wav" -mmin +60 -delete 2>/dev/null
find "$VOICE_DIR" -maxdepth 1 -name "speak_tmp.mp3" -mmin +60 -delete 2>/dev/null
find "$VOICE_DIR" -maxdepth 1 -name "speak_tmp.wav" -mmin +60 -delete 2>/dev/null
find "$VOICE_DIR" -maxdepth 1 -name "last_input.wav" -mmin +60 -delete 2>/dev/null

# Rotate gateway log if over 10MB
GW_LOG="/tmp/picoclaw-gw.log"
if [ -f "$GW_LOG" ] && [ "$(stat -f%z "$GW_LOG" 2>/dev/null || stat -c%s "$GW_LOG" 2>/dev/null)" -gt 10485760 ]; then
    mv "$GW_LOG" "${GW_LOG}.old"
    echo "$(date): Rotated gateway log." >> "$LOG"
fi

# Clean old voice sessions (keep last 5)
SESSION_DIR="$WORKSPACE/sessions"
if [ -d "$SESSION_DIR" ]; then
    count=0
    while IFS= read -r -d '' entry; do
        f="${entry#* }"
        count=$((count + 1))
        if [ "$count" -le 5 ]; then
            continue
        fi
        case "$f" in
            "$SESSION_DIR/"*)
                base="${f#"$SESSION_DIR/"}"
                if [ -z "$base" ] || [ "$base" = "." ] || [ "$base" = ".." ] || [[ "$base" == */* ]]; then
                    continue
                fi
                ;;
            *)
                continue
                ;;
        esac
        rm -f -- "$f" "${f%.jsonl}.meta.json"
        printf '%s: Cleaned old session: %q\n' "$(date)" "$f" >> "$LOG"
    done < <(find "$SESSION_DIR" -maxdepth 1 -type f -name 'voice*.jsonl' -printf '%T@ %p\0' 2>/dev/null | LC_ALL=C sort -z -rn)
fi

echo "$(date): Cleanup done." >> "$LOG"
