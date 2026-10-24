# AfterClass / AnonChat Architecture Baseline & QUANTA Integration Plan (Phase 0)

> **Document Status:** Verified Baseline (Read-Only Inspection)  
> **Target Application:** AfterClass (AnonChat) — [https://afterclass.bond](https://afterclass.bond) / [https://api.afterclass.bond](https://api.afterclass.bond)  
> **Host Infrastructure:** Local Linux Workstation + Cloudflare Edge + Cloudflare Tunnel (`cloudflared`)  
> **Cryptographic Source:** QUANTA (`quanta-channel` TLS 1.3 RFC 10024)

---

## 1. Verified End-to-End Network Topology

Inspection of `/home/prajwal/anonchat/start.sh`, `tunnel.py`, `static/config.js`, `app.py`, and the active systemd services (`cloudflared.service`, `anonchat.service`) reveals the following multi-hop production topology:

```
[ User Browser / Client ]
           │
           │ Hop 1: HTTPS / WSS (Public Internet)
           ▼
[ Cloudflare Anycast Edge (Edge POP) ]
   • TLS 1.3 Terminated: X25519MLKEM768 / TLS_AES_256_GCM_SHA384
   • Edge Certificate: Cloudflare Managed ECDSA P-256 (CN=afterclass.bond)
   • Inspects Plaintext for WAF, DDoS, & Routing
           │
           │ Hop 2: Cloudflare Tunnel (QUIC / UDP 7844 with mTLS)
           ▼
[ Local Host: cloudflared daemon (PID 2668) ]
   • Decapsulates Tunnel Frame to Localhost Loopback
           │
           │ Hop 3: HTTP/1.1 Loopback (Cleartext 127.0.0.1)
           ▼
[ Local Host: Go Gateway (PID 434700 on port 8000) ]
   • High-Concurrency WebSocket Router & Static File Handler
   • Terminates Public Client Cookies & Session Headers
           │
           │ Hop 4: HTTP/1.1 Reverse-Proxy Loopback (Cleartext 127.0.0.1)
           ▼
[ Local Host: Python FastAPI Backend (PID 434692 on port 8001) ]
   • Business Logic, Anonymous Identity Tokens, Moderation, Admin
           │
           │ Hop 5: SQLite C-API Direct Filesystem Access
           ▼
[ Local Host: NVMe Disk / SQLite WAL Database (chat.db) ]
```

---

## 2. Encryption & TLS Termination Boundary Map

| Network Hop | Endpoints | Transport / Protocol | Cryptographic Protection | TLS Termination Point | Plaintext Visible To | Telemetry Available |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Hop 1** | Client Browser $\rightarrow$ Cloudflare Edge | TCP/443 (HTTP/2) or UDP/443 (HTTP/3) | **TLS 1.3 (`X25519MLKEM768`)**; `TLS_AES_256_GCM_SHA384` | Cloudflare Edge POP | Client, Cloudflare Edge | Verified via OpenSSL client: group `X25519MLKEM768` active |
| **Hop 2** | Cloudflare Edge $\rightarrow$ `cloudflared` | UDP/7844 (QUIC) | Mutual TLS / WireGuard-like Tunnel Encryption | `cloudflared` daemon on host | Cloudflare Edge, `cloudflared` | Tunnel logs (`tunnel.log`) |
| **Hop 3** | `cloudflared` $\rightarrow$ Go Gateway | TCP/8000 (HTTP/1.1) | **None** (Cleartext loopback on `127.0.0.1`) | N/A (Terminated at `cloudflared`) | Local root / user | Gateway access logs |
| **Hop 4** | Go Gateway $\rightarrow$ Python FastAPI | TCP/8001 (HTTP/1.1) | **None** (Cleartext loopback on `127.0.0.1`) | N/A (Internal IPC) | Local root / user | Uvicorn logs (`uvicorn.log`) |
| **Hop 5** | FastAPI $\rightarrow$ SQLite | Filesystem IPC | **None** (Plaintext SQLite tables in WAL mode) | N/A | Local root / user | SQLite queries |

### Critical Architectural Finding
1. **Edge PQC Already Active:** Cloudflare Anycast Edge currently negotiates `X25519MLKEM768` on TLS 1.3 with compatible clients (verified empirically via `openssl s_client -connect api.afterclass.bond:443`).
2. **Hop Isolation:** TLS 1.3 terminates at Cloudflare Edge. All communication from `cloudflared` $\rightarrow$ `gateway` (port 8000) $\rightarrow$ `FastAPI` (port 8001) traverses unencrypted loopback interfaces (`127.0.0.1`).
3. **No False E2EE:** Integrating QUANTA into the backend does **not** create browser-to-backend End-to-End Encryption (E2EE), because Cloudflare Edge retains plaintext inspection for WAF and proxying. QUANTA cannot be claimed as browser-to-backend E2EE without client-side WebAssembly/WebCrypto post-quantum key exchange.

---

## 3. Safe Integration Boundary Table for QUANTA Features

| QUANTA Feature | Integration Boundary | Safety Level | Rationale |
| :--- | :--- | :--- | :--- |
| **`quanta-channel` Engine** | Isolated Test Daemon on `127.0.0.1:8766` | **100% Safe (Isolated)** | Runs as an independent process; zero impact on existing chat or production ports (8000/8001). |
| **Local Security Observatory** | Dedicated Local Service on `127.0.0.1:8765` | **100% Safe (Local-Only)** | Binds strictly to `127.0.0.1`; not exposed to Cloudflare Tunnel; zero risk to public chat users. |
| **Backend Telemetry Probe** | Passive read-only collector in `quanta-observatory` | **100% Safe (Read-Only)** | Queries system metrics (CPU, memory, loopback latency) without mutating FastAPI routes or chat state. |
| **Edge TLS Inspector** | Synthetic probe from Observatory $\rightarrow$ `api.afterclass.bond` | **100% Safe (Synthetic)** | Probes public TLS handshake to verify live `X25519MLKEM768` status without transmitting user data. |
| **Bounded Framing (`QNT1`)** | Internal test channel between test client and test server | **100% Safe (Isolated)** | Demonstrates 16 MiB DoS-bounded message exchanges without touching existing WebSocket logic. |

---

## 4. Features That Cannot Be Implemented Under Current Infrastructure

1. **Browser-to-FastAPI End-to-End Encryption:**
   - *Limitation:* Cloudflare Tunnel terminates TLS at `cloudflared`. Cloudflare Edge terminates the browser TLS connection. Full browser-to-backend E2EE would require client-side browser cryptography, bypassing Cloudflare's HTTP layer and re-architecting moderation, message persistence, and real-time animal avatar attribution.
2. **Direct Post-Quantum Authentication on Cloudflare Edge:**
   - *Limitation:* The server certificate on `afterclass.bond` is an ECDSA P-256 certificate issued by Cloudflare's automated CA. Cloudflare does not currently issue public ML-DSA-65 (Dilithium) certificates for edge domains.
3. **Hardware Acceleration on Edge:**
   - *Limitation:* Cloudflare edge compute resources are managed by Cloudflare; host hardware metrics (AVX2/AVX-512) apply only to the local server.

---

## 5. Local Observatory Architecture & Telemetry Schema

The proposed **Local QUANTA Security Observatory** runs completely isolated from production:
- **Host Address:** `http://127.0.0.1:8765` (Strict loopback, never bound to `0.0.0.0`, never added to Cloudflare ingress).
- **Architecture:**
  ```
  quanta-observatory/
  ├── backend/
  │   ├── app.py                 # FastAPI observatory engine on port 8765
  │   ├── collectors/
  │   │   ├── edge_probe.py      # Probes public edge TLS (afterclass.bond)
  │   │   ├── channel_probe.py   # Controls isolated quanta-channel test daemon
  │   │   ├── sys_metrics.py     # CPU, RAM, open sockets, loopback latency
  │   │   └── security_audit.py  # Zero-leakage redaction verifier
  │   └── schemas.py             # Strongly typed telemetry models
  └── frontend/
      └── index.html             # Multi-panel research laboratory UI
  ```

### Telemetry Schema (Zero-Leakage Invariant)
```json
{
  "timestamp": 1729813200.123,
  "observed_boundary": "PUBLIC_EDGE_HOP_1",
  "endpoint": "api.afterclass.bond:443",
  "protocol": "TLSv1.3",
  "negotiated_group": "X25519MLKEM768",
  "is_hybrid_pqc": true,
  "standard_reference": "RFC 10024 / FIPS 203",
  "cipher_suite": "TLS_AES_256_GCM_SHA384",
  "peer_certificate": {
    "subject_cn": "afterclass.bond",
    "signature_algorithm": "ecdsa_secp256r1_sha256",
    "auth_type": "CLASSICAL_ECDSA"
  },
  "handshake_latency_ms": 1.15,
  "bytes_transferred": 2336,
  "leak_audit": {
    "secrets_exposed": false,
    "private_keys_stored": false
  }
}
```

---

## 6. Privacy & Secret-Handling Plan

1. **Zero Chat Payload Capture:**
   The observatory probes connection-level and transport-level metadata only. Chat message bodies, user IDs, auth tokens (`anon_auth_token`), and session cookies are strictly excluded from all collectors.
2. **Zero Cryptographic Secret Exposure:**
   All TLS session secrets, pre-master secrets, and private keys remain encapsulated within OpenSSL memory boundaries. Telemetry structs store only public algorithmic labels and timings.
3. **Synthetic Payloads Only:**
   Any performance or framing tests through the `quanta-channel` engine use strictly synthetic test vectors (e.g. `b"QUANTA_SYNTHETIC_TEST_PAYLOAD"`).
4. **Local Ephemeral Telemetry:**
   Telemetry samples are stored in an in-memory ring buffer (maximum 200 events) and never written to permanent disk or persistent databases.

---

## 7. Baseline Performance & Regression Test Results

Prior to any modifications, baseline measurements were recorded on physical host hardware:

### Application Functional Tests
- **Private Room Security Suite (`tests/test_private_room_auth.py`):** **7/7 Passed (100%)**
  - Identity rotation on refresh verified.
  - Device token persistence verified.
  - Private room authorization & WebSocket filtering verified.
  - Public rooms (`main`, `cse`, `ece`, `mech`, `civil`, `faculty`, `hostel`) verified accessible.
- **Premium Features Suite (`tests/test_premium_features.py`):** **2/2 Passed (100%)**

### Baseline Latency Profile (Local Loopback)
- **Direct FastAPI Backend (`127.0.0.1:8001/api/messages?room_id=main`):**
  - Median: **8.00 ms** (Min: 7.33 ms, Max: 14.24 ms)
- **Go Gateway Proxy (`127.0.0.1:8000/api/messages?room_id=main`):**
  - Median: **9.18 ms** (Min: 7.39 ms, Max: 17.59 ms)
  - Gateway Proxy Overhead: **~1.18 ms**

---

## 8. Phased Implementation & Rollback Plan

### Phase 1: Architecture & Telemetry Schema Alignment (Current Step)
- Review and approve this Phase 0 report.
- Establish clean feature branch `feature/quanta-observatory`.

### Phase 2: Isolated QUANTA Test Daemon
- Launch independent `quanta-channel` test daemon on local port `8766` with test PKI certificates.
- Zero changes to port 8000 (Gateway) or port 8001 (FastAPI).

### Phase 3: Local Observatory Dashboard
- Build and run the local research dashboard on `127.0.0.1:8765`.
- Visual panels: (A) System Overview, (B) Network Topology Map, (C) Cryptographic Profile, (D) Standards Inspector, (E) Connection Timeline, (F) Performance & Latency, (G) Key Lifecycle, (H) PQC Security Inspector.

### Phase 4: Comparative Benchmarks & Regression Verification
- Run automated comparison: Classical TLS 1.3 (`X25519`) vs Hybrid PQC (`X25519MLKEM768`) vs Public Cloudflare Edge.
- Rerun AfterClass regression suite to prove zero degradation on chat traffic.

### Rollback Plan
Because all QUANTA components reside in isolated directories (`quanta-observatory/` and `quanta-channel/`) and bind to dedicated ports (`8765`, `8766`), rollback requires only terminating the observatory process:
```bash
kill $(lsof -t -i:8765 -i:8766) 2>/dev/null || true
```
Production services (`cloudflared`, `gateway`, `app.py`) are never modified and require zero rollback steps.
