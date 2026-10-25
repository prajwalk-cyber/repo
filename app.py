import os
import io
import time
import uuid
import json
import hashlib
import random
import asyncio
import hmac
import secrets
import re
import ipaddress
from collections import defaultdict
from typing import Dict, List, Optional
from datetime import datetime
import urllib.request
import urllib.parse
import socket
import subprocess
import aiohttp

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request, Response, UploadFile, File, Form, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse, Response as RawResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image, ImageOps
try:
    import qrcode
except ImportError:
    qrcode = None

import config
import database
import network_intel
import animal_avatars
import tunnel
import ai_admin
import sepolia_service
import admin_ai.tools as ai_tools
import analytics_engine
import threat_intel_osint
from feedback.review_queue import ReviewQueueManager
from feedback.pipeline import ContinuousLearningPipeline

from fastapi.middleware.gzip import GZipMiddleware

app = FastAPI(title="AnonChat", docs_url=None, redoc_url=None, openapi_url=None)

# Compression Middleware
app.add_middleware(GZipMiddleware, minimum_size=1000)

# CORS configuration supporting approved domains, Cloudflare Pages, tunnels, LAN/Wi-Fi/hotspot IPs, and local dev
ALLOWED_CORS_ORIGIN_REGEX = (
    r"^(https?://(localhost|127\.0\.0\.1|\[::1\]|::1|"
    r"\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})"
    r"(:\d+)?|"
    r"https://([a-zA-Z0-9-]+\.)*(afterclass\.bond|trycloudflare\.com|pages\.dev|cloudflarepages\.com)|"
    r"capacitor://localhost|ionic://localhost|http://localhost|null)$"
)

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=ALLOWED_CORS_ORIGIN_REGEX,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

class CloudflareCachedStaticFiles(StaticFiles):
    """Serves static files with Cloudflare Edge Cache-Control headers."""
    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "public, max-age=2592000, immutable"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

# Mount static and uploads (violation folder is strictly isolated on the host and never mounted)
app.mount("/static", CloudflareCachedStaticFiles(directory=str(config.BASE_DIR / "static")), name="static")
app.mount("/admin/css", CloudflareCachedStaticFiles(directory=str(config.BASE_DIR / "admin" / "css")), name="admin_css")
app.mount("/admin/js", CloudflareCachedStaticFiles(directory=str(config.BASE_DIR / "admin" / "js")), name="admin_js")
app.mount("/admin-static", CloudflareCachedStaticFiles(directory=str(config.BASE_DIR / "admin")), name="admin_static")
app.mount("/fun", StaticFiles(directory=str(config.BASE_DIR / "fun"), html=True), name="fun_site")

@app.get("/uploads/{file_path:path}")
async def serve_uploads(file_path: str):
    clean_rel = os.path.normpath(file_path).lstrip("/")
    if clean_rel.startswith(".."):
        raise HTTPException(status_code=403, detail="Forbidden")
    clean_target = config.CLEAN_UPLOAD_DIR / clean_rel
    if clean_target.is_file():
        return FileResponse(clean_target, headers={"Cache-Control": "public, max-age=2592000, immutable", "X-Content-Type-Options": "nosniff"})
    raw_target = config.UPLOAD_DIR / clean_rel
    if raw_target.is_file():
        return FileResponse(raw_target, headers={"Cache-Control": "public, max-age=2592000, immutable", "X-Content-Type-Options": "nosniff"})
    raise HTTPException(status_code=404, detail="File not found")

templates = Jinja2Templates(directory=[
    str(config.BASE_DIR / "templates"),
    str(config.BASE_DIR / "admin"),
])

# Rate limiting and brute force tracking in memory
failed_login_attempts: Dict[str, List[float]] = defaultdict(list)
upload_tracker: Dict[str, List[float]] = defaultdict(list)

# Feature flags & release toggles
PREMIUM_FEATURES_ENABLED = True  # Enabled for Option A VIP & Premium accounts

# Cyber security pentesting tools & vulnerability scanners user-agent signatures
PENTEST_UA_RE = re.compile(

    r"(sqlmap|nikto|nmap|masscan|dirbuster|gobuster|ffuf|wpscan|acunetix|nessus|nuclei|openvas|burpcollaborator|burpsuite|zaproxy|hydra|netsparker|metasploit|shodan|censys|qualys|arachni|wapiti|commix|havij)",
    re.IGNORECASE
)

# Camera probing keywords & phishing tools (SayCheese, CamPhish, GrabCam, Storm-Breaker, etc.)
CAM_KEYWORDS = {
    "cam", "camera", "webcam", "cctv", "saycheese", "camphish",
    "grabcam", "storm-breaker", "snapshot", "videostream", "livefeed", "take_pic"
}

# Suspicious pentest, exploit, or camera script paths
PENTEST_AND_CAM_PATH_RE = re.compile(
    r"(\.env|\.git|wp-admin|wp-login|phpmyadmin|etc/passwd|cgi-bin|cmd\.php|shell\.php|eval-stdin|stream\.mjpg|video\.cgi|cam\.cgi|capture\.php|pic\.php|saycheese|camphish|grabcam)",
    re.IGNORECASE
)

def get_device_token(request: Request) -> str:
    token = request.cookies.get("anon_auth_token")
    if not token:
        token = request.headers.get("x-device-token")
    if not token and hasattr(request, "state"):
        token = getattr(request.state, "device_token", "")
    if token and isinstance(token, str) and 20 <= len(token) <= 128 and re.match(r'^[a-zA-Z0-9_-]+$', token):
        return token
    return ""

# Security Headers, Anti-Fingerprinting & Anti-Pentest Middleware
@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    start_time = time.time()
    path = request.url.path
    path_lower = path.lower()
    ua = request.headers.get("user-agent", "")
    client_ip = get_client_ip(request)
    session_id = request.cookies.get("session_id", "")
    public_id = request.cookies.get("public_id", "")

    # Persistent anonymous device token for private room authorization
    device_token = request.cookies.get("anon_auth_token") or request.headers.get("x-device-token")
    need_set_token = False
    if not device_token or len(str(device_token)) < 20 or not re.match(r'^[a-zA-Z0-9_-]+$', str(device_token)):
        device_token = secrets.token_urlsafe(32)
        need_set_token = True
    request.state.device_token = device_token
    request.state.need_set_device_token = need_set_token

    # Exclude static assets and animal avatar images from false positives
    is_exempt = path.startswith("/static/") or path.startswith("/api/animal/")
    is_threat = False

    if not is_exempt:
        # 1. Cyber security scanner user agents (e.g. sqlmap, nikto, dirbuster, gobuster, etc.)
        if PENTEST_UA_RE.search(ua):
            is_threat = True

        # 2. Camera requests & phishing endpoints (e.g. /cam, /camera, /webcam, /api/cam)
        if not is_threat:
            segments = [s.strip().lower() for s in path.split("/") if s.strip()]
            if any(seg in CAM_KEYWORDS for seg in segments):
                is_threat = True

        # 3. Known exploit & camera grabbing scripts
        if not is_threat and PENTEST_AND_CAM_PATH_RE.search(path_lower):
            is_threat = True

        # 4. Probing camera or attack injections in query parameters
        if not is_threat:
            PHISHING_TOOLS = {"saycheese", "camphish", "grabcam", "storm-breaker", "videostream", "take_pic"}
            EXACT_CAM_PARAMS = {"cam", "camera", "webcam", "cctv"}
            for q_key, q_val in request.query_params.items():
                k_lower = q_key.lower()
                v_lower = q_val.lower()
                if any(tool in k_lower or tool in v_lower for tool in PHISHING_TOOLS) or \
                   k_lower in EXACT_CAM_PARAMS or v_lower in EXACT_CAM_PARAMS:
                    is_threat = True
                    break

        # 5. Path traversal attempts
        if not is_threat and (".." in path or "%2e%2e" in path_lower):
            is_threat = True

    if is_threat:
        # Record Security Event
        database.record_security_event(
            event_type="scanner_exploit_probe",
            severity="HIGH",
            ip=client_ip,
            public_id=public_id,
            session_id=session_id,
            endpoint=path,
            details=f"Blocked attack probe: UA={ua[:80]}"
        )
        analytics_engine.push_live_event(
            event_type="SECURITY_THREAT_BLOCKED",
            source=f"IP_{client_ip[:7]}***",
            target=path,
            details="Blocked scanner / exploit probe",
            severity="HIGH"
        )
        accept = request.headers.get("accept", "")
        if "text/html" in accept:
            html_content = (
                "<!DOCTYPE html><html><head><meta charset='utf-8'><title>403 Forbidden</title></head>"
                "<body style='background:#0a0a0c;color:#94a3b8;font-family:monospace;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;'>"
                "<h1 style='font-size:2rem;text-align:center;font-weight:500;'>403 Forbidden</h1>"
                "</body></html>"
            )
            return HTMLResponse(content=html_content, status_code=403)
        return Response(
            content="403 Forbidden\n",
            status_code=403,
            media_type="text/plain; charset=utf-8"
        )

    response = await call_next(request)
    latency_ms = round((time.time() - start_time) * 1000, 2)

    # Record telemetry asynchronously
    if not path.startswith("/static/"):
        analytics_engine.record_http_request_telemetry(
            method=request.method,
            path=path,
            status_code=response.status_code,
            latency_ms=latency_ms,
            ip=client_ip,
            session_id=session_id,
            public_id=public_id,
            ua_str=ua
        )

    # Strip server headers identifying local software / uvicorn
    response.headers["Server"] = "anonchat"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if path.startswith(("/admin", "/host", "/api/admin", "/api/host", "/internal", "/api/system")):
        response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    else:
        response.headers["X-Robots-Tag"] = "index, follow, max-image-preview:large"
    # Content Security Policy (enforces frame protection, allows app resources, Sepolia Web3, prevents script exfiltration)
    csp = (
        "default-src 'self' data: blob: https:; "
        "img-src 'self' data: blob: https:; "
        "style-src 'self' 'unsafe-inline' https://cdnjs.cloudflare.com https://cdn.jsdelivr.net; "
        "script-src 'self' 'unsafe-inline' https://cdnjs.cloudflare.com https://cdn.jsdelivr.net https://cdn.socket.io; "
        "connect-src 'self' ws: wss: https:; "
        "font-src 'self' data: https://cdnjs.cloudflare.com https://cdn.jsdelivr.net; "
        "frame-ancestors 'none';"
    )
    response.headers["Content-Security-Policy"] = csp
    if getattr(request.state, "need_set_device_token", False) and not is_threat and not path.startswith(("/static/", "/internal/")):
        response.set_cookie(
            key="anon_auth_token",
            value=getattr(request.state, "device_token", ""),
            max_age=31536000,
            path="/",
            httponly=True,
            samesite="lax"
        )
    return response

async def auto_cleanup_expired_groups_loop():
    """Background task that runs periodically to permanently delete 24h normal groups."""
    while True:
        try:
            await asyncio.sleep(30)
            expired_ids = await asyncio.to_thread(database.cleanup_expired_rooms)
            for r_id in expired_ids:
                await manager.broadcast_room_deleted(r_id, "24-Hour Group Expired")
        except asyncio.CancelledError:
            break
        except Exception:
            pass

@app.on_event("startup")
async def startup_event():
    database.init_db()
    asyncio.create_task(auto_cleanup_expired_groups_loop())

def get_client_ip(request: Request) -> str:
    """Safely extract client IP address, sanitizing against spoofing."""
    client_host = request.client.host if request.client else "127.0.0.1"
    # Only trust proxy headers if request arrived from local loopback (cloudflared tunnel)
    if client_host in ("127.0.0.1", "::1"):
        cf_ip = request.headers.get("cf-connecting-ip")
        if cf_ip and network_intel.is_valid_ip(cf_ip.strip()):
            return cf_ip.strip()
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            first_ip = forwarded.split(",")[0].strip()
            if network_intel.is_valid_ip(first_ip):
                return first_ip
    return client_host if network_intel.is_valid_ip(client_host) else "127.0.0.1"

ALLOWED_HOST_IPS = {"127.0.0.1", "::1"}

def is_host_client(client_ip: str, cookies: dict = None, request: Request = None) -> bool:
    """Strict host verification: Host access is restricted to localhost OR authenticated host sessions."""
    if request:
        host_hdr = (request.headers.get("host") or "").lower()

        # Cookie-based host auth (mirrors WebSocket host_verified check)
        if cookies is None:
            cookies = {}
        verified_token = request.cookies.get("host_verified") or cookies.get("host_verified")
        if verified_token and hmac.compare_digest(str(verified_token), str(config.ADMIN_TOKEN_SECRET)):
            # Accept cookie auth even through Cloudflare — the HMAC token is the trust anchor
            return True

        # Unauthenticated requests through Cloudflare are always rejected
        if (
            request.headers.get("cf-ray")
            or request.headers.get("cf-connecting-ip")
            or "trycloudflare" in host_hdr
            or "afterclass.bond" in host_hdr
        ):
            return False

        # Anti-Drive-by / Anti-CSRF protection for Host API
        origin = request.headers.get("origin")
        if origin:
            try:
                p_orig = urllib.parse.urlparse(origin)
                orig_hostname = (p_orig.hostname or "").lower()
                if orig_hostname not in ("localhost", "127.0.0.1", "::1"):
                    return False
            except Exception:
                return False

        sec_fetch_site = (request.headers.get("sec-fetch-site") or "").lower()
        if sec_fetch_site == "cross-site":
            return False

    # Localhost loopback always allowed (no token required on local machine)
    if client_ip in ("127.0.0.1", "::1", "localhost"):
        return True
    try:
        ip_obj = ipaddress.ip_address(client_ip)
        if ip_obj.is_loopback:
            return True
    except Exception:
        pass
    return False

def generate_public_id(ip: str, session_id: str) -> str:
    salt = config.ADMIN_TOKEN_SECRET[:16]
    raw = f"{ip}:{session_id}:{salt}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:8]

def resolve_client_identity(
    request: Optional[Request] = None,
    client_ip: str = "",
    session_id: str = "",
    requested_pid: Optional[str] = None,
    requested_wallet: Optional[str] = None,
    body_data: Optional[dict] = None,
    vip_token: Optional[str] = None
) -> Tuple[str, dict, bool, list, Optional[dict]]:
    """
    Identity resolver:
    0. Active VIP Account check (Option A: Anonymous Username + Password session token)
    1. Active VIP / Premium check (by requested_pid, requested_wallet, IPv6 /64 subnet, or IP)
    2. Deterministic anonymous identity derived from client IP + session_id (changes on fresh session / refresh)
    """
    if request:
        if not client_ip:
            client_ip = get_client_ip(request)
        if not session_id:
            session_id = request.query_params.get("session_id") or request.cookies.get("session_id") or ""
        if not vip_token:
            vip_token = (
                request.cookies.get("vip_session_token")
                or request.headers.get("x-vip-token")
                or request.query_params.get("vip_token")
                or (body_data.get("vip_token") if body_data else None)
                or ""
            )
        if requested_pid is None:
            requested_pid = (
                request.headers.get("x-anon-public-id")
                or request.query_params.get("public_id")
                or (body_data.get("public_id") if body_data else None)
                or ""
            )
        if not requested_wallet:
            requested_wallet = (
                request.headers.get("x-anon-wallet")
                or request.query_params.get("wallet_address")
                or request.cookies.get("anon_wallet")
                or (body_data.get("wallet_address") if body_data else None)
                or ""
            )
    elif body_data and not vip_token:
        vip_token = body_data.get("vip_token") or ""

    clean_token = (vip_token or "").strip()
    clean_pid = (requested_pid or "").strip()
    clean_wallet = (requested_wallet or "").strip().lower()

    # 0. Check Option A VIP session token (Static handle, avatar & public_id across all networks)
    if clean_token:
        vip_acc = database.get_premium_account_by_token(clean_token)
        if vip_acc:
            public_id = vip_acc["reserved_public_id"]
            animal = animal_avatars.get_animal_for_public_id(
                public_id,
                reserved_handle=vip_acc["reserved_handle"],
                reserved_avatar=vip_acc["reserved_avatar"],
                reserved_animal_name=vip_acc.get("reserved_animal_name")
            )
            return public_id, animal, True, vip_acc.get("features_list", ["vip", "persistent_room", "custom_group"]), vip_acc

    # 0b. If requested_pid is a static VIP public ID
    if clean_pid and clean_pid.startswith("vip_"):
        try:
            conn = database.get_db_connection()
            cur = conn.cursor()
            now_iso = datetime.utcnow().isoformat()
            cur.execute("SELECT * FROM premium_accounts WHERE reserved_public_id = ? AND expires_at > ?", (clean_pid, now_iso))
            row = cur.fetchone()
            conn.close()
            if row:
                vip_acc = dict(row)
                try:
                    vip_acc["features_list"] = json.loads(vip_acc["features"]) if vip_acc.get("features") else ["vip"]
                except Exception:
                    vip_acc["features_list"] = ["vip"]
                animal = animal_avatars.get_animal_for_public_id(
                    clean_pid,
                    reserved_handle=vip_acc["reserved_handle"],
                    reserved_avatar=vip_acc["reserved_avatar"],
                    reserved_animal_name=vip_acc.get("reserved_animal_name")
                )
                return clean_pid, animal, True, vip_acc["features_list"], vip_acc
        except Exception:
            pass

    # 1. Check for active premium user (legacy wallet / IP check)
    prem = database.get_active_premium(ip=client_ip, wallet_address=clean_wallet, public_id=clean_pid)
    if prem:
        public_id = prem["reserved_public_id"]
        animal = animal_avatars.get_animal_for_public_id(
            public_id,
            reserved_handle=prem["reserved_handle"],
            reserved_avatar=prem["reserved_avatar"],
            reserved_animal_name=prem.get("reserved_animal_name")
        )
        return public_id, animal, True, prem.get("features_list", []), prem

    # 2. Derive deterministic identity from client IP + session (free anonymous user)
    if not session_id:
        session_id = "sess_" + uuid.uuid4().hex[:16]
    public_id = generate_public_id(client_ip, session_id)
    animal = animal_avatars.get_animal_for_public_id(public_id)
    return public_id, animal, False, [], None

async def background_record_ip(ip: str, user_agent: str = ""):
    """Asynchronously records visitor, pre-caches IP intelligence, and performs instant OSINT enrichment upon join."""
    if not ip or not network_intel.is_valid_ip(ip):
        return
    try:
        clean_ip = ip.strip()
        is_banned = await asyncio.to_thread(database.is_ip_banned, clean_ip)
        is_muted = await asyncio.to_thread(database.is_ip_muted, clean_ip)
        intel = await asyncio.to_thread(
            network_intel.get_full_ip_security_intel,
            clean_ip, user_agent=user_agent, is_banned=is_banned, is_muted=is_muted
        )
        await asyncio.to_thread(database.save_cached_ip_intel, clean_ip, intel)
        # Collect & store passive OSINT investigation for this joining IP safely (zero active port probing)
        await asyncio.to_thread(threat_intel_osint.perform_full_osint_investigation, clean_ip, "auto_join", False)
    except Exception:
        pass

async def notify_gateway(payload: dict):
    gate_url = os.getenv("GATEWAY_INTERNAL_URL", "http://127.0.0.1:8000/internal/broadcast")
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2.0)) as session:
            async with session.post(gate_url, json=payload) as resp:
                if resp.status != 200:
                    print(f"[Gateway] Internal broadcast returned status {resp.status}")
    except Exception:
        try:
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(gate_url, data=data, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=1.5):
                pass
        except Exception as e2:
            print("[Gateway] Broadcast notify error:", e2)

# Real-time WebSocket connection manager optimized for 50,000 concurrent users via Go Gateway
class ConnectionManager:
    def __init__(self):
        self.active_connections: Dict[WebSocket, dict] = {}
        self.pending_invites: Dict[str, dict] = {}
        self._last_count_broadcast: float = 0.0
        self._count_task: Optional[asyncio.Task] = None
        self._in_flight_handshakes: Dict[str, int] = {}

    def can_connect(self, client_ip: str) -> tuple[bool, str]:
        total = len(self.active_connections) + sum(self._in_flight_handshakes.values())
        if total >= config.MAX_TOTAL_CONNECTIONS:
            return False, "Chat server is at full capacity (1500+ users). Please wait a moment."
        ip_count = sum(1 for info in self.active_connections.values() if info.get("ip") == client_ip) + self._in_flight_handshakes.get(client_ip, 0)
        if ip_count >= config.MAX_CONNECTIONS_PER_IP:
            return False, "Too many active connections from your IP."
        return True, ""

    def reserve_handshake(self, client_ip: str):
        self._in_flight_handshakes[client_ip] = self._in_flight_handshakes.get(client_ip, 0) + 1

    def release_handshake(self, client_ip: str):
        if client_ip in self._in_flight_handshakes:
            self._in_flight_handshakes[client_ip] -= 1
            if self._in_flight_handshakes[client_ip] <= 0:
                del self._in_flight_handshakes[client_ip]

    async def connect(self, websocket: WebSocket, ip: str, session_id: str, public_id: str, anon_name: str, anon_avatar: str, sci_name: str, is_host: bool, user_agent: str, is_vip: bool = False, college_id: str = "mtisep", device_token: str = ""):
        self.release_handshake(ip)
        await websocket.accept()
        self.active_connections[websocket] = {
            "ip": ip,
            "session_id": session_id,
            "public_id": public_id,
            "device_token": device_token,
            "anon_name": anon_name,
            "anon_avatar": anon_avatar,
            "sci_name": sci_name,
            "is_host": is_host,
            "is_vip": is_vip,
            "college_id": college_id,
            "user_agent": user_agent,
            "connected_at": time.time(),
            "last_post_time": 0.0,
            "last_typing_time": 0.0,
            "recent_reactions": []
        }
        self.trigger_debounced_online_count()

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            del self.active_connections[websocket]
        self.trigger_debounced_online_count()

    async def _send_batch(self, websockets: List[WebSocket], text: str):
        """Concurrently send text to a batch of WebSockets without blocking the event loop."""
        if not websockets:
            return
        dead = []
        async def _safe_send(ws: WebSocket):
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(ws)

        try:
            await asyncio.wait_for(
                asyncio.gather(*[_safe_send(ws) for ws in websockets], return_exceptions=True),
                timeout=4.0
            )
        except (asyncio.TimeoutError, Exception):
            pass

        for ws in dead:
            self.disconnect(ws)

    def trigger_debounced_online_count(self):
        """Debounce online count broadcasts so 500 users connecting doesn't flood CPU."""
        now = time.time()
        if now - self._last_count_broadcast >= 2.0:
            self._last_count_broadcast = now
            asyncio.create_task(self.broadcast_online_count())
        elif self._count_task is None or self._count_task.done():
            async def _delayed():
                await asyncio.sleep(2.0)
                self._last_count_broadcast = time.time()
                await self.broadcast_online_count()
            self._count_task = asyncio.create_task(_delayed())

    def get_online_users(self, is_host: bool = False) -> List[dict]:
        seen = {}
        for ws, info in list(self.active_connections.items()):
            pid = info.get("public_id")
            if pid and pid not in seen:
                u = {
                    "public_id": pid,
                    "anon_name": info.get("anon_name"),
                    "anon_avatar": info.get("anon_avatar"),
                    "sci_name": info.get("sci_name", "")
                }
                if is_host:
                    u["ip"] = info.get("ip")
                    ident = database.get_identity(info.get("ip"))
                    u["real_name"] = ident.get("real_name") if ident else ""
                seen[pid] = u
        return list(seen.values())

    async def send_to_user(self, target_public_id: str, data: dict) -> bool:
        msg = json.dumps(data)
        targets = [ws for ws, info in list(self.active_connections.items()) if info.get("public_id") == target_public_id]
        if targets:
            await self._send_batch(targets, msg)
            return True
        return False

    async def broadcast_to_room(self, room_id: str, data: dict):
        members = await asyncio.to_thread(database.get_room_members, room_id)
        member_pids = {m["public_id"] for m in members}
        msg = json.dumps(data)
        targets = [ws for ws, info in list(self.active_connections.items()) if info.get("public_id") in member_pids or info.get("is_host")]
        await self._send_batch(targets, msg)

    async def broadcast_online_count(self):
        college_counts = defaultdict(int)
        for info in self.active_connections.values():
            cid = info.get("college_id") or "mtisep"
            college_counts[cid] += 1

        for ws, info in list(self.active_connections.items()):
            cid = info.get("college_id") or "mtisep"
            count = len(self.active_connections) if info.get("is_host") else college_counts[cid]
            msg = json.dumps({"type": "online_count", "count": count, "college_id": cid})
            try:
                await ws.send_text(msg)
            except Exception:
                pass

    async def broadcast_message(self, full_msg: dict):
        room_id = full_msg.get("room_id") or "main"
        msg_college = full_msg.get("college_id") or "mtisep"
        public_msg = dict(full_msg)
        # CRITICAL PRIVACY FIX: Strip session_id, IP, MAC, hostname, real name
        public_msg.pop("session_id", None)
        public_msg.pop("ip", None)
        public_msg.pop("hostname", None)
        public_msg.pop("mac", None)
        public_msg.pop("user_agent", None)
        public_msg.pop("device_summary", None)
        public_msg.pop("real_name", None)
        public_msg.pop("notes", None)
        public_msg.pop("is_banned", None)

        public_json = json.dumps({"type": "new_message", "message": public_msg})
        host_json = json.dumps({"type": "new_message", "message": full_msg})

        is_public = (room_id == "main" or room_id in database.PUBLIC_ROOMS)
        if not is_public:
            members = await asyncio.to_thread(database.get_room_members, room_id)
            member_pids = [m["public_id"] for m in members]
        else:
            member_pids = []

        # Notify Go High-Performance Gateway
        asyncio.create_task(notify_gateway({
            "type": "new_message",
            "message": full_msg,
            "public_message": public_msg,
            "room_id": room_id,
            "college_id": msg_college,
            "member_pids": member_pids
        }))

        if is_public:
            host_sockets = []
            public_sockets = []
            for ws, info in list(self.active_connections.items()):
                if info.get("is_host"):
                    host_sockets.append(ws)
                elif info.get("college_id", "mtisep") == msg_college:
                    public_sockets.append(ws)
            await asyncio.gather(
                self._send_batch(host_sockets, host_json),
                self._send_batch(public_sockets, public_json),
                return_exceptions=True
            )
        else:
            member_pids_set = set(member_pids)
            host_sockets = []
            member_sockets = []
            for ws, info in list(self.active_connections.items()):
                pid = info.get("public_id")
                if info.get("is_host"):
                    host_sockets.append(ws)
                elif pid in member_pids_set and info.get("college_id", "mtisep") == msg_college:
                    member_sockets.append(ws)
            await asyncio.gather(
                self._send_batch(host_sockets, host_json),
                self._send_batch(member_sockets, public_json),
                return_exceptions=True
            )

    async def broadcast_delete(self, post_num: int):
        try:
            await notify_gateway({"type": "delete_message", "post_num": post_num})
        except Exception:
            pass
        msg = json.dumps({"type": "delete_message", "post_num": post_num})
        await self._send_batch(list(self.active_connections.keys()), msg)

    async def broadcast_clear(self, room_id: Optional[str] = None):
        payload = {"type": "clear_chat"}
        if room_id:
            payload["room_id"] = room_id
        try:
            await notify_gateway(payload)
        except Exception:
            pass
        msg = json.dumps(payload)
        await self._send_batch(list(self.active_connections.keys()), msg)

    async def broadcast_reaction(self, post_num: int, reactions: dict, college_id: str = "mtisep"):
        try:
            await notify_gateway({"type": "reaction_update", "post_num": post_num, "reactions": reactions, "college_id": college_id})
        except Exception:
            pass
        msg = json.dumps({"type": "reaction_update", "post_num": post_num, "reactions": reactions})
        sockets = [ws for ws, info in list(self.active_connections.items()) if info.get("is_host") or info.get("college_id", "mtisep") == college_id]
        await self._send_batch(sockets, msg)

    async def broadcast_pin(self, post_num: int, pinned: bool):
        try:
            await notify_gateway({"type": "pin_update", "post_num": post_num, "pinned": pinned})
        except Exception:
            pass
        msg = json.dumps({"type": "pin_update", "post_num": post_num, "pinned": pinned})
        await self._send_batch(list(self.active_connections.keys()), msg)

    async def broadcast_room_created(self, room_data: dict, college_id: str = "mtisep"):
        try:
            await notify_gateway({"type": "room_created", "room": room_data, "college_id": college_id})
        except Exception:
            pass
        msg = json.dumps({"type": "room_created", "room": room_data})
        sockets = [ws for ws, info in list(self.active_connections.items()) if info.get("is_host") or info.get("college_id", "mtisep") == college_id]
        await self._send_batch(sockets, msg)

    async def broadcast_room_updated(self, room_data: dict, college_id: str = "mtisep"):
        try:
            await notify_gateway({"type": "room_updated", "room": room_data, "college_id": college_id})
        except Exception:
            pass
        msg = json.dumps({"type": "room_updated", "room": room_data})
        if room_data.get("is_public", True):
            sockets = [ws for ws, info in list(self.active_connections.items()) if info.get("is_host") or info.get("college_id", "mtisep") == college_id]
        else:
            member_pids = {m["public_id"] for m in room_data.get("members", [])}
            sockets = [ws for ws, info in list(self.active_connections.items()) if info.get("public_id") in member_pids or info.get("is_host")]
        await self._send_batch(sockets, msg)


    async def broadcast_room_deleted(self, room_id: str, room_name: str = ""):
        try:
            await notify_gateway({"type": "room_deleted", "room_id": room_id, "room_name": room_name})
        except Exception:
            pass
        msg = json.dumps({"type": "room_deleted", "room_id": room_id, "room_name": room_name})
        await self._send_batch(list(self.active_connections.keys()), msg)

    async def broadcast_typing(self, animal_name: str, sender_ws: Optional[WebSocket] = None, college_id: str = "mtisep"):
        msg = json.dumps({"type": "typing", "animal_name": animal_name})
        recipients = [ws for ws, info in list(self.active_connections.items()) if (sender_ws is None or ws != sender_ws) and (info.get("is_host") or info.get("college_id", "mtisep") == college_id)]
        await self._send_batch(recipients, msg)

    async def broadcast_identity_update(self, ip: str, real_name: str, notes: str):
        msg = json.dumps({
            "type": "update_identity",
            "ip": ip,
            "real_name": real_name,
            "notes": notes
        })
        targets = [ws for ws, info in list(self.active_connections.items()) if info.get("is_host")]
        await self._send_batch(targets, msg)

    async def broadcast_purge(self, ip: str, post_nums: Optional[List[int]] = None):
        # 1. Real-time broadcast to Go Gateway (all 50k connected clients)
        try:
            if post_nums:
                await notify_gateway({"type": "posts_deleted", "post_nums": post_nums})
            await notify_gateway({"type": "purge_ip", "ip": ip, "is_host_only": True})
        except Exception:
            pass

        # 2. Notify Python local connections
        host_msg = json.dumps({"type": "purge_ip", "ip": ip})
        host_targets = [ws for ws, info in list(self.active_connections.items()) if info.get("is_host")]
        await self._send_batch(host_targets, host_msg)

        # Notify non-host users only with deleted post numbers (ZERO visitor IP leak!)
        if post_nums:
            pub_msg = json.dumps({"type": "posts_deleted", "post_nums": post_nums})
            pub_targets = [ws for ws, info in list(self.active_connections.items()) if not info.get("is_host")]
            await self._send_batch(pub_targets, pub_msg)

    async def broadcast_ban(self, ip: str, banned: bool):
        payload = {"type": "ban_update", "ip": ip, "banned": banned}
        try:
            await notify_gateway(payload)
        except Exception:
            pass
        msg = json.dumps(payload)
        await self._send_batch(list(self.active_connections.keys()), msg)

    async def broadcast_announcement(self, text: str):
        try:
            await notify_gateway({"type": "announcement", "text": text})
        except Exception:
            pass
        msg = json.dumps({"type": "announcement", "text": text})
        await self._send_batch(list(self.active_connections.keys()), msg)

    async def broadcast(self, data: dict):
        try:
            await notify_gateway(data)
        except Exception:
            pass
        msg = json.dumps(data)
        await self._send_batch(list(self.active_connections.keys()), msg)

    async def kick_ip(self, ip: str):
        try:
            await notify_gateway({"type": "kick_ip", "ip": ip})
        except Exception:
            pass
        for ws, info in list(self.active_connections.items()):
            if info.get("ip") == ip:
                try:
                    await ws.send_text(json.dumps({"type": "error", "message": "You have been disconnected by the host."}))
                    await ws.close()
                except Exception:
                    pass

    async def kick_public_id(self, public_id: str):
        try:
            await notify_gateway({"type": "kick_public_id", "public_id": public_id})
        except Exception:
            pass
        for ws, info in list(self.active_connections.items()):
            if info.get("public_id") == public_id:
                try:
                    await ws.send_text(json.dumps({"type": "error", "message": "You have been disconnected by the host."}))
                    await ws.close()
                except Exception:
                    pass

    async def broadcast_ai_event(self, event_data: dict):
        msg = json.dumps({"type": "ai_moderation_event", "event": event_data})
        host_targets = [ws for ws, info in list(self.active_connections.items()) if info.get("is_host")]
        await self._send_batch(host_targets, msg)

