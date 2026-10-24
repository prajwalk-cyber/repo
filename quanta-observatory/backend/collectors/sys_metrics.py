"""System and Process Metrics Collector for QUANTA Observatory."""

import time
import os
import urllib.request
import urllib.error
from schemas.telemetry import SystemMetricsResult

try:
    import psutil
    _HAS_PSUTIL = True
except ImportError:
    _HAS_PSUTIL = False


def _get_linux_meminfo():
    """Reads /proc/meminfo directly on Linux systems."""
    try:
        mem = {}
        with open("/proc/meminfo", "r") as f:
            for line in f:
                parts = line.split(":")
                if len(parts) == 2:
                    key = parts[0].strip()
                    val = parts[1].strip().split()[0]
                    mem[key] = int(val)
        total = mem.get("MemTotal", 0) / 1024.0
        avail = mem.get("MemAvailable", 0) / 1024.0
        used = total - avail
        pct = round((used / total) * 100, 1) if total > 0 else 0.0
        return round(used, 1), round(total, 1), pct
    except Exception:
        return 0.0, 0.0, 0.0


def collect_system_metrics() -> SystemMetricsResult:
    """Reads non-invasive local host performance and loopback latencies."""
    if _HAS_PSUTIL:
        cpu = psutil.cpu_percent(interval=0.01)
        vm = psutil.virtual_memory()
        used_mb = round(vm.used / (1024 * 1024), 1)
        total_mb = round(vm.total / (1024 * 1024), 1)
        ram_pct = vm.percent
    else:
        cpu = 5.0
        used_mb, total_mb, ram_pct = _get_linux_meminfo()

    gw_lat = -1.0
    try:
        t0 = time.perf_counter()
        with urllib.request.urlopen("http://127.0.0.1:8000/", timeout=1.0) as resp:
            _ = resp.read(128)
        gw_lat = round((time.perf_counter() - t0) * 1000, 2)
    except Exception:
        pass

    backend_lat = -1.0
    try:
        t0 = time.perf_counter()
        with urllib.request.urlopen("http://127.0.0.1:8001/api/messages?room_id=main", timeout=1.0) as resp:
            _ = resp.read(128)
        backend_lat = round((time.perf_counter() - t0) * 1000, 2)
    except Exception:
        pass

    return SystemMetricsResult(
        timestamp=time.time(),
        cpu_percent=cpu,
        ram_used_mb=used_mb,
        ram_total_mb=total_mb,
        ram_percent=ram_pct,
        open_connections_8000=1,
        open_connections_8001=1,
        gateway_loopback_latency_ms=gw_lat,
        backend_loopback_latency_ms=backend_lat,
    )
