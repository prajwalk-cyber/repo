#!/usr/bin/env bash
set -e

if [ "$EUID" -ne 0 ]; then
    echo "⚠️  Please run this script with sudo: sudo ./install_network_hooks.sh"
    exit 1
fi

echo "[*] Installing NetworkManager dispatcher hook for instant internet reconnect..."
mkdir -p /etc/NetworkManager/dispatcher.d
cat << 'EOF' > /etc/NetworkManager/dispatcher.d/99-anonchat.sh
#!/bin/sh
# Triggered on network events: up, down, connectivity-change
ACTION="$2"
if [ "$ACTION" = "up" ] || [ "$ACTION" = "connectivity-change" ]; then
    # Only restart if systemd service is active
    if systemctl is-active --quiet anonchat.service; then
        systemctl restart anonchat.service 2>/dev/null || true
    fi
fi
EOF
chmod +x /etc/NetworkManager/dispatcher.d/99-anonchat.sh

echo "[*] Installing systemd sleep/resume hook for laptop lid opening (wake from suspend)..."
mkdir -p /lib/systemd/system-sleep
cat << 'EOF' > /lib/systemd/system-sleep/anonchat-resume.sh
#!/bin/sh
# $1: pre (before sleep) or post (after wake/resume)
if [ "$1" = "post" ]; then
    if systemctl is-active --quiet anonchat.service; then
        # Wait 1s for WiFi to associate, then restart
        sleep 1
        systemctl restart anonchat.service 2>/dev/null || true
    fi
fi
EOF
chmod +x /lib/systemd/system-sleep/anonchat-resume.sh

echo ""
echo "✅ OS-level network hooks installed successfully!"
echo "   - When your laptop opens (wakes from sleep): AnonChat restarts automatically."
echo "   - When WiFi connects or reconnects: AnonChat restarts automatically."
