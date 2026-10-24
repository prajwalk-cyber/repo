"""Telemetry and Observatory Data Schemas for QUANTA & AfterClass."""

from typing import Dict, Any, List, Optional
from pydantic import BaseModel, Field


class PeerCertInfo(BaseModel):
    subject_cn: str
    issuer_cn: str
    signature_algorithm: str
    auth_classification: str
    is_valid: bool


class EdgeTLSProbeResult(BaseModel):
    target: str = "api.afterclass.bond:443"
    timestamp: float
    ip_address: str
    protocol: str
    cipher_suite: str
    negotiated_group: str
    is_hybrid_pqc: bool
    standard_reference: str
    peer_certificate: PeerCertInfo
    handshake_latency_ms: float
    tls_termination_point: str = "Cloudflare Anycast Edge POP"
    plaintext_visibility: str = "Cloudflare Edge (Decrypted for WAF/DDoS inspection)"
    audit_clean: bool = True


class QuantaChannelHandshakeResult(BaseModel):
    test_id: str
    timestamp: float
    policy_mode: str
    target_endpoint: str
    status: str
    verified_pqc: bool
    negotiated_group: str
    tls_version: str
    cipher_suite: str
    handshake_latency_ms: float
    roundtrip_latency_ms: float
    framing_protocol: str = "QNT1 (11-byte header, 16 MiB bound)"
    peer_identity_verified: bool
    peer_subject: str
    synthetic_payload_echo: str
    private_keys_exposed: bool = False
    shared_secrets_exposed: bool = False
    audit_message: str


class DowngradeTestResult(BaseModel):
    test_id: str
    attempted_group: str
    policy_enforced: str
    result: str
    downgrade_rejected: bool
    error_message: str
    sockets_terminated: bool


class SystemMetricsResult(BaseModel):
    timestamp: float
    cpu_percent: float
    ram_used_mb: float
    ram_total_mb: float
    ram_percent: float
    open_connections_8000: int
    open_connections_8001: int
    gateway_loopback_latency_ms: float
    backend_loopback_latency_ms: float


class TopologyHop(BaseModel):
    hop_number: int
    source: str
    destination: str
    transport: str
    encryption: str
    key_exchange: str
    tls_termination: str
    plaintext_visible_to: str
    telemetry_status: str


class StandardDetail(BaseModel):
    standard_id: str
    title: str
    layer: str
    scope_in_system: str
    conformance_status: str
    verification_evidence: str
    specification_url: str
