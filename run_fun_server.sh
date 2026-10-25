#!/usr/bin/env bash
PORT="${1:-3001}"
DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )/fun"

echo "🎮 Starting Life Game Server on http://localhost:${PORT}"
echo "🌐 Connected to Cloudflare Tunnel: https://fun.afterclass.bond"
echo "Press Ctrl+C to stop."

exec python3 "$( dirname "${BASH_SOURCE[0]}" )/serve_fun.py" "${PORT}" "${DIR}"
