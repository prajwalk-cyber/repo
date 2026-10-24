# QUANTA & AfterClass: Integrated Cryptographic Architecture Specification

## 1. Executive Summary & Context

**QUANTA** (Quantum-Resistant Authenticated Network & Transaction Architecture) is a secure-channel cryptographic architecture and telemetry engine implementing Post-Quantum Cryptography (PQC) aligned with RFC 10024, RFC 8446 (TLS 1.3), and NIST FIPS 203 (ML-KEM).

**AfterClass** (`https://afterclass.bond`) is a high-concurrency anonymous campus discussion platform operating on a multi-tier production stack:
- **Edge / Ingress:** Cloudflare Anycast CDN & WAF terminating TLS on TCP/443 and UDP/443 (HTTP/3).
- **Ingress Tunnel:** Cloudflare Tunnel (`cloudflared`) terminating an authenticated mTLS QUIC stream on port 7844.
- **Reverse Proxy Gateway:** Custom Go 1.22 high-throughput reverse proxy listening on `127.0.0.1:8000`.
- **Application Engine:** FastAPI / Uvicorn Python 3.14 async application on `127.0.0.1:8001`.
- **Persistent State:** SQLite 3 in Write-Ahead Logging (WAL) mode with high-entropy tokenized access controls.

This document specifies the integration architecture between QUANTA and AfterClass. The primary objective is to embed quantum-resilient cryptographic capabilities, formal trust boundary modeling, and real-time cryptographic telemetry without perturbing production traffic or compromising existing anonymous chat invariants.

---

## 2. Cryptographic Foundation & Primitive Selection

### 2.1 The Post-Quantum Threat Model (CRQC & "Harvest Now, Decrypt Later")
Classical key establishment relies predominantly on the hardness of the Discrete Logarithm Problem (DLP) over elliptic curves (ECDH using Curve25519 or NIST P-256) or integer factorization (RSA). Shor's algorithm on a Cryptanalytically Relevant Quantum Computer (CRQC) solves both DLP and integer factorization in polynomial time ($\mathcal{O}((\log N)^3)$).

Adversaries currently capture encrypted network flows across internet transit points (*"Harvest Now, Decrypt Later"* or HNDL). Once a CRQC becomes viable, recorded classical sessions will be retroactively decrypted.

To counteract this threat while guarding against unproven hardness assumptions in novel post-quantum algorithms, QUANTA enforces a **dual-combiner hybrid post-quantum key establishment** mechanism.

### 2.2 Hybrid Key Encapsulation: X25519MLKEM768 (RFC 10024)
QUANTA adopts the standard hybrid key exchange specified in RFC 10024:
$$\text{Group Identifier: } \texttt{X25519MLKEM768} \quad (\texttt{0x11ec})$$

The hybrid exchange combines:
1. **Classical ECDH:** Curve25519 (RFC 7748) providing 128-bit classical security based on Montgomery curve Diffie-Hellman.
2. **Post-Quantum KEM:** ML-KEM-768 (NIST FIPS 203, parameter set derived from Kyber-768) providing Category 3 security (equivalent to AES-192 hardness against quantum and classical attack vectors).

#### The Combiner Invariant:
Let $S_{\text{ECDH}} \in \{0,1\}^{32}$ be the shared secret resulting from Curve25519 Diffie-Hellman key exchange, and let $K_{\text{ML-KEM}} \in \{0,1\}^{32}$ be the shared secret encapsulated via ML-KEM-768. The combined master input $K_{\text{combined}}$ fed into the TLS 1.3 Key Schedule is:

$$K_{\text{combined}} = \text{HKDF-Extract}(\text{salt}=\emptyset, \, S_{\text{ECDH}} \,\|\, K_{\text{ML-KEM}})$$

**Security Property (Dual Robustness):** The session key remains unconditionally secure against passive eavesdropping as long as **at least one** of the underlying computational problems remains intractable:
$$\text{Security}(K_{\text{combined}}) \ge \max\left(\text{Security}(\text{Curve25519}), \, \text{Security}(\text{ML-KEM-768})\right)$$
If ML-KEM-768 suffers an unforeseen mathematical vulnerability, Curve25519 guarantees classical 128-bit security. If Shor's algorithm renders Curve25519 obsolete, ML-KEM-768 prevents retrospective decryption.

