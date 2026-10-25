#!/usr/bin/env python3
"""
High-performance Static & Video Streaming Server for Fun Games
Supports HTTP 206 Partial Content (Range requests) for smooth video playback.
"""
import http.server
import io
import os
import socketserver
import json
import sys
import html
import random
import time
import math
import threading

space_lock = threading.Lock()

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 3001
DIRECTORY = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "fun")

class RangeHTTPRequestHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=DIRECTORY, **kwargs)

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        clean_path = self.path.split("?")[0].rstrip("/")

        # Redirect legacy /fun subpath directly to root on fun domain
        if clean_path in ("/fun", "/fun/index.html"):
            self.send_response(301)
            self.send_header("Location", "/")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            return

        # Space messages API
        if clean_path in ("/api/space/messages", "/space/api/messages", "/messages.json"):
            messages_file = os.path.join(DIRECTORY, "space", "messages.json")
            os.makedirs(os.path.dirname(messages_file), exist_ok=True)
            with space_lock:
                if os.path.exists(messages_file):
                    try:
                        with open(messages_file, "r", encoding="utf-8") as f:
                            msgs = json.load(f)
                    except Exception:
                        msgs = []
                else:
                    msgs = []

            data = json.dumps({"status": "ok", "messages": msgs}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)
            return

        # Auto-discover photos in fun/surprise/images/
        if clean_path in ("/surprise/api/images", "/api/surprise-images"):
            images_dir = os.path.join(DIRECTORY, "surprise", "images")
            valid_exts = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".bmp"}
            img_list = []
            if os.path.isdir(images_dir):
                for f in sorted(os.listdir(images_dir)):
                    ext = os.path.splitext(f)[1].lower()
                    if ext in valid_exts and not f.startswith("."):
                        img_list.append(f"/surprise/images/{f}")

            # Keep images.json manifest synchronized
            try:
                manifest_path = os.path.join(images_dir, "images.json")
                with open(manifest_path, "w") as mf:
                    json.dump(img_list, mf, indent=2)
            except Exception:
                pass

            data = json.dumps(img_list).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)
            return

        return super().do_GET()

    def do_POST(self):
        clean_path = self.path.split("?")[0].rstrip("/")

        # Forward Game Telemetry Heartbeats to main backend
        if clean_path in ("/api/games/heartbeat", "/games/heartbeat"):
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            client_ip = self.headers.get("cf-connecting-ip") or self.headers.get("x-forwarded-for") or self.client_address[0]
            ua_str = self.headers.get("user-agent") or ""
            try:
                import urllib.request
                req = urllib.request.Request(
                    "http://127.0.0.1:8001/api/games/heartbeat",
                    data=raw,
                    headers={
                        "Content-Type": "application/json",
                        "X-Forwarded-For": client_ip,
                        "User-Agent": ua_str
                    }
                )
                with urllib.request.urlopen(req, timeout=2.0) as resp:
                    resp_data = resp.read()
                    self.send_response(resp.status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.send_header("Content-Length", str(len(resp_data)))
                    self.end_headers()
                    self.wfile.write(resp_data)
                    return
            except Exception:
                fallback = json.dumps({"status": "ok", "fallback": True}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Length", str(len(fallback)))
                self.end_headers()
                self.wfile.write(fallback)
                return

        # Submit new thought in Space
        if clean_path in ("/api/space/messages", "/space/api/messages"):
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length).decode("utf-8")
            try:
                payload = json.loads(raw)
            except Exception:
                payload = {}

            text = payload.get("text", "").strip()
            if not text or len(text) > 140:
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": "Text must be 1-140 characters"}).encode("utf-8"))
                return

            safe_text = html.escape(text)
            messages_file = os.path.join(DIRECTORY, "space", "messages.json")
            os.makedirs(os.path.dirname(messages_file), exist_ok=True)

            with space_lock:
                if os.path.exists(messages_file):
                    try:
                        with open(messages_file, "r", encoding="utf-8") as f:
                            msgs = json.load(f)
                    except Exception:
                        msgs = []
                else:
                    msgs = []

                req_x = payload.get("x")
                req_y = payload.get("y")
                req_z = payload.get("z")

                if req_x is not None and req_y is not None:
                    final_x = round(float(req_x), 1)
                    final_y = round(float(req_y), 1)
                else:
                    # Organic spiral positioning away from center
                    count = len(msgs)
                    angle = count * 2.399963
                    radius = 200 + count * 28 + random.uniform(-30, 30)
                    final_x = round(radius * math.cos(angle), 1)
                    final_y = round(radius * math.sin(angle), 1)

                final_z = float(req_z) if req_z is not None else round(random.uniform(0.85, 1.18), 2)

                new_msg = {
                    "id": "m_" + str(int(time.time() * 1000)) + "_" + str(random.randint(100, 999)),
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
                    with open(messages_file, "w", encoding="utf-8") as f:
                        json.dump(msgs, f, indent=2)
                except Exception:
                    pass

            try:
                import urllib.request
                bdata = json.dumps({"type": "space_message", "message": new_msg, "public_message": new_msg}).encode("utf-8")
                breq = urllib.request.Request("http://127.0.0.1:8000/internal/broadcast", data=bdata, headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(breq, timeout=1.0):
                    pass
            except Exception:
                pass

            data = json.dumps({"status": "ok", "message": new_msg}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)
            return

        # Delete Space thought
        if clean_path in ("/api/space/messages/delete", "/space/api/messages/delete", "/api/admin/space/delete"):
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length).decode("utf-8")
            try:
                payload = json.loads(raw)
            except Exception:
                payload = {}
            target_id = payload.get("id")
            delete_all = payload.get("all", False)
            messages_file = os.path.join(DIRECTORY, "space", "messages.json")
            os.makedirs(os.path.dirname(messages_file), exist_ok=True)
            with space_lock:
                if os.path.exists(messages_file):
                    try:
                        with open(messages_file, "r", encoding="utf-8") as f:
                            msgs = json.load(f)
                    except Exception:
                        msgs = []
                else:
                    msgs = []
                if delete_all:
                    msgs = []
                elif target_id:
                    msgs = [m for m in msgs if str(m.get("id")) != str(target_id)]
                try:
                    with open(messages_file, "w", encoding="utf-8") as f:
                        json.dump(msgs, f, indent=2)
                except Exception:
                    pass

            try:
                import urllib.request
                bdata = json.dumps({"type": "space_delete", "id": target_id, "delete_all": delete_all, "public_message": {"id": target_id, "delete_all": delete_all}}).encode("utf-8")
                breq = urllib.request.Request("http://127.0.0.1:8000/internal/broadcast", data=bdata, headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(breq, timeout=1.0):
                    pass
            except Exception:
                pass

            data = json.dumps({"status": "ok", "deleted_id": target_id, "remaining": len(msgs)}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)
            return

        # Resonate / Echo reaction to a thought
        if clean_path in ("/api/space/react", "/space/api/react"):
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length).decode("utf-8")
            try:
                payload = json.loads(raw)
            except Exception:
                payload = {}
            msg_id = payload.get("id")

            messages_file = os.path.join(DIRECTORY, "space", "messages.json")
            os.makedirs(os.path.dirname(messages_file), exist_ok=True)
            updated_echoes = 1
            with space_lock:
                if os.path.exists(messages_file):
                    try:
                        with open(messages_file, "r", encoding="utf-8") as f:
                            msgs = json.load(f)
                    except Exception:
                        msgs = []
                    for m in msgs:
                        if m.get("id") == msg_id:
                            m["echoes"] = m.get("echoes", 0) + 1
                            updated_echoes = m["echoes"]
                            break
                    try:
                        with open(messages_file, "w", encoding="utf-8") as f:
                            json.dump(msgs, f, indent=2)
                    except Exception:
                        pass

            data = json.dumps({"status": "ok", "id": msg_id, "echoes": updated_echoes}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)
            return

        if self.path == "/api/save_snap":
            import base64
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length).decode("utf-8")
            if "," in raw:
                raw = raw.split(",", 1)[1]
            with open("/home/prajwal/anonchat/move_snap.png", "wb") as f:
                f.write(base64.b64decode(raw))
            self.send_response(200)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            return
        self.send_error(404)

    def end_headers(self):
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Access-Control-Allow-Origin", "*")
        clean_p = self.path.split("?")[0]
        if clean_p.endswith(".html") or clean_p.endswith(".css") or clean_p == "/" or "/life" in clean_p:
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
        super().end_headers()

    def send_head(self):
        path = self.translate_path(self.path)
        if os.path.isdir(path):
            return super().send_head()
        if not os.path.exists(path):
            return super().send_head()

        range_header = self.headers.get("Range")
        if not range_header or not range_header.startswith("bytes="):
            return super().send_head()

        try:
            f = open(path, "rb")
        except OSError:
            self.send_error(404, "File not found")
            return None

        total_length = os.path.getsize(path)
        range_val = range_header.split("=")[1].strip()
        parts = range_val.split("-")
        try:
            start = int(parts[0]) if parts[0] else 0
            end = int(parts[1]) if len(parts) > 1 and parts[1] else total_length - 1
        except ValueError:
            start = 0
            end = total_length - 1

        if start >= total_length or end >= total_length or start > end:
            self.send_error(416, "Requested Range Not Satisfiable")
            self.send_header("Content-Range", f"bytes */{total_length}")
            self.end_headers()
            f.close()
            return None

        content_length = end - start + 1
        self.send_response(206)
        self.send_header("Content-type", self.guess_type(path))
        self.send_header("Content-Range", f"bytes {start}-{end}/{total_length}")
        self.send_header("Content-Length", str(content_length))
        self.end_headers()

        f.seek(start)
        return io.BytesIO(f.read(content_length))

if __name__ == "__main__":
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer(("127.0.0.1", PORT), RangeHTTPRequestHandler) as httpd:
        print(f"🎮 Fun Games Streaming Server running on http://127.0.0.1:{PORT}")
        print(f"📂 Serving: {DIRECTORY}")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
