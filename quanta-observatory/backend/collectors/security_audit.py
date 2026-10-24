"""Security Audit and Standards Catalog for QUANTA Observatory."""

from typing import List, Dict, Any
from schemas.telemetry import TopologyHop, StandardDetail

TOPOLOGY_HOPS = [
    TopologyHop(
        hop_number=1,
        source="Browser / Client",
        destination="Cloudflare Edge Anycast POP",
        transport="TCP/443 (HTTP/2) or UDP/443 (QUIC / HTTP/3)",
        encryption="TLS 1.3 / AES-256-GCM / ChaCha20-Poly1305",
        key_exchange="X25519MLKEM768 (RFC 10024 Hybrid PQC)",
        tls_termination="Cloudflare Anycast Edge POP",
        plaintext_visible_to="Client & Cloudflare Edge (Decrypted for WAF, DDoS mitigation, and routing)",
        telemetry_status="Verified Active on api.afterclass.bond (OpenSSL 3.6+ Client)",
    ),
    TopologyHop(
        hop_number=2,
        source="Cloudflare Edge Anycast POP",
        destination="Host cloudflared daemon (PID 2668)",
        transport="UDP/7844 (QUIC Tunnel with mTLS)",
        encryption="Cloudflare Tunnel Encapsulation (mTLS)",
        key_exchange="ECDH Curve25519 Tunnel Keying",
        tls_termination="cloudflared daemon on local host",
        plaintext_visible_to="Cloudflare Edge & cloudflared daemon",
        telemetry_status="Active systemd daemon (cloudflared.service)",
    ),
    TopologyHop(
        hop_number=3,
        source="cloudflared daemon (127.0.0.1)",
        destination="Go Real-Time Gateway (127.0.0.1:8000)",
        transport="TCP/8000 (HTTP/1.1 Loopback)",
        encryption="None (Cleartext Loopback IPC)",
        key_exchange="None",
        tls_termination="Terminated upstream at cloudflared",
        plaintext_visible_to="Host local user & root processes",
        telemetry_status="Active process (PID 434700 on port 8000)",
    ),
    TopologyHop(
        hop_number=4,
        source="Go Real-Time Gateway (127.0.0.1:8000)",
        destination="FastAPI Backend (127.0.0.1:8001)",
        transport="TCP/8001 (HTTP/1.1 Loopback Reverse-Proxy)",
        encryption="None (Cleartext Loopback IPC)",
        key_exchange="None",
        tls_termination="N/A",
        plaintext_visible_to="Host local user & root processes",
        telemetry_status="Active process (PID 434692 on port 8001)",
    ),
    TopologyHop(
        hop_number=5,
        source="FastAPI Backend (127.0.0.1:8001)",
        destination="SQLite NVMe Disk Storage (chat.db)",
        transport="Direct Filesystem C-API (WAL Mode)",
        encryption="None (Plaintext SQLite tables)",
        key_exchange="None",
        tls_termination="N/A",
        plaintext_visible_to="Host local filesystem permissions",
        telemetry_status="Active database (chat.db)",
    ),
    TopologyHop(
        hop_number=6,
        source="QUANTA Test Client (quanta-observatory)",
        destination="QUANTA Test Server (quanta-channel :8766)",
        transport="TCP/8766 (TLS 1.3 / QNT1 Bounded Framing)",
        encryption="TLS 1.3 / AES-256-GCM / SHA-384",
        key_exchange="X25519MLKEM768 (Dual-Combiner IND-CCA2)",
        tls_termination="quanta-channel Python Process (Local End-to-End)",
        plaintext_visible_to="Client & Server processes only",
        telemetry_status="Verified in-process / multi-process socket",
    ),
]