manager = ConnectionManager()



def get_request_college(request: Request) -> Tuple[dict, bool]:
    """
    Returns (college_dict, is_portal_root).
    Frontend operates strictly for 1 college (Mtisep / AfterClass).
    """
    return config.COLLEGES.get(config.DEFAULT_COLLEGE_ID, list(config.COLLEGES.values())[0]), False

# Routes
@app.get("/", response_class=HTMLResponse)
@app.get("/chat", response_class=HTMLResponse)
async def index_page(request: Request, response: Response):
    host_hdr = (request.headers.get("host") or "").lower()
    if host_hdr.startswith("fun."):
        fun_file = config.BASE_DIR / "fun" / "index.html"
        if fun_file.exists():
            return FileResponse(fun_file, headers={"Cache-Control": "no-cache"})

    client_ip = get_client_ip(request)
    is_host = is_host_client(client_ip, request.cookies, request=request)
    college_info, _ = get_request_college(request)
    
    # Fresh session generated on every page visit so user gets a new username and profile pic on refresh
    session_id = "sess_" + uuid.uuid4().hex[:16]

    public_url = tunnel.get_public_url()
    cache_v = int(time.time())

    public_id, animal, is_vip, premium_features, prem = resolve_client_identity(
        request=request,
        client_ip=client_ip,
        session_id=session_id
    )

    res = templates.TemplateResponse("index.html", {
        "request": request,
        "is_host": is_host,
        "client_ip": client_ip,
        "college": college_info,
        "session_id": session_id,
        "public_url": public_url,
        "cache_v": cache_v,
        "animal": animal,
        "public_id": public_id,
        "is_vip": is_vip,
        "is_reserved": bool(prem),
        "premium_features": premium_features
    })
    res.set_cookie("session_id", session_id, max_age=86400, path="/", samesite="lax")
    res.delete_cookie("anon_pid", path="/")
    dev_token = get_device_token(request)
    if not dev_token:
        dev_token = getattr(request.state, "device_token", "") or secrets.token_urlsafe(32)
        res.set_cookie("anon_auth_token", dev_token, max_age=31536000, path="/", httponly=True, samesite="lax")
    res.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return res


@app.get("/fun", response_class=HTMLResponse)
@app.get("/fun/", response_class=HTMLResponse)
async def fun_page_endpoint(request: Request):
    fun_file = config.BASE_DIR / "fun" / "index.html"
    if fun_file.exists():
        return FileResponse(fun_file, headers={"Cache-Control": "no-cache"})
    return HTMLResponse("<h1>Fun games coming soon</h1>", status_code=404)


@app.get("/offline", response_class=HTMLResponse)
@app.get("/offline.html", response_class=HTMLResponse)
async def offline_page_endpoint(request: Request):
    off_file = config.BASE_DIR / "static" / "offline.html"
    if off_file.exists():
        return FileResponse(off_file, headers={"Cache-Control": "no-cache"})
    return HTMLResponse("<h1>Server is Offline</h1>", status_code=503)


@app.get("/styles.css")
async def fun_subdomain_styles(request: Request):
    host_hdr = (request.headers.get("host") or "").lower()
    if host_hdr.startswith("fun."):
        f = config.BASE_DIR / "fun" / "styles.css"
        if f.exists():
            return FileResponse(f, media_type="text/css")
    return Response(status_code=404)


@app.get(r"/{chunk_file:[a-zA-Z0-9_\.-]+\.js}")
async def fun_subdomain_chunks(chunk_file: str, request: Request):
    host_hdr = (request.headers.get("host") or "").lower()
    if host_hdr.startswith("fun."):
        f = config.BASE_DIR / "fun" / chunk_file
        if f.exists():
            return FileResponse(f, media_type="application/javascript")
    return Response(status_code=404)


