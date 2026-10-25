#!/usr/bin/env bash
# ==============================================================================
# AnonChat Server Laptop Optimization Script
# Points covered:
#  - Point 3: Network Socket Backlog, TCP Reuse, & File Descriptor Limits
#  - Point 4: CPU Scaling Governor & Energy Performance Preference
#  - Point 5: Screen Blanking / Thermal Preservation
#  - Point 6: Persistent Systemd Background Service Setup
# (Explicitly excludes Point 1 Lid/Sleep and Point 2 OOM/Swap)
# ==============================================================================

set -e

if [ "$EUID" -ne 0 ]; then
  echo "[-] Please run this script with sudo: sudo ./optimize_server.sh"
  exit 1
fi

REAL_USER="${SUDO_USER:-$USER}"
REAL_HOME=$(getent passwd "$REAL_USER" | cut -d: -f6)

echo "=================================================="
echo "⚡ Starting AnonChat Laptop Server Optimizations"
echo "👤 User: $REAL_USER"
echo "=================================================="

# ------------------------------------------------------------------------------
# POINT 3: Network Sockets, TCP Performance & File Descriptors
# ------------------------------------------------------------------------------
echo "[*] [Point 3] Tuning Kernel Network Sockets and File Descriptors..."

cat << 'SYSCTL_EOF' > /etc/sysctl.d/99-anonchat-network.conf
# Maximum socket connection backlog queue for high concurrency
net.core.somaxconn = 65535
net.ipv4.tcp_max_syn_backlog = 8192
net.core.netdev_max_backlog = 16384

# Enable fast reuse of TIME_WAIT sockets for outgoing/incoming connections
net.ipv4.tcp_tw_reuse = 1

# Protect against SYN flooding under heavy traffic
net.ipv4.tcp_syncookies = 1

# Buffer limits for high throughput
net.core.rmem_max = 16777216
net.core.wmem_max = 16777216
SYSCTL_EOF

sysctl --system >/dev/null 2>&1 || true

mkdir -p /etc/security/limits.d
cat << LIMITS_EOF > /etc/security/limits.d/99-anonchat-nofile.conf
* soft nofile 100000
* hard nofile 100000
root soft nofile 100000
root hard nofile 100000
$REAL_USER soft nofile 100000
$REAL_USER hard nofile 100000
LIMITS_EOF

echo "    ✔ Network socket backlog set to 65535"
echo "    ✔ TCP TIME_WAIT reuse enabled"
echo "    ✔ Max open files (nofile) set to 100,000"

# ------------------------------------------------------------------------------
# POINT 4: CPU Governor & Energy Performance Mode
# ------------------------------------------------------------------------------
echo "[*] [Point 4] Optimizing CPU Governor to 'performance'..."

for gov in /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor; do
  if [ -f "$gov" ]; then
    echo "performance" > "$gov" 2>/dev/null || true
  fi
done

for epp in /sys/devices/system/cpu/cpu*/cpufreq/energy_performance_preference; do
  if [ -f "$epp" ]; then
    echo "performance" > "$epp" 2>/dev/null || true
  fi
done

cat << 'CPUSERVICE_EOF' > /etc/systemd/system/cpu-performance-mode.service
[Unit]
Description=Set CPU governor to performance mode for AnonChat server
After=multi-user.target

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'for g in /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor; do [ -f "$g" ] && echo performance > "$g" || true; done; for e in /sys/devices/system/cpu/cpu*/cpufreq/energy_performance_preference; do [ -f "$e" ] && echo performance > "$e" || true; done'
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
CPUSERVICE_EOF

systemctl daemon-reload
systemctl enable --now cpu-performance-mode.service >/dev/null 2>&1 || true

echo "    ✔ All CPU cores set to 'performance' scaling governor"
echo "    ✔ Persistent systemd unit 'cpu-performance-mode.service' enabled"

# ------------------------------------------------------------------------------
# POINT 5: Screen Blanking & Thermal Protection Helper
# ------------------------------------------------------------------------------
echo "[*] [Point 5] Thermal & Display Off Helpers..."

# Provide a quick script to turn off laptop screen without sleeping CPU
cat << 'SCREEN_EOF' > /usr/local/bin/screen-off
#!/usr/bin/env bash
# Turn off screen safely to save heat & power while laptop server keeps running
if command -v hyprctl >/dev/null 2>&1; then
    hyprctl dispatch dpms off
elif command -v xset >/dev/null 2>&1; then
    xset dpms force off
elif [ -d /sys/class/backlight ]; then
    for bl in /sys/class/backlight/*; do
        [ -f "$bl/brightness" ] && echo 0 > "$bl/brightness"
    done
else
    echo "DPMS or backlight utility not found. Screen could not be blanked."
fi
SCREEN_EOF
chmod +x /usr/local/bin/screen-off

echo "    ✔ Installed '/usr/local/bin/screen-off' (run anytime to blank screen & reduce thermals)"

# ------------------------------------------------------------------------------
# POINT 6: Background Service Persistence (Systemd Service)
# ------------------------------------------------------------------------------
echo "[*] [Point 6] Configuring Systemd Background Service..."

ANONCHAT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
if [ ! -f "$ANONCHAT_DIR/start.sh" ]; then
    ANONCHAT_DIR="/home/$REAL_USER/anonchat"
fi

cat << SERVICE_EOF > /etc/systemd/system/anonchat.service
[Unit]
Description=AnonChat Real-Time High-Performance Server
After=network.target network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$REAL_USER
WorkingDirectory=$ANONCHAT_DIR
ExecStart=/usr/bin/env bash $ANONCHAT_DIR/start.sh
Restart=always
RestartSec=3
LimitNOFILE=100000
Environment=PATH=$REAL_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin
KillMode=mixed
TimeoutStopSec=10

[Install]
WantedBy=multi-user.target
SERVICE_EOF

systemctl daemon-reload
echo "    ✔ Created /etc/systemd/system/anonchat.service"
echo "    ✔ Configured with Restart=always and LimitNOFILE=100000"

# Enable user linger so user processes won't get terminated on logout
loginctl enable-linger "$REAL_USER" >/dev/null 2>&1 || true

echo "=================================================="
echo "🎉 Optimizations Complete!"
echo "=================================================="
echo "Summary of actions applied:"
echo " 1. Network backlog increased to 65,535 & tcp_tw_reuse active (/etc/sysctl.d/99-anonchat-network.conf)"
echo " 2. Open file descriptor limit set to 100,000 (/etc/security/limits.d/99-anonchat-nofile.conf)"
echo " 3. CPU frequency governor locked to 'performance' for zero-latency request handling"
echo " 4. Display-off helper '/usr/local/bin/screen-off' installed for cool & quiet running"
echo " 5. Systemd daemon '/etc/systemd/system/anonchat.service' created"
echo ""
echo "To run AnonChat permanently in background as a service:"
echo "   sudo systemctl enable --now anonchat"
echo "To check its status:"
echo "   sudo systemctl status anonchat"
echo "=================================================="
