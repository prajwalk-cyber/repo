# Cryptographic Observability & Telemetry Architecture

## 1. Motivation & Telemetry Principles

Traditional cryptographic implementations treat secure channels as opaque black boxes. In research, compliance, and post-quantum migration environments, operational transparency is essential.

The **QUANTA Cryptographic Observatory** provides real-time, non-invasive telemetry into handshake dynamics, negotiated key-exchange groups, cipher suite parameters, and CPU resource utilization while strictly enforcing the **Zero-Leakage Invariant**.

---

## 2. Low-Level C-Introspection via OpenSSL 3.6+ C-APIs

Python's standard `ssl` module does not expose high-level accessors for the newly standardized TLS 1.3 key exchange groups (such as `X25519MLKEM768` or `SecP256r1MLKEM768`). To observe the authentic cryptographic state negotiated at the kernel socket layer without reverse engineering memory structures, QUANTA utilizes direct OpenSSL C-API introspection via `ctypes`.

### 2.1 C-API Binding Mechanics
When a TLS connection is negotiated through Python's `SSLSocket`, the underlying C pointer to the `SSL` object is accessed. QUANTA binds directly to `libssl.so.3` and queries the OpenSSL runtime:

```python
import ctypes
import ssl

libssl = ctypes.CDLL("libssl.so.3")

# Define C signature: const char *SSL_get0_group_name(SSL *s);
libssl.SSL_get0_group_name.argtypes = [ctypes.c_void_p]
libssl.SSL_get0_group_name.restype = ctypes.c_char_p

def get_negotiated_group(ssl_sock: ssl.SSLSocket) -> str:
    # Extract native SSL* handle
    ssl_ptr = ctypes.c_void_p.from_address(id(ssl_sock._sslobj) + OFFSET_TO_SSL)
    res = libssl.SSL_get0_group_name(ssl_ptr)
    if res:
        return res.decode("utf-8")
    return "Unknown"
```

### 2.2 Verified Telemetry Attributes

The observatory interrogates the following cryptographic parameters per handshake:

1. **Key Exchange Group (`SSL_get0_group_name`):**
   - Classical: `X25519` (0x001d), `secp256r1` (0x0017)
   - Hybrid Post-Quantum: `X25519MLKEM768` (0x11ec)
2. **Protocol Version (`SSL_get_version`):**
   - Mandated: `TLSv1.3` (Wire version `0x0304`)
3. **Active Cipher Suite (`SSL_CIPHER_get_name`):**
   - `TLS_AES_256_GCM_SHA384` (RFC 8446 standard)
   - `TLS_CHACHA20_POLY1305_SHA256`
4. **Peer Certificate Properties:**
   - Subject Common Name & Alternative Names (SAN)
   - Issuer Distinguished Name
   - Signature Algorithm (e.g., `ecdsa_secp256r1_sha256`)
   - Validity Window & Serial Number

---

## 3. Real-Time Telemetry Collectors

The backend telemetry engine operates four specialized collectors:

```
┌─────────────────────────────────────────────────────────────┐
│                 QUANTA Observability Engine                 │
└──────┬──────────────────┬───────────────────┬───────────────┘
       │                  │                   │
┌──────▼───────┐   ┌──────▼───────┐    ┌──────▼───────┐
│  Edge Probe  │   │Channel Probe │    │ System Probe │
│              │   │              │    │              │
│  Probes live │   │ Isolated IPC │    │ Kernel /proc │
│  Cloudflare  │   │  TLS 1.3 PQC │    │ metrics & lo │
│  Anycast POP │   │  Harness     │    │ ping latency │
└──────────────┘   └──────────────┘    └──────────────┘
```

### 3.1 Edge Probe Collector (`collectors/edge_probe.py`)
- Executes live TLS 1.3 handshakes against `api.afterclass.bond:443`.
- Measures edge connect time and TLS handshake latency in milliseconds.
- Confirms whether Cloudflare Edge successfully negotiates `X25519MLKEM768`.
- Validates the X.509 server certificate chain.

### 3.2 Channel Probe Collector (`collectors/channel_probe.py`)
- Spawns an isolated multi-process server/client pair on ephemeral localhost ports.
- Executes handshakes under three policy modes:
  1. **Strict Hybrid:** Both peers mandate `X25519MLKEM768`.
  2. **Classical Baseline:** Both peers negotiate `X25519`.
  3. **Downgrade Attack Simulation:** Client offers only `X25519` against a strict hybrid server; verifies that the server terminates with `SSLV3_ALERT_HANDSHAKE_FAILURE`.
- Enforces `QNT1` binary framing across the channel.

### 3.3 System Metrics Collector (`collectors/sys_metrics.py`)
- Zero external dependencies; reads directly from Linux kernel interfaces:
  - `/proc/stat` $\rightarrow$ Real-time CPU utilization percentage.
  - `/proc/meminfo` $\rightarrow$ Total, free, and used system RAM in megabytes.
  - `/proc/net/tcp` $\rightarrow$ Count of established connections on port 8000 and 8001.
- Injects non-destructive HTTP `HEAD` probes to `127.0.0.1:8000` and `127.0.0.1:8001` to track loopback latency.

---

## 4. Cryptographic Safety & Zero-Leakage Invariants

To guarantee that the observatory does not create an unintended side-channel or exposure surface:

```python
# Enforced by collectors/security_audit.py
SENSITIVE_PATTERNS = [
    "BEGIN PRIVATE KEY",
    "BEGIN EC PRIVATE KEY",
    "BEGIN RSA PRIVATE KEY",
    "CLIENT_TRAFFIC_SECRET",
    "SERVER_TRAFFIC_SECRET",
    "EXPORTER_SECRET",
    "anon_auth_token",
    "chat_messages",
]
```

1. **Output Sanitization:** Every JSON response produced by an observatory endpoint passes through `audit_sanitized_dictionary()`. If any forbidden token or key fragment is detected, the request is immediately aborted with an HTTP 500 error.
2. **Synthetic Payloads:** Channel probes transmit exclusively synthetic research tokens (e.g., `QUANTA_ISOLATED_OBSERVATORY_TEST_PAYLOAD`). Real user chat messages are never tapped or queried.
3. **Memory Ephemerality:** Ephemeral socket certificates and context objects are discarded and deallocated immediately upon probe termination.
