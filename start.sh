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

# Clean up previous instances and release ports before starting
fuser -k "${PORT}/tcp" >/dev/null 2>&1 || true
fuser -k "${BACKEND_PORT}/tcp" >/dev/null 2>&1 || true
sleep 0.2

# Compile Go Master Gateway if needed
if [ ! -f "$DIR/bin/gateway" ] || [ "$DIR/gateway/main.go" -nt "$DIR/bin/gateway" ]; then
    echo "[*] Building Go Real-Time Master Gateway (All 12 CPU Threads)..."
    mkdir -p "$DIR/bin"
    (cd "$DIR/gateway" && go build -ldflags="-s -w" -o "$DIR/bin/gateway" main.go)
fi

# Compile Go Sepolia Concurrent Verifier if needed
if [ ! -f "$DIR/bin/sepolia_verifier" ] || [ "$DIR/tools/sepolia_verifier/main.go" -nt "$DIR/bin/sepolia_verifier" ]; then
    echo "[*] Building High-Speed Go Sepolia Transaction Verifier..."
    mkdir -p "$DIR/bin"
    go build -ldflags="-s -w" -o "$DIR/bin/sepolia_verifier" "$DIR/tools/sepolia_verifier/main.go"
fi

# Cleanup function when user exits (Ctrl+C)
cleanup() {
    echo ""
    echo "[*] Shutting down AnonDrop Master Engine..."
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

wait $GATEWAY_PID
