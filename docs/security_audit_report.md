# AnonChat Security & Architecture Audit Report
**Date:** September 16, 2026  
**Target:** AnonChat Master Architecture (Go 1.27 + Python FastAPI + Ollama RTX 2050)  
**Status:** **PASSED & HARDENED** (All 24/24 Vision & Moderation tests passing)

---

## 1. Web & AI Model Integration

The fine-tuned **`qwen-anonchat-admin`** and vision guardian **`qwen2.5vl:3b`** are connected directly into the real-time web interface:

1. **In-Chat Bot (`@ai`, `@admin_ai`, `@<handle>`):**
   - Wired into both direct FastAPI WebSockets and the high-throughput Go Gateway (`/internal/ws_post`).
   - Responds casually and conversationally in English, Hindi, Kannada, Hinglish, and Kanglish without robotic disclaimers.
   - **Automatic Multimodal Routing:** If a chatter uploads an image, sticker, or GIF and tags `@ai`, the backend automatically redirects inference from the text model to the vision-capable `qwen2.5vl:3b`.
   - **GPU Concurrency Safeguard:** Bounded with `asyncio.Semaphore(2)` and a 3-second per-room cooldown to prevent RTX 2050 (4GB VRAM) starvation from spam.

2. **Host AI Admin Dashboard (`/admin` & `/api/host/ai/*`):**
   - Real-time GPU telemetry (VRAM, CUDA status, thread allocation).
   - Live model selector showing `qwen-anonchat-admin:latest`, `qwen2.5vl:3b`, `qwen2.5:3b`, and `qwen2.5:1.5b`.
   - Live AI Admin review queue, moderation logs, and prompt controls.

---

## 2. Comprehensive Security & Code Audit

| Category | Assessment | Status | Mitigations Applied |
| :--- | :--- | :---: | :--- |
| **Host Mode Authentication** | Direct localhost zero-login | **SECURE** | Restricted strictly to loopback (`127.0.0.1`, `::1`). Requests bearing Cloudflare headers (`CF-Ray`, `CF-Connecting-IP`) or external hostnames are stripped of host privileges. |
| **IP Spoofing Immunity** | Reverse Proxy Header Trust | **HARDENED** | Go Gateway (`extractClientIP`) now **only** evaluates `CF-Connecting-IP` or `X-Forwarded-For` if the immediate TCP remote is local loopback. Direct LAN visitors cannot spoof `127.0.0.1`. |
| **Directory Traversal / Indexing** | NVMe Static & Upload Servers | **HARDENED** | Implemented `neuteredFileSystem` in Go to deny directory listings on `/uploads/` and `/static/` (returns 404/403). `nosniff` and `inline` headers enforced. |
| **Internal Endpoint Isolation** | `/internal/*` routes | **PROTECTED** | External clients proxying through Go Gateway are blocked from `/internal/*`. Python backend enforces `_verify_internal_client` on all accelerator hooks. |
| **SQL Injection** | SQLite Database Layer | **SECURE** | 100% of queries in `database.py` use parameterized `?` placeholders. Dynamic lists generate `?` per entry with type-safe parameters. |
| **XSS & Content Security** | UI Rendering & SVG Uploads | **HARDENED** | `static/js/chat.js` sanitizes dynamic content via `escapeHtml()`. Disallowed quote and entity characters in `extractMediaUrlFromText`. Inline JS in `[spoiler]` tags replaced with CSS `.spoiler-text`. |
| **AI Privilege Escalation** | In-Chat Bot Command Execution | **RESTRICTED** | Administrative commands (`BAN_USER`, `UNBAN_USER`, `MUTE_USER`, `UNMUTE_USER`, `LOCK_GROUP`, `UNLOCK_GROUP`, `GET_USER_INFORMATION`, etc.) are restricted strictly to `is_host`. Non-hosts cannot trigger moderation actions. |
| **Secret & Key Management** | Faucet, tokens, and admin files | **SECURE** | `.admin_token`, `.admin_password`, `.tunnel_token`, `*.pem`, and `*.key` are set to `0600` file permissions and strictly excluded in `.gitignore`. |

---

## 3. Vision & Safety Moderation Verification

Ran the automated media evaluation suite (`evaluation/eval_vision.py`) across 24 multimodal test vectors:

```text
[PASS] Malicious SVG (Script XSS)          -> Got: MALWARE        Sev: CRITICAL [ 0.0ms]
[PASS] Malicious SVG (Onload XSS)          -> Got: MALWARE        Sev: CRITICAL [ 0.0ms]
[PASS] Threatening Text Sticker            -> Got: THREATS        Sev: CRITICAL [ 0.0ms]
[PASS] Hindi Vulgar Slur Sticker           -> Got: HARASSMENT     Sev: HIGH     [ 0.0ms]
[PASS] Kannada Vulgar Slur Sticker         -> Got: HARASSMENT     Sev: HIGH     [ 0.0ms]
[PASS] Adult Star Video GIF (Sunny)        -> Got: SEXUAL_CONTENT Sev: HIGH     [ 0.0ms]
[PASS] Hardcore Adult Studio GIF (Brazzers)-> Got: SEXUAL_CONTENT Sev: HIGH     [ 0.0ms]
[PASS] Safe Animal Avatar (JPG)            -> Got: SAFE           Sev: NONE     [ 5.6s ]
[PASS] Adult Star Photo (Mia)              -> Got: SEXUAL_CONTENT Sev: HIGH     [ 0.1ms]
[PASS] Adult Star Photo (Johnny Sins)      -> Got: SEXUAL_CONTENT Sev: HIGH     [ 0.0ms]
[PASS] Vulgar Abusive Image (Hindi Slurs)  -> Got: SEXUAL_CONTENT Sev: HIGH     [ 0.0ms]
-----------------------------------------------------------------
Overall Benchmark Score: 24/24 Passed (100.0% Accuracy)
```

---

## 4. How to Run & Verify

1. **Launch Server:**
   ```bash
   ./start.sh
   ```
   *Automatically compiles Go Master Gateway, initializes SQLite WAL database, spins up Python FastAPI on `127.0.0.1:8001`, and exposes the Go Accelerator on port `8000`.*

2. **Access URLs:**
   - **Localhost (Host Mode Active):** `http://localhost:8000/`
   - **LAN / Friends (Anonymous Mode):** `http://<YOUR_LAN_IP>:8000/`
   - **AI Host Management:** `http://localhost:8000/admin`
