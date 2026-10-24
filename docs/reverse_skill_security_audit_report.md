# AnonChat / AfterClass Full Security & Architectural Assessment Report
- case_reference: work/anonchat-full-audit
- scope: Client-Side (Android APK & Web Frontend) & Server-Side (FastAPI Backend, WebSocket Engine, Web3 Sepolia Service)
- date: 2026-10-05
- framework: reverse-skill (Ops Contracts: evidence-finding-path, apk-reverse, code-audit, api-security)

---

## 1. Executive Summary

A comprehensive, dual-sided security and reverse engineering audit was performed on the **AnonChat (AfterClass)** platform, covering:
1. **Client-Side Android Application (`app.apk` / `AfterClass.apk`)**: Decompilation, Dalvik bytecode (`classes.dex`), manifest analysis, permissions, network security configs, cryptographic implementations, and auto-update pipelines.
2. **Client-Side Web Application (`static/`)**: DOM handling, event handler sinks, script dependencies, XSS vectors, and WebSocket communication patterns.
3. **Server-Side Architecture (`app.py`, `database.py`, `threat_intel_osint.py`, `serve_fun.py`, `sepolia_service.py`)**: Host authorization, zero-login bypass guards, WebSocket origin policies, SQLite operations, file upload processing, active threat intelligence probing, and smart contract payment verification.

While the project features strong defenses in several areas (such as robust image re-encoding via Pillow to strip EXIF, strict localhost IP validation against remote tunnel spoofing, SQLite WAL mode, and randomized file IDs), critical vulnerabilities were identified across both client and server layers that require immediate remediation.

---

## 2. Evidence Registry

| ID | Title | Source | Severity |
|---|---|---|---|
| E-001 | Android FileProvider exposes root filesystem via `root-path` in `res/8K.xml` | `res/8K.xml` | High |
| E-002 | `version.json` lacks cryptographic hash or signature for APK update delivery | `version.json` | High |
| E-003 | Insecure `AES/ECB/PKCS5Padding` cipher mode in bundled telemetry SDK | `classes.dex` | Medium |
| E-004 | DOM-based XSS injection vectors via unquoted/unescaped attributes in `chat.js` | `static/js/chat.js:480,1658` | High |
| E-005 | CSWSH origin bypass via `null`, `file://`, and wildcard `*.pages.dev` suffixes | `app.py:4801-4873` | High |
| E-006 | On-chain payment transaction hash replay vulnerability in premium activation | `app.py:4480-4537` | High |
| E-007 | Automatic covert TCP port scanning of connecting clients on `/ws` handshake | `threat_intel_osint.py:916` | Medium |

---

## 3. Findings & Vulnerability Analysis

### F-001
- title: FileProvider exposes root filesystem via root-path in res/8K.xml
- severity: high
- category: misconfig
- status: validated
- evidence_ids: [E-001]
- location: res/8K.xml / AndroidManifest.xml (org.example.annochat.fileprovider)
- confidence: high
- impact: The `<root-path name="root" path="." />` declaration grants the application's FileProvider authority over the entire device filesystem (`/`). If any Intent or external component receives a URI from this provider, or if URI permissions are granted broadly, sensitive application databases, private storage, or system files can be exposed.
- remediation: Remove `<root-path name="root" path="." />` from `res/8K.xml`. Restrict file provider paths strictly to specific directories such as `<cache-path name="updates" path="updates/" />` and `<files-path name="shared" path="shared/" />`.

---

### F-002
- title: Auto-update metadata lacks cryptographic checksum validation
- severity: high
- category: design
- status: validated
- evidence_ids: [E-002]
- location: version.json, app.py, APK updater module
- confidence: high
- impact: The client application requests `android.permission.REQUEST_INSTALL_PACKAGES` and polls `/updates/version.json` for new versions. The update descriptor contains only downloadUrl and version numbers, without a sha256 or signature digest. If DNS, CDN, or network traffic is redirected, tampered binaries are downloaded and only gated by the OS-level signature check upon installation attempt.
- remediation: Add mandatory SHA-256 hash checks (`"sha256": "..."`) and an RSA/ECDSA developer signature field to `version.json`. Verify the SHA-256 digest of the downloaded APK stream before invoking the Android package installer.

