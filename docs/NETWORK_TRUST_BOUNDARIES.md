# Formal Network Trust Boundaries & Topology Analysis

## 1. Architectural Scope & Truthful Cryptographic Claims

A foundational flaw in modern secure communications reporting is the conflation of **Transport Layer Security (TLS)** with **End-to-End Encryption (E2EE)**. 

### Explicit Cryptographic Fact:
> **AfterClass is NOT an End-to-End Encrypted (E2EE) application.** 
> While the connection between a user's web browser and the Cloudflare Anycast Edge negotiates post-quantum hybrid TLS 1.3 (`X25519MLKEM768`), the TLS tunnel **terminates at Cloudflare's Edge POP**. The application layer plaintext is decrypted at the edge for WAF inspection, DDoS mitigation, and tunnel encapsulation before being forwarded to the host server.

This document formally delineates each network hop, its cryptographic properties, termination boundaries, observable plaintext, and adversary models.

---

## 2. Hop-by-Hop Cryptographic Matrix

| Hop | Source Entity | Destination Entity | Transport Protocol | Cryptographic Protection | Key Exchange Group | TLS Termination Point | Plaintext Exposure Scope |
|---|---|---|---|---|---|---|---|
| **1** | User Browser / Client | Cloudflare Anycast POP | TCP/443 (HTTP/2) or UDP/443 (HTTP/3) | TLS 1.3 / AES-256-GCM / SHA-384 | `X25519MLKEM768` (RFC 10024) | Cloudflare Edge POP | Client & Cloudflare Edge |
| **2** | Cloudflare Edge POP | Host `cloudflared` daemon | UDP/7844 (QUIC) | Cloudflare Tunnel mTLS | Curve25519 ECDH | `cloudflared` process (PID 2668) | Cloudflare Infrastructure & Host User |
| **3** | `cloudflared` daemon | Go Gateway (`:8000`) | TCP Loopback (HTTP/1.1) | **None (Cleartext IPC)** | None | N/A (Terminated at Hop 2) | Local OS processes (`prajwal`, `root`) |
| **4** | Go Gateway (`:8000`) | FastAPI Core (`:8001`) | TCP Loopback (HTTP/1.1) | **None (Cleartext IPC)** | None | N/A (Reverse proxy pipe) | Local OS processes (`prajwal`, `root`) |
| **5** | FastAPI Core (`:8001`) | SQLite Database (`chat.db`) | Local NVMe C-API Call | **None (Plaintext Storage)** | None | N/A (Disk files) | Local OS processes with file read rights |
| **6** | QUANTA Client Probe | QUANTA Test Channel (`:8766`) | TCP Loopback (TLS 1.3) | TLS 1.3 / AES-256-GCM / SHA-384 | `X25519MLKEM768` | Probe Process (Multi-process socket) | Client & Server processes only |

---

## 3. Detailed Hop Security Analysis

### Hop 1: User Client $\rightarrow$ Cloudflare Edge Anycast POP
- **Ingress Address:** `api.afterclass.bond:443` (Anycast IPv4 `104.21.17.158` / IPv6 `2606:4700:3033::6815:119e`)
- **Transport Security:** TLS 1.3 mandated. Client Hello advertises Supported Groups including `0x11ec` (`X25519MLKEM768`).
- **Server Authentication:** Cloudflare terminates with an ECDSA P-256 certificate issued by Let's Encrypt / Google Trust Services (`CN=afterclass.bond`).
- **Post-Quantum Protection:** Protects client-to-edge traffic against passive quantum eavesdroppers executing "Harvest Now, Decrypt Later" strategies.
- **Threat Boundary:** Cloudflare Edge terminates the cryptographic envelope. Plaintext HTTP requests (including headers, tokens, and payloads) are fully accessible to Cloudflare Edge workers and WAF engines.

### Hop 2: Cloudflare Edge $\rightarrow$ Host `cloudflared` Daemon
- **Transport Mechanism:** Outbound-only UDP connection from host to Cloudflare Edge via port 7844.
- **Protocol:** QUIC transport with mutual TLS (mTLS) authentication.
- **Key Exchange:** Curve25519 classical ECDH ephemeral key exchange managed by the Cloudflare infrastructure control plane.
- **Threat Boundary:** The host machine does not open listening ports on public interfaces (no public IPv4/IPv6 port forward required). The tunnel terminates inside the memory space of `cloudflared` (PID 2668, running under user `prajwal`).

### Hop 3: `cloudflared` Daemon $\rightarrow$ Go Real-Time Gateway
- **Loopback Interface:** `127.0.0.1:8000`
- **Transport Mechanism:** Unencrypted HTTP/1.1 over Linux loopback virtual network interface (`lo`).
- **Threat Boundary:** Any process running on the host with sufficient user permissions (`UID=1000` or `root`) can attach an eBPF trace, ptrace, or `tcpdump -i lo port 8000` to inspect raw HTTP traffic. This traffic includes cleartext chat payloads and anonymous authorization cookies.

### Hop 4: Go Real-Time Gateway $\rightarrow$ FastAPI Core Service
- **Loopback Interface:** `127.0.0.1:8001`
- **Transport Mechanism:** Unencrypted HTTP/1.1 loopback reverse-proxy.
- **Architectural Role:** The Go Gateway handles route filtering (blocking unauthorized external access to `/internal` routes, rate limiting, and buffering WebSocket frames) before dispatching to Python's ASGI event loop.
- **Threat Boundary:** Same local boundary as Hop 3.

### Hop 5: FastAPI Application $\rightarrow$ SQLite Storage Engine
- **Storage Subsystem:** Local NVMe disk file `/home/prajwal/anonchat/chat.db`.
- **Operating Mode:** SQLite 3 Write-Ahead Logging (`PRAGMA journal_mode=WAL`).
- **Encryption Status:** Plaintext storage on the Linux ext4 filesystem.
- **Threat Boundary:** Physical compromise of the host storage or unauthorized file read access exposes historical message logs. Protection relies on Linux file system permissions (`0644`/`0600`) and OS kernel memory isolation.

### Hop 6: Isolated QUANTA Research Channel
- **Loopback Interface:** Ephemeral localhost port (e.g., `127.0.0.1:34xxx` to `127.0.0.1:8766`).
- **Cryptographic Engine:** Custom QUANTA multi-process socket harness utilizing OpenSSL 3.6+ C-bindings.
- **Policy Enforcement:** Strict Hybrid TLS 1.3 policy (`groups_list = X25519MLKEM768`).
- **Framing:** QUANTA `QNT1` binary framing with an 11-byte header:
  $$\texttt{[4B Magic: 'QNT1'] [1B Version: 0x01] [2B Type: 0x0001] [4B Length: uint32\_be]}$$
- **Threat Boundary:** Emulates true End-to-End cryptographic protection for benchmarking and protocol verification, completely independent of Cloudflare ingress.

---

## 4. Threat Model Summary & Mitigation Matrix

```
[Attacker Location]          [Threat Capability]                       [Defense / Mitigation]
---------------------------------------------------------------------------------------------------------
Global Transit / ISP         Harvest ciphertext for CRQC decryption   Mitigated: Hop 1 uses X25519MLKEM768
Cloudflare Edge Infrastructure Passive / Active Inspection            Accepted: Cloudflare is a trusted proxy
Compromised Host User        Memory inspection / loopback sniff       OS Invariant: Strict user boundary
Compromised SQLite Database  Extraction of historical records         Mitigated: Ephemeral tokenization
Client Browser Sandbox       Malicious script token extraction        Mitigated: HttpOnly cookies + CORS
```