STANDARDS_CATALOG = [
    StandardDetail(
        standard_id="RFC 10024",
        title="X25519MLKEM768 Hybrid Key Agreement for TLS 1.3",
        layer="Transport Layer Security (Layer 4/5)",
        scope_in_system="Client-to-Edge Hop 1 & QUANTA Test Channel",
        conformance_status="CONFIRMED ACTIVE",
        verification_evidence="Direct OpenSSL 3.6+ C-API inspection (SSL_get0_group_name returns X25519MLKEM768)",
        specification_url="https://datatracker.ietf.org/doc/rfc10024/",
    ),
    StandardDetail(
        standard_id="RFC 8446",
        title="The Transport Layer Security (TLS) Protocol Version 1.3",
        layer="Transport Layer Security (Layer 4/5)",
        scope_in_system="Client-to-Edge Hop 1 & QUANTA Test Channel",
        conformance_status="CONFIRMED ACTIVE",
        verification_evidence="Enforced strictly (min/max version set to TLSv1.3; 1-RTT handshake confirmed)",
        specification_url="https://www.rfc-editor.org/rfc/rfc8446",
    ),
    StandardDetail(
        standard_id="RFC 9954",
        title="Hybrid Key Exchange in Transport Layer Security 1.3",
        layer="Transport Layer Security (Layer 4/5)",
        scope_in_system="Cryptographic Key Schedule Combining Rule",
        conformance_status="CONFIRMED ACTIVE",
        verification_evidence="Dual-combiner concatenation inside HKDF-Extract stage",
        specification_url="https://www.rfc-editor.org/rfc/rfc9954.html",
    ),
    StandardDetail(
        standard_id="NIST FIPS 203",
        title="Module-Lattice-Based Key-Encapsulation Mechanism (ML-KEM)",
        layer="Cryptographic Primitive Layer",
        scope_in_system="ML-KEM-768 inside X25519MLKEM768",
        conformance_status="CONFIRMED ACTIVE",
        verification_evidence="1,184-byte public keys and 1,088-byte ciphertexts processed via OpenSSL FIPS provider",
        specification_url="https://csrc.nist.gov/pubs/fips/203/final",
    ),
    StandardDetail(
        standard_id="NIST FIPS 204",
        title="Module-Lattice-Based Digital Signature Standard (ML-DSA)",
        layer="Cryptographic Primitive Layer",
        scope_in_system="AfterClass Signing Module & Threat Lab Demonstration",
        conformance_status="CONFIRMED ACTIVE (Demonstration Module)",
        verification_evidence="ML-DSA-65 3,309-byte signatures verified on physical AMD hardware",
        specification_url="https://csrc.nist.gov/pubs/fips/204/final",
    ),
    StandardDetail(
        standard_id="RFC 9000",
        title="QUIC: A UDP-Based Multiplexed and Secure Transport",
        layer="Transport Layer (Layer 4)",
        scope_in_system="Cloudflare Edge to cloudflared Tunnel (Hop 2)",
        conformance_status="CONFIRMED ACTIVE",
        verification_evidence="cloudflared daemon running over UDP/7844 QUIC transport",
        specification_url="https://www.rfc-editor.org/rfc/rfc9000.html",
    ),
    StandardDetail(
        standard_id="RFC 6455",
        title="The WebSocket Protocol",
        layer="Application Layer (Layer 7)",
        scope_in_system="Real-Time Campus Board WebSocket Dispatch",
        conformance_status="CONFIRMED ACTIVE",
        verification_evidence="Go Gateway routes WSS connections on /ws with room auth verification",
        specification_url="https://www.rfc-editor.org/rfc/rfc6455",
    ),
]


def audit_sanitized_dictionary(data: Dict[str, Any]) -> bool:
    """Verifies that no private keys, session keys, or sensitive secrets exist in telemetry."""
    forbidden_terms = [
        "pre_master",
        "traffic_secret",
        "k_hybrid",
        "master_key",
        "anon_auth_token",
        "session_cookie",
    ]

    def _check(val):
        if isinstance(val, dict):
            for k, v in val.items():
                if k.lower() in ("private_key", "secret_key", "raw_key"):
                    return False
                for f in forbidden_terms:
                    if f in k.lower():
                        return False
                if isinstance(v, str):
                    if "BEGIN PRIVATE KEY" in v or "BEGIN EC PRIVATE KEY" in v:
                        return False
                if not _check(v):
                    return False
        elif isinstance(val, list):
            for item in val:
                if not _check(item):
                    return False
        return True

    return _check(data)
