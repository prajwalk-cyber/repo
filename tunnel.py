import os
import re
import sys
import time
import signal
import subprocess
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
URL_FILE = BASE_DIR / ".tunnel_url"
PID_FILE = BASE_DIR / ".tunnel.pid"
LOG_FILE = BASE_DIR / "tunnel.log"
DOMAIN_FILE = BASE_DIR / ".tunnel_domain"
TOKEN_FILE = BASE_DIR / ".tunnel_token"

CLOUDFLARED_BIN = (
    "/sbin/cloudflared" if Path("/sbin/cloudflared").exists()
    else (str(Path.home() / ".local/bin/cloudflared") if (Path.home() / ".local/bin/cloudflared").exists()
    else "cloudflared")
)


def is_systemd_service_active() -> bool:
    """Check if the systemd cloudflared service is actively running."""
    try:
        res = subprocess.run(
            ["systemctl", "is-active", "--quiet", "cloudflared"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )
        return res.returncode == 0
    except Exception:
        return False


def is_quick_tunnel_running() -> bool:
    """Check if a manual background quick tunnel process is alive."""
    if not PID_FILE.exists():
        return False
    try:
        pid = int(PID_FILE.read_text(encoding="utf-8").strip())
        os.kill(pid, 0)
        return True
    except (ValueError, ProcessLookupError, PermissionError):
        return False


def is_tunnel_running() -> bool:
    """Check if any tunnel (systemd service or manual quick tunnel) is active."""
    return is_systemd_service_active() or is_quick_tunnel_running()


def get_public_url() -> str:
    """Return configured custom domain or cached public quick tunnel URL."""
    # 1. Custom configured domain (.tunnel_domain)
    if DOMAIN_FILE.exists():
        try:
            dom = DOMAIN_FILE.read_text(encoding="utf-8").strip()
            if dom:
                if not dom.startswith("http://") and not dom.startswith("https://"):
                    dom = "https://" + dom
                return dom.rstrip("/")
        except Exception:
            pass

    # 2. Environment variable
    env_dom = os.getenv("CLOUDFLARE_DOMAIN") or os.getenv("PUBLIC_URL")
    if env_dom:
        env_dom = env_dom.strip()
        if not env_dom.startswith("http://") and not env_dom.startswith("https://"):
            env_dom = "https://" + env_dom
        return env_dom.rstrip("/")

    # 3. Quick tunnel URL (.tunnel_url)
    if URL_FILE.exists():
        try:
            url = URL_FILE.read_text(encoding="utf-8").strip()
            if url.startswith("https://"):
                return url
        except Exception:
            pass

    return ""


def stop_tunnel():
    """Stop running manual quick tunnel process cleanly."""
    if PID_FILE.exists():
        try:
            pid = int(PID_FILE.read_text(encoding="utf-8").strip())
            os.kill(pid, signal.SIGTERM)
            time.sleep(0.3)
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        except Exception:
            pass
        finally:
            PID_FILE.unlink(missing_ok=True)

    try:
        URL_FILE.unlink(missing_ok=True)
    except Exception:
        pass


def start_tunnel_background(port: int = 8000, timeout: int = 30) -> str:
    """Start background tunnel (uses active Cloudflare service or launches quick tunnel)."""
    # If systemd cloudflared service is already active, return the configured domain
    if is_systemd_service_active():
        pub = get_public_url()
        return pub

    # If manual quick tunnel already running
    if is_quick_tunnel_running():
        pub = get_public_url()
        if pub:
            return pub
        stop_tunnel()

    stop_tunnel()
    log_fd = open(LOG_FILE, "w", encoding="utf-8")

    # Cloudflare Quick Tunnel (trycloudflare.com)
    cmd = [CLOUDFLARED_BIN, "tunnel", "--url", f"http://127.0.0.1:{port}"]
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=log_fd,
            stderr=subprocess.STDOUT,
            text=True,
            preexec_fn=os.setpgrp
        )
        PID_FILE.write_text(str(proc.pid), encoding="utf-8")
    except FileNotFoundError:
        print(f"[-] '{CLOUDFLARED_BIN}' not found. Please install cloudflared.")
        return ""

    start_time = time.time()
    url = ""
    while time.time() - start_time < timeout:
        if proc.poll() is not None:
            break
        if LOG_FILE.exists():
            try:
                content = LOG_FILE.read_text(encoding="utf-8", errors="ignore")
                matches = re.findall(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com", content)
                if matches:
                    url = matches[-1]
                    URL_FILE.write_text(url, encoding="utf-8")
                    break
            except Exception:
                pass
        time.sleep(0.4)

    return url


def set_domain(domain: str):
    """Save the Cloudflare custom domain/subdomain."""
    clean = domain.strip().replace("http://", "").replace("https://", "").rstrip("/")
    if not clean:
        print("[-] Invalid domain specified.")
        return
    full_url = f"https://{clean}"
    DOMAIN_FILE.write_text(full_url, encoding="utf-8")
    URL_FILE.write_text(full_url, encoding="utf-8")
    print(f"[+] Saved Cloudflare domain: {full_url}")
    if is_systemd_service_active():
        print("[+] Cloudflare Tunnel system service is running and ready.")
    else:
        print("[*] Make sure your Cloudflare Tunnel is connected to this hostname.")


def clear_tunnel():
    """Remove tunnel domain configurations and stop manual tunnel."""
    DOMAIN_FILE.unlink(missing_ok=True)
    URL_FILE.unlink(missing_ok=True)
    TOKEN_FILE.unlink(missing_ok=True)
    stop_tunnel()
    print("[+] Cleared tunnel domain configuration.")


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    port = int(os.getenv("PORT", 8000))

    if action == "status":
        sys_active = is_systemd_service_active()
        quick_active = is_quick_tunnel_running()
        url = get_public_url()

        print("==================================================")
        print("         Cloudflare Tunnel Status                ")
        print("==================================================")
        if sys_active:
            print("  Cloudflare Service (systemd): ACTIVE (Running)")
        elif quick_active:
            print("  Cloudflare Quick Tunnel:      ACTIVE (Running)")
        else:
            print("  Cloudflare Tunnel:            INACTIVE")

        if url:
            print(f"  Public Domain / URL:          {url}")
        else:
            print("  Public Domain / URL:          Not configured")
            if sys_active:
                print("  Tip: Run './tunnel.sh set-domain <your-hostname>' to register your domain.")
        print("==================================================")

    elif action == "start":
        if is_systemd_service_active():
            print("[+] Cloudflare Tunnel service (systemd) is ALREADY active and running!")
            url = get_public_url()
            if url:
                print(f"[+] Public Domain: {url}")
            else:
                print("[!] Domain not recorded locally. Set it with:")
                print("    ./tunnel.sh set-domain <your-domain>")
            return

        print(f"[*] Starting Cloudflare Quick Tunnel for port {port}...")
        url = start_tunnel_background(port=port)
        if url:
            print(f"[+] Cloudflare Quick Tunnel Active: {url}")
        else:
            print("[-] Could not retrieve tunnel URL. Check tunnel.log for details.")
            sys.exit(1)

    elif action == "stop":
        print("[*] Stopping manual quick tunnel (if any)...")
        stop_tunnel()
        if is_systemd_service_active():
            print("[i] Note: The system service 'cloudflared.service' is still active.")
            print("    To stop the system service, run: sudo systemctl stop cloudflared")
        else:
            print("[+] Tunnel stopped.")

    elif action == "url":
        url = get_public_url()
        if url:
            print(url)
        else:
            sys.exit(1)

    elif action in ("set-domain", "domain"):
        if len(sys.argv) < 3:
            print("Usage: python3 tunnel.py set-domain <YOUR_CLOUDFLARE_DOMAIN>")
            print("Example: ./tunnel.sh set-domain chat.example.com")
            sys.exit(1)
        set_domain(sys.argv[2])

    elif action == "clear":
        clear_tunnel()

    else:
        print("Usage: ./tunnel.sh [status | start | stop | url | set-domain <domain> | clear]")


if __name__ == "__main__":
    main()
