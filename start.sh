#!/usr/bin/env bash
set -e

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd "$DIR"

# Ensure user local bin is in PATH
export PATH="$HOME/.local/bin:$PATH"

# Activate Python virtual environment if present
if [ -d "$DIR/.venv" ]; then
    source "$DIR/.venv/bin/activate"
fi

PORT=${PORT:-8000}
BACKEND_PORT=${BACKEND_PORT:-8001}

# If running interactively and anonchat.service is already active, notify user
if [ -z "$INVOCATION_ID" ] && systemctl is-active --quiet anonchat.service 2>/dev/null; then
    echo "=================================================================="
    echo "  ⚡ AnonChat is already running in background (systemd service)  "
    echo "=================================================================="
    echo "  Status:      Active & Serving"
    echo "  URL:         http://localhost:${PORT}/"
    echo ""
    echo "  Commands:"
    echo "    - View live logs:    journalctl -u anonchat -f"
    echo "    - Restart service:   sudo systemctl restart anonchat"
    echo "    - Run manually here: sudo systemctl stop anonchat && ./start.sh"
    echo "=================================================================="
    exit 0
fi

SHOULD_STOP=0

# Cleanup function when user exits (Ctrl+C or script termination)
cleanup() {
    trap - SIGINT SIGTERM EXIT
    SHOULD_STOP=1
    echo ""
    echo "[*] Shutting down AnonDrop Master Engine..."
    if [ -n "$WATCHDOG_PID" ]; then
        kill -TERM "$WATCHDOG_PID" 2>/dev/null || true
    fi
    python3 tunnel.py stop >/dev/null 2>&1 || true
    if [ -n "$GATEWAY_PID" ]; then
        kill -TERM "$GATEWAY_PID" 2>/dev/null || true
    fi
    if [ -n "$UVICORN_PID" ]; then
        kill -TERM "$UVICORN_PID" 2>/dev/null || true
    fi
    if [ -n "$FUN_PID" ]; then
        kill -TERM "$FUN_PID" 2>/dev/null || true
    fi
    exit 0
}
trap cleanup SIGINT SIGTERM

