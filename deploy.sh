#!/bin/bash
# Deploy script — pull latest from git and sync to picoclaw workspace
set -euo pipefail

RESTART=false

while [ "$#" -gt 0 ]; do
    case "$1" in
        --restart)
            RESTART=true
            ;;
        -h|--help)
            echo "Usage: bash deploy.sh [--restart]"
            echo ""
            echo "Options:"
            echo "  --restart  Install changed systemd units, reload systemd, and restart talking-flower"
            exit 0
            ;;
        *)
            echo "Error: unknown option: $1" >&2
            echo "Usage: bash deploy.sh [--restart]" >&2
            exit 1
            ;;
    esac
    shift
done

REPO_DIR="${REPO_DIR:-$HOME/talking-flower}"
WORKSPACE="${WORKSPACE:-$HOME/.picoclaw/workspace}"
SKILL_DIR="${SKILL_DIR:-$WORKSPACE/skills/flowey-telegram-voice}"
SYSTEMD_DIR="${SYSTEMD_DIR:-/etc/systemd/system}"

if [ ! -d "$REPO_DIR" ]; then
    echo "Error: repository directory not found: $REPO_DIR" >&2
    exit 1
fi

if [ ! -d "$WORKSPACE" ]; then
    echo "Error: workspace directory not found: $WORKSPACE" >&2
    exit 1
fi

cd "$REPO_DIR"
OLD_REV="$(git rev-parse HEAD)"

echo "Pulling latest from git..."
git pull --ff-only
NEW_REV="$(git rev-parse HEAD)"

echo "Syncing character files..."
cp "$REPO_DIR/character/SOUL.md" "$WORKSPACE/SOUL.md"
cp "$REPO_DIR/character/AGENTS.md" "$WORKSPACE/AGENTS.md"
cp "$REPO_DIR/character/IDENTITY.md" "$WORKSPACE/IDENTITY.md"
if [ -f "$REPO_DIR/character/USER.md" ]; then
    cp "$REPO_DIR/character/USER.md" "$WORKSPACE/USER.md"
fi

if [ -d "$SKILL_DIR" ]; then
    echo "Syncing idle chatter module..."
    cp "$REPO_DIR/voice-assistant/idle_chatter.py" "$SKILL_DIR/idle_chatter.py"
else
    echo "Warning: skill directory not found ($SKILL_DIR); skipping idle_chatter.py sync." >&2
fi

if [ "$OLD_REV" != "$NEW_REV" ]; then
    REQ_CHANGED="$(git diff --name-only "$OLD_REV" "$NEW_REV" -- "voice-assistant/requirements.txt")"
    if [ -n "$REQ_CHANGED" ]; then
        echo "Python requirements changed; updating voice-assistant/.venv..."
        VENV_PIP="$REPO_DIR/voice-assistant/.venv/bin/pip"
        if [ ! -x "$VENV_PIP" ]; then
            echo "Error: virtualenv pip not found at $VENV_PIP (run scripts/setup.sh first)." >&2
            exit 1
        fi
        "$VENV_PIP" install -q -r "$REPO_DIR/voice-assistant/requirements.txt"
    fi
fi

SYSTEMD_UNITS=("talking-flower.service" "picoclaw-gateway.service")
CHANGED_UNITS=()

for unit in "${SYSTEMD_UNITS[@]}"; do
    repo_unit="$REPO_DIR/systemd/$unit"
    installed_unit="$SYSTEMD_DIR/$unit"
    if [ ! -f "$installed_unit" ]; then
        echo "Systemd unit drift detected: $installed_unit is not installed."
        CHANGED_UNITS+=("$unit")
    elif ! cmp -s "$repo_unit" "$installed_unit"; then
        echo "Systemd unit drift detected: $unit differs from $installed_unit."
        CHANGED_UNITS+=("$unit")
    fi
done

if [ "$RESTART" = true ]; then
    if [ "${#CHANGED_UNITS[@]}" -gt 0 ]; then
        echo "Installing updated systemd unit files..."
        for unit in "${CHANGED_UNITS[@]}"; do
            sudo cp "$REPO_DIR/systemd/$unit" "$SYSTEMD_DIR/$unit"
        done
        echo "Reloading systemd daemon..."
        sudo systemctl daemon-reload
    fi
    echo "Restarting talking-flower..."
    sudo systemctl restart talking-flower
    echo "Done! talking-flower has been restarted."
else
    if [ "${#CHANGED_UNITS[@]}" -gt 0 ]; then
        echo "To apply systemd unit updates, run:"
        for unit in "${CHANGED_UNITS[@]}"; do
            echo "  sudo cp \"$REPO_DIR/systemd/$unit\" \"$SYSTEMD_DIR/$unit\""
        done
        echo "  sudo systemctl daemon-reload"
    fi
    echo "Done! Restart talking-flower to apply changes:"
    echo "  sudo systemctl restart talking-flower"
fi
