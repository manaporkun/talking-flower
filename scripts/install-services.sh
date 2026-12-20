#!/usr/bin/env bash
# Install Talking Flower systemd service units for the active user
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
SYSTEMD_SRC_DIR="$PROJECT_DIR/systemd"
SYSTEMD_DIR="${SYSTEMD_DIR:-/etc/systemd/system}"
SERVICE_USER="${SERVICE_USER:-${SUDO_USER:-$(id -un)}}"

UNITS=(
    "picoclaw-gateway.service"
    "talking-flower.service"
)

echo "Installing systemd services for user '${SERVICE_USER}' into ${SYSTEMD_DIR}..."

for unit in "${UNITS[@]}"; do
    src="$SYSTEMD_SRC_DIR/$unit"
    dst="$SYSTEMD_DIR/$unit"
    if [ ! -f "$src" ]; then
        echo "Error: missing unit template: $src" >&2
        exit 1
    fi
    if [ -w "$SYSTEMD_DIR" ]; then
        sed "s|__USER__|${SERVICE_USER}|g" "$src" > "$dst"
    else
        sed "s|__USER__|${SERVICE_USER}|g" "$src" | sudo tee "$dst" > /dev/null
    fi
    echo "  Installed $dst (User=${SERVICE_USER})"
done

if [ "$SYSTEMD_DIR" = "/etc/systemd/system" ] && command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    if [ "$(id -u)" -eq 0 ]; then
        systemctl daemon-reload
    else
        sudo systemctl daemon-reload
    fi
    echo "  Reloaded systemd daemon."
fi