---

### F-003
- title: Insecure AES ECB cipher mode in bundled telemetry SDK
- severity: medium
- category: vuln
- status: validated
- evidence_ids: [E-003]
- location: classes.dex (Lio/kotzilla/sdk/EncryptionHelperV1;)
- confidence: high
- impact: The compiled Dalvik bytecode includes an embedded analytics/telemetry helper that initializes `Cipher.getInstance("AES/ECB/PKCS5Padding")`. Electronic Codebook (ECB) mode does not employ an Initialization Vector (IV), repeating identical ciphertext blocks for identical plaintext blocks, leaking structural data under passive interception.
- remediation: Upgrade or replace the third-party SDK to utilize AES-GCM (`AES/GCM/NoPadding`) with a unique nonce/IV per message, or remove unused telemetry modules from release builds.

---

### F-004
- title: WebSocket origin validation permits null origin and shared multi-tenant domains
- severity: high
- category: vuln
- status: validated
- evidence_ids: [E-005]
- location: app.py:4801-4873 (websocket_endpoint)
- confidence: high
- impact: `websocket_endpoint` explicitly treats `origin in ("null", "", "file://")` as allowed to support local hybrid apps. However, any sandboxed browser `<iframe>` (`sandbox="allow-scripts"`) from an attacker-controlled website executes with `Origin: null`. Furthermore, allowed suffixes include generic multi-tenant platforms (`pages.dev`, `cloudflarepages.com`), allowing any Cloudflare Pages site to hijack WebSocket connections to a user's local or tunnel instance.
- remediation: Disallow `Origin: null` for web browser connections; require explicit API tokens or nonces for embedded/APK clients. Restrict domain matching to exact known hostnames rather than open multi-tenant root domains like `pages.dev`.

---

### F-005
- title: DOM-based Cross-Site Scripting (XSS) in Client Event Handlers
- severity: high
- category: vuln
- status: validated
- evidence_ids: [E-004]
- location: static/js/chat.js (lines 480, 1658, 1663, 1665)
- confidence: high
- impact: In `renderOnlineUsers`: `<div class="online-user-row" onclick="showUserProfileModal('${u.id}', '${escapeHtml(u.name)}', '${u.avatar}', ...)">`. `u.id` and `u.avatar` are directly interpolated inside single-quoted parameters without JavaScript string escaping. An adversary controlling their session ID, public ID, or custom avatar path can inject single quotes and break out of the JavaScript literal, executing arbitrary JavaScript in the user's browser context.
- remediation: Refactor dynamic event listeners to use standard DOM `addEventListener` or `data-*` attributes (`dataset.userId = u.id`) instead of inline `onclick="..."` string interpolation.

---

### F-006
- title: Sepolia VIP feature activation permits transaction hash replay
- severity: high
- category: vuln
- status: validated
- evidence_ids: [E-006]
- location: app.py:4480-4545, database.py:180-194
- confidence: high
- impact: When a user submits an on-chain `tx_hash` to activate premium VIP or persistent rooms, the backend verifies that the transaction was mined on Sepolia. However, the database table `premium_purchase_history` lacks a `UNIQUE(tx_hash)` constraint, and the endpoint never checks whether the `tx_hash` was already redeemed. An attacker can scrape valid transaction hashes from the Sepolia explorer and replay them to grant themselves free VIP features indefinitely.
- remediation: Add a `UNIQUE` constraint on `tx_hash` in `premium_purchase_history`. Check `SELECT 1 FROM premium_purchase_history WHERE lower(tx_hash) = lower(?)` before granting access. Validate that `tx.from` matches the signed wallet address of the active user.

---

