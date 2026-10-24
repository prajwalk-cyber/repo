# Cryptographic Standards & Protocol Conformance Matrix

## 1. Regulatory & Standards Alignment

QUANTA aligns with the following international and industry standards:

1. **RFC 8446:** The Transport Layer Security (TLS) Protocol Version 1.3
2. **RFC 10024:** Post-Quantum Hybrid Key Exchange in TLS 1.3 using `X25519MLKEM768`
3. **NIST FIPS 203:** Module-Lattice-Based Key-Encapsulation Mechanism Standard (ML-KEM)
4. **NIST FIPS 204:** Module-Lattice-Based Digital Signature Standard (ML-DSA)
5. **RFC 9180:** Hybrid Public Key Encryption (HPKE)
6. **RFC 7748:** Elliptic Curves for Security (Curve25519 & Curve448)

---

## 2. Standards Conformance Matrix

| Specification | Standard Status | Component in QUANTA | Operational Status | Security Level |
|---|---|---|---|---|
| **RFC 8446** | IETF Standard | Base Transport Layer | Verified Active | 256-bit symmetric |
| **RFC 10024** | IETF Proposed Standard | `X25519MLKEM768` Key Exchange Group (`0x11ec`) | Verified Active (Edge & Channel) | Classical 128-bit + Quantum Category 3 |
| **NIST FIPS 203** | Final NIST Standard (Aug 2024) | ML-KEM-768 Primitive (Kyber-768) | Verified Active (OpenSSL 3.6+) | Category 3 (AES-192 equivalent) |
| **NIST FIPS 204** | Final NIST Standard (Aug 2024) | ML-DSA-65 (Dilithium3 Authentication) | Staged for Backend / CA Upgrade | Category 3 (AES-192 equivalent) |
| **RFC 7748** | IETF Standard | Curve25519 Classical Component | Verified Active | 128-bit classical |
| **RFC 8439** | IETF Standard | ChaCha20-Poly1305 AEAD | Available | 256-bit symmetric |

---

## 3. Cryptographic Parameter Comparison

The inclusion of post-quantum lattice primitives introduces higher public key and ciphertext sizes compared to traditional elliptic curves. The following table details the concrete on-wire byte footprints:

| Algorithm / Group | Type | Public Key (bytes) | Ciphertext / KeyShare (bytes) | Combined ClientHello Extension (bytes) | Classical Security (bits) | Quantum Security (NIST Cat.) |
|---|---|---|---|---|---|---|
| **X25519** | Classical ECDH | 32 | 32 | 36 | 128 | 0 (Broken by Shor) |
| **secp256r1** | Classical ECDH | 65 | 65 | 69 | 128 | 0 (Broken by Shor) |
| **ML-KEM-512** | Pure PQC KEM | 800 | 768 | 804 | ~128 | Category 1 |
| **ML-KEM-768** | Pure PQC KEM | 1,184 | 1,088 | 1,188 | ~192 | Category 3 |
| **ML-KEM-1024**| Pure PQC KEM | 1,568 | 1,568 | 1,572 | ~256 | Category 5 |
| **X25519MLKEM768** *(QUANTA)* | Hybrid ECDH + PQC | 1,216 ($32 + 1184$) | 1,120 ($32 + 1088$) | **1,220** | **128** | **Category 3** |
| **SecP256r1MLKEM768** | Hybrid ECDH + PQC | 1,249 ($65 + 1184$) | 1,153 ($65 + 1088$) | 1,253 | 128 | Category 3 |

### 3.1 Packet Fragmentation Implications
In standard IPv4 networks, the default Maximum Transmission Unit (MTU) is 1,500 bytes. Subtracting the 20-byte IP header and 20-byte TCP header leaves a Maximum Segment Size (MSS) of **1,460 bytes**.

- A classical TLS 1.3 `ClientHello` offering X25519 fits comfortably inside a single TCP packet (~300 to 500 bytes).
- A hybrid TLS 1.3 `ClientHello` offering `X25519MLKEM768` carries a 1,220-byte key share. With standard TLS extensions (SNI, ALPN, Supported Versions, Signature Schemes), the total `ClientHello` length reaches approximately **1,600 to 1,800 bytes**.
- **Fragmentation Handling:** The `ClientHello` spans two TCP packets during the initial flight. QUANTA's empirical benchmarks confirm that modern TCP stacks (including Linux BBR and Cubic) assemble fragmented handshakes with **zero round-trip penalty** over high-speed networks, completing within a single round-trip time (1-RTT).

---

## 4. QUANTA `QNT1` Application Framing Protocol

Beyond standard TLS 1.3 transport, the QUANTA research channel implements a bounded framing protocol (`QNT1`) to protect against buffer exhaustion and unbounded memory attacks:

```
 0                   1                   2                   3
 0 1 2 3 4 5 6 7 8 9 0 1 2 3 4 5 6 7 8 9 0 1 2 3 4 5 6 7 8 9 0 1
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|       'Q'     |       'N'     |       'T'     |      '1'      |  (Magic Bytes: 4B)
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|  Version (01) |          Payload Type (uint16_be)             |  (Ver: 1B, Type: 2B)
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|                    Payload Length (uint32_be)                 |  (Length: 4B)
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
|                     Encrypted Application Data                |
|                             ....                              |
+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
```

- **Header Overhead:** Exactly 11 bytes.
- **Maximum Frame Boundary:** 16,777,216 bytes (16 MiB). Packets advertising a length exceeding this ceiling are rejected immediately with socket teardown.
- **Frame Types:**
  - `0x0001`: Synthetic Ping / Heartbeat Frame
  - `0x0002`: Encrypted Data Frame
  - `0x0003`: Observability Telemetry Frame
