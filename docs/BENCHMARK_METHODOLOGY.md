# Benchmark Methodology & Empirical Performance Analysis

## 1. Experimental Methodology & Rigor

Evaluating the performance impact of post-quantum cryptography requires isolating **algorithmic computation overhead** from **network transit variability**.

The QUANTA benchmarking harness executes controlled, multi-process microbenchmarks directly on the host system to measure the precise cost of hybrid key exchange compared to classical elliptic curve cryptography.

---

## 2. Experimental Setup

- **Host Hardware:** Intel Core i5-1135G7 (8 threads, up to 4.20 GHz, 8MB L3 cache)
- **Host OS:** Arch Linux (Linux Kernel 6.17.1-arch1-1, x86_64)
- **Cryptographic Library:** OpenSSL 3.6.5 (compiled with native NIST FIPS 203 ML-KEM assembly optimizations)
- **Runtime Environment:** Python 3.14.8 with native C-extensions
- **Network Interface:** Linux Virtual Loopback (`lo`, MTU 65536)
- **Baseline Protocol:** TLS 1.3 with `X25519` key exchange + `TLS_AES_256_GCM_SHA384`
- **Experimental Protocol:** TLS 1.3 with `X25519MLKEM768` hybrid key exchange + `TLS_AES_256_GCM_SHA384`

---

## 3. Microbenchmark Architecture

The test harness (`run_comparative_benchmark()` in `collectors/channel_probe.py`) operates as follows:

```
  Test Controller (Process A)
        │
        ├── 1. Spawn Thread/Process B: TLS 1.3 Server (Policy: X25519 or X25519MLKEM768)
        │
        ├── 2. Wait for Socket Bind on 127.0.0.1:ephemeral
        │
        ├── 3. Record Timestamp t_start (CLOCK_MONOTONIC_RAW)
        │
        ├── 4. Client TCP Connect & TLS 1.3 Handshake
        │
        ├── 5. Record Timestamp t_handshake (CLOCK_MONOTONIC_RAW)
        │
        ├── 6. Transmit 11-byte QNT1 Frame & Read Echo
        │
        ├── 7. Record Timestamp t_roundtrip (CLOCK_MONOTONIC_RAW)
        │
        └── 8. Close Sockets, Teardown Process, Record Metrics
```

This cycle is repeated across $N$ iterations (default $N=10$, configurable) for both classical and hybrid configurations.

---

## 4. Empirical Evaluation Results

The table below presents the empirical findings gathered across consecutive test runs:

| Metric | Classical Baseline (`X25519`) | QUANTA Hybrid (`X25519MLKEM768`) | Delta ($\Delta$) | Overhead Percentage |
|---|---|---|---|---|
| **Median Handshake Latency** | **0.61 ms** | **0.82 ms** | **+0.21 ms** | **+34.4%** |
| **Minimum Handshake Latency** | 0.55 ms | 0.70 ms | +0.15 ms | +27.2% |
| **Maximum Handshake Latency** | 1.02 ms | 1.11 ms | +0.09 ms | +8.8% |
| **Key Exchange Wire Size** | 32 bytes | 1,216 bytes | +1,184 bytes | +3,700% |
| **ClientHello Packet Count** | 1 TCP frame | 1 - 2 TCP frames | +1 frame (if MTU < 1500) | 0 extra RTT |
| **Network Round Trips** | 1-RTT | 1-RTT | 0 | 0.0% |

### 4.1 Comparative Analysis with Cloudflare Edge
When probing the live production endpoint (`api.afterclass.bond:443`), total handshake latency is governed by physical speed-of-light propagation and internet routing:
- **Cloudflare Edge Total Handshake:** ~287.68 ms (origin round trip from client location to edge POP).
- **Cryptographic Computation Component:** ~0.82 ms.
- **Ratio:** The cryptographic compute overhead (+0.21 ms) accounts for **less than 0.1%** of total real-world connection latency.

---

## 5. Algorithmic Trade-Off Summary

1. **CPU Overhead:** An additional ~0.21 ms of CPU time per handshake is required for polynomial NTT multiplication and pseudo-random matrix sampling in ML-KEM-768.
2. **Memory Footprint:** The increased key material (~1.2 KiB) represents a negligible increase in RAM buffers for modern server workloads.
3. **Network Penalty:** Because TLS 1.3 piggybacks the key shares in `ClientHello` and `ServerHello`, the handshake completes in **exactly one round trip (1-RTT)**, maintaining identical interactive latency for end users.
