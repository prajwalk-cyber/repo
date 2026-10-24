"""Integration tests for the QUANTA Security Observatory."""

import os
import sys

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from fastapi.testclient import TestClient
from app import app

client = TestClient(app)


def test_status_endpoint():
    res = client.get("/api/status")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ONLINE"
    assert data["observatory_mode"] == "LOCAL_RESEARCH_ONLY"
    assert "metrics" in data


def test_topology_endpoint():
    res = client.get("/api/topology")
    assert res.status_code == 200
    data = res.json()
    assert len(data["hops"]) >= 5
    assert data["end_to_end_encryption"] is False
    assert "Zero false E2EE claims" in data["boundary_warning"]


def test_standards_endpoint():
    res = client.get("/api/standards")
    assert res.status_code == 200
    data = res.json()
    assert data["total_standards"] >= 6
    standard_ids = [s["standard_id"] for s in data["catalog"]]
    assert "RFC 10024" in standard_ids
    assert "RFC 8446" in standard_ids
    assert "NIST FIPS 203" in standard_ids


def test_quanta_probe_endpoint():
    res = client.post("/api/probe/quanta")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ESTABLISHED"
    assert data["verified_pqc"] is True
    assert data["negotiated_group"].lower() == "x25519mlkem768"
    assert data["handshake_latency_ms"] > 0
    assert data["private_keys_exposed"] is False
    assert data["shared_secrets_exposed"] is False


def test_classical_probe_endpoint():
    res = client.post("/api/probe/classical")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ESTABLISHED"
    assert data["verified_pqc"] is False
    assert data["negotiated_group"].lower() == "x25519"


def test_downgrade_probe_endpoint():
    res = client.post("/api/probe/downgrade")
    assert res.status_code == 200
    data = res.json()
    assert data["result"] == "DOWNGRADE_BLOCKED"
    assert data["downgrade_rejected"] is True


def test_benchmark_endpoint():
    res = client.post("/api/benchmark?rounds=3")
    assert res.status_code == 200
    data = res.json()
    assert data["rounds"] == 3
    assert data["hybrid_median_ms"] > 0
    assert data["classical_median_ms"] > 0
    assert "1-RTT" in data["network_round_trips"]


def test_edge_probe_endpoint():
    res = client.post("/api/probe/edge")
    assert res.status_code == 200
    data = res.json()
    assert "api.afterclass.bond" in data["target"]
    assert data["protocol"] == "TLSv1.3"
    assert data["negotiated_group"].lower() == "x25519mlkem768"
    assert data["is_hybrid_pqc"] is True
    assert data["audit_clean"] is True