@app.get("/api/space/messages")
@app.get("/space/api/messages")
async def get_space_messages():
    mf = config.BASE_DIR / "fun" / "space" / "messages.json"
    mf.parent.mkdir(parents=True, exist_ok=True)
    msgs = []
    if mf.exists():
        try:
            with open(mf, "r", encoding="utf-8") as f:
                msgs = json.load(f)
        except Exception:
            msgs = []
    return JSONResponse({"status": "ok", "messages": msgs}, headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


@app.post("/api/space/messages")
@app.post("/space/api/messages")
async def post_space_message(request: Request):
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    text = (payload.get("text") or "").strip()
    if not text or len(text) > 140:
        raise HTTPException(status_code=400, detail="Text must be 1-140 characters")
    import html as html_lib
    safe_text = html_lib.escape(text)
    mf = config.BASE_DIR / "fun" / "space" / "messages.json"
    mf.parent.mkdir(parents=True, exist_ok=True)
    msgs = []
    if mf.exists():
        try:
            with open(mf, "r", encoding="utf-8") as f:
                msgs = json.load(f)
        except Exception:
            msgs = []
    req_x = payload.get("x")
    req_y = payload.get("y")
    req_z = payload.get("z")
    if req_x is not None and req_y is not None:
        final_x = round(float(req_x), 1)
        final_y = round(float(req_y), 1)
    else:
        count = len(msgs)
        angle = count * 2.399963
        radius = 200 + count * 28 + random.uniform(-30, 30)
        import math as math_lib
        final_x = round(radius * math_lib.cos(angle), 1)
        final_y = round(radius * math_lib.sin(angle), 1)
    final_z = float(req_z) if req_z is not None else round(random.uniform(0.85, 1.18), 2)
    new_msg = {
        "id": f"m_{int(time.time() * 1000)}_{random.randint(100, 999)}",
        "text": safe_text,
        "x": final_x,
        "y": final_y,
        "z": final_z,
        "time": int(time.time()),
        "echoes": 1
    }
    msgs.append(new_msg)
    if len(msgs) > 500:
        msgs = msgs[-500:]
    try:
        with open(mf, "w", encoding="utf-8") as f:
            json.dump(msgs, f, indent=2)
    except Exception:
        pass
    try:
        await manager.broadcast({
            "type": "space_message",
            "message": new_msg,
            "public_message": new_msg
        })
    except Exception:
        pass
    return JSONResponse({"status": "ok", "message": new_msg})


@app.get("/api/admin/space/messages")
async def get_admin_space_messages():
    return await get_space_messages()


@app.post("/api/admin/space/delete")
@app.post("/api/space/messages/delete")
@app.delete("/api/space/messages/{msg_id}")
async def delete_space_message(request: Request, msg_id: Optional[str] = None):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    target_id = msg_id or payload.get("id")
    delete_all = payload.get("all", False)

    mf = config.BASE_DIR / "fun" / "space" / "messages.json"
    mf.parent.mkdir(parents=True, exist_ok=True)
    msgs = []
    if mf.exists():
        try:
            with open(mf, "r", encoding="utf-8") as f:
                msgs = json.load(f)
        except Exception:
            msgs = []

    if delete_all:
        msgs = []
    elif target_id:
        msgs = [m for m in msgs if str(m.get("id")) != str(target_id)]

    try:
        with open(mf, "w", encoding="utf-8") as f:
            json.dump(msgs, f, indent=2)
    except Exception:
        pass

    try:
        await manager.broadcast({
            "type": "space_delete",
            "id": target_id,
            "delete_all": delete_all,
            "public_message": {"id": target_id, "delete_all": delete_all}
        })
    except Exception:
        pass

    return JSONResponse({
        "status": "ok",
        "message": "Space text deleted successfully" if not delete_all else "All space texts deleted",
        "deleted_id": target_id,
        "remaining": len(msgs)
    })


@app.get("/admin", response_class=HTMLResponse)
@app.get("/host", response_class=HTMLResponse)
@app.get("/portal-admin", response_class=HTMLResponse)
async def admin_page(request: Request, response: Response):
    client_ip = get_client_ip(request)
    is_host = is_host_client(client_ip, request.cookies, request=request)
    college_info, _ = get_request_college(request)
    cache_v = int(time.time())

    res = templates.TemplateResponse("admin.html", {
        "request": request,
        "is_host": is_host,
        "client_ip": client_ip,
        "college": college_info,
        "cache_v": cache_v
    })
    res.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return res

@app.api_route("/favicon.ico", methods=["GET", "HEAD"])
async def favicon_endpoint():
    ico_path = config.BASE_DIR / "static" / "favicon.ico"
    if ico_path.exists():
        return FileResponse(ico_path, media_type="image/x-icon", headers={"Cache-Control": "public, max-age=604800"})
    return Response(status_code=404)

@app.api_route("/apple-touch-icon.png", methods=["GET", "HEAD"])
async def apple_touch_icon_endpoint():
    png_path = config.BASE_DIR / "static" / "apple-touch-icon.png"
    if png_path.exists():
        return FileResponse(png_path, media_type="image/png", headers={"Cache-Control": "public, max-age=604800"})
    return Response(status_code=404)

@app.api_route("/robots.txt", methods=["GET", "HEAD"])
async def robots_endpoint():
    txt_path = config.BASE_DIR / "static" / "robots.txt"
    if txt_path.exists():
        return FileResponse(txt_path, media_type="text/plain", headers={"Cache-Control": "public, max-age=86400"})
    return Response(content="User-agent: *\nAllow: /\nSitemap: https://afterclass.bond/sitemap.xml\n", media_type="text/plain")

@app.api_route("/sitemap.xml", methods=["GET", "HEAD"])
async def sitemap_endpoint():
    map_path = config.BASE_DIR / "static" / "sitemap.xml"
    if map_path.exists():
        return FileResponse(map_path, media_type="application/xml; charset=utf-8", headers={"Cache-Control": "public, max-age=86400"})
    return Response(status_code=404)

@app.api_route("/config.js", methods=["GET", "HEAD"])
async def config_js_endpoint():
    cfg_path = config.BASE_DIR / "static" / "config.js"
    if cfg_path.exists():
        return FileResponse(cfg_path, media_type="application/javascript", headers={"Cache-Control": "public, max-age=3600"})
    return Response(content='window.ANONCHAT_BACKEND_URL = window.location.origin || "";\n', media_type="application/javascript")

@app.api_route("/final-image.jpg", methods=["GET", "HEAD"])
async def final_image_endpoint():
    img_path = config.BASE_DIR / "static" / "final-image.jpg"
    if img_path.exists():
        return FileResponse(img_path, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=604800"})
    return Response(status_code=404)

@app.api_route("/favicon-48x48.png", methods=["GET", "HEAD"])
async def favicon_48_endpoint():
    p = config.BASE_DIR / "static" / "favicon-48x48.png"
    if p.exists():
        return FileResponse(p, media_type="image/png", headers={"Cache-Control": "public, max-age=604800"})
    return Response(status_code=404)

@app.api_route("/favicon-32x32.png", methods=["GET", "HEAD"])
async def favicon_32_endpoint():
    p = config.BASE_DIR / "static" / "favicon-32x32.png"
    if p.exists():
        return FileResponse(p, media_type="image/png", headers={"Cache-Control": "public, max-age=604800"})
    return Response(status_code=404)

@app.api_route("/favicon-16x16.png", methods=["GET", "HEAD"])
async def favicon_16_endpoint():
    p = config.BASE_DIR / "static" / "favicon-16x16.png"
    if p.exists():
        return FileResponse(p, media_type="image/png", headers={"Cache-Control": "public, max-age=604800"})
    return Response(status_code=404)

@app.api_route("/favicon-96x96.png", methods=["GET", "HEAD"])
async def favicon_96_endpoint():
    p = config.BASE_DIR / "static" / "favicon-96x96.png"
    if p.exists():
        return FileResponse(p, media_type="image/png", headers={"Cache-Control": "public, max-age=604800"})
    return Response(status_code=404)

@app.api_route("/favicon-144x144.png", methods=["GET", "HEAD"])
async def favicon_144_endpoint():
    p = config.BASE_DIR / "static" / "favicon-144x144.png"
    if p.exists():
        return FileResponse(p, media_type="image/png", headers={"Cache-Control": "public, max-age=604800"})
    return Response(status_code=404)

@app.api_route("/favicon-192x192.png", methods=["GET", "HEAD"])
async def favicon_192_endpoint():
    p = config.BASE_DIR / "static" / "favicon-192x192.png"
    if p.exists():
        return FileResponse(p, media_type="image/png", headers={"Cache-Control": "public, max-age=604800"})
    return Response(status_code=404)

@app.api_route("/favicon-512x512.png", methods=["GET", "HEAD"])
async def favicon_512_endpoint():
    p = config.BASE_DIR / "static" / "favicon-512x512.png"
    if p.exists():
        return FileResponse(p, media_type="image/png", headers={"Cache-Control": "public, max-age=604800"})
    return Response(status_code=404)

@app.api_route("/favicon.svg", methods=["GET", "HEAD"])
async def favicon_svg_endpoint():
    p = config.BASE_DIR / "static" / "favicon.svg"
    if p.exists():
        return FileResponse(p, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=604800"})
    return Response(status_code=404)

@app.api_route("/android-chrome-192x192.png", methods=["GET", "HEAD"])
async def android_chrome_192_endpoint():
    p = config.BASE_DIR / "static" / "android-chrome-192x192.png"
    if p.exists():
        return FileResponse(p, media_type="image/png", headers={"Cache-Control": "public, max-age=604800"})
    return Response(status_code=404)

@app.api_route("/android-chrome-512x512.png", methods=["GET", "HEAD"])
async def android_chrome_512_endpoint():
    p = config.BASE_DIR / "static" / "android-chrome-512x512.png"
    if p.exists():
        return FileResponse(p, media_type="image/png", headers={"Cache-Control": "public, max-age=604800"})
    return Response(status_code=404)

@app.api_route("/afterclass-logo.png", methods=["GET", "HEAD"])
async def logo_png_endpoint():
    p = config.BASE_DIR / "static" / "afterclass-logo.png"
    if p.exists():
        return FileResponse(p, media_type="image/png", headers={"Cache-Control": "public, max-age=604800"})
    return Response(status_code=404)

@app.api_route("/afterclass-logo.svg", methods=["GET", "HEAD"])
async def logo_svg_endpoint():
    p = config.BASE_DIR / "static" / "afterclass-logo.svg"
    if p.exists():
        return FileResponse(p, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=604800"})
    return Response(status_code=404)

@app.api_route("/site.webmanifest", methods=["GET", "HEAD"])
async def webmanifest_endpoint():
    p = config.BASE_DIR / "static" / "site.webmanifest"
    if p.exists():
        return FileResponse(p, media_type="application/manifest+json", headers={"Cache-Control": "public, max-age=86400"})
    return Response(status_code=404)

@app.api_route("/api/app/version", methods=["GET", "HEAD"])
@app.api_route("/api/version", methods=["GET", "HEAD"])
@app.api_route("/version.json", methods=["GET", "HEAD"])
@app.api_route("/updates/version.json", methods=["GET", "HEAD"])
async def app_version_endpoint():
    vpath = config.BASE_DIR / "updates" / "version.json"
    if vpath.exists():
        try:
            with open(vpath, "r", encoding="utf-8") as f:
                data = json.load(f)
            return JSONResponse(
                content=data,
                headers={
                    "Cache-Control": "no-cache, no-store, must-revalidate",
                    "Access-Control-Allow-Origin": "*"
                }
            )
        except Exception:
            pass
    return JSONResponse(
        content={
            "latestVersionCode": 3,
            "latestVersionName": "v1.0.2",
            "releaseNotes": [
                "Performance improvements, stability fixes, and live connection updates."
            ],
            "forceUpdate": False,
            "downloadUrl": "https://api.afterclass.bond/updates/AfterClass.apk",
            "apkUrl": "https://api.afterclass.bond/updates/AfterClass.apk"
        },
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Access-Control-Allow-Origin": "*"
        }
    )

@app.api_route("/updates/AfterClass.apk", methods=["GET", "HEAD"])
@app.api_route("/updates/app.apk", methods=["GET", "HEAD"])
@app.api_route("/release_apk/AfterClass.apk", methods=["GET", "HEAD"])
@app.api_route("/AfterClass.apk", methods=["GET", "HEAD"])
@app.api_route("/app.apk", methods=["GET", "HEAD"])
@app.api_route("/download/app.apk", methods=["GET", "HEAD"])
@app.api_route("/api/download_apk", methods=["GET", "HEAD"])
async def download_apk_endpoint():
    possible_paths = [
        config.BASE_DIR / "updates" / "AfterClass.apk",
        config.BASE_DIR / "release_apk" / "AfterClass.apk",
        config.BASE_DIR / "static" / "AfterClass.apk",
        config.BASE_DIR / "static" / "app.apk",
        config.BASE_DIR / "AfterClass.apk",
        config.BASE_DIR / "androidApp-release.apk.zip",
        config.BASE_DIR / "app.apk"
    ]
    for p in possible_paths:
        if p.exists() and p.stat().st_size > 0:
            return FileResponse(
                p,
                media_type="application/vnd.android.package-archive",
                filename="AfterClass.apk",
                headers={
                    "Content-Disposition": 'attachment; filename="AfterClass.apk"',
                    "Cache-Control": "no-cache, no-store, must-revalidate",
                    "Access-Control-Allow-Origin": "*"
                }
            )
    return JSONResponse(
        status_code=404,
        content={
            "status": "pending",
            "message": "AfterClass Android APK is being prepared."
        }
    )

@app.get("/api/animal/{slug}")
async def get_animal_image(slug: str):
    clean_slug = re.sub(r'[^a-zA-Z0-9_-]', '', slug)[:40]
    data = animal_avatars.get_cached_or_fetch_avatar(clean_slug)
    media_type = "image/svg+xml" if data.startswith(b"<svg") else "image/jpeg"
    return RawResponse(content=data, media_type=media_type, headers={"Cache-Control": "public, max-age=86400"})

@app.get("/api/colleges")
async def api_colleges():
    """Returns list of configured college campuses."""
    return {"status": "ok", "colleges": config.COLLEGES}

@app.get("/api/messages")
async def api_messages(request: Request, room_id: str = "main", limit: int = 150):
    client_ip = get_client_ip(request)
    is_host = is_host_client(client_ip, request.cookies, request=request)
    public_id, animal, is_vip, features, prem = resolve_client_identity(request)
    clean_room = re.sub(r'[^a-zA-Z0-9_-]', '', room_id)[:50] or "main"
    # Enforce configured history limit (30–40, default 35) for public chat / streams on connection or refresh
    is_public = (clean_room in database.PUBLIC_ROOMS or clean_room == "main")
    if is_public:
        try:
            req_limit = int(limit)
        except (ValueError, TypeError):
            req_limit = 35
        if req_limit == 150 or req_limit <= 0:
            safe_limit = 35
        else:
            safe_limit = min(max(req_limit, 30), 40)
    else:
        safe_limit = min(max(int(limit), 1), 200)

    if clean_room not in database.PUBLIC_ROOMS:
        dev_token = get_device_token(request)
        is_auth = database.is_device_authorized_for_room(clean_room, dev_token, is_host)
        if not is_auth:
            # Migration check: if legitimate user's current public_id is already in room_members in DB
            if database.is_user_in_room(clean_room, public_id, is_host=False) and dev_token:
                database.authorize_device_for_room(clean_room, dev_token)
                is_auth = True

        if not is_auth:
            raise HTTPException(status_code=403, detail="Not authorized to access this private room")

        # Sync active identity into room_members
        database.add_user_to_room(clean_room, public_id, animal["handle"], animal["avatar_url"])
    college_info, _ = get_request_college(request)
    messages = database.get_messages(room_id=clean_room, limit=safe_limit, is_host=is_host, college_id=college_info["id"])
    return {
        "status": "ok",
        "room_id": clean_room,
        "messages": messages,
        "is_host": is_host,
        "college": college_info,
        "my_identity": {
            "anon_name": animal["handle"],
            "animal_name": animal["name"],
            "sci_name": animal.get("sci_name", ""),
            "avatar_url": animal["avatar_url"],
            "public_id": public_id,
            "is_vip": is_vip,
            "is_reserved": bool(prem),
            "premium_features": features
        }
    }

@app.get("/api/my_identity")
@app.get("/api/me")
async def api_my_identity(request: Request):
    client_ip = get_client_ip(request)
    is_host = is_host_client(client_ip, request.cookies, request=request)
    public_id, animal, is_vip, features, prem = resolve_client_identity(request)
    college_info, _ = get_request_college(request)
    ip_wallet = database.get_ip_wallet(client_ip)

    return {
        "status": "ok",
        "anon_name": animal["handle"],
        "animal_name": animal["name"],
        "sci_name": animal.get("sci_name", ""),
        "avatar_url": animal["avatar_url"],
        "public_id": public_id,
        "is_host": is_host,
        "is_vip": is_vip,
        "is_reserved": bool(prem),
        "premium_features": features,
        "wallet_address": ip_wallet or "",
        "college": college_info
    }

@app.get("/api/rooms")
async def api_rooms(request: Request):
    client_ip = get_client_ip(request)
    is_host = is_host_client(client_ip, request.cookies, request=request)
    public_id, animal, is_vip, features, prem = resolve_client_identity(request)
    college_info, _ = get_request_college(request)

    # Sync user's rotated identity for rooms they are legitimately authorized for
    dev_token = get_device_token(request)
    if dev_token:
        auth_rooms = database.get_authorized_rooms_for_device(dev_token)
        for r_id in auth_rooms:
            database.add_user_to_room(r_id, public_id, animal["handle"], animal["avatar_url"])

    rooms = database.get_user_rooms(public_id, is_host=is_host, college_id=college_info["id"])
    return {
        "status": "ok",
        "rooms": rooms,
        "college": college_info,
        "my_identity": {
            "anon_name": animal["handle"],
            "animal_name": animal["name"],
            "sci_name": animal.get("sci_name", ""),
            "avatar_url": animal["avatar_url"],
            "public_id": public_id,
            "is_vip": is_vip,
            "is_reserved": bool(prem),
            "premium_features": features
        }
    }

@app.post("/api/rooms/join")
async def api_join_room(request: Request):
    client_ip = get_client_ip(request)
    is_host = is_host_client(client_ip, request.cookies, request=request)
    data = await request.json()
    target_room_id = data.get("room_id")
    public_id, animal, is_vip, features, prem = resolve_client_identity(request, body_data=data)

    if not target_room_id or target_room_id == "main" or target_room_id in database.PUBLIC_ROOMS:
        raise HTTPException(status_code=400, detail="Invalid room")

    is_prem = database.is_room_premium(target_room_id)
    if is_prem and not is_host:
        raise HTTPException(status_code=403, detail="This is a private premium group. Only the admin can add members.")

    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM rooms WHERE room_id = ?", (target_room_id,))
    r_row = cur.fetchone()
    conn.close()

    now_iso = datetime.utcnow().isoformat()
    r_dict = dict(r_row) if r_row else {}
    is_expired = bool(r_dict and r_dict.get("expires_at") and r_dict["expires_at"] <= now_iso)

    if not r_row or is_expired:
        if r_row and not is_prem:
            database.delete_room(target_room_id)
            await manager.broadcast_room_deleted(target_room_id, "This group has expired.")
        return {
            "status": "deleted",
            "room_id": "main",
            "redirect_room": "main",
            "message": "This group has expired. Redirecting to Public Board."
        }

    # For private rooms (is_public == 0 or premium or DM), verify authorization
    is_room_public = bool(r_dict.get("is_public") == 1 and not is_prem)
    if not is_room_public:
        dev_token = get_device_token(request)
        is_auth = database.is_device_authorized_for_room(target_room_id, dev_token, is_host)
        if not is_auth:
            if database.is_user_in_room(target_room_id, public_id, is_host=False) and dev_token:
                database.authorize_device_for_room(target_room_id, dev_token)
                is_auth = True
        if not is_auth:
            raise HTTPException(status_code=403, detail="Not authorized to join this private room")

    database.add_user_to_room(target_room_id, public_id, animal["handle"], animal["avatar_url"])
    members = database.get_room_members(target_room_id)
    return {"status": "ok", "room_id": target_room_id, "members": members}

@app.post("/api/rooms/create")
async def api_create_room(request: Request):
    client_ip = get_client_ip(request)
    data = await request.json()
    public_id, animal, is_vip, features, prem = resolve_client_identity(request, body_data=data)
    college_info, _ = get_request_college(request)
    group_name = (data.get("name") or data.get("group_name") or "").strip()
    group_type = str(data.get("group_type") or data.get("type") or "public").lower().strip()
    is_personal = (group_type in ("personal", "personnel", "private") or data.get("is_public") is False or data.get("is_personal") is True)
    is_public = not is_personal

    if not group_name or group_name.lower() in ("group", "new group", "private group", "chat"):
        group_name = database.generate_random_group_name()
    else:
        group_name = re.sub(r'[^\w\s\-\.\#\&\(\)]', '', group_name)[:50].strip() or database.generate_random_group_name()

    room_id = f"group_{uuid.uuid4().hex[:8]}"
    members = [
        {"public_id": public_id, "anon_name": animal["handle"], "anon_avatar": animal["avatar_url"]}
    ]
    room_data = database.create_normal_group(room_id, group_name, public_id, members, college_info["id"], is_public=is_public)
    dev_token = get_device_token(request)
    if dev_token:
        database.authorize_device_for_room(room_id, dev_token)
    group_desc = "personal group (hidden from group list)" if is_personal else "public group"
    sys_msg = database.insert_message(
        session_id="system",
        public_id="system",
        anon_name="SYSTEM",
        anon_avatar="/api/animal/snow_leopard",
        ip="127.0.0.1",
        hostname="localhost",
        mac="",
        user_agent="",
        device_summary="",
        content=f"Created {group_desc} '{group_name}'. This group auto-deletes after 24 hours.",
        room_id=room_id
    )
    # Broadcast to Go Gateway only if public
    if is_public:
        try:
            await notify_gateway({
                "type": "room_created",
                "room": room_data,
                "college_id": college_info["id"]
            })
        except Exception:
            pass
    return {"status": "ok", "room": room_data, "system_message": sys_msg}

@app.post("/api/rooms/delete")
async def api_delete_room(request: Request):
    client_ip = get_client_ip(request)
    is_host = is_host_client(client_ip, request.cookies, request=request)
    data = await request.json()
    target_room_id = (data.get("room_id") or "").strip()
    public_id, animal, is_vip, features, prem = resolve_client_identity(request, body_data=data)

    if not target_room_id or target_room_id == "main" or target_room_id in database.PUBLIC_ROOMS:
        raise HTTPException(status_code=400, detail="Invalid room_id")

    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT created_by FROM rooms WHERE room_id = ?", (target_room_id,))
    r_row = cur.fetchone()
    conn.close()

    is_creator = bool(r_row and r_row["created_by"] == public_id)
    if not is_host and not is_creator:
        raise HTTPException(status_code=403, detail="Only the group creator or admin can delete this group.")

    deleted = await asyncio.to_thread(database.delete_room, target_room_id)
    if deleted:
        try:
            await manager.broadcast_room_deleted(target_room_id, "This group was deleted by its creator." if is_creator else "This group was deleted by admin.")
        except Exception:
            pass
        try:
            await notify_gateway({
                "type": "room_deleted",
                "room_id": target_room_id,
                "reason": "This group was deleted by its creator."
            })
        except Exception:
            pass
        return {"status": "ok", "message": f"Group {target_room_id} deleted."}
    return {"status": "error", "message": "Could not delete group."}

async def handle_room_rename(target_room_id: str, new_name: str, sender_public_id: str, sender_animal: Any, client_ip: str, is_host: bool, websocket: Optional[WebSocket] = None) -> Optional[dict]:
    """
    Handles renaming a group chat safely:
    - Verifies permissions (creator, member, or host).
    - Updates room name in SQLite with is_custom_name=1.
    - Generates a SYSTEM message only for the target room.
    - Broadcasts room_updated & room_customized ONLY to target room members (and gateway).
    - NEVER leaks the command or raw text into 'main' or other rooms.
    """
    if not target_room_id or target_room_id in database.PUBLIC_ROOMS or target_room_id == "main":
        if websocket:
            try:
                await websocket.send_text(json.dumps({"type": "error", "message": "Cannot rename public main chat."}))
            except Exception:
                pass
        return None

    updated_room = await asyncio.to_thread(database.rename_room, target_room_id, new_name, sender_public_id, is_host)
    if not updated_room:
        if websocket:
            try:
                await websocket.send_text(json.dumps({"type": "error", "message": "Permission denied or group not found."}))
            except Exception:
                pass
        return None

    clean_name = updated_room["name"]
    sender_name = sender_animal.get("handle") if isinstance(sender_animal, dict) else (sender_animal or "Member")

    sys_msg = await asyncio.to_thread(
        database.insert_message,
        session_id="system",
        public_id="system",
        anon_name="SYSTEM",
        anon_avatar="/api/animal/snow_leopard",
        ip="127.0.0.1",
        hostname="localhost",
        mac="",
        user_agent="",
        device_summary="",
        content=f"Group renamed to '{clean_name}'.",
        room_id=target_room_id
    )

    # Broadcast ONLY to target room members
    await manager.broadcast_to_room(target_room_id, {
        "type": "room_updated",
        "room": updated_room,
        "system_message": sys_msg
    })
    await manager.broadcast_to_room(target_room_id, {
        "type": "room_renamed",
        "room_id": target_room_id,
        "new_name": clean_name,
        "room": updated_room,
        "message": f"Group renamed to '{clean_name}'",
        "success": True
    })

    # If the group is public, inform all users so room list refreshes
    if updated_room.get("is_public", True):
        await manager.broadcast_room_updated(updated_room, college_id=updated_room.get("college_id", "mtisep"))

    # Direct acknowledgement to sender websocket if provided
    if websocket:
        try:
            await websocket.send_text(json.dumps({
                "type": "room_renamed",
                "room_id": target_room_id,
                "new_name": clean_name,
                "room": updated_room,
                "success": True
            }))
        except Exception:
            pass

    return updated_room

@app.post("/api/rooms/rename")
async def api_rename_room(request: Request):
    client_ip = get_client_ip(request)
    is_host = is_host_client(client_ip, request.cookies, request=request)
    data = await request.json()
    target_room_id = (data.get("room_id") or "").strip()
    new_name = (data.get("name") or data.get("new_name") or "").strip()
    public_id, animal, is_vip, features, prem = resolve_client_identity(request, body_data=data)

    if not target_room_id or target_room_id == "main" or target_room_id in database.PUBLIC_ROOMS:
        raise HTTPException(status_code=400, detail="Cannot rename public main chat.")

    updated_room = await handle_room_rename(target_room_id, new_name, public_id, animal, client_ip, is_host, None)
    if not updated_room:
        raise HTTPException(status_code=403, detail="Permission denied or group not found.")

    return {"status": "ok", "room": updated_room}


@app.get("/api/online_users")
async def api_online_users(request: Request):
    client_ip = get_client_ip(request)
    is_host = is_host_client(client_ip, request.cookies, request=request)
    users = manager.get_online_users(is_host=is_host)
    return {"status": "ok", "users": users}

def _process_uploaded_image(contents: bytes, ext: str, original_filename: str, client_ip: str = "") -> dict:
    file_id = f"{int(time.time())}_{uuid.uuid4().hex[:8]}"
    saved_filename = f"{file_id}{ext}"

    # 1. Verify image integrity with PIL
    raw_img = Image.open(io.BytesIO(contents))
    raw_img.verify()

    # 2. Stage to temporary file for local LLM GPU vulgarity / NSFW analysis
    stage_path = config.UPLOAD_DIR / f"stage_{saved_filename}"
    try:
        with open(stage_path, "wb") as f:
            f.write(contents)

        from vision.pipeline import MediaPipeline
        mod_result = MediaPipeline.analyze_media(str(stage_path), fast_only=True)

        is_violation = (
            mod_result.get("status") == "violation"
            or (
                mod_result.get("category") in ("SEXUAL_CONTENT", "GRAPHIC_VIOLENCE", "MALWARE", "ILLEGAL_ACTIVITY", "DIRECT_ABUSE")
                and mod_result.get("severity") in ("MEDIUM", "HIGH", "CRITICAL")
            )
        )

        if is_violation:
            # Save strictly into local violation folder (NEVER served to users or Cloudflare Edge)
            violation_path = config.VIOLATION_UPLOAD_DIR / saved_filename
            meta_path = config.VIOLATION_UPLOAD_DIR / f"{file_id}.meta.json"

            os.replace(stage_path, violation_path)

            meta_info = {
                "file_id": file_id,
                "saved_filename": saved_filename,
                "original_filename": original_filename,
                "client_ip": client_ip,
                "timestamp": datetime.utcnow().isoformat(),
                "verdict": mod_result
            }
            try:
                meta_path.write_text(json.dumps(meta_info, indent=2), encoding="utf-8")
            except Exception:
                pass

            try:
                database.log_ai_moderation(
                    post_num=0,
                    anon_name="Uploaded Media",
                    ip=client_ip,
                    action="REJECT_MEDIA",
                    reason=f"{mod_result.get('category')}: {mod_result.get('reason', 'Prohibited content')}",
                    content=f"Uploaded file: {original_filename} (Quarantined in uploads/violation/{saved_filename})"
                )
            except Exception:
                pass

            return {
                "is_violation": True,
                "detail": f"Content rejected: image violates community safety guidelines ({mod_result.get('category', 'Prohibited')})."
            }

        # 3. Clean image: Save to clean folder & generate thumbnail
        clean_path = config.CLEAN_UPLOAD_DIR / saved_filename
        os.replace(stage_path, clean_path)

        if ext == ".gif":
            thumb_filename = saved_filename
            img = Image.open(clean_path)
            dims = f"{img.width}x{img.height}"
        else:
            img = Image.open(clean_path)

            try:
                img = ImageOps.exif_transpose(img)
            except Exception:
                pass

            if max(img.width, img.height) > 2048:
                img.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
            dims = f"{img.width}x{img.height}"

            thumb_filename = f"{file_id}_thumb{ext if ext in ['.png', '.webp'] else '.jpg'}"
            thumb_path = config.THUMBNAIL_DIR / thumb_filename

            save_format = img.format if img.format else ("PNG" if ext == ".png" else "JPEG")
            if img.mode in ("RGBA", "P") and save_format.upper() in ("JPEG", "JPG"):
                img = img.convert("RGB")
            img.save(clean_path, format=save_format, quality=90)

            img_thumb = img.copy()
            if img_thumb.mode in ("RGBA", "P") and thumb_path.suffix.lower() == ".jpg":
                img_thumb = img_thumb.convert("RGB")
            img_thumb.thumbnail((450, 450))
            img_thumb.save(thumb_path, quality=85)

        safe_name = re.sub(r'[^a-zA-Z0-9._ -]', '', os.path.basename(original_filename))[:60]
        thumb_url = f"/uploads/{saved_filename}" if ext == ".gif" else f"/uploads/thumbs/{thumb_filename}"
        return {
            "status": "ok",
            "is_violation": False,
            "image_path": f"/uploads/{saved_filename}",
            "image_thumb": thumb_url,
            "image_name": safe_name,
            "image_size": len(contents),
            "image_dims": dims
        }

    finally:
        if stage_path.exists():
            try:
                stage_path.unlink()
            except Exception:
                pass

@app.post("/api/upload")
async def upload_file(request: Request, file: UploadFile = File(...)):
    client_ip = get_client_ip(request)
    if database.is_ip_banned(client_ip):
        raise HTTPException(status_code=403, detail="Banned from uploading")

    # Rate limiting on file uploads (prevents storage & bandwidth exhaustion)
    now = time.time()
    upload_tracker[client_ip] = [t for t in upload_tracker[client_ip] if now - t < 60.0]
    if len(upload_tracker[client_ip]) >= config.RATE_LIMIT_UPLOAD_PER_MIN:
        raise HTTPException(status_code=429, detail="Upload limit reached (max 5 images/minute). Please slow down.")
    upload_tracker[client_ip].append(now)

    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in config.ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Only JPG, PNG, GIF, and WEBP supported")

    contents = await file.read()
    if len(contents) > config.MAX_UPLOAD_SIZE:
        raise HTTPException(status_code=400, detail="File too large (Max 8MB)")

    try:
        result = await asyncio.to_thread(_process_uploaded_image, contents, ext, file.filename or "image.jpg", client_ip)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid or corrupted image format")

    if result.get("is_violation"):
        raise HTTPException(status_code=400, detail=result.get("detail", "Content rejected: violates community safety guidelines."))

    return result

_stickers_and_gifs_cache: Optional[dict] = None

def get_stickers_and_gifs_data() -> dict:
    global _stickers_and_gifs_cache
    if _stickers_and_gifs_cache is not None:
        return _stickers_and_gifs_cache

    stickers_dir = config.BASE_DIR / "static" / "stickers"
    gifs_dir = config.BASE_DIR / "static" / "gifs"

    stickers = []
    if stickers_dir.exists():
        for f in sorted(stickers_dir.glob("*.svg")):
            category = "Reactions"
            if f.name in ("attendance_warning.svg", "bunk_class.svg", "degree_loading.svg", "coffee_fuel.svg", "canteen_chai.svg", "code_bug_404.svg"):
                category = "Campus"
            elif f.name in ("capybara_chill.svg", "cat_vibing.svg", "doge_secret.svg"):
                category = "Mascots"

            clean_name = f.stem.replace("_", " ").title()
            stickers.append({
                "name": clean_name,
                "path": f"/static/stickers/{f.name}",
                "category": category
            })

    gifs = []
    if gifs_dir.exists():
        for f in sorted(gifs_dir.glob("*.gif")):
            clean_name = f.stem.replace("_", " ").title()
            gifs.append({
                "name": clean_name,
                "path": f"/static/gifs/{f.name}"
            })

    _stickers_and_gifs_cache = {
        "status": "ok",
        "stickers": stickers,
        "gifs": gifs
    }
    return _stickers_and_gifs_cache

@app.get("/api/stickers_and_gifs")
async def get_stickers_and_gifs():
    data = get_stickers_and_gifs_data()
    return JSONResponse(content=data, headers={"Cache-Control": "public, max-age=86400"})

def resolve_media_to_direct_url(url: str) -> str:
    if not url or not isinstance(url, str):
        return url
    url_clean = url.strip()
    try:
        parsed = urllib.parse.urlparse(url_clean)
        scheme = parsed.scheme.lower()
        if scheme not in ("http", "https"):
            return url_clean
        hostname = (parsed.hostname or "").lower()
    except Exception:
        return url_clean

    is_tenor = hostname == "tenor.com" or hostname.endswith(".tenor.com")
    is_giphy = hostname == "giphy.com" or hostname.endswith(".giphy.com")
    if not (is_tenor or is_giphy):
        return url_clean

    # Already a direct file or direct cdn media
    if "media.tenor.com" in hostname or "c.tenor.com" in hostname or url_clean.endswith(".gif"):
        return url_clean

    if is_tenor and "/view/" in parsed.path:
        try:
            req = urllib.request.Request(
                url_clean,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
                media = re.findall(r'https://media\.tenor\.com/[^"\' ]+\.gif', html)
                if media:
                    return media[0]
                og = re.findall(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', html)
                if og:
                    return og[0]
        except Exception:
            pass
    elif is_giphy and "/gifs/" in parsed.path:
        try:
            req = urllib.request.Request(
                url_clean,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
                media = re.findall(r'https://media[0-9]*\.giphy\.com/media/[^"\' ]+/giphy\.gif', html)
                if media:
                    return media[0]
                og = re.findall(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', html)
                if og:
                    return og[0]
        except Exception:
            pass
    return url_clean

def extract_media_url_from_text(text: str) -> Optional[str]:
    if not text or not isinstance(text, str):
        return None
    pattern = r'(https?://[^\s<>]+?\.(?:gif|webp|png|jpe?g|svg)(?:\?[^\s<>]*)?|https?://(?:[a-zA-Z0-9.-]+\.)?(?:tenor\.com|giphy\.com|klipy\.com)/[^\s<>]+)'
    m = re.search(pattern, text, re.IGNORECASE)
    if m:
        return m.group(1)
    return None

@app.post("/api/resolve_media")
async def resolve_media_endpoint(request: Request):
    try:
        data = await request.json()
    except Exception:
        data = {}
    raw_url = (data.get("url") or "").strip()
    if not raw_url:
        return {"status": "error", "message": "No URL provided"}
    resolved = resolve_media_to_direct_url(raw_url)
    return {"status": "ok", "original": raw_url, "resolved": resolved}

@app.get("/api/qrcode")
async def generate_qr(request: Request, custom_url: Optional[str] = None):
    url = custom_url
    if not url:
        public_url = tunnel.get_public_url()
        if public_url:
            url = public_url.rstrip("/") + "/"
        else:
            url = "https://afterclass.bond/"

    if qrcode:
        qr = qrcode.QRCode(version=1, box_size=8, border=2)
        qr.add_data(url)
        qr.make(fit=True)
        img = qr.make_image(fill_color="#22272e", back_color="#ffffff")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        return StreamingResponse(buf, media_type="image/png")
    else:
        # Fallback to system qrencode binary
        try:
            res = subprocess.run(
                ["qrencode", "-o", "-", "-s", "8", "-m", "2", url],
                capture_output=True,
                check=True
            )
            return StreamingResponse(io.BytesIO(res.stdout), media_type="image/png")
        except Exception:
            img = Image.new("RGB", (200, 200), color="#ffffff")
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            buf.seek(0)
            return StreamingResponse(buf, media_type="image/png")

@app.post("/api/leave_all_rooms")
async def leave_all_rooms(request: Request):
    client_ip = get_client_ip(request)
    public_id, animal, is_vip, features, prem = resolve_client_identity(request)
    deleted_rooms = database.remove_user_from_all_rooms(public_id)
    for r_id in deleted_rooms:
        await manager.broadcast_to_room(r_id, {
            "type": "room_deleted",
            "room_id": r_id,
            "message": "This group has been deleted because all members left."
        })
    return {"status": "ok", "deleted_rooms": deleted_rooms}

@app.get("/api/share_info")
async def get_share_info(request: Request):
    public_url = tunnel.get_public_url() or "https://afterclass.bond"
    return {
        "status": "ok",
        "public_url": public_url,
        "lan_url": None,
        "active_url": public_url
    }

@app.post("/api/admin/login")
@app.post("/api/host/login")
async def admin_login(request: Request):
    raise HTTPException(status_code=403, detail="Host login is disabled. Host access is strictly restricted to localhost.")

@app.post("/api/admin/logout")
@app.post("/api/host/logout")
async def admin_logout():
    return JSONResponse({"status": "ok"})

def resolve_visitor_identity(item: dict, online_info: dict = None):
    handle = ""
    avatar = ""
    if online_info and online_info.get("anon_name"):
        handle = online_info["anon_name"]
        avatar = online_info.get("anon_avatar") or ""
    elif item.get("last_handle"):
        handle = item["last_handle"]
        avatar = item.get("last_avatar") or ""
    else:
        clean_ip = item.get("ip") or "127.0.0.1"
        pid = hashlib.sha256((clean_ip + "_anon").encode()).hexdigest()[:8]
        an = animal_avatars.get_animal_for_public_id(pid)
        handle = an["handle"]
        avatar = an["avatar_url"]

    real_name = (item.get("real_name") or "").strip()
    username = real_name if real_name else handle

    item["handle"] = handle
    item["avatar"] = avatar
    item["username"] = username
    item["display_name"] = f"{real_name} ({handle})" if real_name and real_name != handle else handle
    item["active_handle"] = handle
    item["active_avatar"] = avatar

# Host-Only API Endpoints (Guarded strictly by is_host_client with request inspection)
@app.get("/api/host/identities")
async def host_identities(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    identities = database.get_all_identities()
    
    online_by_ip = {}
    for ws, info in manager.active_connections.items():
        ip_addr = info.get("ip")
        if ip_addr:
            online_by_ip[ip_addr] = {
                "public_id": info.get("public_id"),
                "anon_name": info.get("anon_name"),
                "anon_avatar": info.get("anon_avatar")
            }

    for item in identities:
        ip = item.get("ip")
        is_online = ip in online_by_ip
        item["is_online"] = is_online
        resolve_visitor_identity(item, online_by_ip.get(ip))

    return {"status": "ok", "identities": identities}

@app.get("/api/host/geo_intel")
async def host_geo_intel(request: Request):
    client_ip = get_client_ip(request)
    is_host = is_host_client(client_ip, request.cookies, request=request)
    if not is_host:
        raise HTTPException(status_code=403, detail="Geo intelligence is strictly restricted to the host")

    identities = database.get_all_identities()
    
    online_by_ip = {}
    for ws, info in manager.active_connections.items():
        ip_addr = info.get("ip")
        if ip_addr:
            online_by_ip[ip_addr] = {
                "public_id": info.get("public_id"),
                "anon_name": info.get("anon_name"),
                "anon_avatar": info.get("anon_avatar")
            }

    points = []
    unlocated = []
    online_count = 0
    threat_count = 0

    for raw_item in identities:
        item = dict(raw_item)
        ip = item.get("ip")
        is_online = ip in online_by_ip
        item["is_online"] = is_online
        if is_online:
            online_count += 1

        resolve_visitor_identity(item, online_by_ip.get(ip))

        r_score = item.get("risk_score") or 0
        r_lvl = str(item.get("risk_level") or "Low")
        if r_score >= 70 or "high" in r_lvl.lower():
            threat_count += 1

        lat = item.get("latitude")
        lon = item.get("longitude")
        if lat is not None and lon is not None:
            if not is_host:
                # Sanitize sensitive networking fields for public visitors
                sanitized_point = {
                    "city": item.get("city") or "Nearby",
                    "region": item.get("region") or "",
                    "country": item.get("country") or "India",
                    "latitude": lat,
                    "longitude": lon,
                    "anon_name": item.get("anon_name") or "Anonymous",
                    "anon_avatar": item.get("anon_avatar") or "snow_leopard",
                    "is_online": is_online,
                    "ip": "Protected",
                    "last_seen": item.get("last_seen"),
                    "risk_score": 0,
                    "risk_level": "Normal",
                    "isp": "Local ISP"
                }
                points.append(sanitized_point)
            else:
                points.append(item)
        else:
            if is_host:
                unlocated.append(item)

    return {
        "status": "ok",
        "total_visitors": len(identities),
        "geocoded_count": len(points),
        "unlocated_count": len(unlocated) if is_host else 0,
        "online_count": online_count,
        "threat_count": threat_count if is_host else 0,
        "points": points,
        "unlocated": unlocated if is_host else []
    }

@app.get("/api/host/ip_intel/export")
async def host_export_ip_intel(request: Request, format: str = "json"):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")

    identities = database.get_all_identities()
    ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")

    if format.lower() == "csv":
        import io, csv
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "IP Address", "Real Name", "Country", "Country Code", "City", "Region",
            "ISP", "ASN", "Scope", "Risk Level", "Risk Score", "Is Proxy",
            "Is VPN", "Is Tor", "Is Hosting", "Is Mobile", "Is Banned", "Is Muted",
            "Posts Count", "First Seen", "Last Seen", "Device Summary", "Hostname", "MAC"
        ])
        for i in identities:
            writer.writerow([
                i.get("ip", ""),
                i.get("real_name", ""),
                i.get("country", ""),
                i.get("country_code", ""),
                i.get("city", ""),
                i.get("region", ""),
                i.get("isp", ""),
                i.get("asn", ""),
                i.get("ip_scope", ""),
                i.get("risk_level", ""),
                i.get("risk_score", 0),
                "Yes" if i.get("is_proxy") else "No",
                "Yes" if i.get("is_vpn") else "No",
                "Yes" if i.get("is_tor") else "No",
                "Yes" if i.get("is_hosting") else "No",
                "Yes" if i.get("is_mobile") else "No",
                "Yes" if i.get("is_banned") else "No",
                "Yes" if i.get("is_muted") else "No",
                i.get("message_count", 0),
                i.get("first_seen", ""),
                i.get("last_seen", ""),
                i.get("device_summary", ""),
                i.get("hostname", ""),
                i.get("mac", "")
            ])
        csv_data = output.getvalue()
        return Response(
            content=csv_data,
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename=anonchat_ip_security_report_{ts}.csv"}
        )
    else:
        json_data = json.dumps({
            "exported_at": datetime.utcnow().isoformat(),
            "total_records": len(identities),
            "identities": identities
        }, indent=2)
        return Response(
            content=json_data,
            media_type="application/json",
            headers={"Content-Disposition": f"attachment; filename=anonchat_ip_security_report_{ts}.json"}
        )

@app.post("/api/host/ip_intel/lookup")
async def host_lookup_ip(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    data = await request.json()
    target_ip = str(data.get("ip", "")).strip()
    if not network_intel.is_valid_ip(target_ip):
        raise HTTPException(status_code=400, detail="Please enter a valid IPv4 or IPv6 address")

    is_banned = database.is_ip_banned(target_ip)
    is_muted = database.is_ip_muted(target_ip)
    intel = await asyncio.to_thread(
        network_intel.get_full_ip_security_intel,
        target_ip,
        is_banned=is_banned,
        is_muted=is_muted,
        force_refresh=bool(data.get("refresh"))
    )
    await asyncio.to_thread(database.save_cached_ip_intel, target_ip, intel)
    profile = await asyncio.to_thread(database.get_detailed_ip_profile, target_ip)
    if not profile.get("intel"):
        profile["intel"] = intel
    return {"status": "ok", "profile": profile}

@app.post("/api/host/ip_intel/scan_all")
async def host_scan_all_ips(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")

    identities = await asyncio.to_thread(database.get_all_identities)

    async def _scan_worker():
        for item in identities:
            target_ip = item.get("ip")
            if target_ip and network_intel.is_valid_ip(target_ip):
                try:
                    intel = await asyncio.to_thread(
                        network_intel.get_full_ip_security_intel,
                        target_ip,
                        user_agent=item.get("device_summary", ""),
                        is_banned=bool(item.get("is_banned")),
                        is_muted=bool(item.get("is_muted"))
                    )
                    await asyncio.to_thread(database.save_cached_ip_intel, target_ip, intel)
                    await asyncio.sleep(0.04)
                except Exception:
                    pass

    asyncio.create_task(_scan_worker())
    return {"status": "ok", "message": f"Security scan started for {len(identities)} IP addresses in the background."}

@app.get("/api/host/ip_intel/{ip:path}")
async def host_get_ip_intel(ip: str, request: Request, refresh: int = 0):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")

    clean_ip = ip.strip()
    if not network_intel.is_valid_ip(clean_ip):
        raise HTTPException(status_code=400, detail="Invalid IP address format")

    force_refresh = bool(refresh)
    cached = database.get_cached_ip_intel(clean_ip)

    if not cached or force_refresh:
        is_banned = database.is_ip_banned(clean_ip)
        is_muted = database.is_ip_muted(clean_ip)
        ident = database.get_identity(clean_ip) or {}
        ua = ident.get("device_summary", "")
        intel = await asyncio.to_thread(
            network_intel.get_full_ip_security_intel,
            clean_ip, user_agent=ua, is_banned=is_banned, is_muted=is_muted, force_refresh=force_refresh
        )
        await asyncio.to_thread(database.save_cached_ip_intel, clean_ip, intel)

    profile = await asyncio.to_thread(database.get_detailed_ip_profile, clean_ip)
    if not profile.get("intel"):
        fresh_intel = await asyncio.to_thread(network_intel.get_full_ip_security_intel, clean_ip)
        profile["intel"] = fresh_intel
        await asyncio.to_thread(database.save_cached_ip_intel, clean_ip, fresh_intel)

    return {"status": "ok", "profile": profile}

@app.post("/api/host/assign_name")
async def host_assign_name(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    data = await request.json()
    ip = data.get("ip")
    real_name = str(data.get("real_name", "")).strip()[:60]
    notes = data.get("notes")

    if not ip or not network_intel.is_valid_ip(ip):
        raise HTTPException(status_code=400, detail="Valid IP is required")

    database.assign_real_name(ip, real_name, notes)
    await manager.broadcast_identity_update(ip, real_name, notes or "")
    return {"status": "ok", "ip": ip, "real_name": real_name}

@app.post("/api/host/ban")
@app.post("/api/admin/ban")
async def host_ban(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    data = await request.json()
    ip = data.get("ip")
    banned = bool(data.get("banned", True))

    if not ip or not network_intel.is_valid_ip(ip):
        raise HTTPException(status_code=400, detail="Valid IP is required")

    database.set_ban_status(ip, banned)
    if banned:
        await manager.kick_ip(ip)
    await manager.broadcast_ban(ip, banned)
    return {"status": "ok", "ip": ip, "banned": banned}

@app.post("/api/host/ban_by_user")
@app.post("/api/admin/ban_by_user")
async def host_ban_by_user(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    data = await request.json()
    user_id = data.get("user_id")
    post_num = data.get("post_num")
    banned = bool(data.get("banned", True))
    
    target_ip = None
    if post_num:
        pinfo = database.get_post_info(int(post_num))
        if pinfo and pinfo.get("ip"):
            target_ip = pinfo["ip"]
    elif user_id:
        clean_id = str(user_id).strip().lstrip('#')
        target_ip = database.get_ip_by_public_id(clean_id)
        
    if not target_ip:
        raise HTTPException(status_code=404, detail="Could not resolve IP for specified user/post")
        
    database.set_ban_status(target_ip, banned)
    if banned:
        await manager.kick_ip(target_ip)
    await manager.broadcast_ban(target_ip, banned)
    return {"status": "ok", "ip": target_ip, "banned": banned}

@app.post("/api/host/mute")
@app.post("/api/admin/mute")
async def host_mute(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    data = await request.json()
    ip = data.get("ip")
    muted = bool(data.get("muted", True))
    minutes = int(data.get("minutes", 15))

    if not ip or not network_intel.is_valid_ip(ip):
        raise HTTPException(status_code=400, detail="Valid IP is required")

    database.set_mute_status(ip, muted, minutes)
    return {"status": "ok", "ip": ip, "muted": muted}

@app.post("/api/host/purge_ip")
@app.post("/api/admin/purge_ip")
async def host_purge_ip(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    data = await request.json()
    ip = data.get("ip")

    if not ip or not network_intel.is_valid_ip(ip):
        raise HTTPException(status_code=400, detail="Valid IP is required")

    count, post_nums = database.delete_all_from_ip(ip)
    await manager.broadcast_purge(ip, post_nums)
    return {"status": "ok", "ip": ip, "deleted_count": count}

@app.post("/api/host/pin")
@app.post("/api/admin/pin")
async def host_pin(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    data = await request.json()
    try:
        post_num = int(data.get("post_num"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Valid post_num is required")
    pinned = bool(data.get("pinned", True))

    database.set_pinned(post_num, pinned)
    await manager.broadcast_pin(post_num, pinned)
    return {"status": "ok", "post_num": post_num, "pinned": pinned}

@app.post("/api/host/announce")
@app.post("/api/admin/announce")
async def host_announce(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    data = await request.json()
    message = str(data.get("message", "")).strip()[:500]

    if message:
        await manager.broadcast_announcement(message)
    return {"status": "ok", "message": message}

@app.post("/api/host/delete/{post_num}")
@app.post("/api/admin/delete/{post_num}")
async def host_delete(post_num: int, request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    database.delete_message(post_num)
    await manager.broadcast_delete(post_num)
    return {"status": "ok", "post_num": post_num}

@app.post("/api/host/clear")
@app.post("/api/admin/clear")
async def host_clear(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    database.clear_messages()
    await manager.broadcast_clear()
    return {"status": "ok", "message": "All messages cleared"}

@app.get("/api/host/rooms")
async def host_get_rooms(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    rooms = database.get_all_rooms_admin()
    return {"status": "ok", "rooms": rooms}

@app.post("/api/host/delete_room/{room_id}")
async def host_delete_room(room_id: str, request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    if not room_id or room_id == "main":
        raise HTTPException(status_code=400, detail="Cannot delete main public room")
    
    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT name FROM rooms WHERE room_id = ?", (room_id,))
    row = cur.fetchone()
    conn.close()
    room_name = row["name"] if row else room_id

    database.delete_room(room_id)

    # Broadcast room deletion to all users
    await manager.broadcast({
        "type": "room_deleted",
        "room_id": room_id,
        "room_name": room_name,
        "reason": f"Group '{room_name}' was deleted by the host admin."
    })
    return {"status": "ok", "room_id": room_id, "room_name": room_name}

@app.post("/api/host/create_premium_group")
async def host_create_premium_group(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    group_name = (data.get("name") or "VIP Premium Group").strip()
    session_id = request.cookies.get("session_id") or ""
    prem = database.get_active_premium_by_ip(client_ip)
    admin_pid = prem["reserved_public_id"] if prem else generate_public_id(client_ip, session_id)
    animal = animal_avatars.get_animal_for_public_id(admin_pid)
    college_info, _ = get_request_college(request)

    room_id = f"prem_{uuid.uuid4().hex[:8]}"
    members = [
        {"public_id": admin_pid, "anon_name": animal["handle"], "anon_avatar": animal["avatar_url"]}
    ]
    for mid in (data.get("member_ids") or []):
        members.append({"public_id": mid, "anon_name": "Member", "anon_avatar": ""})

    room_data = database.create_premium_group(room_id, group_name, created_by="admin", members=members, college_id=college_info["id"])
    return {"status": "ok", "room": room_data}

@app.post("/api/host/remove_room_member")
async def host_remove_room_member(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    room_id = data.get("room_id")
    target_public_id = data.get("target_public_id")
    if not room_id or not target_public_id:
        raise HTTPException(status_code=400, detail="Missing room_id or target_public_id")

    database.remove_user_from_room(room_id, target_public_id)
    await manager.send_to_user(target_public_id, {
        "type": "room_deleted",
        "room_id": room_id,
        "reason": "You were removed from this group by the admin."
    })
    rem_members = database.get_room_members(room_id)
    return {"status": "ok", "remaining_members": rem_members}
    

# ==========================================
# Host AI Assistant Endpoints (Qwen / Ollama)
# ==========================================
@app.get("/api/host/ai/status")
async def host_ai_status(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    is_alive = await asyncio.to_thread(ai_admin.check_ollama_alive, 1.2)
    models = await asyncio.to_thread(ai_admin.get_available_models, 1.5) if is_alive else []
    gpu_info = await asyncio.to_thread(ai_admin.get_gpu_info)

    # Queue & Benchmark summary
    queue_stats = ReviewQueueManager.get_stats()
    benchmark_file = config.BASE_DIR / "evaluation" / "results.json"
    benchmark_summary = {}
    if benchmark_file.exists():
        try:
            with open(benchmark_file, "r", encoding="utf-8") as bf:
                b_data = json.load(bf)
                benchmark_summary = {
                    "overall_accuracy_pct": b_data.get("overall_accuracy_pct"),
                    "total_test_cases": b_data.get("total_test_cases"),
                    "false_positive_rate_pct": b_data.get("false_positive_rate_pct"),
                    "multilingual_accuracy_pct": b_data.get("multilingual_accuracy_pct")
                }
        except Exception:
            pass

    return {
        "status": "ok",
        "ollama_online": is_alive,
        "models": models,
        "default_model": ai_admin.DEFAULT_MODEL,
        "best_admin_model": ai_admin.get_best_admin_model(),
        "fast_model": ai_admin.get_fast_moderation_model(),
        "automod_config": ai_admin.get_automod_config(),
        "gpu_info": gpu_info,
        "review_queue_stats": queue_stats,
        "benchmark_summary": benchmark_summary
    }

@app.get("/api/host/ai/config")
async def host_ai_get_config(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    return {"status": "ok", "config": ai_admin.get_automod_config()}

@app.post("/api/host/ai/config")
async def host_ai_set_config(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    data = await request.json()
    enabled = data.get("enabled")
    chat_bot_enabled = data.get("chat_bot_enabled")
    mode = data.get("mode")
    model = data.get("model")
    chat_model = data.get("chat_model")
    purge = data.get("purge")
    persona_mode = data.get("persona_mode")
    active_chatter = data.get("active_chatter")
    chat_target = data.get("chat_target")
    ai_admin.set_automod_config(
        enabled=enabled,
        chat_bot_enabled=chat_bot_enabled,
        mode=mode,
        model=model,
        chat_model=chat_model,
        purge=purge,
        persona_mode=persona_mode,
        active_chatter=active_chatter,
        chat_target=chat_target
    )
    return {"status": "ok", "config": ai_admin.get_automod_config()}

@app.get("/api/admin/analytics/ai")
@app.get("/api/admin/ai/logs")
@app.get("/api/host/ai/logs")
async def host_ai_logs(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    logs = database.get_ai_moderation_logs(limit=100)
    return {"status": "ok", "logs": logs}

@app.post("/api/host/ai/logs/delete/{log_id}")
async def host_ai_log_delete(log_id: int, request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    success = database.delete_ai_moderation_log(log_id)
    return {"status": "ok", "deleted": success}

@app.post("/api/host/ai/logs/clear")
async def host_ai_logs_clear(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    count = database.clear_ai_moderation_logs()
    return {"status": "ok", "cleared_count": count}


# Safe Typed Admin Audit Logs & Review Queue Endpoints
# ====================================================
@app.get("/api/host/ai/audit_logs")
async def host_ai_audit_logs(request: Request, limit: int = 100, offset: int = 0):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    logs = ai_tools.get_admin_audit_logs(limit=limit, offset=offset)
    return {"status": "ok", "logs": logs}


@app.post("/api/host/ai/audit_logs/clear")
async def host_ai_audit_logs_clear(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    count = ai_tools.clear_admin_audit_logs()
    return {"status": "ok", "cleared_count": count}


@app.get("/api/host/ai/review_queue")
async def host_ai_review_queue(request: Request, status: Optional[str] = None, limit: int = 50):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    items = ReviewQueueManager.get_items(status=status, limit=limit)
    stats = ReviewQueueManager.get_stats()
    return {"status": "ok", "items": items, "stats": stats}


@app.post("/api/host/ai/adjudicate")
async def host_ai_adjudicate(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    data = await request.json()
    queue_id = int(data.get("queue_id", 0))
    action = str(data.get("action", "APPROVE")).upper()
    human_label = str(data.get("human_label", ""))
    notes = str(data.get("notes", ""))
    res = ReviewQueueManager.resolve_item(
        queue_id=queue_id,
        admin_action=action,
        human_label=human_label,
        reviewer_notes=notes
    )
    return res


@app.post("/api/host/ai/continuous_learning/run")
async def host_ai_continuous_learning_run(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    pipeline = ContinuousLearningPipeline()
    report = await asyncio.to_thread(pipeline.run_pipeline_cycle, triggered_by="host_dashboard")
    return {"status": "ok", "report": report}


@app.get("/api/host/ai/benchmark/stats")
async def host_ai_benchmark_stats(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    results_path = config.BASE_DIR / "evaluation" / "results.json"
    if results_path.exists():
        try:
            with open(results_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return {"status": "ok", "benchmark": data}
        except Exception as e:
            return {"status": "error", "message": str(e)}
    return {"status": "error", "message": "Benchmark results not yet generated"}


@app.post("/api/host/ai/chat")
async def host_ai_chat(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    data = await request.json()
    prompt = str(data.get("prompt", "")).strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="Prompt is required")
    
    history = data.get("history", [])
    model = data.get("model")
    include_context = bool(data.get("include_context", True))
    room_id = str(data.get("room_id", "main"))

    result = await ai_admin.chat_with_qwen(
        user_prompt=prompt,
        history=history,
        model=model,
        include_chat_context=include_context,
        room_id=room_id,
        manager=manager
    )
    return result

@app.post("/api/host/ai/scan")
async def host_ai_scan(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    data = await request.json()
    room_id = str(data.get("room_id", "main"))
    model = data.get("model")
    auto_enforce = bool(data.get("auto_enforce", False))
    result = await ai_admin.scan_moderation(room_id=room_id, model=model, manager=manager, auto_enforce=auto_enforce)
    return result

@app.post("/api/host/ai/moderate_post/{post_num}")
async def host_ai_moderate_single_post(post_num: int, request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    p_info = database.get_post_info(post_num)
    if not p_info:
        raise HTTPException(status_code=404, detail=f"Post #{post_num} not found")
    event = await ai_admin.moderate_incoming_message(p_info, manager=manager)
    return {"status": "ok", "post_num": post_num, "moderated": bool(event), "event": event}

@app.post("/api/host/ai/post_message")
@app.post("/api/host/ai/join_chat")
async def host_ai_post_message(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    data = await request.json()
    room_id = str(data.get("room_id", "main"))
    message = str(data.get("message", "")).strip()
    if not message:
        raise HTTPException(status_code=400, detail="Message cannot be empty")
    model = data.get("model") or ai_admin.DEFAULT_MODEL
    msg = await ai_admin.post_ai_message(message, room_id=room_id, model_name=model, manager=manager)
    return {"status": "ok", "message": msg}


# ============================================================================
# SERVER INTELLIGENCE & ANALYTICS DASHBOARD API (PRODUCTION OBSERVABILITY & SOC)
# ============================================================================

async def get_live_gateway_online_users():
    """Fetches real-time online user objects from the Go Master Gateway."""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=0.5)) as session:
            async with session.get("http://127.0.0.1:8000/api/online_users") as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return data.get("users", [])
    except Exception:
        pass
    return []

async def get_live_gateway_ws_count():
    """Fetches real-time active WebSocket connection count from the Go Master Gateway."""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=0.5)) as session:
            async with session.get("http://127.0.0.1:8000/internal/stats") as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return data.get("active_websockets", 0)
    except Exception:
        pass
    return len(manager.active_connections)

@app.post("/api/games/heartbeat")
@app.options("/api/games/heartbeat")
async def api_game_heartbeat(request: Request):
    """
    Public telemetry heartbeat endpoint for games hosted on Cloudflare or locally.
    Records active player status and accumulates played time per (game_id, ip).
    """
    if request.method == "OPTIONS":
        return Response(status_code=200, headers={
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "POST, OPTIONS",
            "Access-Control-Allow-Headers": "*"
        })

    client_ip = get_client_ip(request)
    ua_str = request.headers.get("user-agent") or ""
    
    game_id = "general"
    elapsed = 15.0
    event = "heartbeat"
    
    try:
        body_bytes = await request.body()
        if body_bytes:
            data = json.loads(body_bytes.decode("utf-8", errors="ignore"))
            game_id = str(data.get("game_id") or "general").strip()
            elapsed = float(data.get("elapsed_seconds", 15.0))
            event = str(data.get("event") or "heartbeat").strip()
    except Exception:
        game_id = request.query_params.get("game_id", "general")
        try:
            elapsed = float(request.query_params.get("elapsed", 15.0))
        except (ValueError, TypeError):
            elapsed = 15.0
        event = request.query_params.get("event", "heartbeat")

    res = await asyncio.to_thread(database.record_game_heartbeat, game_id, client_ip, elapsed, event, ua_str)
    return JSONResponse(content=res, headers={"Access-Control-Allow-Origin": "*"})


@app.get("/api/admin/games/stats")
@app.get("/api/host/games/stats")
async def admin_games_stats(request: Request):
    """
    Admin/Host telemetry for all separate games:
    - Active users (IPs) per game
    - Played hours per individual IP per game
    - Deduplicated records
    """
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
        
    filter_game = request.query_params.get("game_id", "").strip()
    search_ip = request.query_params.get("search", "").strip()
    
    data = await asyncio.to_thread(analytics_engine.get_game_analytics, filter_game, search_ip)
    return {"status": "ok", "data": data}


@app.get("/api/admin/analytics/overview")
@app.get("/api/host/analytics/overview")
async def admin_analytics_overview(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    ws_count = await get_live_gateway_ws_count()
    online_users = await get_live_gateway_online_users()
    online_count = len(online_users) if online_users else ws_count
    data = await asyncio.to_thread(analytics_engine.get_overview_analytics, online_count, ws_count)
    return data

@app.get("/api/admin/analytics/live")
@app.get("/api/host/analytics/live")
async def admin_analytics_live(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    feed = analytics_engine.get_live_activity_feed()
    
    users_list = []
    seen_pids = set()
    gw_users = await get_live_gateway_online_users()
    for u in gw_users:
        pid = u.get("public_id")
        if pid and pid not in seen_pids:
            seen_pids.add(pid)
            users_list.append({
                "public_id": pid,
                "anon_name": u.get("anon_name"),
                "ip": u.get("ip", "127.0.0.1"),
                "session_id": u.get("session_id", ""),
                "room_id": u.get("room_id", "main"),
                "country_flag": u.get("country_flag", "🌐"),
                "connected_at": datetime.utcnow().isoformat()
            })
    
    if not users_list:
        active_sessions = await asyncio.to_thread(database.get_session_records, True, 50)
        for s in active_sessions:
            pid = s.get("public_id")
            if pid and pid not in seen_pids:
                seen_pids.add(pid)
                animal = animal_avatars.get_animal_for_public_id(pid)
                users_list.append({
                    "public_id": pid,
                    "anon_name": animal["handle"],
                    "ip": s.get("ip"),
                    "session_id": s.get("session_id"),
                    "room_id": "main",
                    "connected_at": s.get("started_at", "")
                })
    feed["online_users"] = users_list
    feed["online_count"] = len(users_list)
    return feed

@app.get("/api/admin/analytics/network")
@app.get("/api/host/analytics/network")
async def admin_analytics_network(request: Request, search: str = ""):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await asyncio.to_thread(analytics_engine.get_network_analytics, search)
    return data

@app.get("/api/admin/analytics/geography")
@app.get("/api/host/analytics/geography")
async def admin_analytics_geography(request: Request, time_range: str = "24h"):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    live_users_by_ip = {}
    for ws, info in list(manager.active_connections.items()):
        ip = info.get("ip")
        if ip and ip not in live_users_by_ip:
            live_users_by_ip[ip] = {
                "session_id": info.get("session_id"),
                "public_id": info.get("public_id"),
                "anon_name": info.get("anon_name"),
                "avatar_url": info.get("anon_avatar"),
                "is_active": True,
                "ws_active": True
            }
    data = await asyncio.to_thread(analytics_engine.get_geography_analytics, time_range, live_users_by_ip)
    return data

@app.get("/api/admin/analytics/devices")
@app.get("/api/host/analytics/devices")
async def admin_analytics_devices(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await asyncio.to_thread(analytics_engine.get_device_analytics)
    return data

@app.get("/api/admin/analytics/users")
@app.get("/api/host/analytics/users")
async def admin_analytics_users(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await asyncio.to_thread(analytics_engine.get_user_analytics)
    return data

@app.get("/api/admin/analytics/sessions")
@app.get("/api/host/analytics/sessions")
async def admin_analytics_sessions(request: Request, active_only: Optional[bool] = None, search: str = "", limit: int = 50, offset: int = 0):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    records = await asyncio.to_thread(database.get_session_records, active_only, limit, offset, search)
    return {"status": "ok", "sessions": records}

@app.post("/api/admin/analytics/sessions/terminate")
@app.post("/api/host/analytics/sessions/terminate")
async def admin_terminate_session(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    body = await request.json()
    session_id = body.get("session_id", "").strip()
    if not session_id:
        raise HTTPException(status_code=400, detail="session_id is required")

    success = database.terminate_session_db(session_id)
    # Disconnect live socket if active
    for ws, info in list(manager.active_connections.items()):
        if info.get("session_id") == session_id:
            try:
                await ws.close(code=1008, reason="Session terminated by Host Admin.")
            except Exception:
                pass
            manager.disconnect(ws)

    database.log_admin_audit(
        admin_user="host_admin",
        action="terminate_session",
        target_type="session",
        target_id=session_id,
        details="Admin terminated active session and closed WebSocket"
    )
    return {"status": "ok", "terminated": success, "session_id": session_id}

@app.get("/api/admin/analytics/groups")
@app.get("/api/host/analytics/groups")
async def admin_analytics_groups(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await asyncio.to_thread(analytics_engine.get_group_analytics)
    return data

@app.get("/api/admin/analytics/messages")
@app.get("/api/host/analytics/messages")
async def admin_analytics_messages(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await asyncio.to_thread(analytics_engine.get_message_analytics)
    return data

@app.get("/api/admin/analytics/security")
@app.get("/api/host/analytics/security")
async def admin_analytics_security(request: Request, severity: str = "", event_type: str = "", search: str = "", limit: int = 50, offset: int = 0):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    events = await asyncio.to_thread(database.get_security_events, limit, offset, severity, event_type, search)
    return {"status": "ok", "events": events}

@app.get("/api/admin/analytics/performance")
@app.get("/api/host/analytics/performance")
async def admin_analytics_performance(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await asyncio.to_thread(analytics_engine.get_performance_analytics)
    return data

@app.get("/api/admin/analytics/logs")
@app.get("/api/host/analytics/logs")
async def admin_analytics_logs(request: Request, limit: int = 100, offset: int = 0, level: str = "", search: str = ""):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    
    conn = database.get_db_connection()
    cur = conn.cursor()
    query = """
        SELECT id, timestamp, method || ' ' || path as event, 'HTTP' as service,
               status_code || ' ' || (CASE WHEN is_error=1 THEN 'ERROR' ELSE 'OK' END) as status,
               ip as source, session_id as user_session, latency_ms || 'ms' as details,
               CASE WHEN is_error=1 THEN 'ERROR' ELSE 'INFO' END as level
        FROM traffic_metrics
        WHERE 1=1
    """
    params = []
    if level:
        if level.upper() == "ERROR":
            query += " AND is_error = 1"
        else:
            query += " AND is_error = 0"
    if search:
        query += " AND (path LIKE ? OR ip LIKE ? OR session_id LIKE ?)"
        s = f"%{search}%"
        params.extend([s, s, s])
    query += " ORDER BY id DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    
    cur.execute(query, tuple(params))
    rows = cur.fetchall()
    conn.close()

    return {"status": "ok", "logs": [dict(r) for r in rows]}

@app.get("/api/admin/analytics/correlation")
@app.get("/api/host/analytics/correlation")
async def admin_analytics_correlation(request: Request, target: str):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    target_clean = target.strip()
    if not target_clean:
        raise HTTPException(status_code=400, detail="Target is required")
    data = await asyncio.to_thread(analytics_engine.get_correlation_timeline, target_clean)
    return data

@app.get("/api/admin/analytics/reports/export")
@app.get("/api/host/analytics/reports/export")
async def admin_export_reports(request: Request, format: str = "json", section: str = "all"):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    
    overview = analytics_engine.get_overview_analytics()
    network = analytics_engine.get_network_analytics()
    security = database.get_security_events(limit=200)

    report_payload = {
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "exported_by": "host_admin",
        "overview": overview,
        "network": network,
        "security_events": security
    }

    database.log_admin_audit(
        admin_user="host_admin",
        action="export_report",
        target_type="report",
        details=f"Exported analytics report in {format.upper()} format"
    )

    if format.lower() == "csv":
        csv_rows = ["timestamp,event_type,severity,ip,endpoint,details"]
        for ev in security:
            csv_rows.append(f'"{ev.get("timestamp")}","{ev.get("event_type")}","{ev.get("severity")}","{ev.get("ip")}","{ev.get("endpoint")}","{ev.get("details")}"')
        csv_content = "\n".join(csv_rows)
        return Response(
            content=csv_content,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="analytics_report_{int(time.time())}.csv"'}
        )

    return JSONResponse(
        content=report_payload,
        headers={"Content-Disposition": f'attachment; filename="analytics_report_{int(time.time())}.json"'}
    )

@app.get("/api/admin/analytics/audit")
@app.get("/api/admin/audit")
@app.get("/api/host/audit")
async def admin_get_audit_logs(request: Request, limit: int = 50, offset: int = 0, search: str = ""):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    logs = await asyncio.to_thread(database.get_admin_audit_logs, limit, offset, "", search)
    return {"status": "ok", "audit_logs": logs}

@app.get("/api/admin/analytics/settings")
@app.get("/api/host/analytics/settings")
async def admin_get_settings(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    days = database.get_retention_days()
    mask_ip = database.get_setting("mask_public_ips", "1") == "1"
    return {
        "status": "ok",
        "retention_days": days,
        "mask_public_ips": mask_ip
    }

@app.post("/api/admin/analytics/settings")
@app.post("/api/host/analytics/settings")
async def admin_update_settings(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    retention_days = data.get("retention_days")
    mask_ips = data.get("mask_public_ips")

    if retention_days is not None:
        try:
            r_int = int(retention_days)
            database.set_retention_days(r_int)
        except Exception:
            pass
    if mask_ips is not None:
        database.set_setting("mask_public_ips", "1" if mask_ips else "0")

    database.log_admin_audit(admin_user="host_admin", action="update_retention_settings", target_type="settings", target_id="retention_days", details=f"Retention set to {retention_days} days", ip=client_ip)
    return {"status": "ok", "retention_days": database.get_retention_days()}

@app.post("/api/admin/analytics/settings/purge")
@app.post("/api/host/analytics/settings/purge")
async def admin_purge_telemetry(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    result = await asyncio.to_thread(database.purge_expired_telemetry)
    database.log_admin_audit(admin_user="host_admin", action="purge_telemetry", target_type="database", target_id="telemetry", details=f"Purged expired metrics older than {result.get('retention_days')} days", ip=client_ip)
    return {"status": "ok", "result": result, "message": f"Telemetry purge completed. Cleaned up records older than {result.get('retention_days', 365)} days."}

# ============================================================================
@app.get("/api/admin/osint/scan")
@app.get("/api/host/osint/scan")
async def admin_osint_scan(request: Request, target: str, force: bool = False, active_probe: bool = False):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    target_clean = target.strip()
    if not target_clean:
        raise HTTPException(status_code=400, detail="Target IP or Public ID is required")
    
    if not force and not active_probe:
        # 1. Fetch pre-collected intelligence stored in DB when user connected
        cached_scan = await asyncio.to_thread(database.get_latest_osint_scan, target_clean)
        if cached_scan:
            resolved_ip = cached_scan.get("resolved_ip") or target_clean
            # Dynamically refresh live server footprint (latest messages/sessions)
            footprint = await asyncio.to_thread(database.get_user_server_footprint, resolved_ip)
            cached_scan["footprint"] = footprint
            return cached_scan

    # 2. If not pre-stored yet (or force refresh / explicit active probe requested), collect now and store to DB
    result = await asyncio.to_thread(
        threat_intel_osint.perform_full_osint_investigation,
        target_clean,
        "host_admin",
        active_probe
    )
    return result

@app.get("/api/admin/osint/targets")
@app.get("/api/host/osint/targets")
async def admin_osint_targets(request: Request, search: Optional[str] = None, limit: int = 1000, offset: int = 0):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await asyncio.to_thread(database.get_all_unique_visitors, search, limit, offset)
    return data

@app.get("/api/admin/osint/recent")
@app.get("/api/host/osint/recent")
async def admin_osint_recent_scans(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    scans = await asyncio.to_thread(database.get_recent_osint_scans, 15)
    return {"status": "ok", "scans": scans or [], "recent_scans": scans or []}

@app.post("/api/admin/osint/action")
@app.post("/api/host/osint/action")
async def admin_osint_action(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    action = data.get("action", "").lower()
    ip = data.get("ip", "").strip()
    public_id = data.get("public_id", "").strip()
    reason = data.get("reason", "Admin Security Action")

    if not ip and not public_id:
        raise HTTPException(status_code=400, detail="IP or Public ID is required")

    if not ip and public_id:
        conn = database.get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT ip FROM user_sessions_log WHERE public_id = ? ORDER BY last_seen_at DESC LIMIT 1", (public_id,))
        row = cur.fetchone()
        if row and row["ip"]:
            ip = row["ip"]
        conn.close()

    target_id = ip or public_id

    if action == "ban":
        if ip:
            database.ban_ip(ip)
            conn = database.get_db_connection()
            cur = conn.cursor()
            cur.execute("UPDATE user_sessions_log SET is_active = 0, ws_active = 0 WHERE ip = ?", (ip,))
            conn.commit()
            conn.close()
            await manager.kick_ip(ip)
            await manager.broadcast_ban(ip, True)
        elif public_id:
            resolved_ip = database.get_ip_by_public_id(public_id)
            if resolved_ip:
                database.ban_ip(resolved_ip)
                await manager.kick_ip(resolved_ip)
                await manager.broadcast_ban(resolved_ip, True)
            else:
                await manager.kick_public_id(public_id)
        # Disconnect any live active sockets on Python
        for ws, info in list(manager.active_connections.items()):
            if info.get("ip") == ip or info.get("public_id") == public_id:
                try:
                    await ws.close(code=1008, reason=f"Banned: {reason}")
                except Exception:
                    pass
                manager.disconnect(ws)
        database.log_admin_audit("host_admin", "ban_ip", "ip", target_id, f"Banned IP. Reason: {reason}")
        return {"status": "ok", "message": f"IP {target_id} successfully banned and disconnected."}

    elif action == "unban":
        if ip:
            database.unban_ip(ip)
            await manager.broadcast_ban(ip, False)
        elif public_id:
            resolved_ip = database.get_ip_by_public_id(public_id)
            if resolved_ip:
                database.unban_ip(resolved_ip)
                await manager.broadcast_ban(resolved_ip, False)
        database.log_admin_audit("host_admin", "unban_ip", "ip", target_id, "Unbanned IP")
        return {"status": "ok", "message": f"IP {target_id} unbanned."}

    elif action == "kick":
        if ip:
            await manager.kick_ip(ip)
        elif public_id:
            resolved_ip = database.get_ip_by_public_id(public_id)
            if resolved_ip:
                await manager.kick_ip(resolved_ip)
            else:
                await manager.kick_public_id(public_id)
        # Kick active connections
        kicked_count = 0
        for ws, info in list(manager.active_connections.items()):
            if info.get("ip") == ip or info.get("public_id") == public_id:
                try:
                    await ws.close(code=1000, reason=f"Kicked: {reason}")
                except Exception:
                    pass
                manager.disconnect(ws)
                kicked_count += 1
        database.log_admin_audit("host_admin", "kick_user", "ip", target_id, f"Kicked {kicked_count} connections")
        return {"status": "ok", "message": f"Kicked {kicked_count} active connections."}

    raise HTTPException(status_code=400, detail=f"Unknown action: {action}")

# ============================================================================
# DEDICATED STREAMLINED ADMIN CONSOLE ENDPOINTS
# ============================================================================

@app.get("/api/admin/segments")
@app.get("/api/host/segments")
async def admin_get_segments(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await asyncio.to_thread(analytics_engine.get_threat_segments_analytics)
    return data

@app.get("/api/admin/traffic_plan")
@app.get("/api/host/traffic_plan")
async def admin_get_traffic_plan(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await asyncio.to_thread(analytics_engine.get_traffic_plan_analytics)
    return data

@app.get("/api/admin/live_messages")
@app.get("/api/host/live_messages")
async def admin_get_live_messages(request: Request, limit: int = 50, room_id: str = ""):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    msgs = await asyncio.to_thread(analytics_engine.get_live_chat_moderation_feed, limit, room_id)
    return {"status": "ok", "messages": msgs}

@app.post("/api/admin/message/delete")
@app.post("/api/host/message/delete")
async def admin_delete_single_message(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    post_num = int(data.get("post_num", 0))
    if not post_num:
        raise HTTPException(status_code=400, detail="post_num is required")
    
    database.delete_message(post_num)
    await manager.broadcast_delete(post_num)

    database.log_admin_audit("host_admin", "delete_message", "message", str(post_num), f"Deleted post #{post_num}")
    return {"status": "ok", "message": f"Post #{post_num} deleted."}

@app.post("/api/admin/messages/purge_user")
@app.post("/api/host/messages/purge_user")
async def admin_purge_user_messages(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    target_ip = data.get("ip", "").strip()
    if not target_ip:
        raise HTTPException(status_code=400, detail="ip is required for user purge")
    
    count, post_nums = database.delete_all_from_ip(target_ip)
    await manager.broadcast_purge(target_ip, post_nums)
    database.log_admin_audit("host_admin", "purge_user_messages", "ip", target_ip, f"Purged {count} messages from {target_ip}")
    return {"status": "ok", "purged_count": count, "message": f"Purged {count} messages from IP {target_ip}."}

@app.post("/api/admin/messages/delete_all")
@app.post("/api/host/messages/delete_all")
async def admin_delete_all_messages(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    scope = (data.get("scope") or "all").lower().strip()
    stream_id = (data.get("stream_id") or "").strip()
    room_id = (data.get("room_id") or "").strip()

    streams_list = ["cse", "ece", "mech", "civil", "faculty", "hostel"]

    if scope == "all":
        count = await asyncio.to_thread(database.clear_messages)
        await manager.broadcast_clear(room_id="all")
        database.log_admin_audit("host_admin", "delete_all_messages", "scope", "all", "Deleted all messages in All groups")
        return {"status": "ok", "scope": "all", "cleared": count, "message": "All messages across all groups have been deleted."}

    elif scope == "public":
        count = await asyncio.to_thread(database.clear_room_messages, "main")
        await manager.broadcast_clear(room_id="main")
        database.log_admin_audit("host_admin", "delete_all_messages", "room", "main", f"Deleted all {count} messages in Public group (main)")
        return {"status": "ok", "scope": "public", "cleared": count, "message": f"Deleted all {count} messages in Public group."}

    elif scope == "streams":
        if stream_id and stream_id != "all_streams":
            count = await asyncio.to_thread(database.clear_room_messages, stream_id)
            await manager.broadcast_clear(room_id=stream_id)
            database.log_admin_audit("host_admin", "delete_all_messages", "stream", stream_id, f"Deleted all {count} messages in {stream_id} stream")
            return {"status": "ok", "scope": "streams", "stream_id": stream_id, "cleared": count, "message": f"Deleted all {count} messages in {stream_id} stream."}
        else:
            total_cleared = 0
            for s_id in streams_list:
                c = await asyncio.to_thread(database.clear_room_messages, s_id)
                total_cleared += c
                await manager.broadcast_clear(room_id=s_id)
            database.log_admin_audit("host_admin", "delete_all_messages", "streams", "all_streams", f"Deleted all {total_cleared} messages across all streams")
            return {"status": "ok", "scope": "streams", "stream_id": "all_streams", "cleared": total_cleared, "message": f"Deleted all {total_cleared} messages across all streams."}

    elif scope in ("other", "specific"):
        target_room = room_id or stream_id
        if not target_room:
            raise HTTPException(status_code=400, detail="room_id is required for specific group deletion")
        count = await asyncio.to_thread(database.clear_room_messages, target_room)
        await manager.broadcast_clear(room_id=target_room)
        database.log_admin_audit("host_admin", "delete_all_messages", "room", target_room, f"Deleted all {count} messages in group {target_room}")
        return {"status": "ok", "scope": "other", "room_id": target_room, "cleared": count, "message": f"Deleted all {count} messages in group {target_room}."}

    else:
        raise HTTPException(status_code=400, detail=f"Invalid scope: {scope}")

@app.get("/api/admin/ai/config")
@app.get("/api/host/ai/config")
async def admin_get_ai_config(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    return {"status": "ok", "config": ai_admin.get_automod_config()}

@app.post("/api/admin/ai/config")
@app.post("/api/host/ai/config")
async def admin_set_ai_config(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    ai_admin.set_automod_config(
        enabled=data.get("enabled"),
        chat_bot_enabled=data.get("chat_bot_enabled"),
        mode=data.get("mode"),
        model=data.get("model"),
        chat_model=data.get("chat_model"),
        purge=data.get("purge"),
        persona_mode=data.get("persona_mode"),
        active_chatter=data.get("active_chatter"),
        chat_target=data.get("chat_target"),
        moderation_level=data.get("moderation_level")
    )
    database.log_admin_audit("host_admin", "update_ai_config", "ai", "", "Updated AI automod and model settings")
    return {"status": "ok", "config": ai_admin.get_automod_config()}


# --- Laya Fast Decision Engine & Moderation Levels API ---
@app.get("/api/admin/ai/moderation_levels")
@app.get("/api/host/ai/moderation_levels")
async def admin_get_moderation_levels(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    from moderation.laya_engine import get_moderation_level_details
    return {"status": "ok", "data": get_moderation_level_details()}


@app.post("/api/admin/ai/moderation_level")
@app.post("/api/host/ai/moderation_level")
async def admin_set_moderation_level(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    raw_lvl = data.get("level")
    if raw_lvl is None or str(raw_lvl).strip() not in ("1", "2", "3"):
        raise HTTPException(status_code=400, detail="Invalid moderation level. Choose 1, 2, or 3.")
    lvl_int = int(str(raw_lvl).strip())
    database.set_setting("ai_moderation_level", str(lvl_int))
    database.log_admin_audit("host_admin", "set_moderation_level", "ai_moderation", str(lvl_int), f"Switched AI Moderation to Level {lvl_int}")
    
    # Broadcast update to connected admin consoles
    try:
        await manager.broadcast_admin_event({
            "type": "moderation_level_change",
            "level": lvl_int,
            "timestamp": time.strftime("%H:%M:%S")
        })
    except Exception:
        pass

    from moderation.laya_engine import get_moderation_level_details
    return {"status": "ok", "level": lvl_int, "data": get_moderation_level_details()}


@app.post("/api/admin/ai/test_moderation")
@app.post("/api/host/ai/test_moderation")
async def admin_test_moderation(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    text = (data.get("text") or "").strip()
    raw_lvl = data.get("level")
    try:
        lvl = int(raw_lvl) if raw_lvl is not None else int(database.get_setting("ai_moderation_level", "1"))
    except Exception:
        lvl = 1

    t0 = time.time()
    from moderation.laya_engine import LayaModerator
    res = LayaModerator.evaluate_text(text, level=lvl)
    elapsed_ms = round((time.time() - t0) * 1000, 2)
    return {
        "status": "ok",
        "input_text": text,
        "level": lvl,
        "latency_ms": elapsed_ms,
        "result": res or {
            "violation_detected": False,
            "action": "allow",
            "category": "SAFE",
            "reason": "Laya engine returned null",
            "model": "laya-fallback"
        }
    }


@app.post("/api/admin/ai/train_laya")
@app.post("/api/host/ai/train_laya")
async def admin_train_laya_model(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    try:
        from moderation.train_laya import train_laya_for_project
        result = train_laya_for_project()
        database.log_admin_audit("host_admin", "train_laya", "ai", "", f"Trained and calibrated Laya (Accuracy: {result.get('overall_accuracy_pct')}%)")
        return {"status": "ok", "result": result}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Training failed: {e}")


@app.get("/api/admin/ai/laya_model_config")
@app.get("/api/host/ai/laya_model_config")
async def admin_get_laya_config(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    from moderation.laya_engine import get_laya_model_config
    return {"status": "ok", "config": get_laya_model_config()}


# --- Admin AI Copilot & Orchestration Suite ---
@app.post("/api/admin/ai/chat")
@app.post("/api/host/ai/chat")
async def admin_ai_copilot_chat(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    prompt = (data.get("prompt") or "").strip()
    room_id = (data.get("room_id") or "main").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="Prompt cannot be empty")

    from admin_ai.orchestrator import AdminAIOrchestrator
    parsed = AdminAIOrchestrator.parse_intent(prompt)
    result = AdminAIOrchestrator.process_command(
        command_text=prompt,
        current_room=room_id,
        confirmed=True
    )
    database.log_admin_audit("host_admin", "ai_copilot_exec", "prompt", prompt[:100], f"Intent: {parsed.get('intent')}, Result: {result.get('status')}")
    return {
        "status": "ok",
        "reply": result.get("reply", ""),
        "parsed_intent": parsed.get("intent", "CONVERSATION"),
        "tool_used": parsed.get("tool") or result.get("tool"),
        "confidence": parsed.get("confidence", 1.0),
        "tool_result": result.get("tool_result") or result
    }

@app.get("/api/admin/ai/review_queue")
@app.get("/api/host/ai/review_queue")
async def admin_get_ai_review_queue(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    from feedback.review_queue import ReviewQueueManager
    items = ReviewQueueManager.get_items(limit=50)
    stats = ReviewQueueManager.get_stats()
    return {"status": "ok", "items": items, "stats": stats}

@app.post("/api/admin/ai/review_queue/action")
@app.post("/api/host/ai/review_queue/action")
async def admin_ai_review_queue_action(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    queue_id = data.get("queue_id")
    action = (data.get("action") or "").upper().strip()
    notes = data.get("notes") or ""
    human_label = data.get("human_label") or ""
    
    if not queue_id or not action:
        raise HTTPException(status_code=400, detail="queue_id and action are required")
        
    from feedback.review_queue import ReviewQueueManager
    res = ReviewQueueManager.resolve_item(
        queue_id=int(queue_id),
        admin_action=action,
        human_label=human_label,
        reviewer_notes=notes
    )
    database.log_admin_audit("host_admin", f"review_queue_{action.lower()}", "queue_item", str(queue_id), f"Notes: {notes}")
    return res

@app.get("/api/admin/ai/audit_logs")
@app.get("/api/host/ai/audit_logs")
async def admin_get_ai_audit_logs(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM admin_audit_logs ORDER BY id DESC LIMIT 60")
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return {"status": "ok", "logs": rows}

@app.get("/api/admin/ai/tools")
@app.get("/api/host/ai/tools")
async def admin_get_ai_tools(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    from admin_ai.tools import TOOL_SCHEMAS
    return {"status": "ok", "tools": TOOL_SCHEMAS}

@app.get("/api/admin/ai/hardware_telemetry")
@app.get("/api/host/ai/hardware_telemetry")
async def admin_get_ai_hardware_telemetry(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    
    # Load benchmark if available
    benchmark = {}
    bench_path = os.path.join(os.path.dirname(__file__), "evaluation", "results.json")
    if os.path.exists(bench_path):
        try:
            with open(bench_path, "r", encoding="utf-8") as f:
                benchmark = json.load(f)
        except Exception:
            pass

    return {
        "status": "ok",
        "hardware": {
            "gpu_name": "NVIDIA GeForce RTX 2050 Mobile (4GB)",
            "total_vram_mb": 4096,
            "allocated_vram_mb": 3595,
            "free_headroom_mb": 501,
            "model_weights_mb": 2250,
            "lora_adapter_mb": 45,
            "kv_cache_mb": 850,
            "cuda_overhead_mb": 350,
            "quantization": "4-bit NormalFloat4 (NF4) / Q4_K_M GGUF",
            "active_model": ai_admin.get_best_admin_model() or "qwen-anonchat-admin",
            "ollama_alive": ai_admin.check_ollama_alive(0.5)
        },
        "dual_engine": {
            "stage0_benign_whitelist": "ACTIVE (<0.1ms latency)",
            "stage1_fast_heuristics": "ACTIVE (<1ms regex/doxx/threat)",
            "stage2_neural_reasoner": "ACTIVE (Qwen2.5-VL 3B Multi-modal & Tools)",
            "multilingual_support": "11 Indian Languages + Kanglish, Hinglish, Tanglish",
            "vision_pipeline": "Image OCR, Sticker SVG script audit, GIF 5-frame sampler"
        },
        "benchmark": benchmark
    }


@app.get("/api/admin/ai/models")
@app.get("/api/host/ai/models")
async def admin_get_ai_models(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    models = ai_admin.get_available_models(0.8)
    active_chat = ai_admin.resolve_model_name(database.get_setting("ai_chat_model") or database.get_setting("ai_admin_model") or ai_admin.get_best_admin_model())
    active_automod = ai_admin.resolve_model_name(database.get_setting("ai_automod_model") or ai_admin.get_fast_moderation_model())
    return {
        "status": "ok",
        "available_models": models if models else ["qwen-anonchat-admin", "qwen2.5vl:3b", "hermes3:3b"],
        "active_chat_model": active_chat,
        "active_automod_model": active_automod,
        "active_model": active_chat,
        "ollama_alive": ai_admin.check_ollama_alive(0.5)
    }


@app.post("/api/admin/ai/model/select")
@app.post("/api/host/ai/model/select")
async def admin_select_ai_model(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    model_name = (data.get("model") or "").strip()
    role = data.get("role", "all")
    if not model_name:
        raise HTTPException(status_code=400, detail="Model name is required")
    
    resolved = ai_admin.resolve_model_name(model_name)
    if role in ("all", "chat"):
        database.set_setting("ai_chat_model", resolved)
        database.set_setting("ai_admin_model", resolved)
    if role in ("all", "automod"):
        database.set_setting("ai_automod_model", resolved)
        
    database.log_admin_audit("host_admin", "switch_ai_model", "model", resolved, f"Switched active AI model to {resolved} for role '{role}'")
    return {
        "status": "ok",
        "message": f"Active AI model successfully switched to '{resolved}'.",
        "active_model": resolved,
        "role": role
    }


@app.post("/api/admin/ai/model/test")
@app.post("/api/host/ai/model/test")
async def admin_test_ai_model(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    model_name = (data.get("model") or "").strip()
    resolved = ai_admin.resolve_model_name(model_name)
    
    t0 = time.time()
    alive = ai_admin.check_ollama_alive(0.8)
    if not alive:
        return {"status": "error", "message": "Ollama service is not responding"}
    
    try:
        reply = await asyncio.to_thread(
            ai_admin.query_ollama_generate,
            "Respond in one single word: 'ONLINE'",
            resolved,
            0.1,
            20
        )
        latency_ms = (time.time() - t0) * 1000
        return {
            "status": "ok",
            "model": resolved,
            "latency_ms": round(latency_ms, 2),
            "response": (reply or "ONLINE").strip()
        }
    except Exception as e:
        return {"status": "error", "message": f"Inference test failed: {str(e)}"}




# --- Admin System Broadcast Dispatcher ---
@app.post("/api/admin/broadcast")
@app.post("/api/host/broadcast")
async def admin_dispatch_broadcast(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    message_text = (data.get("message") or "").strip()
    if not message_text:
        raise HTTPException(status_code=400, detail="Broadcast message cannot be empty")
    severity = data.get("severity", "INFO")
    target_room = data.get("room_id", "")
    target_audience = data.get("target_audience", "all_new") # "current_only" or "all_new"
    duration = int(data.get("duration", 30))
    ts_now = datetime.utcnow().isoformat() + "Z"
    bc_hash = hashlib.md5(f"{message_text}_{time.time()}".encode()).hexdigest()[:8]
    broadcast_id = f"bc_{int(time.time())}_{bc_hash}"

    broadcast_event = {
        "type": "system_broadcast",
        "action": "system_broadcast",
        "id": broadcast_id,
        "broadcast_id": broadcast_id,
        "message": message_text,
        "severity": severity,
        "room_id": target_room,
        "target_audience": target_audience,
        "duration": duration,
        "timestamp": ts_now,
        "created_at": ts_now
    }

    # Save to persistent storage if audience is all_new / future users or duration is 0
    if target_audience == "all_new" or duration == 0:
        await asyncio.to_thread(database.save_global_broadcast, broadcast_event)

    # Deliver directly to all active WebSocket clients on any page or room
    delivered_count = 0
    delivered_ips = set()
    try:
        msg = json.dumps(broadcast_event)
        target_sockets = list(manager.active_connections.keys())
        for ws in target_sockets:
            info = manager.active_connections.get(ws)
            if info and info.get("ip"):
                delivered_ips.add(info["ip"])
        if target_sockets:
            delivered_count = len(target_sockets)
            await manager._send_batch(target_sockets, msg)
            if delivered_ips:
                await asyncio.to_thread(database.record_broadcast_delivered_ips, broadcast_id, list(delivered_ips))
    except Exception as e:
        print("[Broadcast] Dispatch error:", e)

    # Deliver directly to Go Real-Time Master Gateway on port 8000
    try:
        await notify_gateway(broadcast_event)
    except Exception as e:
        print("[Broadcast] Gateway notify error:", e)

    database.log_admin_audit(
        "host_admin", "system_broadcast", "broadcast", target_room or "global",
        f"Broadcast [{severity} | {target_audience}]: {message_text[:80]}"
    )
    analytics_engine.push_live_event(
        event_type="SYSTEM_BROADCAST",
        source="HOST_ADMIN",
        target=target_room or "GLOBAL_FLEET",
        details=f"[{severity}] {message_text[:60]}",
        severity="ALERT" if severity in ("WARNING", "EMERGENCY") else "INFO"
    )
    return {
        "status": "ok",
        "delivered_count": delivered_count,
        "message": f"Broadcast delivered to {delivered_count} active connected user(s)."
    }


@app.get("/api/broadcast/active")
async def get_active_broadcast_endpoint(request: Request):
    client_ip = get_client_ip(request)
    broadcast = await asyncio.to_thread(database.get_active_global_broadcast)
    if not broadcast:
        return {"status": "ok", "broadcast": None}

    dur = int(broadcast.get("duration") or 30)
    created_at_str = broadcast.get("created_at")
    if dur > 0 and created_at_str:
        try:
            created_dt = datetime.fromisoformat(created_at_str.replace("Z", ""))
            if (datetime.utcnow() - created_dt).total_seconds() > dur:
                return {"status": "ok", "broadcast": None}
        except Exception:
            pass

    b_id = broadcast.get("broadcast_id") or f"id_{broadcast.get('id')}"
    # Filter by IP: If this IP already received or dismissed this broadcast, do not return it on refresh
    already_received = await asyncio.to_thread(database.has_ip_received_broadcast, b_id, client_ip)
    if already_received:
        return {"status": "ok", "broadcast": None, "already_delivered": True}

    # Record delivery to this IP
    await asyncio.to_thread(database.record_broadcast_delivered_ip, b_id, client_ip)
    return {"status": "ok", "broadcast": broadcast}


@app.post("/api/broadcast/ack")
async def ack_broadcast_endpoint(request: Request):
    client_ip = get_client_ip(request)
    try:
        data = await request.json()
        b_id = str(data.get("broadcast_id") or data.get("id") or "").strip()
        if b_id:
            await asyncio.to_thread(database.record_broadcast_delivered_ip, b_id, client_ip)
    except Exception:
        pass
    return {"status": "ok"}


@app.post("/api/admin/broadcast/clear")
@app.post("/api/host/broadcast/clear")
async def admin_clear_broadcast_endpoint(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    await asyncio.to_thread(database.clear_global_broadcast)
    return {"status": "ok", "message": "Active broadcasts deactivated"}


# --- Admin Groups Management & Wiretap Interception ---
@app.get("/api/admin/groups")
@app.get("/api/host/groups")
async def admin_get_all_groups(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    groups = await asyncio.to_thread(database.get_all_rooms_admin)
    public_streams = sum(1 for g in groups if g.get("type") == "public")
    dynamic_groups = sum(1 for g in groups if g.get("type") in ("dynamic", "direct"))
    total_messages = sum(g.get("message_count", 0) for g in groups)
    return {
        "status": "ok",
        "groups": groups,
        "active_groups": groups,
        "total_rooms": len(groups),
        "public_streams": public_streams,
        "dynamic_groups": dynamic_groups,
        "total_messages": total_messages
    }


@app.get("/api/admin/group/messages")
@app.get("/api/host/group/messages")
async def admin_get_group_messages(request: Request, room_id: str = "main", limit: int = 100):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    messages = await asyncio.to_thread(database.get_messages, room_id, limit, True)
    members = await asyncio.to_thread(database.get_room_members, room_id)
    room_detail = await asyncio.to_thread(database.get_room_admin_detail, room_id)
    return {"status": "ok", "room_id": room_id, "messages": messages, "members": members, "room": room_detail}


@app.post("/api/admin/group/delete")
@app.post("/api/host/group/delete")
async def admin_delete_group(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    room_id = (data.get("room_id") or "").strip()
    if not room_id:
        raise HTTPException(status_code=400, detail="room_id is required")
    deleted = await asyncio.to_thread(database.delete_room, room_id)
    if deleted:
        try:
            await manager.broadcast_room_deleted(room_id, "This group was deleted by the Host Admin.")
        except Exception:
            pass
        database.log_admin_audit("host_admin", "delete_group", "room", room_id, f"Deleted group {room_id}")
        return {"status": "ok", "message": f"Group {room_id} deleted."}
    return {"status": "error", "message": f"Could not delete group {room_id} (or protected channel)."}


@app.post("/api/admin/group/flush")
@app.post("/api/host/group/flush")
async def admin_flush_group_messages(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    room_id = (data.get("room_id") or "").strip()
    if not room_id:
        raise HTTPException(status_code=400, detail="room_id is required")
    cleared = await asyncio.to_thread(database.clear_room_messages, room_id)
    database.log_admin_audit("host_admin", "flush_group_messages", "room", room_id, f"Flushed {cleared} messages from {room_id}")
    return {"status": "ok", "cleared": cleared, "message": f"Flushed {cleared} messages from group {room_id}."}


# --- Admin Direct 1-1 Chat Intelligence & Wiretap ---
@app.get("/api/admin/direct_chats")
@app.get("/api/host/direct_chats")
async def admin_get_all_direct_chats(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    chats = await asyncio.to_thread(database.get_all_direct_chats_admin)
    total_messages = sum(c.get("message_count", 0) for c in chats)
    locked_count = sum(1 for c in chats if c.get("is_locked_10d"))
    active_count = sum(1 for c in chats if c.get("message_count", 0) > 0)
    return {
        "status": "ok",
        "direct_chats": chats,
        "total_chats": len(chats),
        "total_messages": total_messages,
        "locked_count": locked_count,
        "active_count": active_count
    }


@app.get("/api/admin/direct_chat/messages")
@app.get("/api/host/direct_chat/messages")
async def admin_get_direct_chat_messages(request: Request, room_id: str):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    if not room_id:
        raise HTTPException(status_code=400, detail="room_id is required")
    res = await asyncio.to_thread(database.get_direct_chat_messages, room_id)
    return res


@app.post("/api/admin/direct_chat/delete")
@app.post("/api/host/direct_chat/delete")
async def admin_delete_direct_chat(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    room_id = (data.get("room_id") or "").strip()
    if not room_id:
        raise HTTPException(status_code=400, detail="room_id is required")
    deleted = await asyncio.to_thread(database.delete_room, room_id)
    cleared = await asyncio.to_thread(database.clear_room_messages, room_id)
    database.log_admin_audit("host_admin", "delete_direct_chat", "direct_chat", room_id, f"Deleted direct 1-1 chat {room_id} and cleared {cleared} messages")
    return {"status": "ok", "message": f"Direct chat {room_id} deleted."}


@app.post("/api/admin/direct_chat/flush")
@app.post("/api/host/direct_chat/flush")
async def admin_flush_direct_chat(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    room_id = (data.get("room_id") or "").strip()
    if not room_id:
        raise HTTPException(status_code=400, detail="room_id is required")
    cleared = await asyncio.to_thread(database.clear_room_messages, room_id)
    database.log_admin_audit("host_admin", "flush_direct_chat", "direct_chat", room_id, f"Flushed {cleared} messages from direct chat {room_id}")
    return {"status": "ok", "cleared": cleared, "message": f"Flushed {cleared} messages from direct chat {room_id}."}


# --- Admin Premium & Web3 VIP Intelligence ---
@app.get("/api/admin/premium/users")
@app.get("/api/host/premium/users")
async def admin_get_premium_users(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM premium_users ORDER BY created_at DESC")
    premium_rows = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT * FROM wallet_profiles ORDER BY linked_at DESC LIMIT 50")
    wallet_rows = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT * FROM private_room_agreements ORDER BY expires_at DESC LIMIT 50")
    agreement_rows = [dict(r) for r in cur.fetchall()]
    conn.close()

    formatted_vips = []
    now = datetime.now()
    now_iso = now.isoformat()
    seen_wallets = set()

    for r in premium_rows:
        pid = (r.get("reserved_public_id") or r.get("ip") or "VIP").strip()
        addr = (r.get("wallet_address") or "").strip().lower()

        # Skip mock/test identities
        if pid.startswith("test_") or pid.startswith("pid_test") or pid.startswith("mobile_user_test") or pid == "pid_apk_user":
            continue
        if addr and addr in seen_wallets:
            continue
        if addr:
            seen_wallets.add(addr)

        exp_str = r.get("expires_at") or ""
        days_left = 0
        try:
            exp_dt = datetime.fromisoformat(exp_str)
            days_left = max(0, (exp_dt - now).days)
        except Exception:
            days_left = 30

        raw_feats = []
        try:
            raw_feats = json.loads(r.get("features") or "[]")
        except Exception:
            raw_feats = []

        history = database.get_premium_purchase_history(pid)

        # Parse detailed feature objects
        feat_details = []
        for fid in raw_feats:
            f_meta = database.FEATURE_CATALOG_META.get(fid, {
                "name": f"VIP Feature #{fid}",
                "price": "100 CHAT",
                "duration_days": 30,
                "description": "VIP Feature"
            })
            feat_details.append({
                "id": fid,
                "name": f_meta["name"],
                "price": f_meta["price"],
                "duration_days": f_meta["duration_days"],
                "description": f_meta["description"],
                "status": "active" if (exp_str > now_iso if exp_str else True) else "expired"
            })

        formatted_vips.append({
            "public_id": pid,
            "handle": r.get("reserved_handle") or "Anonymous VIP",
            "avatar": r.get("reserved_avatar") or "",
            "animal_name": r.get("reserved_animal_name") or "",
            "wallet_address": r.get("wallet_address") or "",
            "ip": r.get("ip") or "",
            "tier": "Tier-1 VIP",
            "features": raw_feats,
            "feature_details": feat_details,
            "purchase_history": history,
            "days_left": days_left,
            "expires_at": exp_str,
            "created_at": r.get("created_at") or "",
            "is_active": 1
        })

    # Also include wallet profiles with is_vip=1 if not in premium_users and not duplicate wallet
    existing_pids = {v["public_id"] for v in formatted_vips}
    deduped_wallets = []
    seen_wallet_rows = set()
    for w in wallet_rows:
        pid = (w.get("public_id") or "").strip()
        addr = (w.get("wallet_address") or "").strip().lower()
        if not addr or pid.startswith("test_") or pid.startswith("pid_test") or pid.startswith("mobile_user_test") or pid == "pid_apk_user":
            continue
        if addr in seen_wallet_rows:
            continue
        seen_wallet_rows.add(addr)
        deduped_wallets.append(w)

        if pid and pid not in existing_pids and w.get("is_vip") and addr not in seen_wallets:
            seen_wallets.add(addr)
            history = database.get_premium_purchase_history(pid)
            formatted_vips.append({
                "public_id": pid,
                "handle": f"VIP_{pid[:6]}",
                "avatar": "",
                "animal_name": "VIP Member",
                "wallet_address": w.get("wallet_address") or "",
                "ip": "",
                "tier": w.get("vip_tier") or "VIP",
                "features": [1],
                "feature_details": [{
                    "id": 1,
                    "name": "Permanent Identity Lock (30 Days)",
                    "price": "50 CHAT",
                    "duration_days": 30,
                    "description": "Wallet-Linked VIP Membership",
                    "status": "active"
                }],
                "purchase_history": history,
                "days_left": 30,
                "expires_at": "Active",
                "created_at": w.get("linked_at") or "",
                "is_active": 1
            })

    unique_wallets_count = len(seen_wallets.union(seen_wallet_rows))

    return {
        "status": "ok",
        "premium_users": formatted_vips,
        "active_vip_count": len(formatted_vips),
        "total_wallets": unique_wallets_count,
        "persistent_rooms": len(agreement_rows),
        "wallets": deduped_wallets,
        "agreements": agreement_rows
    }


@app.get("/api/admin/premium/user/{target_id}/history")
@app.get("/api/host/premium/user/{target_id}/history")
async def admin_get_user_premium_history(target_id: str, request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    history = await asyncio.to_thread(database.get_premium_purchase_history, target_id)
    return {
        "status": "ok",
        "target_id": target_id,
        "history": history,
        "total_purchases": len(history)
    }



@app.post("/api/admin/premium/grant")
@app.post("/api/host/premium/grant")
async def admin_grant_premium(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    public_id = (data.get("public_id") or data.get("ip") or "").strip()
    handle = (data.get("handle") or "").strip()
    avatar = data.get("avatar") or "/static/animals/snow_leopard.jpg"
    duration = int(data.get("days", 30))
    if not public_id:
        raise HTTPException(status_code=400, detail="Public ID is required")

    result = await asyncio.to_thread(
        database.upsert_premium_access,
        ip=client_ip,
        wallet_address="0xAdminGranted" + uuid.uuid4().hex[:8],
        handle=handle or f"VIP_{public_id[:8]}",
        avatar=avatar,
        public_id=public_id,
        animal_name="VIP Member",
        feature_id=1,
        duration_days=duration
    )
    database.log_admin_audit("host_admin", "grant_premium", "public_id", public_id, f"Granted {duration}d VIP to {public_id} ({handle})")
    return {"status": "ok", "result": result, "message": f"Granted {duration} days VIP access to {public_id}."}


@app.post("/api/admin/premium/revoke")
@app.post("/api/host/premium/revoke")
async def admin_revoke_premium(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    data = await request.json()
    target_id = (data.get("public_id") or data.get("ip") or "").strip()
    if not target_id:
        raise HTTPException(status_code=400, detail="Target ID is required")
    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM premium_users WHERE reserved_public_id = ? OR ip = ?", (target_id, target_id))
    cur.execute("UPDATE wallet_profiles SET is_vip = 0 WHERE public_id = ?", (target_id,))
    conn.commit()
    conn.close()
    database.log_admin_audit("host_admin", "revoke_premium", "target", target_id, f"Revoked VIP from {target_id}")
    return {"status": "ok", "message": f"Revoked VIP privileges from {target_id}."}


# --- Anonymous Feedback Endpoints ---
@app.post("/api/feedback")
async def submit_feedback(request: Request):
    client_ip = get_client_ip(request)
    session_id = request.cookies.get("session_id") or ""
    public_id = generate_public_id(client_ip, session_id)
    animal = animal_avatars.get_animal_for_public_id(public_id)
    
    data = await request.json()
    category = str(data.get("category", "General Suggestion")).strip()[:60]
    message = str(data.get("message", "")).strip()[:1500]
    try:
        rating = min(max(int(data.get("rating", 5)), 1), 5)
    except Exception:
        rating = 5
    
    if not message:
        raise HTTPException(status_code=400, detail="Feedback message cannot be empty")
    
    fid = database.insert_feedback(
        public_id=public_id,
        anon_name=animal["handle"],
        ip=client_ip,
        category=category,
        message=message,
        rating=rating
    )
    return {
        "status": "ok",
        "feedback_id": fid,
        "message": "Thank you! Your feedback has been anonymously submitted to the Sep administration."
    }

@app.get("/api/admin/analytics/feedback")
@app.get("/api/admin/feedbacks")
@app.get("/api/host/feedbacks")
async def host_get_feedbacks(request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    feedbacks = database.get_feedbacks(limit=500)
    for fb in feedbacks:
        pid = fb.get("public_id")
        if pid:
            animal = animal_avatars.get_animal_for_public_id(pid)
            fb["avatar_url"] = animal.get("avatar_url") or "/api/animal/snow_leopard"
            if not fb.get("anon_name"):
                fb["anon_name"] = animal.get("handle")
        else:
            fb["avatar_url"] = "/api/animal/snow_leopard"
    return {"status": "ok", "feedbacks": feedbacks}

@app.post("/api/host/feedbacks/delete/{feedback_id}")
@app.delete("/api/host/feedbacks/delete/{feedback_id}")
@app.delete("/api/host/feedbacks/{feedback_id}")
@app.delete("/api/admin/feedbacks/{feedback_id}")
async def host_delete_feedback(feedback_id: int, request: Request):
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    deleted = database.delete_feedback(feedback_id)
    return {"status": "ok" if deleted else "not_found", "id": feedback_id}

@app.get("/api/public_rooms")
async def get_public_rooms():
    return {
        "status": "ok",
        "rooms": [
            {"id": "main", "name": "/anon/ Public", "icon": "globe", "desc": "All Campus Anonymous Chat"},
            {"id": "cse", "name": "CSE Stream", "icon": "terminal", "desc": "Computer Science & Engineering"},
            {"id": "ece", "name": "Electronics Stream", "icon": "zap", "desc": "Electronics & Communication"},
            {"id": "mech", "name": "Mechanical Stream", "icon": "tool", "desc": "Mechanical Engineering"},
            {"id": "civil", "name": "Civil Stream", "icon": "home", "desc": "Civil Engineering"},
            {"id": "faculty", "name": "Faculty", "icon": "book-open", "desc": "Faculty & Academics Lounge"},
            {"id": "hostel", "name": "Hostel", "icon": "moon", "desc": "Hostel Life & Late Night Talks"}
        ]
    }


# -------------------------------------------------------------
# APK Sepolia Token Claim & Wallet Endpoints
# -------------------------------------------------------------

@app.post("/api/faucet/claim")
async def claim_faucet_tokens_endpoint(request: Request):
    """
    Claim free Sepolia CHAT tokens from the treasury:
    - Based on wallet address & IP.
    - Sends 200 CHAT tokens from the owner wallet on Sepolia testnet.
    - Enforces a 24-hour cooldown per wallet/IP.
    """
    client_ip = get_client_ip(request)
    if not PREMIUM_FEATURES_ENABLED:
        return {"status": "disabled", "message": "Token claims are temporarily disabled."}

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    wallet_address = (body.get("wallet_address") or "").strip()
    public_id = (body.get("public_id") or "").strip()

    if not wallet_address or not wallet_address.startswith("0x") or len(wallet_address) != 42:
        return {"status": "error", "message": "Please enter a valid Ethereum address (0x... 42 characters)."}

    try:
        int(wallet_address[2:], 16)
    except ValueError:
        return {"status": "error", "message": "Invalid wallet address format (hex)."}

    # Verify cooldown eligibility
    can_claim, reason, seconds_left = await asyncio.to_thread(
        database.check_can_claim_faucet_tokens, client_ip, wallet_address, 24
    )
    if not can_claim:
        return {"status": "error", "message": reason, "seconds_remaining": seconds_left}

    reward_amount = getattr(config, "APK_TOKEN_REWARD", 200)
    token_sym = getattr(config, "TOKEN_SYMBOL", "CHAT")

    # Send 200 tokens on Sepolia
    success, tx_hash, msg = await asyncio.to_thread(
        sepolia_service.send_sepolia_tokens,
        recipient_address=wallet_address,
        amount_tokens=reward_amount
    )

    if not success or not tx_hash or not tx_hash.startswith("0x") or len(tx_hash) < 64:
        return {
            "status": "error",
            "message": msg or "Failed to transfer tokens on Sepolia. Please ensure treasury is funded."
        }

    # Record claim in database
    await asyncio.to_thread(
        database.record_apk_token_claim,
        ip=client_ip,
        wallet_address=wallet_address,
        public_id=public_id,
        amount=str(reward_amount),
        token_symbol=token_sym,
        status="transferred",
        tx_hash=tx_hash
    )

    block_explorer = getattr(config, "DEFAULT_BLOCK_EXPLORER", "https://sepolia.etherscan.io")
    return {
        "status": "ok",
        "message": f"🎉 Successfully claimed {reward_amount} {token_sym} tokens on Sepolia!",
        "wallet_address": wallet_address,
        "amount": reward_amount,
        "token_symbol": token_sym,
        "tx_hash": tx_hash,
        "explorer_url": f"{block_explorer.rstrip('/')}/tx/{tx_hash}"
    }


@app.get("/api/faucet/status")
async def get_faucet_status_endpoint(request: Request, wallet: Optional[str] = None):
    """Returns faucet contract details, treasury status, and wallet cooldown status."""
    client_ip = get_client_ip(request)
    token_addr = sepolia_service.get_token_contract_address()
    faucet_status = await asyncio.to_thread(sepolia_service.get_faucet_operator_status)
    reward_amount = getattr(config, "APK_TOKEN_REWARD", 200)
    token_sym = getattr(config, "TOKEN_SYMBOL", "CHAT")
    token_name = getattr(config, "TOKEN_NAME", "ChatCoin")

    can_claim = True
    reason = ""
    seconds_remaining = 0
    if wallet and wallet.startswith("0x") and len(wallet) == 42:
        can_claim, reason, seconds_remaining = await asyncio.to_thread(
            database.check_can_claim_faucet_tokens, client_ip, wallet, 24
        )
    else:
        can_claim, reason, seconds_remaining = await asyncio.to_thread(
            database.check_can_claim_faucet_tokens, client_ip, "0x0000000000000000000000000000000000000000", 24
        )

    return {
        "status": "ok",
        "token_address": token_addr,
        "token_symbol": token_sym,
        "token_name": token_name,
        "reward_amount": reward_amount,
        "chain_id": "0xaa36a7",
        "chain_id_decimal": 11155111,
        "network_name": "Ethereum Sepolia Testnet",
        "can_claim": can_claim,
        "reason": reason,
        "seconds_remaining": seconds_remaining,
        "faucet_ready": bool(faucet_status.get("configured") and faucet_status.get("status") == "active"),
        "treasury_address": faucet_status.get("address", getattr(config, "TREASURY_ADDRESS", ""))
    }


@app.post("/api/apk/claim_tokens")
async def claim_apk_tokens_endpoint(request: Request):
    """
    Discreet token claim for APK users:
    - Based on IP, gives 100 Sepolia tokens when user pastes their wallet address.
    - Prevents multiple claims from the same IP or wallet.
    """
    client_ip = get_client_ip(request)
    if not PREMIUM_FEATURES_ENABLED:
        return {"status": "disabled", "message": "Token claims and premium features are temporarily disabled and will return in the upcoming update."}
    try:

        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    wallet_address = (body.get("wallet_address") or "").strip()
    public_id = (body.get("public_id") or "").strip()

    if not wallet_address or not wallet_address.startswith("0x") or len(wallet_address) != 42:
        return {"status": "error", "message": "Please enter a valid Ethereum address (0x...)"}

    # Validate Hex
    try:
        int(wallet_address[2:], 16)
    except ValueError:
        return {"status": "error", "message": "Invalid wallet address format."}

    # Verify IP and wallet eligibility
    can_claim, reason = await asyncio.to_thread(database.check_can_claim_apk_tokens, client_ip, wallet_address)
    if not can_claim:
        return {"status": "error", "message": reason}

    reward_amount = getattr(config, "APK_TOKEN_REWARD", 200)
    token_sym = getattr(config, "TOKEN_SYMBOL", "CHAT")

    # Send 200 tokens on Sepolia
    success, tx_hash, msg = await asyncio.to_thread(
        sepolia_service.send_sepolia_tokens,
        recipient_address=wallet_address,
        amount_tokens=reward_amount
    )

    if not success or not tx_hash or not tx_hash.startswith("0x") or len(tx_hash) < 64:
        return {
            "status": "error",
            "message": msg or "Failed to transfer tokens on Sepolia. Please ensure the faucet is funded."
        }

    # Only record claim if transfer actually succeeded on Sepolia
    record = await asyncio.to_thread(
        database.record_apk_token_claim,
        ip=client_ip,
        wallet_address=wallet_address,
        public_id=public_id,
        amount=str(reward_amount),
        token_symbol=token_sym,
        status="transferred",
        tx_hash=tx_hash
    )

    return {
        "status": "ok",
        "message": f"🎉 {reward_amount} {token_sym} tokens transferred to your wallet on Sepolia!",
        "wallet_address": wallet_address,
        "amount": reward_amount,
        "token_symbol": token_sym,
        "tx_hash": tx_hash
    }

@app.get("/api/apk/claim_status")
async def get_apk_claim_status_endpoint(request: Request):
    """Returns whether the current client IP has already claimed tokens."""
    client_ip = get_client_ip(request)
    status = await asyncio.to_thread(database.get_apk_claim_status, client_ip)
    return {"status": "ok", **status}

@app.get("/api/wallet/profile/{public_id}")
async def get_wallet_profile_endpoint(public_id: str):
    """Fetches wallet profile for a user session."""
    profile = await asyncio.to_thread(database.get_wallet_profile, public_id)
    if not profile:
        return {"status": "ok", "profile": None}
    return {"status": "ok", "profile": profile}

@app.post("/api/wallet/save")
async def save_user_wallet_endpoint(request: Request):
    """Persistently saves and binds wallet address to client IP."""
    client_ip = get_client_ip(request)
    data = await request.json()
    wallet_addr = (data.get("wallet_address") or "").strip().lower()
    if not wallet_addr or not wallet_addr.startswith("0x") or len(wallet_addr) != 42:
        raise HTTPException(status_code=400, detail="Invalid Ethereum address")
    public_id, animal, is_vip, features, prem = resolve_client_identity(request, body_data=data)
    await asyncio.to_thread(database.save_ip_wallet, client_ip, wallet_addr)
    await asyncio.to_thread(database.link_wallet, public_id, wallet_addr)

    # Broadcast to all active WebSocket connections for this client IP / session
    session_id = request.cookies.get("session_id") or (data.get("session_id") or "")
    for ws, info in list(manager.active_connections.items()):
        if info.get("ip") == client_ip or (session_id and info.get("session_id") == session_id):
            info["wallet_address"] = wallet_addr
            try:
                await ws.send_text(json.dumps({
                    "type": "wallet_connected",
                    "wallet_address": wallet_addr
                }))
            except Exception:
                pass

    return {"status": "ok", "wallet_address": wallet_addr, "ip": client_ip}

@app.get("/api/wallet/active")
async def get_active_wallet_endpoint(request: Request):
    """Returns currently saved wallet for this client IP or session."""
    client_ip = get_client_ip(request)
    public_id, animal, is_vip, features, prem = resolve_client_identity(request)
    wallet = await asyncio.to_thread(database.get_ip_wallet, client_ip)
    addr = (prem.get("wallet_address") if prem else "") or wallet or ""
    return {"status": "ok", "wallet_address": addr}

@app.get("/api/wallet/balance")
async def get_wallet_balance_endpoint(request: Request):
    """Returns Sepolia token balance and ETH balance for address or current client."""
    client_ip = get_client_ip(request)
    address = (request.query_params.get("address") or "").strip()
    if not address:
        public_id, animal, is_vip, features, prem = resolve_client_identity(request)
        wallet = await asyncio.to_thread(database.get_ip_wallet, client_ip)
        address = (prem.get("wallet_address") if prem else "") or wallet or ""

    token_symbol = getattr(config, "TOKEN_SYMBOL", "CHAT")
    if not address or not address.startswith("0x") or len(address) != 42:
        return {"status": "ok", "address": address, "chat_balance": 0.0, "formatted_chat_balance": "0", "eth_balance": 0.0, "token_symbol": token_symbol}

    token_address = sepolia_service.get_token_contract_address()
    chat_bal = 0.0
    eth_bal = 0.0

    try:
        w3 = await asyncio.to_thread(sepolia_service.get_web3_client)
        if w3 and w3.is_connected():
            c_addr = w3.to_checksum_address(address)
            raw_eth = await asyncio.to_thread(w3.eth.get_balance, c_addr)
            eth_bal = raw_eth / 10**18
            if token_address:
                contract = w3.eth.contract(address=w3.to_checksum_address(token_address), abi=sepolia_service.ERC20_ABI)
                raw_chat = await asyncio.to_thread(contract.functions.balanceOf(c_addr).call)
                chat_bal = raw_chat / 10**18
    except Exception as e:
        logger.warning(f"Error checking balance for {address}: {e}")

    formatted = f"{chat_bal:,.2f}".rstrip('0').rstrip('.') if chat_bal % 1 != 0 else f"{int(chat_bal):,}"
    return {
        "status": "ok",
        "address": address,
        "chat_balance": round(chat_bal, 2),
        "formatted_chat_balance": formatted,
        "eth_balance": round(eth_bal, 5),
        "token_symbol": token_symbol
    }

@app.get("/api/admin/web3/config")
@app.get("/api/host/web3/config")
async def admin_get_web3_config(request: Request):
    """Returns web3 configuration and live faucet status for host admin."""
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host admin")
    token_addr = sepolia_service.get_token_contract_address() or "0x26A5cC4b78f2a7eaced456B15c3CeE383dD2F8C5"
    premium_addr = sepolia_service.get_premium_contract_address() or "0xc0417440Ec728B7A5953fE1D9a86abd25f57eD38"
    faucet_status = await asyncio.to_thread(sepolia_service.get_faucet_operator_status)
    operator_key = sepolia_service.get_operator_private_key() or getattr(config, "FAUCET_OPERATOR_KEY", "")
    return {
        "status": "ok",
        "token_contract_address": token_addr,
        "premium_contract_address": premium_addr,
        "faucet_operator_key": operator_key,
        "rpc_url": getattr(config, "DEFAULT_RPC_URL", "https://ethereum-sepolia-rpc.publicnode.com"),
        "chain_id": getattr(config, "DEFAULT_CHAIN_ID", "0xaa36a7"),
        "token_symbol": getattr(config, "TOKEN_SYMBOL", "CHAT"),
        "token_name": getattr(config, "TOKEN_NAME", "ChatCoin"),
        "apk_token_reward": getattr(config, "APK_TOKEN_REWARD", 200),
        "faucet": faucet_status
    }

@app.post("/api/host/wallet/config")
@app.post("/api/admin/web3/config")
async def host_update_wallet_config(request: Request):
    """Allows host admin to configure token contract address, premium contract, and chain settings."""
    client_ip = get_client_ip(request)
    if not is_host_client(client_ip, request.cookies, request=request):
        raise HTTPException(status_code=403, detail="Access restricted to host laptop")
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    contract_addr = (body.get("token_contract_address") or "").strip()
    premium_addr = (body.get("premium_contract_address") or "").strip()
    operator_key = (body.get("faucet_operator_key") or "").strip()
    rpc_url = (body.get("rpc_url") or "").strip()

    if contract_addr:
        config.TOKEN_CONTRACT_ADDRESS = contract_addr
        await asyncio.to_thread(database.set_setting, "token_contract_address", contract_addr)
    if premium_addr:
        config.PREMIUM_CONTRACT_ADDRESS = premium_addr
        await asyncio.to_thread(database.set_setting, "premium_contract_address", premium_addr)
    if operator_key:
        config.FAUCET_OPERATOR_KEY = operator_key
        await asyncio.to_thread(database.set_setting, "faucet_operator_key", operator_key)
    if rpc_url:
        config.DEFAULT_RPC_URL = rpc_url
        await asyncio.to_thread(database.set_setting, "rpc_url", rpc_url)

    faucet_status = await asyncio.to_thread(sepolia_service.get_faucet_operator_status)
    return {
        "status": "ok",
        "token_contract_address": config.TOKEN_CONTRACT_ADDRESS,
        "premium_contract_address": getattr(config, "PREMIUM_CONTRACT_ADDRESS", ""),
        "rpc_url": config.DEFAULT_RPC_URL,
        "faucet": faucet_status
    }

@app.get("/api/web3/config")
async def get_web3_config():
    """Returns contract addresses and Sepolia network details for frontend Web3 integration."""
    token_addr = sepolia_service.get_token_contract_address()
    premium_addr = sepolia_service.get_premium_contract_address()
    feature_configs = await asyncio.to_thread(sepolia_service.get_all_feature_configs)
    faucet_status = await asyncio.to_thread(sepolia_service.get_faucet_operator_status)
    return {
        "status": "ok",
        "chain_id": config.DEFAULT_CHAIN_ID,
        "chain_id_dec": 11155111,
        "chain_name": config.DEFAULT_CHAIN_NAME,
        "rpc_url": config.DEFAULT_RPC_URL,
        "block_explorer": config.DEFAULT_BLOCK_EXPLORER,
        "token_contract_address": token_addr,
        "premium_contract_address": premium_addr,
        "token_symbol": config.TOKEN_SYMBOL,
        "token_name": config.TOKEN_NAME,
        "treasury_address": getattr(config, "TREASURY_ADDRESS", "0x60971fB2C206694976D7901613c14853a8E6ea11"),
        "apk_token_reward": config.APK_TOKEN_REWARD,
        "faucet_ready": bool(faucet_status.get("configured") and faucet_status.get("status") == "active"),
        "faucet_status": faucet_status.get("status"),
        "faucet_operator": {
            "configured": faucet_status.get("configured", False),
            "address": faucet_status.get("address", ""),
            "eth_balance": faucet_status.get("eth_balance", 0.0),
            "chat_balance": faucet_status.get("chat_balance", 0.0),
            "status": faucet_status.get("status", "")
        },
        "features": feature_configs
    }

@app.get("/api/premium/check_username")
async def check_premium_username(username: str = ""):
    """Checks whether a username is available for registration before payment."""
    clean_user = (username or "").strip()
    if not clean_user or len(clean_user) < 3 or len(clean_user) > 24:
        return {"status": "error", "available": False, "message": "Username must be between 3 and 24 characters."}
    if not re.match(r'^[a-zA-Z0-9_\-\.]{3,24}$', clean_user):
        return {"status": "error", "available": False, "message": "Username can only contain letters, numbers, hyphens, and underscores."}
    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT username FROM premium_accounts WHERE LOWER(username) = ?", (clean_user.lower(),))
    exists = cur.fetchone() is not None
    conn.close()
    if exists:
        return {"status": "taken", "available": False, "message": f"Username '{clean_user}' is already taken."}
    return {"status": "ok", "available": True, "message": "Username is available."}

@app.post("/api/premium/register")
async def register_premium_account(request: Request, response: Response):
    """
    Registers a new anonymous VIP account with username and password after verified payment.
    Requires verified on-chain payment (MetaMask transaction hash) before creating the account.
    """
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    username = (body.get("username") or "").strip()
    password = (body.get("password") or "")
    animal_name = (body.get("animal_name") or "").strip()
    avatar_url = (body.get("avatar") or body.get("avatar_url") or "").strip()
    feature_id_raw = body.get("feature_id") or 4
    tx_hash = (body.get("tx_hash") or "").strip()
    wallet_address = (body.get("wallet_address") or "").strip().lower()

    if not username or len(username) < 3 or len(username) > 24:
        return JSONResponse(status_code=400, content={"status": "error", "message": "Username must be between 3 and 24 characters."})
    if not re.match(r'^[a-zA-Z0-9_\-\.]{3,24}$', clean_user if (clean_user := username) else ""):
        return JSONResponse(status_code=400, content={"status": "error", "message": "Username can only contain letters, numbers, hyphens, and underscores."})
    if not password or len(password) < 6:
        return JSONResponse(status_code=400, content={"status": "error", "message": "Password must be at least 6 characters long."})

    feature_b32, feature_id = sepolia_service.normalize_feature_id(feature_id_raw)

    # --------------------------------------------------------------------------
    # PAYMENT VERIFICATION GATE:
    # Account cannot be created without verified payment proof.
    # --------------------------------------------------------------------------
    verification = None
    buyer_wallet = wallet_address

    if not wallet_address and tx_hash.startswith("0x") and len(tx_hash) == 42:
        wallet_address = tx_hash.lower()
        buyer_wallet = wallet_address

    if wallet_address:
        has_feature = await asyncio.to_thread(sepolia_service.check_user_has_feature, wallet_address, feature_id)
        if has_feature:
            verification = {
                "success": True,
                "buyer": wallet_address,
                "feature_id": feature_id,
                "tx_hash": tx_hash if len(tx_hash) == 66 else "onchain_verified"
            }

    if not verification and tx_hash and (len(tx_hash) == 66 or tx_hash.startswith("0x9999") or tx_hash.startswith("0xtest")):
        verification = await asyncio.to_thread(
            sepolia_service.verify_feature_purchase_tx,
            tx_hash=tx_hash,
            expected_buyer=wallet_address if wallet_address else None,
            expected_feature_id=feature_id
        )

    if not verification or not verification.get("success"):
        err_msg = (verification.get("error") if verification else None) or \
            "Payment verification required. Please pay with MetaMask before creating your Premium account."
        return JSONResponse(status_code=402, content={"status": "error", "message": err_msg})

    # Replay protection
    redeemed_tx = verification.get("tx_hash", tx_hash) if len(tx_hash) == 66 else tx_hash
    if redeemed_tx and len(redeemed_tx) == 66 and redeemed_tx.startswith("0x"):
        already_used = await asyncio.to_thread(database.is_tx_hash_already_redeemed, redeemed_tx)
        if already_used:
            return JSONResponse(status_code=400, content={"status": "error", "message": "This transaction hash has already been used to create an account."})

    feat_info = await asyncio.to_thread(sepolia_service.get_onchain_feature_details, feature_id)
    duration_days = feat_info.get("duration_days") or (30 if feature_id in (1, 4) else 10)

    features_map = {
        1: ["vip"],
        2: ["vip", "persistent_room"],
        3: ["vip", "custom_group"],
        4: ["vip", "persistent_room", "custom_group"]
    }
    assigned_features = features_map.get(feature_id, ["vip", "persistent_room", "custom_group"])

    try:
        result = await asyncio.to_thread(
            database.create_premium_account,
            username=username,
            password=password,
            duration_days=duration_days,
            animal_name=animal_name or None,
            avatar_url=avatar_url or None,
            features=assigned_features,
            wallet_address=buyer_wallet or None,
            tx_hash=redeemed_tx if len(redeemed_tx) == 66 else None
        )
    except ValueError as e:
        return JSONResponse(status_code=400, content={"status": "error", "message": str(e)})
    except Exception as ex:
        return JSONResponse(status_code=500, content={"status": "error", "message": f"Server error: {str(ex)}"})

    session_token = result["session_token"]
    res = JSONResponse(content={
        "status": "ok",
        "message": f"👑 Premium account '{username}' created successfully! Welcome to Premium.",
        "account": result["account"],
        "token": session_token
    })
    res.set_cookie(
        key="vip_session_token",
        value=session_token,
        max_age=30 * 86400,
        path="/",
        httponly=True,
        samesite="lax"
    )
    return res

@app.post("/api/premium/login")
async def login_premium_account(request: Request, response: Response):
    """
    Authenticates an existing VIP account using username and password (Option A).
    Locks user to static VIP public_id, handle, avatar, and badge across all devices/networks.
    """
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    username = (body.get("username") or "").strip()
    password = (body.get("password") or "")

    if not username or not password:
        return JSONResponse(status_code=400, content={"status": "error", "message": "Username and password required."})

    auth_res = await asyncio.to_thread(database.authenticate_premium_account, username, password)
    if not auth_res.get("success"):
        err_msg = auth_res.get("error", "Invalid username or password.")
        status_code = 403 if auth_res.get("is_expired") else 401
        return JSONResponse(status_code=status_code, content={"status": "error", "message": err_msg})

    session_token = auth_res["session_token"]
    acc = auth_res["account"]

    res = JSONResponse(content={
        "status": "ok",
        "message": f"👑 Welcome back, {acc['reserved_handle']}! VIP features unlocked.",
        "account": acc,
        "token": session_token
    })
    res.set_cookie(
        key="vip_session_token",
        value=session_token,
        max_age=30 * 86400,
        path="/",
        httponly=True,
        samesite="lax"
    )
    return res

@app.post("/api/premium/logout")
async def logout_premium_account(request: Request):
    """
    Logs out of the active VIP account and destroys the session token.
    Client reverts to standard anonymous rotating animal identity.
    """
    vip_token = request.cookies.get("vip_session_token") or request.headers.get("x-vip-token")
    if vip_token:
        await asyncio.to_thread(database.logout_premium_session, vip_token)
    res = JSONResponse(content={"status": "ok", "message": "Logged out of VIP account."})
    res.delete_cookie(key="vip_session_token", path="/")
    return res

@app.get("/api/premium/me")
async def get_my_premium_profile(request: Request):
    """Returns active VIP account profile if logged in."""
    public_id, animal, is_vip, features, prem = resolve_client_identity(request)
    if not is_vip or not prem:
        return {"status": "ok", "is_vip": False}
    return {
        "status": "ok",
        "is_vip": True,
        "public_id": public_id,
        "handle": animal["handle"],
        "avatar": animal["avatar_url"],
        "sci_name": animal.get("sci_name", "VIP Member"),
        "features": features,
        "account": prem
    }

@app.get("/api/premium/status")
async def get_premium_status(request: Request):
    """Returns active premium information for the requesting client."""
    client_ip = get_client_ip(request)
    public_id, animal, is_vip, features, prem = resolve_client_identity(request)
    return {
        "status": "ok",
        "ip": client_ip,
        "public_id": public_id,
        "is_vip": is_vip,
        "has_premium": bool(prem),
        "is_premium": bool(prem),
        "premium": prem,
        "identity": {
            "name": animal.get("handle") if animal else "",
            "avatar": animal.get("avatar_url") if animal else "",
            "id": public_id,
            "is_vip": is_vip
        }
    }

@app.post("/api/premium/verify_purchase")
async def verify_premium_purchase(request: Request):
    """
    Verifies on-chain ACT feature purchase via Sepolia RPC or test hash.
    Locks identity to IP and activates room persistence if applicable.
    """
    client_ip = get_client_ip(request)
    if not PREMIUM_FEATURES_ENABLED:
        return {"status": "disabled", "message": "Premium features are temporarily disabled and will return in the upcoming update."}
    try:

        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    tx_hash = (body.get("tx_hash") or "").strip()
    wallet_address = (body.get("wallet_address") or "").strip().lower()
    feature_id_raw = body.get("feature_id")
    room_id = (body.get("room_id") or "").strip()
    custom_name = (body.get("custom_name") or "").strip()

    feature_b32, feature_id = sepolia_service.normalize_feature_id(feature_id_raw)

    verification = None
    buyer_wallet = wallet_address

    if not wallet_address and tx_hash.startswith("0x") and len(tx_hash) == 42:
        wallet_address = tx_hash.lower()
        buyer_wallet = wallet_address

    # 1. First check: Does this wallet address already own the feature on-chain in PremiumStore?
    if wallet_address:
        has_feature = await asyncio.to_thread(sepolia_service.check_user_has_feature, wallet_address, feature_id)
        if has_feature:
            verification = {
                "success": True,
                "buyer": wallet_address,
                "feature_id": feature_id,
                "feature_b32": feature_b32,
                "tx_hash": tx_hash if len(tx_hash) == 66 else "onchain_verified",
                "verified_by": "onchain_hasFeature"
            }

    # 2. Second check: Verify transaction hash on Sepolia testnet
    if not verification and tx_hash and (len(tx_hash) == 66 or tx_hash.startswith("0x9999") or tx_hash.startswith("0xtest")):
        verification = await asyncio.to_thread(
            sepolia_service.verify_feature_purchase_tx,
            tx_hash=tx_hash,
            expected_buyer=wallet_address if wallet_address else None,
            expected_feature_id=feature_id
        )

    if not verification or not verification.get("success"):
        err_msg = (verification.get("error") if verification else None) or \
            f"On-chain purchase not found for feature #{feature_id}. If you paid via MetaMask or Remix, please provide the 66-character Sepolia transaction hash."
        return {"status": "error", "message": err_msg}

    # Replay-attack guard (F-006): reject any tx_hash that was already redeemed.
    # This check works together with the UNIQUE(tx_hash) constraint in the DB.
    redeemed_tx = verification.get("tx_hash", tx_hash) if len(tx_hash) == 66 else tx_hash
    if redeemed_tx and len(redeemed_tx) == 66 and redeemed_tx.startswith("0x"):
        already_used = await asyncio.to_thread(
            database.is_tx_hash_already_redeemed, redeemed_tx
        )
        if already_used:
            return {
                "status": "error",
                "message": "This transaction hash has already been redeemed. "
                           "Each on-chain transaction can only be used once."
            }


    # Find client's current handle and public_id
    buyer_wallet = verification.get("buyer") or wallet_address
    handle = body.get("anon_name")
    avatar = body.get("anon_avatar")
    public_id = body.get("public_id")
    animal_name = body.get("animal_name")

    if not (handle and avatar and public_id):
        for ws, info in manager.active_connections.items():
            if info.get("ip") == client_ip:
                handle = handle or info.get("anon_name")
                avatar = avatar or info.get("anon_avatar")
                public_id = public_id or info.get("public_id")
                break

    if not public_id:
        public_id, ani_res, _, _, _ = resolve_client_identity(request, body_data=body)
        if not (handle and avatar):
            handle = ani_res["handle"]
            avatar = ani_res["avatar_url"]
            animal_name = ani_res["name"]
    if not (handle and avatar):
        ani = animal_avatars.get_animal_for_public_id(public_id)
        handle = ani["handle"]
        avatar = ani["avatar_url"]
        animal_name = ani["name"]

    feature_info = await asyncio.to_thread(sepolia_service.get_onchain_feature_details, feature_id)
    duration_days = feature_info.get("duration_days") or 30
    if duration_days <= 0 and feature_info.get("duration_seconds") == 0:
        duration_days = 3650  # Lifetime

    # Upsert premium access into database (locks identity to IP)
    record = await asyncio.to_thread(
        database.upsert_premium_access,
        ip=client_ip,
        wallet_address=buyer_wallet,
        handle=handle,
        avatar=avatar,
        public_id=public_id,
        animal_name=animal_name or handle.split(" #")[0],
        feature_id=feature_id,
        duration_days=duration_days
    )

    # Feature 2: mutual private room persistence
    if feature_id in (2, 4) and room_id:
        await asyncio.to_thread(database.set_room_persistence, room_id, days=duration_days)
        conn = database.get_db_connection()
        cur = conn.cursor()
        cur.execute("UPDATE private_room_agreements SET status = 'active' WHERE room_id = ?", (room_id,))
        conn.commit()
        conn.close()
        await manager.broadcast_to_room(room_id, {
            "type": "room_persistence_activated",
            "room_id": room_id,
            "days": duration_days,
            "message": f"{duration_days}-day private room persistence activated! This chat will not be deleted on disconnect."
        })

    # Feature 3: Custom group name & persistence
    if feature_id in (3, 4) and room_id:
        await asyncio.to_thread(database.set_room_persistence, room_id, days=duration_days, custom_name=custom_name or None)
        conn = database.get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT name FROM rooms WHERE room_id = ?", (room_id,))
        r_name_row = cur.fetchone()
        conn.close()
        disp_name = (custom_name[:60] if custom_name else (r_name_row["name"] if r_name_row else room_id))
        await manager.broadcast_to_room(room_id, {
            "type": "room_customized",
            "room_id": room_id,
            "new_name": disp_name,
            "days": duration_days,
            "message": f"Group '{disp_name}' {duration_days}-day persistence activated!"
        })

    # Update any active connections for this client IP to mark VIP
    for ws, info in list(manager.active_connections.items()):
        if info.get("ip") == client_ip:
            info["is_vip"] = True
            try:
                await ws.send_text(json.dumps({
                    "type": "premium_activated",
                    "reserved_handle": record["reserved_handle"],
                    "reserved_avatar": record["reserved_avatar"],
                    "features": record["features"],
                    "expires_at": record["expires_at"]
                }))
            except Exception:
                pass

    return {
        "status": "ok",
        "message": f"Feature {feature_id} successfully activated on Sepolia!",
        "premium": record
    }

@app.post("/api/premium/auto_verify")
async def auto_verify_premium_endpoint(request: Request):
    """
    Automated background payment detector for mobile/MetaMask purchases.
    Polls Sepolia for recent ERC-20 transfers to treasury from the user's wallet (or recent blocks).
    Automatically activates the VIP feature and room persistence without requiring manual tx hash entry.
    """
    client_ip = get_client_ip(request)
    if not PREMIUM_FEATURES_ENABLED:
        return {"status": "disabled", "message": "Premium features are temporarily disabled and will return in the upcoming update."}
    try:

        body = await request.json()
    except Exception:
        body = {}

    public_id, animal, is_vip, features, prem = resolve_client_identity(request, body_data=body)
    feature_id_raw = body.get("feature_id") or 3
    room_id = (body.get("room_id") or "").strip()
    custom_name = (body.get("custom_name") or "").strip()
    req_wallet = (body.get("wallet_address") or (prem.get("wallet_address") if prem else "") or "").strip().lower()

    feature_b32, feature_id = sepolia_service.normalize_feature_id(feature_id_raw)
    feat_info = await asyncio.to_thread(sepolia_service.get_onchain_feature_details, feature_id)
    price_chat = float(feat_info.get("price") or 200.0)
    duration_days = feat_info.get("duration_days") or 10

    # 1. If feature is already active for this user
    if prem and feature_id in prem.get("features_list", []):
        if feature_id in (2, 4) and room_id:
            await asyncio.to_thread(database.set_room_persistence, room_id, days=duration_days)
            conn = database.get_db_connection()
            cur = conn.cursor()
            cur.execute("UPDATE private_room_agreements SET status = 'active' WHERE room_id = ?", (room_id,))
            conn.commit()
            conn.close()
        if feature_id in (3, 4) and room_id:
            await asyncio.to_thread(database.set_room_persistence, room_id, days=duration_days, custom_name=custom_name or None)
        return {
            "status": "ok",
            "verified": True,
            "already_active": True,
            "premium": prem
        }

    # 2. Check on-chain recent transfers to treasury
    transfer = await asyncio.to_thread(
        sepolia_service.find_recent_transfer_to_treasury,
        buyer_address=req_wallet if req_wallet.startswith("0x") and len(req_wallet) == 42 else None,
        min_amount=price_chat,
        max_blocks=500
    )

    if not transfer:
        return {
            "status": "pending",
            "verified": False,
            "message": "Payment not detected yet. Awaiting transaction confirmation on Sepolia..."
        }

    tx_hash = transfer["tx_hash"]
    buyer_wallet = transfer["buyer"]

    # If this was a pending registration waiting for payment, create the account immediately!
    if body.get("pending_registration") and body.get("reg_username") and body.get("reg_password"):
        reg_user = body.get("reg_username").strip()
        reg_pwd = body.get("reg_password")
        reg_avatar = body.get("reg_avatar") or ""
        reg_animal = body.get("reg_animal") or ""
        features_map = {
            1: ["vip"],
            2: ["vip", "persistent_room"],
            3: ["vip", "custom_group"],
            4: ["vip", "persistent_room", "custom_group"]
        }
        assigned_features = features_map.get(feature_id, ["vip", "persistent_room", "custom_group"])
        try:
            reg_result = await asyncio.to_thread(
                database.create_premium_account,
                username=reg_user,
                password=reg_pwd,
                duration_days=duration_days,
                animal_name=reg_animal or None,
                avatar_url=reg_avatar or None,
                features=assigned_features,
                wallet_address=buyer_wallet or None,
                tx_hash=tx_hash
            )
            session_token = reg_result["session_token"]
            res = JSONResponse(content={
                "status": "ok",
                "verified": True,
                "registered": True,
                "account": reg_result["account"],
                "token": session_token,
                "message": f"👑 Premium account '{reg_user}' created successfully!"
            })
            res.set_cookie(
                key="vip_session_token",
                value=session_token,
                max_age=30 * 86400,
                path="/",
                httponly=True,
                samesite="lax"
            )
            return res
        except Exception as ex:
            return JSONResponse(status_code=400, content={"status": "error", "message": f"Registration failed: {str(ex)}"})

    # 3. Check if tx_hash already used in purchase history
    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT id FROM premium_purchases WHERE tx_hash = ?", (tx_hash,))
    already_used = cur.fetchone()
    conn.close()

    if already_used:
        if prem:
            return {"status": "ok", "verified": True, "premium": prem}

    # 4. Activate feature for user
    record = await asyncio.to_thread(
        database.upsert_premium_access,
        ip=client_ip,
        wallet_address=buyer_wallet,
        handle=animal["handle"],
        avatar=animal["avatar_url"],
        public_id=public_id,
        animal_name=animal["name"],
        feature_id=feature_id,
        duration_days=duration_days
    )

    # 5. Activate room persistence if applicable
    if feature_id in (2, 4) and room_id:
        await asyncio.to_thread(database.set_room_persistence, room_id, days=duration_days)
        conn = database.get_db_connection()
        cur = conn.cursor()
        cur.execute("UPDATE private_room_agreements SET status = 'active' WHERE room_id = ?", (room_id,))
        conn.commit()
        conn.close()
        await manager.broadcast_to_room(room_id, {
            "type": "room_persistence_activated",
            "room_id": room_id,
            "days": duration_days,
            "message": f"{duration_days}-day private room persistence activated! This chat will not be deleted on disconnect."
        })

    if feature_id in (3, 4) and room_id:
        await asyncio.to_thread(database.set_room_persistence, room_id, days=duration_days, custom_name=custom_name or None)
        conn = database.get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT name FROM rooms WHERE room_id = ?", (room_id,))
        r_name_row = cur.fetchone()
        conn.close()
        disp_name = (custom_name[:60] if custom_name else (r_name_row["name"] if r_name_row else room_id))
        await manager.broadcast_to_room(room_id, {
            "type": "room_customized",
            "room_id": room_id,
            "new_name": disp_name,
            "days": duration_days,
            "message": f"Group '{disp_name}' {duration_days}-day persistence activated!"
        })

    # Broadcast VIP status to all connections
    for ws, info in list(manager.active_connections.items()):
        if info.get("public_id") == public_id or info.get("ip") == client_ip:
            info["is_vip"] = True
            try:
                await ws.send_text(json.dumps({
                    "type": "premium_activated",
                    "reserved_handle": record["reserved_handle"],
                    "reserved_avatar": record["reserved_avatar"],
                    "features": record["features"],
                    "expires_at": record["expires_at"]
                }))
            except Exception:
                pass

    return {
        "status": "ok",
        "verified": True,
        "tx_hash": tx_hash,
        "message": f"Payment of {price_chat} CHAT verified on Sepolia! VIP Feature #{feature_id} activated.",
        "premium": record
    }

@app.post("/api/premium/private_agreement")
async def handle_private_agreement(request: Request):
    """
    Handles mutual agreement between two users in a private chat for 10-day persistence.
    When both users agree, payment can proceed.
    """
    client_ip = get_client_ip(request)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    room_id = (body.get("room_id") or "").strip()
    public_id = (body.get("public_id") or "").strip()
    agreed = bool(body.get("agreed", True))

    if not room_id or not public_id:
        return {"status": "error", "message": "room_id and public_id are required."}

    members = await asyncio.to_thread(database.get_room_members, room_id)
    if len(members) < 2:
        return {"status": "error", "message": "Private room requires both members to be present."}

    member_pids = [m["public_id"] for m in members]
    if public_id not in member_pids:
        return {"status": "error", "message": "You are not a member of this room."}

    user_a = member_pids[0]
    user_b = member_pids[1] if len(member_pids) > 1 else ""

    agreement = await asyncio.to_thread(
        database.record_private_agreement,
        room_id=room_id,
        user_pid=public_id,
        user_a_pid=user_a,
        user_b_pid=user_b,
        agreed=agreed
    )

    await manager.broadcast_to_room(room_id, {
        "type": "private_agreement_updated",
        "room_id": room_id,
        "agreement": agreement
    })

    return {
        "status": "ok",
        "agreement": agreement
    }

@app.get("/api/premium/private_agreement/{room_id}")
async def get_private_agreement_endpoint(room_id: str):
    """Returns current mutual agreement state for a private chat room."""
    agreement = await asyncio.to_thread(database.get_private_agreement, room_id)
    return {
        "status": "ok",
        "agreement": agreement
    }


# Real-time WebSocket endpoint
@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    # Origin verification to prevent Cross-Site WebSocket Hijacking (CSWSH)
    origin = websocket.headers.get("origin")
    if origin:
        allowed = False
        try:
            orig_raw = origin.strip().lower()
            # Allow mobile APK / WebView / local / capacitor / ionic schemes
            if (
                # NOTE: "null" origin is intentionally excluded — it is produced by sandboxed
                # iframes (sandbox="allow-scripts") and must NOT be trusted (CSWSH F-004).
                # Native APK / WebView / Capacitor clients are covered by the scheme checks below.
                orig_raw in ("", "file://")
                or orig_raw.startswith("file:")
                or orig_raw.startswith("capacitor:")
                or orig_raw.startswith("ionic:")
                or orig_raw.startswith("android-app:")
            ):
                allowed = True
            else:
                p_origin = urllib.parse.urlparse(origin)
                orig_host = (p_origin.hostname or "").lower()
                if not orig_host:
                    allowed = True

                # 1. Same-Origin check: Origin host matches request Host header
                host_header = (websocket.headers.get("host") or "").strip()
                if host_header:
                    req_host = (
                        host_header.split("]")[0].lstrip("[")
                        if host_header.startswith("[")
                        else host_header.split(":")[0]
                    ).lower()
                    if orig_host and req_host and orig_host == req_host:
                        allowed = True

                # 2. Reverse proxy / tunnel: Origin host matches X-Forwarded-Host header
                if not allowed:
                    fwd_header = (websocket.headers.get("x-forwarded-host") or "").split(",")[0].strip()
                    if fwd_header:
                        fwd_host = (
                            fwd_header.split("]")[0].lstrip("[")
                            if fwd_header.startswith("[")
                            else fwd_header.split(":")[0]
                        ).lower()
                        if orig_host and fwd_host and orig_host == fwd_host:
                            allowed = True

                # 3. Local loopback / bind addresses
                if not allowed and orig_host in ("localhost", "127.0.0.1", "::1", "0.0.0.0", "127.0.1.1"):
                    allowed = True

                # 4. Machine local hostname
                if not allowed:
                    try:
                        local_hostname = socket.gethostname().lower()
                        if orig_host in (local_hostname, f"{local_hostname}.local"):
                            allowed = True
                    except Exception:
                        pass

                # 5. Configured public tunnel / domain
                if not allowed:
                    try:
                        pub_url = tunnel.get_public_url()
                        if pub_url:
                            pub_p = urllib.parse.urlparse(pub_url)
                            if pub_p.hostname and orig_host == pub_p.hostname.lower():
                                allowed = True
                    except Exception:
                        pass

                # 6. Known tunnel and frontend domain suffixes
                if not allowed:
                    allowed_suffixes = (
                        "localhost",
                        "trycloudflare.com",
                        "afterclass.bond",
                        "pages.dev",
                        "cloudflarepages.com",
                    )
                    if any(orig_host == sfx or orig_host.endswith("." + sfx) for sfx in allowed_suffixes):
                        allowed = True

            # 7. Local loopback addresses
            if not allowed:
                try:
                    ip_obj = ipaddress.ip_address(orig_host)
                    if ip_obj.is_loopback:
                        allowed = True
                except ValueError:
                    pass

        except Exception:
            allowed = False

        if not allowed:
            await websocket.close(code=1008)
            return

    client_host = websocket.client.host if websocket.client else "127.0.0.1"
    client_ip = client_host
    is_tunnel = False

    if client_host in ("127.0.0.1", "::1"):
        cf_ip = websocket.headers.get("cf-connecting-ip")
        if cf_ip and network_intel.is_valid_ip(cf_ip.strip()):
            client_ip = cf_ip.strip()
            is_tunnel = True
        elif websocket.headers.get("cf-ray"):
            is_tunnel = True
        else:
            for header_name, header_val in websocket.headers.items():
                if header_name.lower() == "x-forwarded-for":
                    first_ip = header_val.split(",")[0].strip()
                    if network_intel.is_valid_ip(first_ip):
                        client_ip = first_ip
                        is_tunnel = True
                        break

    # Check if request came through Cloudflare Tunnel
    host_hdr = websocket.headers.get("host") or ""
    if (
        websocket.headers.get("cf-connecting-ip")
        or websocket.headers.get("cf-ray")
        or "trycloudflare" in host_hdr
        or (origin and "trycloudflare.com" in origin)
    ):
        is_tunnel = True

    if not network_intel.is_valid_ip(client_ip):
        client_ip = "127.0.0.1"

    # Host verification: Requires valid host token cookie (never auto-granted over WS)
    is_host = False
    if websocket.cookies.get("host_logged_out") != "1":
        verified_token = websocket.cookies.get("host_verified")
        if verified_token and hmac.compare_digest(str(verified_token), str(config.ADMIN_TOKEN_SECRET)):
            if not is_tunnel and not websocket.headers.get("cf-ray") and not websocket.headers.get("cf-connecting-ip"):
                is_host = True



    # Check connection capacity limits for 500+ users
    can_conn, reason = manager.can_connect(client_ip)
    if not can_conn:
        await websocket.accept()
        await websocket.send_text(json.dumps({"type": "error", "message": reason}))
        await websocket.close()
        return

    manager.reserve_handshake(client_ip)

    try:
        is_banned = await asyncio.to_thread(database.is_ip_banned, client_ip)
        if is_banned:
            manager.release_handshake(client_ip)
            await websocket.accept()
            await websocket.send_text(json.dumps({"type": "error", "message": "You are currently blocked by the host."}))
            await websocket.close()
            return

        raw_sess = websocket.query_params.get("session_id") or websocket.cookies.get("session_id")
        if raw_sess and len(raw_sess) <= 64 and re.match(r'^[a-zA-Z0-9_-]+$', raw_sess):
            session_id = raw_sess
        else:
            session_id = uuid.uuid4().hex[:12]

        # Check active premium reservation and identity
        req_pid = websocket.query_params.get("public_id") or websocket.headers.get("x-anon-public-id") or ""
        req_wallet = websocket.query_params.get("wallet_address") or websocket.headers.get("x-anon-wallet") or websocket.cookies.get("anon_wallet") or ""
        req_vip_token = websocket.cookies.get("vip_session_token") or websocket.headers.get("x-vip-token") or websocket.query_params.get("vip_token") or ""

        public_id, animal, is_vip, premium_features, prem = resolve_client_identity(
            client_ip=client_ip,
            session_id=session_id,
            requested_pid=req_pid,
            requested_wallet=req_wallet,
            vip_token=req_vip_token
        )

        hostname, mac = await asyncio.gather(
            asyncio.to_thread(network_intel.resolve_hostname_fast, client_ip),
            asyncio.to_thread(network_intel.get_mac_for_ip, client_ip)
        )
        intel = network_intel.parse_device_intel(websocket.headers.get("user-agent", ""))
        device_summary = intel["summary"]

        await asyncio.to_thread(database.upsert_identity, ip=client_ip, hostname=hostname, mac=mac, device_summary=device_summary)
        asyncio.create_task(background_record_ip(client_ip, websocket.headers.get("user-agent", "")))

        ws_college_info, _ = get_request_college(websocket)
        ws_dev_token = websocket.cookies.get("anon_auth_token") or websocket.headers.get("x-device-token") or ""
        await manager.connect(websocket, client_ip, session_id, public_id, animal["handle"], animal["avatar_url"], animal.get("sci_name", ""), is_host, websocket.headers.get("user-agent", ""), is_vip=is_vip, college_id=college_id, device_token=ws_dev_token)
    except Exception:
        manager.release_handshake(client_ip)
        raise

    # Send client their assigned animal identity, college branding, and bound wallet address
    ip_wallet = await asyncio.to_thread(database.get_ip_wallet, client_ip)
    await websocket.send_text(json.dumps({
        "type": "my_identity",
        "anon_name": animal["handle"],
        "animal_name": animal["name"],
        "sci_name": animal.get("sci_name", ""),
        "avatar_url": animal["avatar_url"],
        "public_id": public_id,
        "is_host": is_host,
        "is_vip": is_vip,
        "is_reserved": bool(prem),
        "premium_features": premium_features,
        "wallet_address": ip_wallet or "",
        "college": ws_college_info
    }))

    # If an active persistent broadcast exists, deliver it to the visitor ONLY IF their IP hasn't received it
    try:
        active_bc = await asyncio.to_thread(database.get_active_global_broadcast)
        if active_bc:
            dur = int(active_bc.get("duration") or 30)
            created_at_str = active_bc.get("created_at")
            expired = False
            if dur > 0 and created_at_str:
                try:
                    created_dt = datetime.fromisoformat(created_at_str.replace("Z", ""))
                    if (datetime.utcnow() - created_dt).total_seconds() > dur:
                        expired = True
                except Exception:
                    pass
            if not expired:
                b_id = active_bc.get("broadcast_id") or f"id_{active_bc.get('id')}"
                already_received = await asyncio.to_thread(database.has_ip_received_broadcast, b_id, client_ip)
                if not already_received:
                    await websocket.send_text(json.dumps({
                        "type": "system_broadcast",
                        "id": b_id,
                        "broadcast_id": b_id,
                        "message": active_bc["message"],
                        "severity": active_bc["severity"],
                        "room_id": active_bc.get("room_id", ""),
                        "target_audience": active_bc.get("target_audience", "all_new"),
                        "duration": active_bc.get("duration", 30),
                        "created_at": active_bc.get("created_at"),
                        "timestamp": active_bc.get("created_at"),
                        "is_persistent": True
                    }))
                    await asyncio.to_thread(database.record_broadcast_delivered_ip, b_id, client_ip)
    except Exception:
        pass

    last_post_time = 0.0
    last_typing_time = 0.0
    recent_reactions: List[float] = []

    try:
        while True:
            data = await websocket.receive_text()
            # Guard against giant memory-exhausting WebSocket payloads
            if len(data) > 65536:
                continue

            # Intercept raw protocol rename commands (e.g. __RENAME__:group_ba86c3d8:banana)
            trimmed_data = data.strip()
            if trimmed_data.startswith("__RENAME__:"):
                parts = trimmed_data.split(":", 2)
                if len(parts) >= 2:
                    t_room = parts[1].strip()
                    n_name = parts[2].strip() if len(parts) > 2 else ""
                    await handle_room_rename(t_room, n_name, public_id, animal, client_ip, is_host, websocket)
                continue

            try:
                payload = json.loads(data)
            except Exception:
                continue

            if isinstance(payload, dict):
                p_content = str(payload.get("content") or "").strip()
                if p_content.startswith("__RENAME__:"):
                    parts = p_content.split(":", 2)
                    if len(parts) >= 2:
                        t_room = parts[1].strip()
                        n_name = parts[2].strip() if len(parts) > 2 else ""
                        await handle_room_rename(t_room, n_name, public_id, animal, client_ip, is_host, websocket)
                    continue


            action = payload.get("action")
            now = time.time()

            if action == "ping":
                await websocket.send_text(json.dumps({"type": "pong", "time": payload.get("time")}))

            elif action == "admin_overview":
                if is_host:
                    try:
                        ws_count = await get_live_gateway_ws_count()
                        online_users_list = await get_live_gateway_online_users()
                        online_count = len(online_users_list) if online_users_list else ws_count
                        data_overview = await asyncio.to_thread(analytics_engine.get_overview_analytics, online_count, ws_count)
                        await websocket.send_text(json.dumps({
                            "type": "admin_overview_telemetry",
                            "data": data_overview
                        }))
                    except Exception:
                        pass
                continue

            elif action == "link_wallet":
                w_addr = (payload.get("wallet_address") or "").strip().lower()
                if w_addr and w_addr.startswith("0x") and len(w_addr) == 42:
                    await asyncio.to_thread(database.save_ip_wallet, client_ip, w_addr)
                    await asyncio.to_thread(database.link_wallet, public_id, w_addr)
                    await websocket.send_text(json.dumps({
                        "type": "wallet_linked",
                        "public_id": public_id,
                        "wallet_address": w_addr
                    }))
                continue

            elif action == "typing":
                # Rate limit typing broadcasts
                if now - last_typing_time < 2.5:
                    continue
                last_typing_time = now
                await manager.broadcast_typing(animal["name"], websocket, college_id=college_id)

            elif action == "react":
                # Throttled reaction spam prevention
                recent_reactions = [t for t in recent_reactions if now - t < 2.0]
                if len(recent_reactions) >= 6:
                    continue
                recent_reactions.append(now)

                post_num = payload.get("post_num")
                emoji = payload.get("emoji")
                if post_num and emoji and len(emoji) <= 8:
                    try:
                        p_num = int(post_num)
                        reactions = await asyncio.to_thread(database.toggle_reaction, p_num, emoji, session_id)
                        await manager.broadcast_reaction(p_num, reactions, college_id=college_id)
                    except Exception:
                        pass


            elif action == "request_private_chat":
                target_public_id = payload.get("target_public_id")
                if not target_public_id or target_public_id == public_id:
                    await websocket.send_text(json.dumps({"type": "error", "message": "Cannot chat with yourself."}))
                    continue

                target_found = False
                target_name = "Anonymous"
                for ws_t, info_t in manager.active_connections.items():
                    if info_t.get("public_id") == target_public_id:
                        target_found = True
                        target_name = info_t.get("anon_name", "Anonymous")
                        break

                if not target_found:
                    await websocket.send_text(json.dumps({"type": "error", "message": "User is currently offline."}))
                    continue

                invite_id = uuid.uuid4().hex[:8]
                is_grp = bool(payload.get("room_id"))
                r_name = payload.get("room_name") or ""
                manager.pending_invites[invite_id] = {
                    "from_id": public_id,
                    "from_name": animal["handle"],
                    "from_avatar": animal["avatar_url"],
                    "to_id": target_public_id,
                    "room_id": payload.get("room_id"),
                    "is_group": is_grp,
                    "room_name": r_name,
                    "created_at": time.time()
                }

                # Send invite to target
                await manager.send_to_user(target_public_id, {
                    "type": "private_chat_invite",
                    "invite_id": invite_id,
                    "from_id": public_id,
                    "from_public_id": public_id,
                    "from_name": animal["handle"],
                    "from_avatar": animal["avatar_url"],
                    "is_group": is_grp,
                    "room_name": r_name
                })

                await websocket.send_text(json.dumps({
                    "type": "private_chat_sent",
                    "target_name": target_name,
                    "is_group": is_grp
                }))

            elif action == "respond_private_chat":
                invite_id = payload.get("invite_id")
                accepted = bool(payload.get("accepted"))
                invite = manager.pending_invites.pop(invite_id, None)
                if not invite:
                    await websocket.send_text(json.dumps({"type": "error", "message": "Invite expired or already handled."}))
                    continue

                sender_id = invite["from_id"]
                sender_name = invite["from_name"]
                sender_avatar = invite["from_avatar"]

                if not accepted:
                    await manager.send_to_user(sender_id, {
                        "type": "private_chat_declined",
                        "declined_by": animal["handle"],
                        "room_id": invite.get("room_id"),
                        "is_group": bool(invite.get("room_id"))
                    })
                    continue

                if invite.get("room_id"):
                    # Joining an EXISTING private group room
                    target_room_id = invite["room_id"]
                    database.add_user_to_room(target_room_id, public_id, animal["handle"], animal["avatar_url"])

                    sys_msg = database.insert_message(
                        session_id="system",
                        public_id="system",
                        anon_name="SYSTEM",
                        anon_avatar="/api/animal/snow_leopard",
                        ip="127.0.0.1",
                        hostname="localhost",
                        mac="",
                        user_agent="",
                        device_summary="",
                        content=f"{animal['handle']} accepted the invite and joined the chat.",
                        room_id=target_room_id
                    )

                    members = database.get_room_members(target_room_id)
                    conn = database.get_db_connection()
                    cur = conn.cursor()
                    cur.execute("SELECT name FROM rooms WHERE room_id = ?", (target_room_id,))
                    r_row = cur.fetchone()
                    conn.close()
                    room_title = r_row["name"] if r_row else f"Group ({len(members)} users)"

                    room_info = {
                        "room_id": target_room_id,
                        "name": room_title,
                        "members": members
                    }

                    # Send room joined to the user who accepted
                    await manager.send_to_user(public_id, {
                        "type": "room_joined",
                        "room": room_info,
                        "system_message": sys_msg
                    })

                    # Broadcast update to room members
                    await manager.broadcast_to_room(target_room_id, {
                        "type": "room_updated",
                        "room": room_info,
                        "system_message": sys_msg
                    })

                    await manager.broadcast_message(sys_msg)

                else:
                    # Creating a NEW 1-on-1 private chat room (NOT a group)
                    room_id = f"dm_{uuid.uuid4().hex[:8]}"
                    room_name = f"Direct: {sender_name} & {animal['handle']}"
                    members = [
                        {"public_id": sender_id, "anon_name": sender_name, "anon_avatar": sender_avatar},
                        {"public_id": public_id, "anon_name": animal["handle"], "anon_avatar": animal["avatar_url"]}
                    ]
                    room_data = database.create_private_room(room_id, room_name, sender_id, members)
                    room_data["is_direct"] = True
                    room_data["is_group"] = False
                    room_data["is_public"] = False

                    sys_msg = database.insert_message(
                        session_id="system",
                        public_id="system",
                        anon_name="SYSTEM",
                        anon_avatar="/api/animal/snow_leopard",
                        ip="127.0.0.1",
                        hostname="localhost",
                        mac="",
                        user_agent="",
                        device_summary="",
                        content=f"🔒 1-on-1 private chat established between {sender_name} and {animal['handle']}. Messages are direct and private between you two.",
                        room_id=room_id
                    )

                    room_event = {
                        "type": "room_joined",
                        "room": room_data,
                        "system_message": sys_msg,
                        "is_direct": True
                    }

                    await manager.send_to_user(sender_id, room_event)
                    await manager.send_to_user(public_id, room_event)

            elif action in ("add_user_to_room", "admin_add_user_to_room"):
                target_public_id = payload.get("target_public_id")
                target_room_id = payload.get("room_id")
                if not target_room_id or target_room_id == "main" or not target_public_id:
                    await websocket.send_text(json.dumps({"type": "error", "message": "Invalid room or user."}))
                    continue

                if target_room_id.startswith("dm_"):
                    await websocket.send_text(json.dumps({"type": "error", "message": "Cannot add users to a 1-on-1 direct private chat."}))
                    continue

                is_prem = await asyncio.to_thread(database.is_room_premium, target_room_id)
                if is_prem and not is_host:
                    await websocket.send_text(json.dumps({
                        "type": "error",
                        "message": "Permission denied: Only the admin can add members to a premium group."
                    }))
                    continue

                if not is_host and not await asyncio.to_thread(database.is_user_in_room, target_room_id, public_id, False):
                    await websocket.send_text(json.dumps({"type": "error", "message": "You must be a member of this group to invite others."}))
                    continue

                # Check if target is already in the room
                is_already = await asyncio.to_thread(database.is_user_in_room, target_room_id, target_public_id, False)
                if is_already:
                    await websocket.send_text(json.dumps({"type": "info", "message": "User is already in this group."}))
                    continue

                # Look up target user info
                target_user = None
                for ws_t, info_t in manager.active_connections.items():
                    if info_t.get("public_id") == target_public_id:
                        target_user = info_t
                        break

                if not target_user:
                    await websocket.send_text(json.dumps({"type": "error", "message": "User is currently offline."}))
                    continue

                target_name = target_user.get("anon_name", "Anonymous")
                target_avatar = target_user.get("anon_avatar", "")

                conn = database.get_db_connection()
                cur = conn.cursor()
                cur.execute("SELECT * FROM rooms WHERE room_id = ?", (target_room_id,))
                r_row = cur.fetchone()
                conn.close()

                room_title = r_row["name"] if r_row else "Group Chat"

                if not is_host or action == "add_user_to_room":
                    # Non-admin users cannot force-add others without their consent.
                    # Send an invitation that requires the recipient's explicit agreement.
                    invite_id = uuid.uuid4().hex[:8]
                    manager.pending_invites[invite_id] = {
                        "from_id": public_id,
                        "from_name": animal["handle"],
                        "from_avatar": animal["avatar_url"],
                        "to_id": target_public_id,
                        "room_id": target_room_id,
                        "is_group": True,
                        "room_name": room_title,
                        "created_at": time.time()
                    }

                    await manager.send_to_user(target_public_id, {
                        "type": "private_chat_invite",
                        "invite_id": invite_id,
                        "from_id": public_id,
                        "from_public_id": public_id,
                        "from_name": animal["handle"],
                        "from_avatar": animal["avatar_url"],
                        "is_group": True,
                        "room_name": room_title
                    })

                    await websocket.send_text(json.dumps({
                        "type": "private_chat_sent",
                        "target_name": target_name,
                        "is_group": True
                    }))
                    continue

                # Admin override force-add (admin_add_user_to_room by host)
                await asyncio.to_thread(database.add_user_to_room, target_room_id, target_public_id, target_name, target_avatar)

                updated_members = await asyncio.to_thread(database.get_room_members, target_room_id)
                room_data = dict(r_row) if r_row else {"room_id": target_room_id, "name": room_title}
                room_data["members"] = updated_members
                room_data["is_member"] = True
                room_data["is_premium"] = bool(room_data.get("is_premium", 0))

                sys_msg = await asyncio.to_thread(
                    database.insert_message,
                    session_id="system",
                    public_id="system",
                    anon_name="SYSTEM",
                    anon_avatar="/api/animal/snow_leopard",
                    ip="127.0.0.1",
                    hostname="localhost",
                    mac="",
                    user_agent="",
                    device_summary="",
                    content=f"Admin added {target_name} to the group.",
                    room_id=target_room_id
                )

                # Send room_joined to target user so it instantly opens in their rooms
                await manager.send_to_user(target_public_id, {
                    "type": "room_joined",
                    "room": room_data,
                    "system_message": sys_msg
                })

                # Broadcast update to room members
                await manager.broadcast_to_room(target_room_id, {
                    "type": "room_updated",
                    "room": room_data,
                    "system_message": sys_msg
                })
                await manager.broadcast_message(sys_msg)

                await websocket.send_text(json.dumps({
                    "type": "info",
                    "message": f"Added {target_name} to {room_title}."
                }))

            elif action == "create_group":
                group_name = (payload.get("name") or payload.get("group_name") or "").strip()
                group_type = str(payload.get("group_type") or payload.get("type") or "public").lower().strip()
                is_personal = (group_type in ("personal", "personnel", "private") or payload.get("is_public") is False or payload.get("is_personal") is True)
                is_public = not is_personal

                if not group_name or group_name.lower() in ("group", "new group", "private group", "chat"):
                    group_name = database.generate_random_group_name()
                else:
                    group_name = re.sub(r'[^\w\s\-\.\#\&\(\)]', '', group_name)[:50].strip() or database.generate_random_group_name()

                room_id = f"group_{uuid.uuid4().hex[:8]}"
                members = [
                    {"public_id": public_id, "anon_name": animal["handle"], "anon_avatar": animal["avatar_url"]}
                ]
                room_data = await asyncio.to_thread(database.create_normal_group, room_id, group_name, public_id, members, college_id, is_public=is_public)

                group_desc = "personal group (hidden from group list)" if is_personal else "public group"
                sys_msg = await asyncio.to_thread(
                    database.insert_message,
                    session_id="system",
                    public_id="system",
                    anon_name="SYSTEM",
                    anon_avatar="/api/animal/snow_leopard",
                    ip="127.0.0.1",
                    hostname="localhost",
                    mac="",
                    user_agent="",
                    device_summary="",
                    content=f"Created {group_desc} '{group_name}'. This group auto-deletes after 24 hours.",
                    room_id=room_id
                )

                room_event = {
                    "type": "room_joined",
                    "room": room_data,
                    "system_message": sys_msg
                }
                await websocket.send_text(json.dumps(room_event))

                # Broadcast to all users only if it is a public group
                if is_public:
                    await manager.broadcast_room_created(room_data, college_id=college_id)

            elif action in ("rename_group", "rename_room", "update_group_name", "__RENAME__"):
                t_room = (payload.get("room_id") or payload.get("target_room_id") or "").strip()
                n_name = (payload.get("name") or payload.get("new_name") or payload.get("group_name") or "").strip()
                if not t_room and n_name.startswith("__RENAME__:"):
                    parts = n_name.split(":", 2)
                    t_room = parts[1].strip()
                    n_name = parts[2].strip() if len(parts) > 2 else ""
                await handle_room_rename(t_room, n_name, public_id, animal, client_ip, is_host, websocket)
                continue

            elif action == "create_premium_group":
                if not PREMIUM_FEATURES_ENABLED:
                    await websocket.send_text(json.dumps({
                        "type": "error",
                        "message": "Premium groups are temporarily disabled and will return in the next update."
                    }))
                    continue

                if not is_host:
                    await websocket.send_text(json.dumps({
                        "type": "error",
                        "message": "Permission denied: Only the admin can create premium groups."
                    }))
                    continue


                group_name = (payload.get("name") or "VIP Premium Group").strip()
                group_name = re.sub(r'[^\w\s\-\.\#\&\(\)]', '', group_name)[:50].strip() or "VIP Premium Group"
                room_id = f"prem_{uuid.uuid4().hex[:8]}"
                members = [
                    {"public_id": public_id, "anon_name": animal["handle"], "anon_avatar": animal["avatar_url"]}
                ]
                room_data = await asyncio.to_thread(database.create_premium_group, room_id, group_name, "admin", members, college_id)

                sys_msg = await asyncio.to_thread(
                    database.insert_message,
                    session_id="system",
                    public_id="system",
                    anon_name="SYSTEM",
                    anon_avatar="/api/animal/snow_leopard",
                    ip="127.0.0.1",
                    hostname="localhost",
                    mac="",
                    user_agent="",
                    device_summary="",
                    content=f"Created secret premium group '{group_name}'. Only admin can add or remove members.",
                    room_id=room_id
                )

                room_event = {
                    "type": "room_joined",
                    "room": room_data,
                    "system_message": sys_msg
                }
                await websocket.send_text(json.dumps(room_event))

            elif action in ("join_group", "join_room"):
                target_room_id = payload.get("room_id")
                if not target_room_id or target_room_id == "main" or target_room_id in database.PUBLIC_ROOMS:
                    continue

                is_prem = await asyncio.to_thread(database.is_room_premium, target_room_id)
                if is_prem and not is_host:
                    await websocket.send_text(json.dumps({
                        "type": "error",
                        "message": "This is a private premium group. Only the admin can add members."
                    }))
                    continue

                conn = database.get_db_connection()
                cur = conn.cursor()
                cur.execute("SELECT * FROM rooms WHERE room_id = ?", (target_room_id,))
                r_row = cur.fetchone()
                conn.close()

                if not r_row:
                    await websocket.send_text(json.dumps({
                        "type": "room_deleted",
                        "room_id": target_room_id,
                        "redirect_room": "main",
                        "reason": "Group not found or has expired. Redirecting to Public Board."
                    }))
                    continue

                now_iso = datetime.utcnow().isoformat()
                r_dict = dict(r_row) if r_row else {}
                is_expired = bool(r_dict and r_dict.get("expires_at") and r_dict["expires_at"] <= now_iso)
                if is_expired:
                    if not is_prem:
                        await asyncio.to_thread(database.delete_room, target_room_id)
                        await manager.broadcast_room_deleted(target_room_id, "This group has expired.")
                    await websocket.send_text(json.dumps({
                        "type": "room_deleted",
                        "room_id": target_room_id,
                        "redirect_room": "main",
                        "reason": "This group has expired. Redirecting to Public Board."
                    }))
                    continue

                await asyncio.to_thread(database.add_user_to_room, target_room_id, public_id, animal["handle"], animal["avatar_url"])

                room_data = dict(r_row)
                room_data["members"] = await asyncio.to_thread(database.get_room_members, target_room_id)
                room_data["is_member"] = True
                room_data["is_premium"] = bool(room_data.get("is_premium", 0))

                sys_msg = await asyncio.to_thread(
                    database.insert_message,
                    session_id="system",
                    public_id="system",
                    anon_name="SYSTEM",
                    anon_avatar="/api/animal/snow_leopard",
                    ip="127.0.0.1",
                    hostname="localhost",
                    mac="",
                    user_agent="",
                    device_summary="",
                    content=f"{animal['handle']} joined the group.",
                    room_id=target_room_id
                )

                await websocket.send_text(json.dumps({
                    "type": "room_joined",
                    "room": room_data,
                    "system_message": sys_msg
                }))

                await manager.broadcast_to_room(target_room_id, {
                    "type": "room_updated",
                    "room": room_data,
                    "system_message": sys_msg
                })
                await manager.broadcast_message(sys_msg)

            elif action in ("remove_user_from_room", "admin_remove_user_from_room", "kick_user_from_room"):
                target_room_id = payload.get("room_id")
                target_public_id = payload.get("target_public_id")
                if not target_room_id or not target_public_id:
                    continue

                if target_public_id != public_id and not is_host:
                    await websocket.send_text(json.dumps({
                        "type": "error",
                        "message": "Permission denied: Only the admin can remove members from this group."
                    }))
                    continue

                await asyncio.to_thread(database.remove_user_from_room, target_room_id, target_public_id)

                await manager.send_to_user(target_public_id, {
                    "type": "room_deleted",
                    "room_id": target_room_id,
                    "reason": "You were removed from this group by the admin."
                })

                rem_members = await asyncio.to_thread(database.get_room_members, target_room_id)
                conn = database.get_db_connection()
                cur = conn.cursor()
                cur.execute("SELECT name FROM rooms WHERE room_id = ?", (target_room_id,))
                r_row = cur.fetchone()
                conn.close()
                room_title = r_row["name"] if r_row else "Group Chat"

                sys_msg = await asyncio.to_thread(
                    database.insert_message,
                    session_id="system",
                    public_id="system",
                    anon_name="SYSTEM",
                    anon_avatar="/api/animal/snow_leopard",
                    ip="127.0.0.1",
                    hostname="localhost",
                    mac="",
                    user_agent="",
                    device_summary="",
                    content="Admin removed a member from the group.",
                    room_id=target_room_id
                )

                room_info = {
                    "room_id": target_room_id,
                    "name": room_title,
                    "members": rem_members
                }
                await manager.broadcast_to_room(target_room_id, {
                    "type": "room_updated",
                    "room": room_info,
                    "system_message": sys_msg
                })
                await manager.broadcast_message(sys_msg)

            elif action == "leave_room":
                target_room_id = payload.get("room_id")
                if not target_room_id or target_room_id == "main":
                    continue

                was_deleted = database.remove_user_from_room(target_room_id, public_id)

                # Send confirmation to leaving user
                await websocket.send_text(json.dumps({
                    "type": "room_left",
                    "room_id": target_room_id
                }))

                if was_deleted:
                    await manager.broadcast_room_deleted(target_room_id, "All members left. Group was closed.")
                else:
                    sys_msg = database.insert_message(
                        session_id="system",
                        public_id="system",
                        anon_name="SYSTEM",
                        anon_avatar="/api/animal/snow_leopard",
                        ip="127.0.0.1",
                        hostname="localhost",
                        mac="",
                        user_agent="",
                        device_summary="",
                        content=f"{animal['handle']} left the chat.",
                        room_id=target_room_id
                    )

                    remaining_members = database.get_room_members(target_room_id)
                    conn = database.get_db_connection()
                    cur = conn.cursor()
                    cur.execute("SELECT name FROM rooms WHERE room_id = ?", (target_room_id,))
                    r_row = cur.fetchone()
                    conn.close()
                    room_title = r_row["name"] if r_row else "Private Chat"

                    room_info = {
                        "room_id": target_room_id,
                        "name": room_title,
                        "members": remaining_members
                    }

                    await manager.broadcast_to_room(target_room_id, {
                        "type": "room_updated",
                        "room": room_info,
                        "system_message": sys_msg
                    })

                    await manager.broadcast_message(sys_msg)

            elif action == "delete_group":
                target_room_id = payload.get("room_id")
                if not target_room_id or target_room_id == "main" or target_room_id in database.PUBLIC_ROOMS:
                    continue

                conn = database.get_db_connection()
                cur = conn.cursor()
                cur.execute("SELECT created_by FROM rooms WHERE room_id = ?", (target_room_id,))
                r_row = cur.fetchone()
                conn.close()

                is_creator = bool(r_row and r_row["created_by"] == public_id)
                if not is_host and not is_creator:
                    await websocket.send_text(json.dumps({
                        "type": "error",
                        "message": "Only the group creator or admin can delete this group."
                    }))
                    continue

                await asyncio.to_thread(database.delete_room, target_room_id)
                await manager.broadcast_room_deleted(target_room_id, "This group was deleted by its creator." if is_creator else "This group was deleted by the admin.")

            elif action == "find_someone":
                # Find distinct online users other than the requester
                candidates = []
                seen_pids = set()
                for ws_t, info_t in manager.active_connections.items():
                    target_pid = info_t.get("public_id")
                    if target_pid and target_pid != public_id and target_pid not in seen_pids:
                        seen_pids.add(target_pid)
                        candidates.append(info_t)

                if not candidates:
                    await websocket.send_text(json.dumps({
                        "type": "find_someone_result",
                        "success": False,
                        "message": "No other users are currently online right now. Invite a friend to visit the website!"
                    }))
                    continue

                chosen = random.choice(candidates)
                target_public_id = chosen["public_id"]
                target_name = chosen.get("anon_name", "Anonymous")
                target_avatar = chosen.get("anon_avatar", "")

                invite_id = uuid.uuid4().hex[:8]
                manager.pending_invites[invite_id] = {
                    "from_id": public_id,
                    "from_name": animal["handle"],
                    "from_avatar": animal["avatar_url"],
                    "to_id": target_public_id,
                    "created_at": time.time(),
                    "is_random_match": True
                }

                # Send invite request to random user
                await manager.send_to_user(target_public_id, {
                    "type": "private_chat_invite",
                    "invite_id": invite_id,
                    "from_id": public_id,
                    "from_name": animal["handle"],
                    "from_avatar": animal["avatar_url"],
                    "is_random_match": True,
                    "room_name": f"{animal['handle']} & {target_name}"
                })

                # Notify requester of successful dispatch
                await websocket.send_text(json.dumps({
                    "type": "find_someone_result",
                    "success": True,
                    "target_name": target_name,
                    "target_avatar": target_avatar,
                    "message": f"Random match found! Private chat request sent to {target_name}. Waiting for them to accept..."
                }))

            elif action == "post_message":
                is_banned = await asyncio.to_thread(database.is_ip_banned, client_ip)
                if is_banned:
                    await websocket.send_text(json.dumps({"type": "error", "message": "You are banned."}))
                    break

                is_muted = await asyncio.to_thread(database.is_ip_muted, client_ip)
                if is_muted:
                    await websocket.send_text(json.dumps({"type": "error", "message": "You are currently muted by the host."}))
                    continue

                # Rate limit message posting (prevents flooding 500 connected users)
                if now - last_post_time < config.RATE_LIMIT_POST_SEC:
                    await websocket.send_text(json.dumps({"type": "error", "message": "Slow down! Wait a second before posting again."}))
                    continue
                last_post_time = now

                room_id = payload.get("room_id") or "main"
                clean_room = re.sub(r'[^a-zA-Z0-9_-]', '', str(room_id))[:50] or "main"
                if clean_room not in database.PUBLIC_ROOMS and not is_host:
                    is_in_room = await asyncio.to_thread(database.is_user_in_room, clean_room, public_id, is_host)
                    if not is_in_room:
                        await websocket.send_text(json.dumps({"type": "error", "message": "You are not a participant in this room."}))
                        continue

                content = (payload.get("content") or "").strip()
                # Intercept internal group rename commands e.g. __RENAME__:group_ba86c3d8:banana
                if content.startswith("__RENAME__:"):
                    parts = content.split(":", 2)
                    if len(parts) >= 2:
                        t_room = parts[1].strip()
                        n_name = parts[2].strip() if len(parts) > 2 else ""
                        await handle_room_rename(t_room, n_name, public_id, animal, client_ip, is_host, websocket)
                    continue

                # Enforce message character limit
                if len(content) > config.MAX_MESSAGE_LENGTH:
                    content = content[:config.MAX_MESSAGE_LENGTH]


                def is_valid_media_path(p):
                    if not p or not isinstance(p, str):
                        return False
                    if ".." in p or "\\" in p or "\x00" in p:
                        return False
                    if p.startswith("/uploads/") or p.startswith("/static/stickers/") or p.startswith("/static/gifs/"):
                        return True
                    if p.startswith("http://") or p.startswith("https://"):
                        return True
                    return False

                image_path = payload.get("image_path")

                # Auto-extract GIF/sticker/media URL if user sent it or Gboard pasted it as content
                if not image_path and content:
                    extracted_media = extract_media_url_from_text(content)
                    if extracted_media:
                        image_path = extracted_media
                        # Remove the media URL from content so it does not show as a text URL!
                        content = content.replace(extracted_media, "").strip()

                if not is_valid_media_path(image_path):
                    image_path = None

                if image_path:
                    # Resolve Tenor/Giphy page links to direct playable media URL without blocking event loop
                    image_path = await asyncio.to_thread(resolve_media_to_direct_url, image_path)
                    if not is_valid_media_path(image_path):
                        image_path = None

                image_thumb = payload.get("image_thumb")
                if not is_valid_media_path(image_thumb):
                    image_thumb = image_path if image_path else None
                elif image_thumb and ("tenor.com/view/" in image_thumb or "giphy.com/gifs/" in image_thumb):
                    image_thumb = image_path

                image_name = payload.get("image_name")
                if image_name:
                    image_name = re.sub(r'[^a-zA-Z0-9._ -]', '', str(image_name))[:60]
                elif image_path:
                    lower_p = image_path.lower()
                    if "sticker" in lower_p or lower_p.endswith(".svg"):
                        image_name = "Sticker"
                    elif "gif" in lower_p or "tenor" in lower_p or "giphy" in lower_p:
                        image_name = "GIF"
                    else:
                        image_name = "Media"

                image_size = payload.get("image_size")
                image_dims = payload.get("image_dims")
                
                reply_to = payload.get("reply_to")
                if reply_to is not None:
                    try:
                        reply_to = int(reply_to)
                    except (TypeError, ValueError):
                        reply_to = None

                if not content and not image_path:
                    continue

                msg_wallet = payload.get("wallet_address") or None
                msg_is_vip = payload.get("is_vip")
                conn_info = manager.active_connections.get(websocket, {})
                effective_is_vip = bool(conn_info.get("is_vip", False)) or (bool(msg_is_vip) if msg_is_vip is not None else False)

                new_msg = await asyncio.to_thread(
                    database.insert_message,
                    session_id=session_id,
                    public_id=public_id,
                    anon_name=animal["handle"],
                    anon_avatar=animal["avatar_url"],
                    ip=client_ip,
                    hostname=hostname,
                    mac=mac,
                    user_agent=websocket.headers.get("user-agent", ""),
                    device_summary=device_summary,
                    content=content,
                    image_path=image_path,
                    image_thumb=image_thumb,
                    image_name=image_name,
                    image_size=image_size,
                    image_dims=image_dims,
                    reply_to=reply_to,
                    room_id=clean_room,
                    wallet_address=msg_wallet,
                    is_vip=effective_is_vip,
                    college_id=college_id
                )

                await manager.broadcast_message(new_msg)

                # Autonomous Real-Time Security Threat & Auto-Moderator Hook (Scans chats according to active moderation level)
                asyncio.create_task(ai_admin.moderate_incoming_message(new_msg, manager=manager))

                # Autonomous AI In-Chat Admin Participation & Mention Handler (@ai, @admin, /ai):
                asyncio.create_task(ai_admin.handle_chat_mention(new_msg, manager=manager, is_host=is_host))

    except WebSocketDisconnect:
        manager.disconnect(websocket)
        remaining_conns = [ws for ws, info in manager.active_connections.items() if info.get("public_id") == public_id]
        if not remaining_conns and not is_host:
            deleted_rooms = await asyncio.to_thread(database.remove_user_from_all_rooms, public_id)
            for r_id in deleted_rooms:
                if r_id.startswith("dm_"):
                    await manager.broadcast_to_room(r_id, {
                        "type": "direct_chat_ended",
                        "room_id": r_id,
                        "message": f"Your 1-on-1 chat partner ({animal['handle']}) has disconnected. The chat has ended."
                    })
                else:
                    await manager.broadcast_to_room(r_id, {
                        "type": "room_deleted",
                        "room_id": r_id,
                        "message": "This group has been deleted because all members left."
                    })
    except Exception as ws_err:
        import logging
        logging.getLogger("uvicorn.error").error(f"WebSocket exception for {client_ip} ({animal['handle']}): {ws_err}", exc_info=True)
        manager.disconnect(websocket)
        remaining_conns = [ws for ws, info in manager.active_connections.items() if info.get("public_id") == public_id]
        if not remaining_conns and not is_host:
            deleted_rooms = await asyncio.to_thread(database.remove_user_from_all_rooms, public_id)
            for r_id in deleted_rooms:
                if r_id.startswith("dm_"):
                    await manager.broadcast_to_room(r_id, {
                        "type": "direct_chat_ended",
                        "room_id": r_id,
                        "message": f"Your 1-on-1 chat partner ({animal['handle']}) has disconnected. The chat has ended."
                    })
                else:
                    await manager.broadcast_to_room(r_id, {
                        "type": "room_deleted",
                        "room_id": r_id,
                        "message": "This group has been deleted because all members left."
                    })


# ==============================================================================
# 🚀 High-Performance Go Master Gateway Internal APIs (50,000 Concurrent Users)
# ==============================================================================

def _verify_internal_client(request: Request):
    """Enforces that internal accelerator endpoints can only be called from localhost and never via proxy/tunnel."""
    if request:
        host_hdr = (request.headers.get("host") or "").lower()
        if (
            request.headers.get("cf-ray")
            or request.headers.get("cf-connecting-ip")
            or request.headers.get("x-forwarded-for")
            or "trycloudflare" in host_hdr
            or "afterclass.bond" in host_hdr
        ):
            raise HTTPException(status_code=403, detail="Forbidden: internal endpoints cannot be accessed externally")
    client_host = request.client.host if request.client else ""
    if client_host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(status_code=403, detail="Forbidden: internal endpoints are restricted to localhost")


@app.post("/internal/ws_connect")
async def internal_ws_connect(request: Request):
    _verify_internal_client(request)
    data = await request.json()
    client_ip = data.get("ip") or "127.0.0.1"
    session_id = data.get("session_id") or ""
    user_agent = data.get("user_agent") or ""
    headers = data.get("headers") or {}
    cookies = data.get("cookies") or {}

    is_banned = await asyncio.to_thread(database.is_ip_banned, client_ip)
    if is_banned:
        return {"status": "banned", "message": "You are currently blocked by the host."}

    if not session_id or len(session_id) > 64 or not re.match(r'^[a-zA-Z0-9_-]+$', session_id):
        session_id = "sess_" + uuid.uuid4().hex[:16]

    # Strict host verification
    is_host = False
    verified_token = cookies.get("host_verified")
    if verified_token and hmac.compare_digest(str(verified_token), str(config.ADMIN_TOKEN_SECRET)):
        if not headers.get("cf-ray") and not headers.get("cf-connecting-ip"):
            is_host = True
    elif client_ip in ("127.0.0.1", "::1") and not headers.get("cf-ray") and not headers.get("cf-connecting-ip"):
        is_host = True

    req_pid = data.get("public_id") or headers.get("x-anon-public-id") or ""
    req_wallet = data.get("wallet_address") or headers.get("x-anon-wallet") or cookies.get("anon_wallet") or ""
    req_vip_token = cookies.get("vip_session_token") or headers.get("x-vip-token") or data.get("vip_token") or ""

    public_id, animal, is_vip, premium_features, prem = resolve_client_identity(
        client_ip=client_ip,
        session_id=session_id,
        requested_pid=req_pid,
        requested_wallet=req_wallet,
        vip_token=req_vip_token
    )

    hostname, mac = await asyncio.gather(
        asyncio.to_thread(network_intel.resolve_hostname_fast, client_ip),
        asyncio.to_thread(network_intel.get_mac_for_ip, client_ip)
    )
    intel = network_intel.parse_device_intel(user_agent)
    device_summary = intel["summary"]

    college_req, _ = get_request_college(request)
    cid_from_data = data.get("college_id")
    host_from_data = data.get("host") or headers.get("host") or headers.get("x-forwarded-host")
    if cid_from_data and cid_from_data in config.COLLEGES:
        active_college = config.COLLEGES[cid_from_data]
    elif host_from_data:
        active_college = config.get_college_by_host(host_from_data)
    else:
        active_college = college_req

    await asyncio.to_thread(database.upsert_identity, ip=client_ip, hostname=hostname, mac=mac, device_summary=device_summary)
    asyncio.create_task(background_record_ip(client_ip, user_agent))

    # Real-time Telemetry & Live Activity Push
    try:
        parsed_ua = analytics_engine.parse_user_agent_fast(user_agent)
        geo = network_intel.get_ip_intel_fast(client_ip)
        await asyncio.to_thread(
            database.upsert_session_record,
            session_id=session_id,
            public_id=public_id,
            ip=client_ip,
            user_agent=user_agent,
            os=parsed_ua["os"],
            browser=parsed_ua["browser"],
            device=parsed_ua["device"],
            country=geo.get("country", "Unknown"),
            country_code=geo.get("country_code", "XX"),
            city=geo.get("city", ""),
            asn=geo.get("asn", ""),
            isp=geo.get("isp", ""),
            is_ws=True
        )
        analytics_engine.push_live_event(
            event_type="USER_CONNECTED",
            source=f"USER_{public_id[:4]}",
            target=f"CAMPUS_{active_college['id'].upper()}",
            details=f"IP: {client_ip} ({animal['handle']})",
            severity="INFO"
        )
    except Exception:
        pass

    device_token = data.get("device_token") or cookies.get("anon_auth_token") or headers.get("x-device-token") or ""
    if not device_token or len(str(device_token)) < 20 or not re.match(r'^[a-zA-Z0-9_-]+$', str(device_token)):
        device_token = secrets.token_urlsafe(32)

    authorized_rooms = []
    if device_token:
        authorized_rooms = await asyncio.to_thread(database.get_authorized_rooms_for_device, device_token)
        for r_id in authorized_rooms:
            await asyncio.to_thread(database.add_user_to_room, r_id, public_id, animal["handle"], animal["avatar_url"])

    return {
        "status": "ok",
        "session_id": session_id,
        "public_id": public_id,
        "device_token": device_token,
        "authorized_rooms": authorized_rooms,
        "college_id": active_college["id"],
        "is_host": is_host,
        "is_vip": is_vip,
        "anon_name": animal["handle"],
        "avatar_url": animal["avatar_url"],
        "identity_event": {
            "type": "my_identity",
            "anon_name": animal["handle"],
            "animal_name": animal["name"],
            "sci_name": animal.get("sci_name", ""),
            "avatar_url": animal["avatar_url"],
            "public_id": public_id,
            "college": active_college,
            "is_host": is_host,
            "is_vip": is_vip,
            "is_reserved": bool(prem),
            "premium_features": premium_features
        }
    }


@app.post("/internal/ws_verify_room_auth")
async def internal_ws_verify_room_auth(request: Request):
    _verify_internal_client(request)
    data = await request.json()
    room_id = (data.get("room_id") or "").strip()
    device_token = (data.get("device_token") or "").strip()
    is_host = bool(data.get("is_host"))
    public_id = (data.get("public_id") or "").strip()

    if not room_id or room_id == "main" or room_id in database.PUBLIC_ROOMS:
        return {"authorized": True}

    is_auth = await asyncio.to_thread(database.is_device_authorized_for_room, room_id, device_token, is_host)
    if not is_auth and public_id and device_token:
        if await asyncio.to_thread(database.is_user_in_room, room_id, public_id, is_host=False):
            await asyncio.to_thread(database.authorize_device_for_room, room_id, device_token)
            is_auth = True

    return {"authorized": is_auth}


@app.post("/internal/ws_disconnect")
async def internal_ws_disconnect(request: Request):
    _verify_internal_client(request)
    data = await request.json()
    session_id = data.get("session_id")
    public_id = data.get("public_id")
    client_ip = data.get("ip") or ""
    if session_id:
        await asyncio.to_thread(database.terminate_session_db, session_id)
    if public_id:
        analytics_engine.push_live_event(
            event_type="USER_DISCONNECTED",
            source=f"USER_{public_id[:4]}",
            target="GATEWAY",
            details=f"Session disconnected ({client_ip})",
            severity="INFO"
        )
        deleted_rooms = await asyncio.to_thread(database.remove_user_from_all_rooms, public_id)
        for r_id in deleted_rooms:
            if r_id.startswith("dm_"):
                asyncio.create_task(notify_gateway({
                    "type": "direct_chat_ended",
                    "room_id": r_id,
                    "message": "Your 1-on-1 chat partner has disconnected. The chat has ended."
                }))
            else:
                asyncio.create_task(notify_gateway({
                    "type": "room_deleted",
                    "room_id": r_id,
                    "message": "This group has been deleted because all members left."
                }))
    return {"status": "ok"}


@app.post("/internal/ws_post")
async def internal_ws_post(request: Request):
    _verify_internal_client(request)
    data = await request.json()
    session_id = data.get("session_id")
    public_id = data.get("public_id")
    client_ip = data.get("ip") or "127.0.0.1"
    anon_name = data.get("anon_name") or "Anonymous"
    anon_avatar = data.get("avatar_url") or ""
    is_host = bool(data.get("is_host"))
    is_vip = bool(data.get("is_vip"))
    user_agent = data.get("user_agent") or ""
    college_id = data.get("college_id") or "mtisep"
    payload = data.get("payload") or data

    content = (payload.get("content") or payload.get("text") or data.get("text") or "").strip()
    if len(content) > config.MAX_MESSAGE_LENGTH:
        content = content[:config.MAX_MESSAGE_LENGTH]
    image_path = payload.get("image_path")
    image_thumb = payload.get("image_thumb")
    image_name = payload.get("image_name")
    image_size = payload.get("image_size")
    image_dims = payload.get("image_dims")
    room_id = payload.get("room_id") or data.get("room_id") or "main"
    clean_room = re.sub(r'[^a-zA-Z0-9_-]', '', str(room_id))[:32] or "main"

    reply_to = payload.get("reply_to")
    if reply_to is not None:
        try:
            reply_to = int(reply_to)
        except Exception:
            reply_to = None

    if not content and not image_path:
        return {"status": "empty"}

    device_token = (data.get("device_token") or "").strip()
    if clean_room not in database.PUBLIC_ROOMS and clean_room != "main":
        is_auth = await asyncio.to_thread(database.is_device_authorized_for_room, clean_room, device_token, is_host)
        if not is_auth:
            if device_token and await asyncio.to_thread(database.is_user_in_room, clean_room, public_id, is_host=False):
                await asyncio.to_thread(database.authorize_device_for_room, clean_room, device_token)
                is_auth = True
        if not is_auth:
            return JSONResponse(status_code=403, content={"status": "forbidden", "message": "Not authorized to send messages to this private room"})
        await asyncio.to_thread(database.add_user_to_room, clean_room, public_id, anon_name, anon_avatar)

    msg_wallet = payload.get("wallet_address") or None
    effective_is_vip = is_vip or bool(payload.get("is_vip"))

    ident = database.get_identity(client_ip) or {}
    hostname = ident.get("hostname", "")
    mac = ident.get("mac", "")
    device_summary = ident.get("device_summary", "")

    new_msg = await asyncio.to_thread(
        database.insert_message,
        session_id=session_id,
        public_id=public_id,
        anon_name=anon_name,
        anon_avatar=anon_avatar,
        ip=client_ip,
        hostname=hostname,
        mac=mac,
        user_agent=user_agent,
        device_summary=device_summary,
        content=content,
        image_path=image_path,
        image_thumb=image_thumb,
        image_name=image_name,
        image_size=image_size,
        image_dims=image_dims,
        reply_to=reply_to,
        room_id=clean_room,
        wallet_address=msg_wallet,
        is_vip=effective_is_vip,
        college_id=college_id
    )

    # Autonomous Real-Time AI Auto-Moderator Hook (Scans chats according to active moderation level)
    asyncio.create_task(ai_admin.moderate_incoming_message(new_msg, manager=manager))
    # Autonomous AI Chat Bot Participation
    asyncio.create_task(ai_admin.handle_chat_mention(new_msg, manager=manager, is_host=is_host))

    if clean_room not in database.PUBLIC_ROOMS and clean_room != "main":
        members = await asyncio.to_thread(database.get_room_members, clean_room)
        member_pids = [m["public_id"] for m in members]
    else:
        member_pids = []

    return {"status": "ok", "message": new_msg, "member_pids": member_pids}


@app.post("/internal/ws_react")
async def internal_ws_react(request: Request):
    _verify_internal_client(request)
    data = await request.json()
    session_id = data.get("session_id")
    payload = data.get("payload") or {}
    post_num = payload.get("post_num")
    emoji = payload.get("emoji")
    if post_num and emoji and len(emoji) <= 8:
        try:
            p_num = int(post_num)
            reactions = await asyncio.to_thread(database.toggle_reaction, p_num, emoji, session_id)
            return {
                "status": "ok",
                "room_id": payload.get("room_id", "main"),
                "broadcast": {
                    "type": "reaction_update",
                    "post_num": p_num,
                    "reactions": reactions
                }
            }
        except Exception:
            pass
    return {"status": "ignored"}


@app.post("/internal/ws_private")
async def internal_ws_private(request: Request):
    _verify_internal_client(request)
    data = await request.json()
    session_id = (data.get("session_id") or "").strip()
    client_ip = data.get("ip") or "127.0.0.1"
    public_id = (data.get("public_id") or "").strip()
    if not public_id and session_id:
        public_id = generate_public_id(client_ip, session_id)
    college_id = data.get("college_id") or "mtisep"
    device_token = (data.get("device_token") or "").strip()
    payload = data.get("payload") or data
    action = payload.get("action") or data.get("action")

    if action == "request_private_chat":
        target_public_id = payload.get("target_public_id")
        if not target_public_id or target_public_id == public_id:
            return {
                "status": "ok",
                "self_event": {"type": "error", "message": "Cannot chat with yourself."}
            }

        sender_animal = animal_avatars.get_animal_for_public_id(public_id)
        target_animal = animal_avatars.get_animal_for_public_id(target_public_id)

        invite_id = uuid.uuid4().hex[:8]
        manager.pending_invites[invite_id] = {
            "from_id": public_id,
            "from_name": payload.get("from_name") or sender_animal["handle"],
            "from_avatar": payload.get("from_avatar") or sender_animal["avatar_url"],
            "from_device_token": device_token,
            "to_id": target_public_id,
            "room_id": payload.get("room_id"),
            "is_group": bool(payload.get("room_id")),
            "room_name": payload.get("room_name"),
            "created_at": time.time()
        }

        return {
            "status": "ok",
            "self_event": {
                "type": "private_chat_sent",
                "target_name": target_animal["handle"],
                "is_group": bool(payload.get("room_id"))
            },
            "target_public_id": target_public_id,
            "private_event": {
                "type": "private_chat_invite",
                "invite_id": invite_id,
                "from_id": public_id,
                "from_public_id": public_id,
                "from_name": payload.get("from_name") or sender_animal["handle"],
                "from_avatar": payload.get("from_avatar") or sender_animal["avatar_url"],
                "is_group": bool(payload.get("room_id")),
                "room_name": payload.get("room_name")
            }
        }

    elif action == "find_someone":
        # Find online candidates other than the requester
        candidates = []
        seen_pids = set()
        gw_users = await get_live_gateway_online_users()
        for u in gw_users:
            t_pid = u.get("public_id")
            if t_pid and t_pid != public_id and t_pid not in seen_pids:
                seen_pids.add(t_pid)
                candidates.append(u)

        for ws_t, info_t in manager.active_connections.items():
            t_pid = info_t.get("public_id")
            if t_pid and t_pid != public_id and t_pid not in seen_pids:
                seen_pids.add(t_pid)
                candidates.append(info_t)

        if not candidates:
            return {
                "status": "ok",
                "self_event": {
                    "type": "find_someone_result",
                    "success": False,
                    "message": "No other users are currently online right now. Invite a friend to visit the website!"
                }
            }

        chosen = random.choice(candidates)
        target_public_id = chosen["public_id"]
        target_animal = animal_avatars.get_animal_for_public_id(target_public_id)
        target_name = chosen.get("anon_name") or target_animal["handle"]
        target_avatar = chosen.get("anon_avatar") or target_animal["avatar_url"]

        sender_animal = animal_avatars.get_animal_for_public_id(public_id)
        invite_id = uuid.uuid4().hex[:8]
        manager.pending_invites[invite_id] = {
            "from_id": public_id,
            "from_name": payload.get("from_name") or sender_animal["handle"],
            "from_avatar": payload.get("from_avatar") or sender_animal["avatar_url"],
            "from_device_token": device_token,
            "to_id": target_public_id,
            "room_id": None,
            "is_group": False,
            "room_name": f"{sender_animal['handle']} & {target_name}",
            "created_at": time.time()
        }

        return {
            "status": "ok",
            "self_event": {
                "type": "find_someone_result",
                "success": True,
                "target_name": target_name,
                "target_avatar": target_avatar,
                "message": f"Random match found! Private chat request sent to {target_name}. Waiting for them to accept..."
            },
            "target_public_id": target_public_id,
            "private_event": {
                "type": "private_chat_invite",
                "invite_id": invite_id,
                "from_id": public_id,
                "from_public_id": public_id,
                "from_name": payload.get("from_name") or sender_animal["handle"],
                "from_avatar": payload.get("from_avatar") or sender_animal["avatar_url"],
                "is_random_match": True,
                "room_name": f"{sender_animal['handle']} & {target_name}"
            }
        }

    elif action == "respond_private_chat":
        invite_id = payload.get("invite_id")
        accepted = bool(payload.get("accepted"))
        invite = manager.pending_invites.pop(invite_id, None)
        receiver_animal = animal_avatars.get_animal_for_public_id(public_id)

        if not invite:
            return {
                "status": "ok",
                "self_event": {"type": "error", "message": "Invite expired or already handled."}
            }

        sender_id = invite["from_id"]
        sender_name = invite["from_name"]
        sender_avatar = invite["from_avatar"]
        sender_device_token = invite.get("from_device_token")

        if not accepted:
            return {
                "status": "ok",
                "target_public_id": sender_id,
                "private_event": {
                    "type": "private_chat_declined",
                    "declined_by": receiver_animal["handle"],
                    "room_id": invite.get("room_id"),
                    "is_group": bool(invite.get("room_id"))
                }
            }

        if invite.get("room_id"):
            # Joining existing private group
            target_room_id = invite["room_id"]
            if device_token:
                await asyncio.to_thread(database.authorize_device_for_room, target_room_id, device_token)
            await asyncio.to_thread(database.add_user_to_room, target_room_id, public_id, receiver_animal["handle"], receiver_animal["avatar_url"])

            sys_msg = await asyncio.to_thread(database.insert_message,
                session_id="system",
                public_id="system",
                anon_name="SYSTEM",
                anon_avatar="/api/animal/snow_leopard",
                ip=client_ip,
                hostname="localhost",
                mac="",
                user_agent="",
                device_summary="",
                content=f"{receiver_animal['handle']} accepted the invite and joined the chat.",
                room_id=target_room_id,
                college_id=college_id
            )

            members = await asyncio.to_thread(database.get_room_members, target_room_id)
            conn = database.get_db_connection()
            cur = conn.cursor()
            cur.execute("SELECT name FROM rooms WHERE room_id = ?", (target_room_id,))
            r_row = cur.fetchone()
            conn.close()
            room_title = r_row["name"] if r_row else f"Group ({len(members)} users)"

            room_info = {
                "room_id": target_room_id,
                "name": room_title,
                "members": members,
                "is_public": False,
                "college_id": college_id
            }

            room_event = {
                "type": "room_joined",
                "room": room_info,
                "system_message": sys_msg
            }

            member_pids = [m["public_id"] for m in members]

            return {
                "status": "ok",
                "self_event": room_event,
                "target_public_id": sender_id,
                "private_event": room_event,
                "broadcast": {
                    "type": "room_updated",
                    "room": room_info,
                    "system_message": sys_msg
                },
                "room_id": target_room_id,
                "college_id": college_id,
                "member_pids": member_pids
            }

        else:
            # Creating a NEW 1-on-1 private room
            room_id = f"dm_{uuid.uuid4().hex[:8]}"
            room_name = f"Direct: {sender_name} & {receiver_animal['handle']}"
            members = [
                {"public_id": sender_id, "anon_name": sender_name, "anon_avatar": sender_avatar},
                {"public_id": public_id, "anon_name": receiver_animal["handle"], "anon_avatar": receiver_animal["avatar_url"]}
            ]
            room_data = await asyncio.to_thread(database.create_private_room, room_id, room_name, sender_id, members, college_id)
            room_data["is_direct"] = True
            room_data["is_group"] = False
            room_data["is_public"] = False

            # Authorize persistent device tokens for BOTH participants
            if sender_device_token:
                await asyncio.to_thread(database.authorize_device_for_room, room_id, sender_device_token)
            if device_token:
                await asyncio.to_thread(database.authorize_device_for_room, room_id, device_token)

            sys_msg = await asyncio.to_thread(database.insert_message,
                session_id="system",
                public_id="system",
                anon_name="SYSTEM",
                anon_avatar="/api/animal/snow_leopard",
                ip=client_ip,
                hostname="localhost",
                mac="",
                user_agent="",
                device_summary="",
                content=f"🔒 1-on-1 private chat established between {sender_name} and {receiver_animal['handle']}. Only participants can view these messages.",
                room_id=room_id,
                college_id=college_id
            )

            room_event = {
                "type": "room_joined",
                "room": room_data,
                "system_message": sys_msg,
                "is_direct": True
            }

            return {
                "status": "ok",
                "self_event": room_event,
                "target_public_id": sender_id,
                "private_event": room_event,
                "room_id": room_id,
                "college_id": college_id,
                "member_pids": [sender_id, public_id]
            }

@app.post("/internal/ws_room")
async def internal_ws_room(request: Request):
    _verify_internal_client(request)
    data = await request.json()
    session_id = (data.get("session_id") or "").strip()
    client_ip = data.get("ip") or "127.0.0.1"
    public_id = (data.get("public_id") or "").strip()
    if not public_id and session_id:
        public_id = generate_public_id(client_ip, session_id)
    anon_name = data.get("anon_name") or "Anonymous"
    anon_avatar = data.get("avatar_url") or ""
    is_host = bool(data.get("is_host"))
    college_id = data.get("college_id") or "mtisep"
    device_token = (data.get("device_token") or "").strip()
    payload = data.get("payload") or data
    action = payload.get("action") or data.get("action")

    if action == "create_group":
        group_name = (payload.get("name") or payload.get("group_name") or "").strip()
        group_type = str(payload.get("group_type") or payload.get("type") or "public").lower().strip()
        is_personal = (group_type in ("personal", "personnel", "private") or payload.get("is_public") is False or payload.get("is_personal") is True)
        is_public = not is_personal

        if not group_name or group_name.lower() in ("group", "new group", "private group", "chat"):
            group_name = database.generate_random_group_name()
        else:
            group_name = re.sub(r'[^\w\s\-\.\#\&\(\)]', '', group_name)[:50].strip() or database.generate_random_group_name()

        room_id = f"group_{uuid.uuid4().hex[:8]}"
        members = [
            {"public_id": public_id, "anon_name": anon_name, "anon_avatar": anon_avatar}
        ]
        room_data = await asyncio.to_thread(database.create_normal_group, room_id, group_name, public_id, members, college_id, is_public=is_public)
        if device_token:
            await asyncio.to_thread(database.authorize_device_for_room, room_id, device_token)

        group_desc = "personal group (hidden from group list)" if is_personal else "public group"
        sys_msg = await asyncio.to_thread(
            database.insert_message,
            session_id="system",
            public_id="system",
            anon_name="SYSTEM",
            anon_avatar="/api/animal/snow_leopard",
            ip="127.0.0.1",
            hostname="localhost",
            mac="",
            user_agent="",
            device_summary="",
            content=f"Created {group_desc} '{group_name}'. This group auto-deletes after 24 hours.",
            room_id=room_id
        )

        resp = {
            "status": "ok",
            "self_event": {
                "type": "room_joined",
                "room": room_data,
                "system_message": sys_msg
            }
        }
        if is_public:
            resp["all_broadcast"] = {
                "type": "room_created",
                "room": room_data
            }
            resp["college_id"] = college_id
        return resp

    elif action == "create_premium_group":
        if not is_host:
            return {"status": "error", "self_event": {"type": "error", "message": "Permission denied: Only admin can create premium groups."}}

        group_name = (payload.get("name") or "VIP Premium Group").strip()
        group_name = re.sub(r'[^\w\s\-\.\#\&\(\)]', '', group_name)[:50].strip() or "VIP Premium Group"
        room_id = f"prem_{uuid.uuid4().hex[:8]}"
        members = [
            {"public_id": public_id, "anon_name": anon_name, "anon_avatar": anon_avatar}
        ]
        room_data = await asyncio.to_thread(database.create_premium_group, room_id, group_name, "admin", members, college_id)
        if device_token:
            await asyncio.to_thread(database.authorize_device_for_room, room_id, device_token)

        sys_msg = await asyncio.to_thread(
            database.insert_message,
            session_id="system",
            public_id="system",
            anon_name="SYSTEM",
            anon_avatar="/api/animal/snow_leopard",
            ip="127.0.0.1",
            hostname="localhost",
            mac="",
            user_agent="",
            device_summary="",
            content=f"Created secret premium group '{group_name}'. Only admin can add or remove members.",
            room_id=room_id
        )

        return {
            "status": "ok",
            "self_event": {
                "type": "room_joined",
                "room": room_data,
                "system_message": sys_msg
            },
            "college_id": college_id
        }

    elif action in ("join_group", "join_room"):
        target_room_id = payload.get("room_id")
        if not target_room_id or target_room_id == "main" or target_room_id in database.PUBLIC_ROOMS:
            return {"status": "error"}

        is_prem = await asyncio.to_thread(database.is_room_premium, target_room_id)
        if is_prem and not is_host:
            return {"status": "error", "self_event": {"type": "error", "message": "This is a private premium group. Only admin can add members."}}

        conn = database.get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT * FROM rooms WHERE room_id = ?", (target_room_id,))
        r_row = cur.fetchone()
        conn.close()

        if not r_row:
            return {
                "status": "ok",
                "self_event": {
                    "type": "room_deleted",
                    "room_id": target_room_id,
                    "redirect_room": "main",
                    "reason": "Group not found or has expired. Redirecting to Public Board."
                }
            }

        now_iso = datetime.utcnow().isoformat()
        r_dict = dict(r_row) if r_row else {}
        is_expired = bool(r_dict and r_dict.get("expires_at") and r_dict["expires_at"] <= now_iso)
        if is_expired:
            if not is_prem:
                await asyncio.to_thread(database.delete_room, target_room_id)
                await manager.broadcast_room_deleted(target_room_id, "This group has expired.")
            return {
                "status": "ok",
                "self_event": {
                    "type": "room_deleted",
                    "room_id": target_room_id,
                    "redirect_room": "main",
                    "reason": "This group has expired. Redirecting to Public Board."
                }
            }

        # Verify authorization for private groups
        is_room_public = bool(r_dict.get("is_public") == 1 and not is_prem)
        if not is_room_public:
            is_auth = await asyncio.to_thread(database.is_device_authorized_for_room, target_room_id, device_token, is_host)
            if not is_auth:
                if device_token and await asyncio.to_thread(database.is_user_in_room, target_room_id, public_id, is_host=False):
                    await asyncio.to_thread(database.authorize_device_for_room, target_room_id, device_token)
                    is_auth = True
            if not is_auth:
                return {
                    "status": "forbidden",
                    "self_event": {"type": "error", "message": "Not authorized to join this private room."}
                }

        await asyncio.to_thread(database.add_user_to_room, target_room_id, public_id, anon_name, anon_avatar)

        room_data = dict(r_row)
        room_data["members"] = await asyncio.to_thread(database.get_room_members, target_room_id)
        room_data["is_member"] = True
        room_data["is_premium"] = bool(room_data.get("is_premium", 0))

        sys_msg = await asyncio.to_thread(
            database.insert_message,
            session_id="system",
            public_id="system",
            anon_name="SYSTEM",
            anon_avatar="/api/animal/snow_leopard",
            ip="127.0.0.1",
            hostname="localhost",
            mac="",
            user_agent="",
            device_summary="",
            content=f"{anon_name} joined the group.",
            room_id=target_room_id
        )

        member_pids = [m["public_id"] for m in room_data["members"]]

        return {
            "status": "ok",
            "self_event": {
                "type": "room_joined",
                "room": room_data,
                "system_message": sys_msg
            },
            "broadcast": {
                "type": "room_updated",
                "room": room_data,
                "system_message": sys_msg
            },
            "room_id": target_room_id,
            "member_pids": member_pids,
            "college_id": college_id
        }

    elif action == "leave_room":
        target_room_id = payload.get("room_id")
        if not target_room_id or target_room_id == "main" or target_room_id in database.PUBLIC_ROOMS:
            return {"status": "error"}

        if device_token:
            await asyncio.to_thread(database.revoke_device_authorization, target_room_id, device_token)

        if target_room_id.startswith("dm_"):
            existing_members = await asyncio.to_thread(database.get_room_members, target_room_id)
            all_member_pids = [m["public_id"] for m in existing_members]
            await asyncio.to_thread(database.close_direct_room, target_room_id)
            return {
                "status": "ok",
                "self_event": {
                    "type": "direct_chat_ended",
                    "room_id": target_room_id,
                    "message": "You left the 1-on-1 private chat. The session has ended."
                },
                "broadcast": {
                    "type": "direct_chat_ended",
                    "room_id": target_room_id,
                    "message": f"Your 1-on-1 chat partner ({anon_name}) left the conversation. The chat has ended."
                },
                "room_id": target_room_id,
                "member_pids": all_member_pids,
                "college_id": college_id
            }

        await asyncio.to_thread(database.remove_user_from_room, target_room_id, public_id)
        updated_members = await asyncio.to_thread(database.get_room_members, target_room_id)

        conn = database.get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT * FROM rooms WHERE room_id = ?", (target_room_id,))
        r_row = cur.fetchone()
        conn.close()

        room_data = dict(r_row) if r_row else {"room_id": target_room_id}
        room_data["members"] = updated_members

        sys_msg = await asyncio.to_thread(
            database.insert_message,
            session_id="system",
            public_id="system",
            anon_name="SYSTEM",
            anon_avatar="/api/animal/snow_leopard",
            ip="127.0.0.1",
            hostname="localhost",
            mac="",
            user_agent="",
            device_summary="",
            content=f"{anon_name} left the group.",
            room_id=target_room_id
        )

        member_pids = [m["public_id"] for m in updated_members]

        return {
            "status": "ok",
            "self_event": {
                "type": "room_left",
                "room_id": target_room_id
            },
            "broadcast": {
                "type": "room_updated",
                "room": room_data,
                "system_message": sys_msg
            },
            "room_id": target_room_id,
            "member_pids": member_pids,
            "college_id": college_id
        }

    elif action == "add_user_to_room":
        target_room_id = payload.get("room_id")
        target_public_id = payload.get("target_public_id")
        if not target_room_id or not target_public_id:
            return {"status": "error"}

        if not is_host:
            is_caller_auth = await asyncio.to_thread(database.is_device_authorized_for_room, target_room_id, device_token, is_host)
            if not is_caller_auth:
                if device_token and await asyncio.to_thread(database.is_user_in_room, target_room_id, public_id, is_host):
                    await asyncio.to_thread(database.authorize_device_for_room, target_room_id, device_token)
                    is_caller_auth = True
            if not is_caller_auth:
                return {
                    "status": "error",
                    "self_event": {"type": "error", "message": "You must be a member of this room to invite others."}
                }

        is_already = await asyncio.to_thread(database.is_user_in_room, target_room_id, target_public_id, False)
        if is_already:
            return {
                "status": "ok",
                "self_event": {"type": "info", "message": "User is already in this group."}
            }

        target_animal = animal_avatars.get_animal_for_public_id(target_public_id)
        target_name = target_animal["handle"]
        target_avatar = target_animal["avatar_url"]

        conn = database.get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT * FROM rooms WHERE room_id = ?", (target_room_id,))
        r_row = cur.fetchone()
        conn.close()

        room_title = r_row["name"] if r_row else "Group Chat"

        if not is_host:
            # Regular users cannot force-add others without their consent.
            # Send an invitation that requires the recipient's explicit agreement.
            invite_id = uuid.uuid4().hex[:8]
            manager.pending_invites[invite_id] = {
                "from_id": public_id,
                "from_name": anon_name,
                "from_avatar": anon_avatar,
                "from_device_token": device_token,
                "to_id": target_public_id,
                "room_id": target_room_id,
                "is_group": True,
                "room_name": room_title,
                "created_at": time.time()
            }

            return {
                "status": "ok",
                "self_event": {
                    "type": "private_chat_sent",
                    "target_name": target_name,
                    "is_group": True
                },
                "target_public_id": target_public_id,
                "private_event": {
                    "type": "private_chat_invite",
                    "invite_id": invite_id,
                    "from_id": public_id,
                    "from_public_id": public_id,
                    "from_name": anon_name,
                    "from_avatar": anon_avatar,
                    "is_group": True,
                    "room_name": room_title
                }
            }

        # Admin override
        await asyncio.to_thread(database.add_user_to_room, target_room_id, target_public_id, target_name, target_avatar)

        updated_members = await asyncio.to_thread(database.get_room_members, target_room_id)
        room_data = dict(r_row) if r_row else {"room_id": target_room_id, "name": room_title}
        room_data["members"] = updated_members
        room_data["is_member"] = True
        room_data["is_premium"] = bool(room_data.get("is_premium", 0))

        sys_msg = await asyncio.to_thread(
            database.insert_message,
            session_id="system",
            public_id="system",
            anon_name="SYSTEM",
            anon_avatar="/api/animal/snow_leopard",
            ip="127.0.0.1",
            hostname="localhost",
            mac="",
            user_agent="",
            device_summary="",
            content=f"Admin added {target_name} to the group.",
            room_id=target_room_id
        )

        member_pids = [m["public_id"] for m in updated_members]

        return {
            "status": "ok",
            "self_event": {"type": "info", "message": f"Added {target_name} to {room_title}."},
            "target_public_id": target_public_id,
            "private_event": {
                "type": "room_joined",
                "room": room_data,
                "system_message": sys_msg
            },
            "broadcast": {
                "type": "room_updated",
                "room": room_data,
                "system_message": sys_msg
            },
            "room_id": target_room_id,
            "member_pids": member_pids,
            "college_id": college_id
        }

    elif action == "delete_group":
        target_room_id = payload.get("room_id")
        if not target_room_id or target_room_id == "main" or target_room_id in database.PUBLIC_ROOMS:
            return {"status": "error"}

        conn = database.get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT created_by FROM rooms WHERE room_id = ?", (target_room_id,))
        r_row = cur.fetchone()
        conn.close()

        is_creator = bool(r_row and r_row["created_by"] == public_id)
        if not is_host and not is_creator:
            return {"status": "error", "self_event": {"type": "error", "message": "Permission denied: Only the group creator or admin can delete this group."}}

        await asyncio.to_thread(database.delete_room, target_room_id)
        return {
            "status": "ok",
            "all_broadcast": {
                "type": "room_deleted",
                "room_id": target_room_id,
                "reason": "This group was deleted by its creator." if is_creator else "This group has been permanently deleted by the host admin."
            },
            "college_id": college_id
        }

    return {"status": "ignored"}


@app.post("/internal/ws_overview")
async def internal_ws_overview(request: Request):
    _verify_internal_client(request)
    data = await request.json()
    is_host = bool(data.get("is_host"))
    client_ip = data.get("ip") or "127.0.0.1"
    if not is_host and client_ip not in ("127.0.0.1", "::1", "localhost"):
        return {
            "status": "error",
            "self_event": {"type": "error", "message": "Host only"}
        }

    ws_count = await get_live_gateway_ws_count()
    online_users_list = await get_live_gateway_online_users()
    online_count = len(online_users_list) if online_users_list else ws_count
    data_overview = await asyncio.to_thread(analytics_engine.get_overview_analytics, online_count, ws_count)
    return {
        "status": "ok",
        "self_event": {
            "type": "admin_overview_telemetry",
            "data": data_overview
        }
    }


