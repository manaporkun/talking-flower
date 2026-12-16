#!/usr/bin/env bash
# Talking Flower — setup script for Raspberry Pi Zero 2 WH
set -e

echo "=== Talking Flower Setup ==="

# Install system dependencies
echo "[1/5] Installing system packages..."
sudo apt-get update -qq
sudo apt-get install -y -qq python3 python3-venv python3-pip \
    portaudio19-dev libsndfile1 ffmpeg mpg123 alsa-utils

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_DIR="$(dirname "$SCRIPT_DIR")"

# Create venv and install Python deps
echo "[2/5] Setting up Python environment..."
cd "$REPO_DIR/voice-assistant"
python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt

# Copy .env if not present
echo "[3/5] Checking config..."
if [ ! -f .env ]; then
    cp .env.example .env
    echo "  Created .env from template — edit it with your API keys!"
else
    echo "  .env already exists, skipping."
fi

# Copy character templates and verify bundled sounds
echo "[4/5] Setting up character templates and verifying bundled sounds..."
WORKSPACE="$HOME/.picoclaw/workspace"
mkdir -p "$WORKSPACE"
for f in SOUL.md IDENTITY.md AGENTS.md; do
    if [ ! -f "$WORKSPACE/$f" ]; then
        cp "$REPO_DIR/character/$f" "$WORKSPACE/$f"
        echo "  Copied character/$f to $WORKSPACE/$f"
    else
        echo "  $WORKSPACE/$f already exists, skipping."
    fi
done
if [ ! -f "$WORKSPACE/USER.md" ] && [ -f "$REPO_DIR/character/USER.md.example" ]; then
    cp "$REPO_DIR/character/USER.md.example" "$WORKSPACE/USER.md"
    echo "  Copied character/USER.md.example to $WORKSPACE/USER.md — customize it with your info!"
else
    echo "  $WORKSPACE/USER.md already exists, skipping."
fi

for sound_dir in quips indicators; do
    dir_path="$REPO_DIR/voice-assistant/sounds/$sound_dir"
    if [ ! -d "$dir_path" ]; then
        echo "  Warning: bundled sound directory missing: $dir_path"
    else
        wav_count=$(find "$dir_path" -maxdepth 1 -type f -name '*.wav' | wc -l | tr -d ' ')
        if [ "$wav_count" -eq 0 ]; then
            echo "  Warning: no WAV files found in $dir_path"
        else
            echo "  Found $wav_count bundled $sound_dir WAV file(s)."
        fi
    fi
done

# Check audio devices
echo "[5/5] Checking audio devices..."
echo "  Playback devices:"
aplay -l 2>/dev/null | grep "^card" || echo "  (none found)"
echo "  Capture devices:"
arecord -l 2>/dev/null | grep "^card" || echo "  (none found)"

echo ""
echo "=== Setup complete! ==="
echo "Next steps:"
echo "  1. Edit voice-assistant/.env with your API keys"
echo "  2. Customize ~/.picoclaw/workspace/USER.md"
echo "  3. Install PicoClaw: https://github.com/sipeed/picoclaw"
echo "  4. Run: ./scripts/start.sh"
