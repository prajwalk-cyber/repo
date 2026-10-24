# Deployment, Operational Safety & Rollback Procedures

## 1. Operational Safety Model

The QUANTA integration follows a strict non-invasive design pattern:
1. **Zero Production Mutation:** No existing production files (`app.py`, `database.py`, `config.py`, `start.sh`, `static/index.html`, etc.) were altered or replaced to support the observatory.
2. **Complete Namespace Isolation:** All observatory code, assets, and scripts reside exclusively inside the isolated `quanta-observatory/` directory.
3. **Dedicated Port Allocation:** The observatory uses dedicated port `8765`, which does not overlap with Go Gateway (`:8000`), FastAPI Core (`:8001`), or test port (`:3001`).
4. **Local Loopback Enforcement:** Traffic is strictly bound to `127.0.0.1`. No routes are exposed through `cloudflared` or public interfaces.

---

## 2. Launching and Operating the Observatory

### 2.1 Starting the Observatory
To start the observatory daemon interactively:

```bash
/home/prajwal/anonchat/quanta-observatory/run_observatory.sh
```

Alternatively, launch in the background using `nohup` or `uvicorn`:
```bash
cd /home/prajwal/anonchat/quanta-observatory/backend
uv run uvicorn app:app --host 127.0.0.1 --port 8765 --log-level info &
```

The web dashboard is immediately accessible at:
$$\text{\texttt{http://127.0.0.1:8765}}$$

### 2.2 Optional Systemd Service Unit (`quanta-observatory.service`)
If you wish to manage the observatory as a standard Linux background daemon alongside `anonchat.service`:

```ini
[Unit]
Description=QUANTA Cryptographic & Network Observability Service
After=network.target anonchat.service

[Service]
Type=simple
User=prajwal
WorkingDirectory=/home/prajwal/anonchat/quanta-observatory/backend
ExecStart=/home/prajwal/.cargo/bin/uv run uvicorn app:app --host 127.0.0.1 --port 8765
Restart=on-failure
RestartSec=3s
LimitNOFILE=65536

# Strict Security Sandboxing
ProtectSystem=full
ProtectHome=read-only
PrivateTmp=true
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
```

To install and activate:
```bash
sudo cp quanta-observatory.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now quanta-observatory.service
```

---

## 3. Rollback & Deactivation Plan

Because all QUANTA functionality is modularized within `quanta-observatory/` and branch `feature/quanta-observatory`, decommissioning or rolling back requires zero downtime and carries zero regression risk for AfterClass:

### 3.1 Immediate Process Termination
If the observatory is running, terminate it cleanly:

```bash
pkill -f "uvicorn app:app --host 127.0.0.1 --port 8765"
```

Verify that port 8765 is released:
```bash
ss -tlpn 'sport = :8765'
```

### 3.2 Complete Codebase Rollback
To return the Git workspace to its prior state without the observatory feature branch:

```bash
git checkout main
```

Or, to permanently remove the observatory directory:
```bash
rm -rf /home/prajwal/anonchat/quanta-observatory
```

### 3.3 Verification of Post-Rollback Production Health
Confirm that live services remain unaffected:
```bash
systemctl status anonchat.service
systemctl status cloudflared.service
curl -s http://127.0.0.1:8000/api/health
curl -s https://api.afterclass.bond/api/health
```
Both health checks must return `200 OK`.
