#!/usr/bin/env bash
set -e
DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )/.."
cd "$DIR"

# Ensure socket limits are set to 100,000
ulimit -n 100000 2>/dev/null || ulimit -n 65535 2>/dev/null || true

echo "================================================================="
echo "  🚀 AnonChat C10K Master Benchmark (10,000 Users / 5 Minutes)   "
echo "================================================================="
echo "  - Target: 10,000 Concurrent WebSockets"
echo "  - Duration: 300 Seconds (5 Minutes)"
echo "  - Chat Injection: Continuous Live Message Stream"
echo "  - Telemetry: CPU, Memory, GPU VRAM, TCP Sockets, SQLite WAL"
echo "================================================================="

# Start background hardware telemetry monitor
python3 tools/hw_monitor.py --duration=315 --interval=5 --out=loadtest_hardware.json &
MONITOR_PID=$!

# Run load tester
./bin/loadtest -users=10000 -duration=300s -ramp=250 -rate=8 -out=loadtest_result.json

# Wait for monitor to finalize
wait $MONITOR_PID 2>/dev/null || true

echo ""
echo "================================================================="
echo "  ✅ All Benchmark & Telemetry Logs Recorded Successfully"
echo "================================================================="