### F-007
- title: Server automatically launches port scans against visitor IPs
- severity: medium
- category: design
- status: validated
- evidence_ids: [E-007]
- location: app.py:403, threat_intel_osint.py:883-930
- confidence: high
- impact: On client connection (`auto_join`), the backend spawns background threads executing a 20-port TCP scan (`scan_extended_ports`) and TLS cert extraction against the connecting IP address. This causes unauthorized port scanning against carrier gateways, campus routers, and innocent third parties sharing NAT/CGNAT, risking ISP abuse reports or firewall blacklisting.
- remediation: Disable active outbound port scanning on visitor join. Restrict OSINT to passive lookups (WHOIS, Tor list, ASN classification) and gate active port probing strictly to explicit manual admin audit actions.

---

## 4. Attack Paths (Paths)

### P-001
- title: Web-to-Host Cross-Site WebSocket Hijacking Attack Path
- path_type: attack
- start: Remote anonymous visitor browses an external malicious website while connected to AfterClass
- goal: Execute unauthorized moderation commands or exfiltrate private messages
- steps:
  1. action: Attacker hosts a page containing sandboxed iframe — evidence: E-005 — finding: F-004
  2. action: The iframe initiates a WebSocket connection to ws://localhost:8000/ws — evidence: E-005 — finding: F-004
  3. action: Server websocket_endpoint evaluates origin = null and accepts the connection — evidence: E-005 — finding: F-004
  4. action: Attacker script intercepts private room messages and broadcasts spoofed events — evidence: E-005 — finding: F-004
- residual_risks: Even without host auth, private room invites and unencrypted room traffic are intercepted.

---

### P-002
- title: Blockchain Free-Rider Transaction Replay Attack Path
- path_type: attack
- start: Unauthenticated user on client side
- goal: Acquire permanent VIP badge, custom animal handle, and persistent room creation without payment
- steps:
  1. action: Attacker views Sepolia Etherscan for contract 0xc0417440Ec728B7A5953fE1D9a86abd25f57eD38 — evidence: E-006 — finding: F-006
  2. action: Attacker copies mined transaction hash — evidence: E-006 — finding: F-006
  3. action: Attacker sends POST /api/premium/verify_purchase with tx_hash — evidence: E-006 — finding: F-006
  4. action: Backend verifies transaction validity and grants VIP without replay check — evidence: E-006 — finding: F-006
- residual_risks: Revenue loss and unauthorized persistent database room storage.

---

### P-003
- title: Insecure Auto-Update APK Delivery Hijack
- path_type: attack
- start: Network attacker on public campus Wi-Fi / DNS hijack
- goal: Deliver trojanized APK to Android clients upon update prompt
- steps:
  1. action: Android client periodically queries /updates/version.json — evidence: E-002 — finding: F-002
  2. action: Attacker intercepts or spoofs version.json with higher latestVersionCode — evidence: E-002 — finding: F-002
  3. action: Client downloads APK without SHA-256 hash or signature digest verification — evidence: E-002 — finding: F-002
  4. action: Package installer prompt presented to user without pre-download integrity check — evidence: E-002 — finding: F-002
- residual_risks: User may still be warned by OS if signing keystore does not match.

---

## 5. Architectural Strengths & Hardening In Place

1. **Host Zero-Login Isolation**:
   - `is_host_client()` enforces strict checks: requests via Cloudflare (`cf-ray`, `cf-connecting-ip`, `trycloudflare.com`, `afterclass.bond`) are explicitly blocked from localhost auto-authentication.
   - Remote host administration strictly requires the cryptographically secure 256-bit cookie `host_verified` matching `.admin_token`.
2. **Media Pipeline & EXIF Scrubbing**:
   - Uploaded images are re-encoded through Pillow (`ImageOps.exif_transpose`, `img.save`) before being written to `uploads/clean/`, stripping GPS coordinates and camera metadata.
   - Random UUID prefixes (`{timestamp}_{uuid}.ext`) prevent directory traversal attacks on upload.
3. **Database Concurrency & Integrity**:
   - SQLite WAL mode with `PRAGMA synchronous = NORMAL` prevents database corruption during high-throughput concurrent broadcasts.
   - SQL queries across message retrieval and reactions use parameterized inputs (`?`), preventing SQL injection.
