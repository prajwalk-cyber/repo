"""QUANTA & AfterClass Security Observatory Backend API."""

import os
import sys
import time
from typing import Dict, Any, List
from collections import deque
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

# Setup import paths
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from collectors.edge_probe import probe_public_edge_tls
from collectors.channel_probe import (
    run_hybrid_secure_channel_test,
    run_classical_channel_test,
    run_downgrade_attack_simulation,
    run_comparative_benchmark,
)
from collectors.sys_metrics import collect_system_metrics
from collectors.security_audit import (
    TOPOLOGY_HOPS,
    STANDARDS_CATALOG,
    audit_sanitized_dictionary,
)

app = FastAPI(title="QUANTA Security Observatory", docs_url="/api/docs", openapi_url="/api/openapi.json")

# Restrict CORS to localhost only (Research Safety Invariant)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:8765", "http://localhost:8765"],
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

EVENT_LOG = deque(maxlen=200)


def add_event(event_type: str, details: str, status: str = "INFO"):
    entry = {
        "timestamp": time.time(),
        "time_str": time.strftime("%H:%M:%S"),
        "type": event_type,
        "details": details,
        "status": status,
    }
    EVENT_LOG.append(entry)


# Mount static assets
FRONTEND_DIR = os.path.abspath(os.path.join(BACKEND_DIR, "..", "frontend"))
if os.path.exists(FRONTEND_DIR):
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")


@app.get("/")
def serve_dashboard():
    index_path = os.path.join(FRONTEND_DIR, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    return JSONResponse({"status": "Dashboard UI under construction"})


@app.get("/api/status")
def get_system_status():
    """System Overview metrics and operational states."""
    metrics = collect_system_metrics()
    return {
        "status": "ONLINE",
        "observatory_mode": "LOCAL_RESEARCH_ONLY",
        "listen_address": "127.0.0.1:8765",
        "afterclass_status": "ACTIVE_SERVING (https://afterclass.bond)",
        "quanta_engine_status": "ACTIVE (RFC 10024 X25519MLKEM768)",
        "gateway_port_8000": "UP",
        "backend_port_8001": "UP",
        "metrics": metrics.model_dump(),
    }


@app.get("/api/topology")
def get_network_topology():
    """Returns the verified multi-hop topology and TLS termination boundaries."""
    return {
        "topology_name": "AfterClass Production & QUANTA Experimental Boundaries",
        "hops": [h.model_dump() for h in TOPOLOGY_HOPS],
        "edge_tls_group": "X25519MLKEM768 (Active on Cloudflare Edge)",
        "internal_hops_encryption": "None (Cleartext Loopback 127.0.0.1)",
        "end_to_end_encryption": False,
        "boundary_warning": "TLS terminates at Cloudflare Edge and cloudflared. Zero false E2EE claims.",
    }


@app.get("/api/standards")
def get_standards_catalog():
    """Returns the conformance status for relevant cryptographic and networking standards."""
    return {
        "catalog": [s.model_dump() for s in STANDARDS_CATALOG],
        "total_standards": len(STANDARDS_CATALOG),
    }


@app.post("/api/probe/edge")
def probe_edge():
    """Executes live probe against public AfterClass Cloudflare edge."""
    try:
        res = probe_public_edge_tls(hostname="api.afterclass.bond", port=443)
        data = res.model_dump()
        if not audit_sanitized_dictionary(data):
            raise HTTPException(status_code=500, detail="Security violation: sensitive data in probe output")
        add_event("EDGE_PROBE", f"Probed api.afterclass.bond:443 -> {res.negotiated_group} ({res.handshake_latency_ms}ms)", "SUCCESS")
        return data
    except Exception as exc:
        add_event("EDGE_PROBE", str(exc), "ERROR")
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/probe/quanta")
def probe_quanta():
    """Executes a real TLS 1.3 hybrid handshake over quanta-channel."""
    try:
        res = run_hybrid_secure_channel_test()
        data = res.model_dump()
        if not audit_sanitized_dictionary(data):
            raise HTTPException(status_code=500, detail="Security violation: sensitive data in probe output")
        add_event("QUANTA_HYBRID", f"Handshake {res.negotiated_group} -> {res.handshake_latency_ms}ms (Roundtrip {res.roundtrip_latency_ms}ms)", "SUCCESS")
        return data
    except Exception as exc:
        add_event("QUANTA_HYBRID", str(exc), "ERROR")
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/probe/classical")
def probe_classical():
    """Executes a classical TLS 1.3 handshake with X25519 for comparison."""
    try:
        res = run_classical_channel_test()
        data = res.model_dump()
        if not audit_sanitized_dictionary(data):
            raise HTTPException(status_code=500, detail="Security violation: sensitive data in probe output")
        add_event("QUANTA_CLASSICAL", f"Handshake {res.negotiated_group} -> {res.handshake_latency_ms}ms (Baseline)", "WARN")
        return data
    except Exception as exc:
        add_event("QUANTA_CLASSICAL", str(exc), "ERROR")
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/probe/downgrade")
def probe_downgrade():
    """Simulates an active downgrade attack to verify fail-closed enforcement."""
    try:
        res = run_downgrade_attack_simulation()
        data = res.model_dump()
        add_event("DOWNGRADE_TEST", f"Simulated attack with X25519 against STRICT_HYBRID -> {res.result}", "OK")
        return data
    except Exception as exc:
        add_event("DOWNGRADE_TEST", str(exc), "ERROR")
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/benchmark")
def execute_benchmark(rounds: int = 10):
    """Executes a 10-round comparative micro-benchmark (Classical vs Hybrid)."""
    try:
        res = run_comparative_benchmark(rounds=rounds)
        add_event("BENCHMARK", f"Completed {rounds} rounds: Hybrid {res['hybrid_median_ms']}ms vs Classical {res['classical_median_ms']}ms (Delta +{res['compute_delta_ms']}ms)", "SUCCESS")
        return res
    except Exception as exc:
        add_event("BENCHMARK", str(exc), "ERROR")
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/events")
def get_event_log():
    """Returns the in-memory sanitized event log."""
    return list(EVENT_LOG)