while [ "$SHOULD_STOP" -eq 0 ]; do
    # Clean up previous instances and release ports gracefully before starting
    fuser -k -TERM "${PORT}/tcp" >/dev/null 2>&1 || true
    fuser -k -TERM "${BACKEND_PORT}/tcp" >/dev/null 2>&1 || true
    sleep 0.4
    fuser -k -KILL "${PORT}/tcp" >/dev/null 2>&1 || true
    fuser -k -KILL "${BACKEND_PORT}/tcp" >/dev/null 2>&1 || true
    sleep 0.2

    # Check Cloudflare Tunnel status and domain
    PUBLIC_URL=$(python3 tunnel.py url 2>/dev/null || echo "")
    CF_SERVICE_ACTIVE=false
    if systemctl is-active --quiet cloudflared 2>/dev/null; then
        CF_SERVICE_ACTIVE=true
    fi

    if [ -z "$PUBLIC_URL" ] && [ "$CF_SERVICE_ACTIVE" = false ]; then
        echo "[*] Starting Cloudflare Quick Tunnel..."
        python3 tunnel.py start >/dev/null 2>&1 || true
        PUBLIC_URL=$(python3 tunnel.py url 2>/dev/null || echo "")
    fi

    echo "=================================================================="
    echo "    🚀 AnonDrop Master Architecture (50,000 Concurrent Scale)     "
    echo "=================================================================="
    echo "  💻 Host Laptop (You):        http://localhost:${PORT}/"
    if [ -n "$PUBLIC_URL" ]; then
    echo "  🌐 Website Link:             ${PUBLIC_URL}"
    elif [ "$CF_SERVICE_ACTIVE" = true ]; then
    echo "  🌐 Cloudflare Tunnel:        Active (systemd)"
    echo "     👉 Set your domain:       ./tunnel.sh set-domain <your-domain>"
    else
    echo "  🌐 Website Link:             Run './tunnel.sh start' to activate"
    fi
    echo "  👑 Host Mode:                Automatic on Laptop (Zero Login)"
    echo "  🎮 Fun Games (Life):         http://localhost:3001/ (https://fun.afterclass.bond)"
    echo "=================================================================="
    echo "  - ⚡ Real-Time Engine:       Go 1.27 Accelerator (12 CPU Threads)"
    echo "  - 🧠 AI Moderation Engine:   NVIDIA RTX 2050 (4GB VRAM Async)"
    echo "  - 💾 High-Concurrency WAL:   SQLite NVMe Zero-Copy Static Pipeline"
    echo "  - 👥 Hardware Capacity:      50,000+ Concurrent WebSockets"
    echo "  - 🔄 Reconnect Watchdog:     Auto-restart on network drop/laptop open"
    echo "=================================================================="
    echo ""

    # Raise Linux socket limit for 50,000+ concurrent WebSockets
    ulimit -n 100000 2>/dev/null || ulimit -n 65535 2>/dev/null || ulimit -n 4096 2>/dev/null || true

    # 1. Start Python Backend (Business logic, DB, AI co-pilot on RTX 2050)
    PORT=$BACKEND_PORT python3 -m uvicorn app:app \
        --host 127.0.0.1 \
        --port "$BACKEND_PORT" \
        --backlog 8192 \
        --limit-concurrency 10000 \
        --no-server-header \
        --proxy-headers \
        --forwarded-allow-ips="127.0.0.1,::1" &
    UVICORN_PID=$!

    # Wait for backend to be ready
    sleep 1.2

    # 2. Start Go Real-Time Master Gateway on localhost
    HOST="127.0.0.1" PORT=$PORT BACKEND_URL="http://127.0.0.1:${BACKEND_PORT}" BASE_DIR="$DIR" "$DIR/bin/gateway" &
    GATEWAY_PID=$!

    # 3. Start Fun Games Server (Life on port 3001)
    if ! fuser 3001/tcp >/dev/null 2>&1; then
        python3 "$DIR/serve_fun.py" 3001 "$DIR/fun" >/dev/null 2>&1 &
        FUN_PID=$!
    fi

    # 4. Internet Reconnection Watchdog (Background)
    # Monitors network connectivity. When internet drops and reconnects (e.g. WiFi reconnect or laptop open),
    # it automatically restarts the engine so WebSockets, RPC, and Cloudflare tunnels refresh immediately.
    (
        was_offline=0
        offline_count=0
        if ! ping -c 1 -W 2 1.1.1.1 >/dev/null 2>&1 && ! curl -s -m 2 -o /dev/null http://connectivitycheck.gstatic.com/generate_204 >/dev/null 2>&1; then
            was_offline=1
        fi

        while true; do
            sleep 3
            if ping -c 1 -W 2 1.1.1.1 >/dev/null 2>&1 || curl -s -m 2 -o /dev/null http://connectivitycheck.gstatic.com/generate_204 >/dev/null 2>&1; then
                if [ "$was_offline" -eq 1 ]; then
                    echo ""
                    echo "[🌐] Internet connection re-established! Triggering automatic engine restart..."
                    kill -TERM "$GATEWAY_PID" 2>/dev/null || true
                    break
                fi
                offline_count=0
            else
                offline_count=$((offline_count + 1))
                if [ "$offline_count" -ge 2 ]; then
                    was_offline=1
                fi
            fi
        done
    ) &
    WATCHDOG_PID=$!

    wait $GATEWAY_PID || true

    # Terminate watchdog child
    if [ -n "$WATCHDOG_PID" ]; then
        kill -TERM "$WATCHDOG_PID" 2>/dev/null || true
        wait "$WATCHDOG_PID" 2>/dev/null || true
    fi

    if [ "$SHOULD_STOP" -eq 1 ]; then
        break
    fi

    echo "[*] Network state changed. Refreshing AnonDrop services..."
    kill -TERM "$UVICORN_PID" 2>/dev/null || true
    if [ -n "$FUN_PID" ]; then
        kill -TERM "$FUN_PID" 2>/dev/null || true
    fi
    sleep 1
done
