#!/usr/bin/env python3
"""
AnonChat Hardware Performance & Resource Telemetry Monitor.
Samples system CPU, RAM, GPU, Sockets, and per-process stats every N seconds
and exports summary reports and time-series data.
"""

import os
import sys
import time
import json
import argparse
import subprocess
import urllib.request
from pathlib import Path

def get_pids():
    gw_pid = None
    py_pid = None
    try:
        out = subprocess.check_output(["pgrep", "-f", "bin/gateway"], text=True).strip()
        if out:
            gw_pid = int(out.split()[0])
    except Exception:
        pass

    try:
        out = subprocess.check_output(["pgrep", "-f", "port 8001"], text=True).strip()
        if out:
            py_pid = int(out.split()[0])
    except Exception:
        pass
    return gw_pid, py_pid

def get_process_stat(pid):
    if not pid or not os.path.exists(f"/proc/{pid}"):
        return {"cpu_pct": 0.0, "rss_mb": 0.0, "threads": 0, "fds": 0}
    try:
        # Read statm for memory
        with open(f"/proc/{pid}/statm", "r") as f:
            parts = f.read().split()
            rss_pages = int(parts[1])
            page_size = os.sysconf("SC_PAGE_SIZE")
            rss_mb = (rss_pages * page_size) / (1024 * 1024)

        # Count open FDs
        fds = 0
        fd_dir = f"/proc/{pid}/fd"
        if os.path.exists(fd_dir):
            try:
                fds = len(os.listdir(fd_dir))
            except Exception:
                pass

        # Threads
        threads = 0
        task_dir = f"/proc/{pid}/task"
        if os.path.exists(task_dir):
            try:
                threads = len(os.listdir(task_dir))
            except Exception:
                pass

        # Use ps for cpu percentage
        ps_out = subprocess.check_output(["ps", "-p", str(pid), "-o", "%cpu"], text=True).strip().split()
        cpu_pct = float(ps_out[1]) if len(ps_out) > 1 else 0.0

        return {
            "cpu_pct": cpu_pct,
            "rss_mb": round(rss_mb, 2),
            "threads": threads,
            "fds": fds
        }
    except Exception:
        return {"cpu_pct": 0.0, "rss_mb": 0.0, "threads": 0, "fds": 0}

def get_system_memory():
    mem = {"total_mb": 0, "used_mb": 0, "free_mb": 0, "available_mb": 0, "swap_used_mb": 0}
    try:
        with open("/proc/meminfo", "r") as f:
            for line in f:
                parts = line.split(":")
                key = parts[0].strip()
                val = parts[1].strip().split()[0]
                if key == "MemTotal":
                    mem["total_mb"] = int(val) // 1024
                elif key == "MemFree":
                    mem["free_mb"] = int(val) // 1024
                elif key == "MemAvailable":
                    mem["available_mb"] = int(val) // 1024
                elif key == "SwapTotal":
                    swap_tot = int(val) // 1024
                elif key == "SwapFree":
                    swap_free = int(val) // 1024
            mem["used_mb"] = mem["total_mb"] - mem["available_mb"]
            mem["swap_used_mb"] = max(0, swap_tot - swap_free)
    except Exception:
        pass
    return mem

def get_system_cpu():
    try:
        with open("/proc/loadavg", "r") as f:
            parts = f.read().split()
            return {"load_1m": float(parts[0]), "load_5m": float(parts[1])}
    except Exception:
        return {"load_1m": 0.0, "load_5m": 0.0}

def get_sockstats():
    res = {"tcp_inuse": 0, "tcp_tw": 0, "tcp_alloc": 0, "sockets_used": 0}
    try:
        with open("/proc/net/sockstat", "r") as f:
            for line in f:
                if line.startswith("sockets:"):
                    parts = line.split()
                    res["sockets_used"] = int(parts[2])
                elif line.startswith("TCP:"):
                    parts = line.split()
                    for i in range(len(parts)):
                        if parts[i] == "inuse":
                            res["tcp_inuse"] = int(parts[i+1])
                        elif parts[i] == "tw":
                            res["tcp_tw"] = int(parts[i+1])
                        elif parts[i] == "alloc":
                            res["tcp_alloc"] = int(parts[i+1])
    except Exception:
        pass
    return res

def get_gpu_telemetry():
    res = {"gpu_util_pct": 0, "vram_used_mb": 0, "vram_total_mb": 4096}
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
            text=True, timeout=1.5
        ).strip()
        if out:
            p = [x.strip() for x in out.split(",")]
            res["gpu_util_pct"] = int(p[0])
            res["vram_used_mb"] = int(p[1])
            res["vram_total_mb"] = int(p[2])
    except Exception:
        pass
    return res

def get_gateway_stats():
    try:
        req = urllib.request.Request("http://127.0.0.1:8000/internal/stats", headers={"User-Agent": "HWMonitor"})
        with urllib.request.urlopen(req, timeout=0.8) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        pass
    return {}

