# Testing, Verification & Validation Guide

## 1. Quality Assurance Strategy

To ensure absolute system stability, validation is partitioned into two distinct phases:
1. **Production Regression Suite:** Validates that live chat functionality, room authorization, token rotation, and premium features remain 100% operational.
2. **Observatory Verification Suite:** Validates cryptographic accuracy, downgrade blocking, C-introspection, and data sanitization.

---

## 2. Running the Production Regression Tests

All tests run from the repository root `/home/prajwal/anonchat`.

### 2.1 Private Room Security & WebSocket Auth Test
Validates that anonymous token authorization, identity rotation on browser refresh, private room access controls, and WebSocket subscriptions work correctly without regressions.

```bash
uv run python tests/test_private_room_auth.py
```

**Expected Result:**
```
==================================================
Starting AnonChat Private-Room Security Test Suite
==================================================
[Test 1] Testing Identity Rotation on Refresh...               ✓
[Test 2] User A creates private room and posts message...     ✓
[Test 3] User A refreshes browser and accesses room...        ✓
[Test 4] Attacker B tries to access private room (Negative)... ✓
[Test 5] WebSocket Subscription & Authorization Enforcement... ✓
[Test 6] 1-on-1 Private DM Authorization & Refresh Flow...    ✓
[Test 7] Verifying Public Rooms remain open...                 ✓
==================================================
ALL SECURITY TESTS PASSED SUCCESSFULLY! (7/7)
==================================================
```

### 2.2 Premium Features & Web3 Wallet Authentication Test
Validates MetaMask/Ethereum signature verification, user tier management, and database persistence.

```bash
PYTHONPATH=. uv run --with pytest pytest tests/test_premium_features.py
```

**Expected Result:**
```
tests/test_premium_features.py ..                                        [100%]
======================== 2 passed in 8.27s ========================
```

---

## 3. Running the QUANTA Observatory Test Suite

The observatory test suite validates all REST endpoints, C-introspection parsers, multi-process channel handshakes, and security sanitizers.

```bash
uv run --with pytest pytest quanta-observatory/backend/tests/test_observatory.py -v
```

**Expected Result:**
```
quanta-observatory/backend/tests/test_observatory.py::test_status_endpoint PASSED
quanta-observatory/backend/tests/test_observatory.py::test_topology_endpoint PASSED
quanta-observatory/backend/tests/test_observatory.py::test_standards_endpoint PASSED
quanta-observatory/backend/tests/test_observatory.py::test_sys_metrics PASSED
quanta-observatory/backend/tests/test_observatory.py::test_quanta_probe_endpoint PASSED
quanta-observatory/backend/tests/test_observatory.py::test_edge_probe_endpoint PASSED
quanta-observatory/backend/tests/test_observatory.py::test_downgrade_probe_endpoint PASSED
quanta-observatory/backend/tests/test_observatory.py::test_benchmark_endpoint PASSED

======================== 8 passed in 1.07s ========================
```

---

## 4. Manual Verification Scenarios via CLI

You can also trigger individual tests directly against the running observatory daemon:

### 4.1 Verify Strict Hybrid Channel
```bash
curl -s -X POST http://127.0.0.1:8765/api/probe/quanta | jq .
```
Verify that `"negotiated_group"` is `"X25519MLKEM768"` and `"verified_pqc"` is `true`.

### 4.2 Verify Downgrade Attack Prevention
```bash
curl -s -X POST http://127.0.0.1:8765/api/probe/downgrade | jq .
```
Verify that `"result"` is `"DOWNGRADE_BLOCKED"` and `"downgrade_rejected"` is `true`.

### 4.3 Verify Real-Time Cloudflare Edge Probe
```bash
curl -s -X POST http://127.0.0.1:8765/api/probe/edge | jq .
```
Verify that `"negotiated_group"` is `"X25519MLKEM768"` and `"is_hybrid_pqc"` is `true`.
