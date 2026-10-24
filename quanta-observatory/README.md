# QUANTA Cryptographic & Network Observability Laboratory

## Overview
The **QUANTA Observability Dashboard** is a local-only, research-grade security and network telemetry suite designed to inspect the authentic cryptographic state of **AfterClass** (`https://afterclass.bond`) and test quantum-resilient communications (`X25519MLKEM768` / RFC 10024) without disrupting production services.

---

## Key Features

1. **Active Real-Time Edge Prober:**
   - Connects live to `api.afterclass.bond:443` using OpenSSL 3.6+ C-APIs.
   - Inspects `SSL_get0_group_name()` to verify hybrid post-quantum key exchange (`X25519MLKEM768`).
   - Verifies X.509 ECDSA certificate properties and measures remote handshake latency.

2. **Isolated Multi-Process Research Channel:**
   - Runs on local ephemeral loopback sockets (`127.0.0.1:34xxx`).
   - Tests strict hybrid policy enforcement, classical baseline fallback, and downgrade attack interception.
   - Encapsulates traffic with QUANTA `QNT1` binary bounded framing.

3. **Multi-Hop Trust Boundary Visualizer:**
   - Formally details all 5 production hops from user browser to SQLite database.
   - Accurately reports TLS termination points and loopback cleartext boundaries (zero false E2EE claims).

4. **Microbenchmark Suite:**
   - Executes paired classical vs. hybrid TLS 1.3 handshakes.
   - Calculates exact compute delta ($\Delta \approx +0.21\text{ ms}$) and verifies 1-RTT flight completion.

5. **Hardware & Loopback Metrics Engine:**
   - Linux `/proc/stat` and `/proc/meminfo` zero-dependency telemetry.
   - Continuously monitors latency to Go Gateway (`:8000`) and FastAPI (`:8001`).

6. **Zero-Leakage Security Invariant:**
   - Enforced by automated sanitization on all endpoints.
   - Zero private keys, pre-master secrets, or real user chat bodies are ever inspected or logged.

---

## Directory Structure

```
quanta-observatory/
├── run_observatory.sh          # One-click startup script (binds strictly to 127.0.0.1:8765)
├── README.md                   # System documentation
├── backend/
│   ├── app.py                  # FastAPI observatory REST API and static server
│   ├── schemas/
│   │   └── telemetry.py        # Pydantic telemetry models
│   ├── collectors/
│   │   ├── edge_probe.py       # Live OpenSSL 3.6+ probe of api.afterclass.bond:443
│   │   ├── channel_probe.py    # Multi-process TLS 1.3 PQC channel harness
│   │   ├── sys_metrics.py      # Linux /proc and loopback latency collectors
│   │   └── security_audit.py   # Boundary metadata, RFC catalog & sanitizer
│   └── tests/
│       └── test_observatory.py # 8 automated tests for the observatory
└── frontend/
    ├── index.html              # Multi-panel dark-themed research dashboard
    ├── css/
    │   └── observatory.css     # CSS Grid, glowing status badges, responsive styling
    └── js/
        └── observatory.js      # Polling, interactive tabs, dynamic probe triggers
```

---

## Quickstart

### 1. Launch the Observatory
From the repository root:
```bash
./quanta-observatory/run_observatory.sh
```

### 2. Access the Dashboard
Open your browser to:
```
http://127.0.0.1:8765
```

### 3. Run Automated Tests
```bash
uv run --with pytest pytest quanta-observatory/backend/tests/test_observatory.py -v
```
