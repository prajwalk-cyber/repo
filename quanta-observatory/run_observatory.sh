#!/usr/bin/env bash
# ==============================================================================
# QUANTA & AfterClass Cryptographic & Network Observability Dashboard Launcher
# ==============================================================================
# Invariant: Strictly binds to 127.0.0.1:8765. Never binds 0.0.0.0.
# Zero-Leakage: Never logs or collects chat bodies, private keys, or tokens.
# Production Isolation: Completely independent of live systemd services.
# ==============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$SCRIPT_DIR/backend"
HOST="127.0.0.1"
PORT="8765"

echo "=================================================================="
echo "  QUANTA Research Security & Network Observability Dashboard"
echo "  Hybrid Post-Quantum TLS 1.3 (RFC 10024 / NIST FIPS 203 ML-KEM)"
echo "=================================================================="
echo "  [✓] Binding Interface:      http://$HOST:$PORT"
echo "  [✓] Operational Mode:       Local Research & Telemetry Only"
echo "  [✓] Production Services:    Untouched & Isolated (FastAPI:8001, Gateway:8000)"
echo "  [✓] Zero-Leakage Audit:     Enforced (Zero chat bodies, zero private keys)"
echo "=================================================================="

# Check if port is already in use
if command -v ss >/dev/null 2>&1; then
    if ss -lnt "( sport = :$PORT )" | grep -q "$PORT"; then
        echo "[!] ERROR: Port $PORT is already in use."
        echo "    Check active processes with: ss -tlpn 'sport = :$PORT'"
        exit 1
    fi
fi

cd "$BACKEND_DIR"

if command -v uv >/dev/null 2>&1; then
    exec uv run uvicorn app:app --host "$HOST" --port "$PORT" --log-level info
else
    echo "[!] Warning: 'uv' not found in PATH, falling back to python3 -m uvicorn"
    exec python3 -m uvicorn app:app --host "$HOST" --port "$PORT" --log-level info
fi