def get_db_file_sizes(base_dir):
    sizes = {"db_mb": 0.0, "wal_mb": 0.0}
    db_p = Path(base_dir) / "anonchat.db"
    wal_p = Path(base_dir) / "anonchat.db-wal"
    if db_p.exists():
        sizes["db_mb"] = round(db_p.stat().st_size / (1024 * 1024), 2)
    if wal_p.exists():
        sizes["wal_mb"] = round(wal_p.stat().st_size / (1024 * 1024), 2)
    return sizes

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--duration", type=int, default=300, help="Duration in seconds")
    parser.add_argument("--interval", type=float, default=5.0, help="Sampling interval in seconds")
    parser.add_argument("--out", type=str, default="loadtest_hardware.json", help="Output JSON file")
    args = parser.parse_args()

    gw_pid, py_pid = get_pids()
    base_dir = Path(__file__).resolve().parent.parent

    print(f"[*] Starting Hardware Telemetry Monitor (Duration: {args.duration}s, Interval: {args.interval}s)")
    print(f"    - Go Gateway PID: {gw_pid}")
    print(f"    - Python Uvicorn PID: {py_pid}")

    samples = []
    start_time = time.time()

    while time.time() - start_time < args.duration:
        now = time.time()
        elapsed = round(now - start_time, 1)

        mem = get_system_memory()
        cpu = get_system_cpu()
        sock = get_sockstats()
        gpu = get_gpu_telemetry()
        gw_proc = get_process_stat(gw_pid)
        py_proc = get_process_stat(py_pid)
        gw_stats = get_gateway_stats()
        db_sizes = get_db_file_sizes(base_dir)

        sample = {
            "elapsed_sec": elapsed,
            "timestamp": now,
            "system": {
                "ram_used_mb": mem["used_mb"],
                "ram_available_mb": mem["available_mb"],
                "ram_total_mb": mem["total_mb"],
                "swap_used_mb": mem["swap_used_mb"],
                "load_1m": cpu["load_1m"]
            },
            "network": {
                "tcp_inuse": sock["tcp_inuse"],
                "tcp_alloc": sock["tcp_alloc"],
                "sockets_total": sock["sockets_used"]
            },
            "gpu": {
                "util_pct": gpu["gpu_util_pct"],
                "vram_used_mb": gpu["vram_used_mb"],
                "vram_total_mb": gpu["vram_total_mb"]
            },
            "gateway_process": {
                "pid": gw_pid,
                "cpu_pct": gw_proc["cpu_pct"],
                "rss_mb": gw_proc["rss_mb"],
                "threads": gw_proc["threads"],
                "open_fds": gw_proc["fds"],
                "active_websockets": gw_stats.get("active_websockets", 0),
                "go_alloc_mb": gw_stats.get("alloc_mb", 0),
                "go_goroutines": gw_stats.get("goroutines", 0)
            },
            "python_process": {
                "pid": py_pid,
                "cpu_pct": py_proc["cpu_pct"],
                "rss_mb": py_proc["rss_mb"],
                "threads": py_proc["threads"],
                "open_fds": py_proc["fds"]
            },
            "storage": {
                "sqlite_db_mb": db_sizes["db_mb"],
                "sqlite_wal_mb": db_sizes["wal_mb"]
            }
        }
        samples.append(sample)

        time.sleep(args.interval)

    # Summarize metrics
    if not samples:
        return

    peak_ram = max(s["system"]["ram_used_mb"] for s in samples)
    peak_tcp = max(s["network"]["tcp_inuse"] for s in samples)
    peak_gw_rss = max(s["gateway_process"]["rss_mb"] for s in samples)
    peak_gw_cpu = max(s["gateway_process"]["cpu_pct"] for s in samples)
    peak_py_rss = max(s["python_process"]["rss_mb"] for s in samples)
    peak_py_cpu = max(s["python_process"]["cpu_pct"] for s in samples)
    peak_vram = max(s["gpu"]["vram_used_mb"] for s in samples)
    peak_ws = max(s["gateway_process"]["active_websockets"] for s in samples)

    avg_gw_cpu = sum(s["gateway_process"]["cpu_pct"] for s in samples) / len(samples)
    avg_py_cpu = sum(s["python_process"]["cpu_pct"] for s in samples) / len(samples)

    report = {
        "duration_seconds": round(time.time() - start_time, 1),
        "total_samples": len(samples),
        "summary": {
            "peak_active_websockets": peak_ws,
            "peak_tcp_sockets_inuse": peak_tcp,
            "system_ram_peak_used_mb": peak_ram,
            "gateway_peak_rss_mb": peak_gw_rss,
            "gateway_peak_cpu_pct": peak_gw_cpu,
            "gateway_avg_cpu_pct": round(avg_gw_cpu, 2),
            "python_backend_peak_rss_mb": peak_py_rss,
            "python_backend_peak_cpu_pct": peak_py_cpu,
            "python_backend_avg_cpu_pct": round(avg_py_cpu, 2),
            "nvidia_gpu_peak_vram_mb": peak_vram
        },
        "samples": samples
    }

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    print(f"[*] Hardware telemetry saved to {args.out}")

if __name__ == "__main__":
    main()