---

## 3. Integrated System Architecture

The following diagram illustrates the topological integration between the live AfterClass production pipeline and the QUANTA Cryptographic Observatory:

```mermaid
flowchart TD
    subgraph WAN ["Untrusted Public Network (Internet)"]
        Browser["User Browser / Mobile Client\n(ECDSA / Ed25519 Auth Tokens)"]
    end

    subgraph CF_EDGE ["Hop 1: Cloudflare Global Anycast Edge (api.afterclass.bond)"]
        EdgeTLS["TLS 1.3 Termination\nX25519MLKEM768 Hybrid Key Exchange\nTLS_AES_256_GCM_SHA384\nServer Cert: ECDSA P-256"]
        WAF["Edge WAF & DDoS Shield\nRate Limiting & Threat Inspection"]
    end

    subgraph TUNNEL ["Hop 2: Cloudflare Ingress Tunnel"]
        CFTunnel["UDP/7844 QUIC Tunnel (mTLS)\nCurve25519 Session Keys"]
        HostDaemon["cloudflared daemon (PID 2668)\nLocal Ingress Demultiplexer"]
    end

    subgraph PROD_HOST ["AfterClass Production Loopback (127.0.0.1)"]
        direction TB
        Gateway["Hop 3: Go Real-Time Gateway\nPID 434700 (:8000)\nReverse Proxy & Route Filtering"]
        FastAPI["Hop 4: FastAPI Core Service\nPID 434692 (:8001)\nSession & Auth Engine"]
        SQLite[("Hop 5: SQLite Database\nchat.db (WAL Mode)\nNVMe Storage")]
    end

    subgraph OBSERVATORY ["Hop 6: QUANTA Research Observatory (127.0.0.1:8765)"]
        ObsApp["Observatory API Engine\n(FastAPI / Uvicorn :8765)"]
        ObsUI["Real-Time Security Dashboard\n(HTML5 / CSS3 / Vanilla JS)"]
        ChannelTest["Isolated Multi-Process Channel Test\nStrict Hybrid Policy (:34xxx)"]
        EdgeProber["Live OpenSSL 3.6+ Edge Probe\nC-API SSL_get0_group_name"]
        SysMon["Kernel /proc Metrics Engine\nZero Dependencies"]
    end

    Browser -->|TLS 1.3 Hybrid| EdgeTLS
    EdgeTLS --> WAF
    WAF --> CFTunnel
    CFTunnel --> HostDaemon
    HostDaemon -->|Cleartext HTTP/1.1| Gateway
    Gateway -->|Cleartext HTTP/1.1| FastAPI
    FastAPI -->|Direct C-API| SQLite

    ObsApp --- ObsUI
    ObsApp -->|Periodic TLS Handshake Probe| EdgeTLS
    ObsApp -->|Local Loopback Latency| Gateway
    ObsApp -->|Local Loopback Latency| FastAPI
    ObsApp -->|Spawn Isolated Client/Server| ChannelTest
```

---

## 4. Key Protocol Invariants

1. **Isolation of Production Traffic:**
   Production client traffic entering `https://afterclass.bond` and `https://api.afterclass.bond` is never routed through the QUANTA observatory daemon. The observatory runs as a passive and probe-based diagnostic harness on `127.0.0.1:8765`.

2. **Binding Boundary:**
   The observatory service binds exclusively to loopback interface `127.0.0.1`. It is strictly blocked from binding to `0.0.0.0` or being exposed through Cloudflare Tunnel ingress configurations.

3. **Zero Secret Leakage:**
   In accordance with research safety standards, the observatory never captures, stores, logs, or renders:
   - User chat bodies or message strings.
   - User identity tokens (`anon_auth_token`, session cookies).
   - Ephemeral private keys or pre-master secrets.
   - Server certificate private keys.

4. **Cryptographic Ground Truth:**
   The observatory does not simulate or mock TLS negotiation. Probes execute authentic network sockets using OpenSSL 3.6.5+ FIPS-203 integrated C-APIs, interrogating peer handshakes for `SSL_get0_group_name()`.
