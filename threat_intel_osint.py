import time
import socket
import ssl
import re
import json
import ipaddress
import urllib.request
import urllib.error
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, Any, List, Optional, Tuple

import database
import network_intel

_osint_executor = ThreadPoolExecutor(max_workers=24)

VULNERABLE_PORTS_CATALOG: Dict[int, Dict[str, Any]] = {
    21: {
        "service": "FTP",
        "description": "File Transfer Protocol",
        "vuln_severity": "HIGH",
        "cves": ["CVE-2011-2523", "CVE-2015-3306"],
        "threat": "Cleartext credentials transmission, anonymous FTP login risks, potential backdoor in legacy daemons (vsftpd/proftpd).",
        "remediation": "Disable plaintext FTP; migrate to SFTP (port 22) or FTPS with enforced TLS. Disable anonymous access."
    },
    22: {
        "service": "SSH",
        "description": "Secure Shell Remote Admin",
        "vuln_severity": "MEDIUM",
        "cves": ["CVE-2024-6387 (RegreSSHion)", "CVE-2023-48795 (Terrapin)"],
        "threat": "Primary target for dictionary brute-force attacks and signal handler race conditions in glibc OpenSSH.",
        "remediation": "Enforce ED25519 key-based auth only, disable password authentication, update OpenSSH to latest release, implement fail2ban."
    },
    23: {
        "service": "Telnet",
        "description": "Unencrypted Remote Terminal",
        "vuln_severity": "CRITICAL",
        "cves": ["RFC-854-CLEARTEXT", "CVE-2020-10188"],
        "threat": "All keystrokes, passwords, and shell commands are transmitted across WAN in cleartext unencrypted ASCII.",
        "remediation": "IMMEDIATE ACTION: Terminate and disable telnetd service; replace immediately with SSH."
    },
    25: {
        "service": "SMTP",
        "description": "Mail Transfer Protocol",
        "vuln_severity": "MEDIUM",
        "cves": ["CVE-2020-28018", "CVE-2019-15846"],
        "threat": "Open mail relay vulnerability, spam botnet staging, user enumeration via VRFY and EXPN commands.",
        "remediation": "Enforce SMTP authentication (STARTTLS), disable VRFY/EXPN, restrict relaying to authorized upstream hosts."
    },
    53: {
        "service": "DNS",
        "description": "Domain Name Server",
        "vuln_severity": "LOW",
        "cves": ["CVE-2020-1350 (SIGRed)", "DNS-AMP-DDOS"],
        "threat": "Open recursive resolver exposure can be weaponized in high-volume UDP reflection DDoS attacks.",
        "remediation": "Restrict DNS recursion to internal subnet only; rate-limit DNS response size (RRL)."
    },
    69: {
        "service": "TFTP",
        "description": "Trivial File Transfer Protocol",
        "vuln_severity": "HIGH",
        "cves": ["CVE-2018-0131", "TFTP-NOAUTH"],
        "threat": "No authentication or encryption. Used by network gear for firmware/config backups; enables config exfiltration.",
        "remediation": "Disable TFTP on public interfaces; isolate to dedicated provisioning VLAN."
    },
    80: {
        "service": "HTTP",
        "description": "Cleartext Web Server",
        "vuln_severity": "LOW",
        "cves": ["OWASP-TOP-10", "INSECURE-HTTP"],
        "threat": "Unencrypted HTTP session traffic subject to interception, credential sniffing, and man-in-the-middle attacks.",
        "remediation": "Enforce 301 redirect to HTTPS (port 443) and enable HSTS (Strict-Transport-Security)."
    },
    111: {
        "service": "RPCbind",
        "description": "SunRPC Portmapper",
        "vuln_severity": "HIGH",
        "cves": ["CVE-2017-8779", "RPC-REFLECTION"],
        "threat": "Exposes internal RPC services (NFS, NIS, mountd) and can be used for large UDP amplification reflection attacks.",
        "remediation": "Block port 111 at edge firewall; disable rpcbind if NFS is not required across WAN."
    },
    135: {
        "service": "MSRPC",
        "description": "Microsoft RPC Endpoint Mapper",
        "vuln_severity": "HIGH",
        "cves": ["CVE-2022-26809", "MS03-026 (Blaster)"],
        "threat": "Exposes Windows DCE/RPC endpoint mapping; targeted by remote code execution exploits in RPC runtime.",
        "remediation": "Block port 135 at perimeter firewall; never expose Microsoft RPC to public Internet."
    },
    139: {
        "service": "NetBIOS-SSN",
        "description": "NetBIOS Session Service",
        "vuln_severity": "HIGH",
        "cves": ["MS08-067", "NETBIOS-ENUM"],
        "threat": "Allows unauthenticated network reconnaissance, workgroup and NetBIOS name enumeration on Windows hosts.",
        "remediation": "Disable NetBIOS over TCP/IP in network adapter settings and block at firewall."
    },
    443: {
        "service": "HTTPS",
        "description": "Secure Web Server / TLS",
        "vuln_severity": "LOW",
        "cves": ["CVE-2014-0160 (Heartbleed)", "TLS-DEPRECATED"],
        "threat": "Secure web service; requires monitoring for outdated TLS 1.0/1.1 protocols or vulnerable cryptographic suites.",
        "remediation": "Enforce TLS 1.2+ minimum, configure robust cipher suites, ensure certificates are renewed."
    },
    445: {
        "service": "SMB",
        "description": "Server Message Block",
        "vuln_severity": "CRITICAL",
        "cves": ["CVE-2017-0144 (EternalBlue)", "MS17-010", "CVE-2020-0796 (SMBGhost)", "CVE-2017-7494 (SambaCry)"],
        "threat": "CRITICAL EXPOSURE: Prime ransomware entry vector (WannaCry, NotPetya). Remote unauthenticated kernel code execution.",
        "remediation": "URGENT: Block TCP 445 at firewall immediately. Disable SMBv1 across entire network."
    },
    1080: {
        "service": "SOCKS5",
        "description": "SOCKS5 Proxy Relay",
        "vuln_severity": "HIGH",
        "cves": ["OPEN-PROXY-ABUSE", "TOR-RELAY-ATTACK"],
        "threat": "Open unauthenticated proxy relay allows external threat actors to bounce malicious traffic through this host.",
        "remediation": "Require authentication on proxy or bind exclusively to 127.0.0.1; block external access."
    },
    1194: {
        "service": "OpenVPN",
        "description": "OpenVPN Gateway",
        "vuln_severity": "MEDIUM",
        "cves": ["CVE-2024-27459", "CVE-2020-15078"],
        "threat": "VPN gateway access point. Vulnerable to authentication bypass or denial of service if unpatched.",
        "remediation": "Ensure tls-auth / tls-crypt HMAC signature is enabled; enforce MFA on VPN logins."
    },
    1433: {
        "service": "MSSQL",
        "description": "Microsoft SQL Server",
        "vuln_severity": "CRITICAL",
        "cves": ["CVE-2020-0618", "CVE-2019-1068", "MSSQL-BRUTE"],
        "threat": "Exposed enterprise relational database. Attackers routinely brute-force 'sa' user and execute shell commands via xp_cmdshell.",
        "remediation": "Never expose MSSQL directly to WAN; require VPN or SSH tunnel; disable xp_cmdshell."
    },
    1521: {
        "service": "Oracle-TNS",
        "description": "Oracle Database Listener",
        "vuln_severity": "CRITICAL",
        "cves": ["CVE-2012-1675 (TNS Poison)", "ORACLE-DEFAULT-SID"],
        "threat": "Oracle TNS listener exposed to WAN. Susceptible to TNS poisoning, SID enumeration, and unauthenticated query execution.",
        "remediation": "Implement SECURE_REGISTER_listener in sqlnet.ora; restrict access to authorized application servers via firewall."
    },
    2049: {
        "service": "NFS",
        "description": "Network File System",
        "vuln_severity": "CRITICAL",
        "cves": ["CVE-2022-24448", "NFS-NOAUTH-ROOT"],
        "threat": "CRITICAL EXPOSURE: Misconfigured NFS shares allow remote clients to mount file systems with root squash disabled, granting full OS control.",
        "remediation": "Enforce strict IP filtering in /etc/exports, enable root_squash, migrate to NFSv4 with Kerberos."
    },
    2375: {
        "service": "Docker-Daemon",
        "description": "Docker Remote REST API (Cleartext)",
        "vuln_severity": "CRITICAL",
        "cves": ["CVE-2019-5736", "DOCKER-API-ROOT-TAKEOVER"],
        "threat": "CRITICAL RISK: Unauthenticated Docker API allows any remote user to spawn privileged containers with host root filesystem mounted, taking total host control.",
        "remediation": "CRITICAL: Do NOT expose port 2375 to WAN. Switch to socket (/var/run/docker.sock) or port 2376 with mutual TLS."
    },
    2376: {
        "service": "Docker-TLS",
        "description": "Docker Daemon (TLS Encrypted)",
        "vuln_severity": "HIGH",
        "cves": ["CVE-2020-13401", "DOCKER-CONTAINER-ESCAPE"],
        "threat": "Docker management port exposed to public Internet. Vulnerable to stolen client certificates or container escapes.",
        "remediation": "Restrict Docker TLS port to trusted admin CIDRs via firewall rules."
    },
    3128: {
        "service": "Squid",
        "description": "Squid Web Proxy",
        "vuln_severity": "MEDIUM",
        "cves": ["CVE-2023-46847", "SQUID-OPEN-RELAY"],
        "threat": "Open caching proxy. Can be abused for internal network pivoting and perimeter security bypass.",
        "remediation": "Restrict proxy ACLs in squid.conf to trusted LAN subnets; enforce proxy authentication."
    },
    3306: {
        "service": "MySQL",
        "description": "MySQL Database Server",
        "vuln_severity": "CRITICAL",
        "cves": ["CVE-2012-2122", "CVE-2016-6662", "MYSQL-RANSOMWARE"],
        "threat": "Direct database exposure. Vulnerable to automated root brute-forcing, data exfiltration, and ransomware wiping.",
        "remediation": "Bind MySQL to 127.0.0.1 in my.cnf; block port 3306 on perimeter firewall."
    },
    3389: {
        "service": "RDP",
        "description": "Windows Remote Desktop",
        "vuln_severity": "CRITICAL",
        "cves": ["CVE-2019-0708 (BlueKeep)", "CVE-2019-1181", "CVE-2019-1182 (DejaBlue)"],
        "threat": "HIGH RISK EXPOSURE: Pre-authentication remote code execution (BlueKeep). Primary ransomware initial access point via brute-force.",
        "remediation": "Enable Network Level Authentication (NLA), place RDP behind VPN or Remote Desktop Gateway, enforce account lockout policies."
    },
    5000: {
        "service": "Dev-HTTP / Docker-Registry",
        "description": "Development Web / Container Registry",
        "vuln_severity": "HIGH",
        "cves": ["WERKZEUG-DEBUG-PIN", "DOCKER-REG-V2-LEAK"],
        "threat": "Frequently exposes Flask/Werkzeug Interactive Debug Console (arbitrary Python code execution) or unauthenticated Docker images.",
        "remediation": "Ensure debug=False in production web apps; enforce token authentication on container registries."
    },
    5432: {
        "service": "PostgreSQL",
        "description": "PostgreSQL Database Server",
        "vuln_severity": "CRITICAL",
        "cves": ["CVE-2019-9193", "CVE-2020-25695", "POSTGRES-EXPOSED"],
        "threat": "Direct database exposure. Authenticated users can execute OS commands via 'COPY TO/FROM PROGRAM'.",
        "remediation": "Bind Postgres to localhost/private socket in postgresql.conf; enforce scram-sha-256 in pg_hba.conf."
    },
    5900: {
        "service": "VNC",
        "description": "VNC Virtual Network Computing",
        "vuln_severity": "CRITICAL",
        "cves": ["CVE-2019-15690", "CVE-2006-2369", "VNC-NULL-AUTH"],
        "threat": "Remote screen / desktop access. Weak 8-character DES password limit, null-authentication bypass vulnerabilities.",
        "remediation": "Tunnel VNC exclusively through SSH or VPN; never expose raw VNC port 5900 to public Internet."
    },
    6379: {
        "service": "Redis",
        "description": "Redis In-Memory Key-Value Store",
        "vuln_severity": "CRITICAL",
        "cves": ["CVE-2022-0543", "REDIS-UNAUTH-RCE", "CVE-2023-36824"],
        "threat": "CRITICAL RISK: Unauthenticated Redis instances allow remote attackers to write SSH authorized_keys, set root crontabs, or load malicious Lua modules for instant RCE.",
        "remediation": "Bind to 127.0.0.1 in redis.conf, set requirepass, rename dangerous commands (CONFIG, EVAL, FLUSHALL)."
    },
    8000: {
        "service": "Dev-Web",
        "description": "Alternate / Python Development Server",
        "vuln_severity": "MEDIUM",
        "cves": ["PYTHON-SIMPLEHTTP-TRAVERSAL", "DEV-SERVER-WAN"],
        "threat": "Development servers (e.g. Python http.server, Django runserver) lack production security hardening and rate limiting.",
        "remediation": "Use production WSGI/ASGI servers (Uvicorn, Gunicorn) behind reverse proxies (Nginx)."
    },
    8080: {
        "service": "HTTP-Proxy / Tomcat / Jenkins",
        "description": "Alternate HTTP / Application Server",
        "vuln_severity": "HIGH",
        "cves": ["CVE-2024-23897 (Jenkins CLI)", "CVE-2017-12615 (Tomcat)", "SPRING-BOOT-ACTUATOR"],
        "threat": "Exposes management dashboards (Tomcat manager, Jenkins dashboard, Spring Boot Actuators) with potential arbitrary code execution.",
        "remediation": "Restrict management endpoints to internal admin IPs; disable unneeded actuator endpoints."
    },
    8443: {
        "service": "HTTPS-Alt",
        "description": "Alternate HTTPS Admin Interface",
        "vuln_severity": "LOW",
        "cves": ["ALT-HTTPS-ADMIN", "WEAK-CIPHERS"],
        "threat": "Alternate encrypted service; commonly used by router/firewall web management GUIs.",
        "remediation": "Enforce strong authentication and IP whitelisting for admin portal access."
    },
    8888: {
        "service": "Jupyter / Web-Alt",
        "description": "Jupyter Notebook / Web Administration",
        "vuln_severity": "CRITICAL",
        "cves": ["CVE-2019-10255", "JUPYTER-NOAUTH-RCE"],
        "threat": "CRITICAL EXPOSURE: If token authentication is disabled, allows remote unauthenticated users to execute arbitrary Python/Bash commands as the notebook user.",
        "remediation": "Enforce strong token/password authentication; bind to 127.0.0.1 and tunnel via SSH."
    },
    9000: {
        "service": "SonarQube / PHP-FPM / MinIO",
        "description": "Development / S3 Storage / FastCGI",
        "vuln_severity": "HIGH",
        "cves": ["CVE-2023-28432 (MinIO)", "CVE-2019-11043 (PHP-FPM)"],
        "threat": "Exposes S3 object storage APIs, SonarQube code quality database, or PHP-FPM FastCGI socket.",
        "remediation": "Restrict port 9000 to internal container bridge networks; update MinIO and PHP-FPM."
    },
    9050: {
        "service": "Tor-SOCKS",
        "description": "Tor Client SOCKS5 Proxy",
        "vuln_severity": "HIGH",
        "cves": ["TOR-UNAUTH-RELAY"],
        "threat": "Open Tor proxy port allows external users to route arbitrary traffic anonymously through this host.",
        "remediation": "Bind Tor SOCKS listener strictly to 127.0.0.1:9050 in torrc."
    },
    9200: {
        "service": "Elasticsearch",
        "description": "Elasticsearch REST Cluster API",
        "vuln_severity": "CRITICAL",
        "cves": ["CVE-2015-1427 (Groovy RCE)", "CVE-2014-3120", "ELASTIC-UNAUTH-DUMP"],
        "threat": "CRITICAL EXPOSURE: Exposes full REST API allowing unauthenticated remote attackers to search, dump, or delete entire document indexes.",
        "remediation": "Enable X-Pack security with password authentication; bind network.host to 127.0.0.1."
    },
    11211: {
        "service": "Memcached",
        "description": "Memcached Key-Value Cache",
        "vuln_severity": "CRITICAL",
        "cves": ["CVE-2018-1000115 (Memcrashed)", "MEMCACHED-DATA-DUMP"],
        "threat": "Massive 50,000x UDP amplification DDoS vector and unauthenticated memory cache dumping via cleartext protocol.",
        "remediation": "Disable UDP support (-U 0); bind daemon strictly to localhost (-l 127.0.0.1)."
    },
    27017: {
        "service": "MongoDB",
        "description": "MongoDB NoSQL Database",
        "vuln_severity": "CRITICAL",
        "cves": ["CVE-2015-1609", "MONGO-UNAUTH-RANSOMWARE"],
        "threat": "CRITICAL RISK: Unauthenticated MongoDB instances are automatically scanned and wiped by automated ransomware bots.",
        "remediation": "Enable authorization (security.authorization: enabled in mongod.conf); bind to 127.0.0.1."
    }
}

EXTENDED_PROBE_PORTS: List[Tuple[int, str, str]] = [
    (port, data["service"], data["description"])
    for port, data in VULNERABLE_PORTS_CATALOG.items()
]


DATACENTER_KEYWORDS = [
    "amazon", "aws", "digitalocean", "hetzner", "linode", "ovh", "vultr",
    "choopa", "leaseweb", "contabo", "oracle", "microsoft", "azure", "google cloud",
    "gcp", "alibaba", "tencent", "fastly", "cloudflare", "m247", "ipxe",
    "server", "hosting", "datacenter", "data center", "cloud", "vps", "dedicated",
    "rackspace", "kamatera", "hostinger", "ionos", "equinix"
]

MOBILE_CARRIER_KEYWORDS = [
    "jio", "airtel", "vodafone", "vi india", "bsnl", "verizon", "at&t", "t-mobile",
    "sprint", "orange", "telefonica", "claro", "telecom", "cellular", "wireless", "mobile"
]

DNSBL_LIST = [
    ("Tor Project Exit Node", "dnsel.torproject.org", "127.0.0.2", 40, "TOR_EXIT"),
    ("Spamhaus ZEN (Exploits/Spam/PBL)", "zen.spamhaus.org", None, 30, "SPAMHAUS_LISTED"),
    ("DroneBL (Botnets/Abusers/Proxies)", "dnsbl.dronebl.org", None, 25, "DRONEBL_LISTED"),
    ("Barracuda Central Reputation", "b.barracudacentral.org", "127.0.0.2", 20, "BARRACUDA_LISTED")
]


def check_dnsbl_single(ip: str, name: str, zone: str, expected_ip: Optional[str] = None, timeout: float = 0.8) -> Optional[Dict[str, Any]]:
    """Check IP against a specific DNSBL blacklist."""
    try:
        parts = ip.strip().split(".")
        rev = ".".join(reversed(parts))
        query_host = f"{rev}.{zone}"
        
        # Fast DNS lookup
        resolved_ip = socket.gethostbyname(query_host)
        if resolved_ip:
            if expected_ip is None or resolved_ip == expected_ip or resolved_ip.startswith("127.0.0."):
                return {
                    "name": name,
                    "zone": zone,
                    "listed": True,
                    "return_code": resolved_ip
                }
    except Exception:
        pass
    return None


def check_multi_dnsbl_reputation(ip: str) -> List[Dict[str, Any]]:
    """Query multi-source DNSBL blacklists in parallel."""
    if not network_intel.is_valid_ip(ip):
        return []
    try:
        obj = ipaddress.ip_address(ip)
        if obj.version != 4 or obj.is_private or obj.is_loopback:
            return []
    except Exception:
        return []

    futures = [
        _osint_executor.submit(check_dnsbl_single, ip, name, zone, exp)
        for name, zone, exp, _, _ in DNSBL_LIST
    ]

    listed = []
    try:
        for f in as_completed(futures, timeout=1.8):
            try:
                res = f.result()
                if res:
                    listed.append(res)
            except Exception:
                pass
    except (TimeoutError, Exception):
        pass
    return listed


def check_and_grab_port_banner(ip: str, port: int, service_name: str, desc: str, timeout: float = 0.2) -> Optional[Dict[str, Any]]:
    """Non-intrusive connect and banner grab for open service identification."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        result = s.connect_ex((ip, port))
        
        banner = ""
        if result == 0:
            # Attempt non-blocking banner read if service speaks first (e.g. SSH, FTP, SMTP)
            try:
                if port in (21, 22, 25, 110):
                    s.settimeout(0.15)
                    data = s.recv(256)
                    banner = data.decode("utf-8", errors="ignore").strip()[:100]
                elif port in (80, 8080, 8888):
                    # Send simple HTTP HEAD
                    s.sendall(b"HEAD / HTTP/1.0\r\nHost: " + ip.encode() + b"\r\n\r\n")
                    s.settimeout(0.15)
                    data = s.recv(256).decode("utf-8", errors="ignore")
                    m = re.search(r"Server:\s*([^\r\n]+)", data, re.IGNORECASE)
                    if m:
                        banner = f"HTTP Server: {m.group(1).strip()}"
            except Exception:
                pass
            finally:
                s.close()

            vuln_info = VULNERABLE_PORTS_CATALOG.get(port, {})
            return {
                "port": port,
                "service": service_name,
                "description": desc,
                "state": "OPEN",
                "banner": banner or "Open (Listening)",
                "vuln_severity": vuln_info.get("vuln_severity", "LOW"),
                "cves": vuln_info.get("cves", []),
                "threat": vuln_info.get("threat", "Port open and accepting external TCP connections."),
                "remediation": vuln_info.get("remediation", "Restrict or block port access at edge firewall if not strictly necessary.")
            }
        s.close()
    except Exception:
        pass
    return None


def scan_extended_ports(ip: str) -> List[Dict[str, Any]]:
    """Scan vulnerable administrative, database, and proxy ports in parallel."""
    if not network_intel.is_valid_ip(ip):
        return []
    try:
        ip_obj = ipaddress.ip_address(ip)
        if ip_obj.version != 4:
            return []
    except Exception:
        return []

    futures = [
        _osint_executor.submit(check_and_grab_port_banner, ip, p, name, desc)
        for p, name, desc in EXTENDED_PROBE_PORTS
    ]

    open_ports = []
    try:
        for f in as_completed(futures, timeout=0.8):
            try:
                res = f.result()
                if res:
                    open_ports.append(res)
            except Exception:
                pass
    except (TimeoutError, Exception):
        pass
    return sorted(open_ports, key=lambda x: x["port"])


def fingerprint_tcp_os_and_network_distance(ip: str, sample_port: Optional[int] = None) -> Dict[str, Any]:
    """Passively analyze TCP SYN-ACK TTL to infer operating system family and network hop distance."""
    if not network_intel.is_valid_ip(ip):
        return {"status": "unavailable", "os_family": "Unknown", "ttl": 0, "estimated_hops": 0}
    try:
        ip_obj = ipaddress.ip_address(ip)
        if ip_obj.is_private or ip_obj.is_loopback:
            return {"status": "local", "os_family": "Local / Private Subnet (RFC1918)", "observed_ttl": 64, "estimated_hops": 0}
    except Exception:
        return {"status": "unavailable", "os_family": "Unknown", "ttl": 0, "estimated_hops": 0}

    test_ports = [sample_port] if sample_port else [80, 443, 22, 53, 8080]
    for port in test_ports:
        if not port:
            continue
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(0.35)
            res = s.connect_ex((ip, port))
            if res == 0:
                try:
                    ttl = s.getsockopt(socket.IPPROTO_IP, socket.IP_TTL)
                except Exception:
                    ttl = 0
                s.close()
                if ttl > 0:
                    if ttl <= 64:
                        os_family = "Linux / Android / macOS / iOS Kernel"
                        est_hops = max(0, 64 - ttl)
                    elif ttl <= 128:
                        os_family = "Microsoft Windows (Client / Server)"
                        est_hops = max(0, 128 - ttl)
                    else:
                        os_family = "Cisco IOS / FreeBSD / Solaris / Appliance"
                        est_hops = max(0, 255 - ttl)
                    return {
                        "status": "success",
                        "os_family": os_family,
                        "observed_ttl": ttl,
                        "estimated_hops": est_hops,
                        "port_used": port
                    }
            s.close()
        except Exception:
            pass

    return {
        "status": "inconclusive",
        "os_family": "Generic Network Host (ICMP/TCP Filtered)",
        "observed_ttl": 0,
        "estimated_hops": 0
    }


def audit_http_security_headers(ip: str, port: int = 80, timeout: float = 0.6) -> Dict[str, Any]:
    """Audit HTTP security headers (HSTS, CSP, X-Frame-Options, X-Content-Type-Options) on open web services."""
    if not network_intel.is_valid_ip(ip):
        return {"has_web": False}
    try:
        ip_obj = ipaddress.ip_address(ip)
        if ip_obj.is_private or ip_obj.is_loopback:
            return {"has_web": False, "note": "Local Subnet"}
    except Exception:
        return {"has_web": False}

    proto = "https" if port in (443, 8443) else "http"
    url = f"{proto}://{ip}:{port}/"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"})
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            headers = {k.lower(): v for k, v in resp.getheaders()}
            has_hsts = "strict-transport-security" in headers
            has_csp = "content-security-policy" in headers
            has_xfo = "x-frame-options" in headers
            has_xcto = "x-content-type-options" in headers
            server_header = headers.get("server", "Hidden")

            score = 100
            missing = []
            if not has_hsts and proto == "https":
                score -= 25
                missing.append("Strict-Transport-Security (HSTS)")
            if not has_csp:
                score -= 25
                missing.append("Content-Security-Policy (CSP)")
            if not has_xfo:
                score -= 20
                missing.append("X-Frame-Options (Clickjacking Protection)")
            if not has_xcto:
                score -= 15
                missing.append("X-Content-Type-Options (MIME Sniffing)")
            if server_header != "Hidden":
                score -= 15
                missing.append(f"Server Software Identity Leaked: {server_header}")

            if score >= 85:
                grade = "A"
            elif score >= 65:
                grade = "B"
            elif score >= 45:
                grade = "C"
            else:
                grade = "F"

            return {
                "has_web": True,
                "port": port,
                "protocol": proto.upper(),
                "server_banner": server_header,
                "security_grade": grade,
                "score": max(0, score),
                "hsts": has_hsts,
                "csp": has_csp,
                "x_frame_options": has_xfo,
                "x_content_type_options": has_xcto,
                "missing_headers": missing
            }
    except Exception:
        pass
    return {"has_web": False}


def extract_tls_certificate_intel(ip: str, port: int = 443, timeout: float = 0.5) -> Dict[str, Any]:
    """Connect via TLS and extract certificate subject, issuer, SANs (reveals all associated hostnames)."""
    if not network_intel.is_valid_ip(ip):
        return {"has_tls": False}

    try:
        ip_obj = ipaddress.ip_address(ip)
        if ip_obj.is_private or ip_obj.is_loopback:
            return {"has_tls": False, "note": "Local / Private Subnet"}
    except Exception:
        return {"has_tls": False}

    t0 = time.time()
    try:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        with ctx.wrap_socket(s, server_hostname=ip) as ss:
            ss.connect((ip, port))
            handshake_ms = round((time.time() - t0) * 1000, 1)
            cert = ss.getpeercert() or {}
            cipher_info = ss.cipher()
            tls_version = ss.version()
            
            # Extract Subject & Issuer
            subject_dict = {}
            for item in cert.get("subject", []):
                for k, v in item:
                    subject_dict[k] = v

            issuer_dict = {}
            for item in cert.get("issuer", []):
                for k, v in item:
                    issuer_dict[k] = v

            sans = [v for k, v in cert.get("subjectAltName", []) if k == "DNS"]
            
            not_after = cert.get("notAfter", "")
            days_left = -1
            if not_after:
                try:
                    exp_dt = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z")
                    days_left = (exp_dt - datetime.utcnow()).days
                except Exception:
                    pass

            return {
                "has_tls": True,
                "common_name": subject_dict.get("commonName", ""),
                "organization": subject_dict.get("organizationName", ""),
                "issuer": issuer_dict.get("commonName", "") or issuer_dict.get("organizationName", ""),
                "issuer_org": issuer_dict.get("organizationName", ""),
                "alt_names": sans[:15],
                "alt_names_count": len(sans),
                "not_before": cert.get("notBefore", ""),
                "not_after": not_after,
                "days_remaining": days_left,
                "is_expired": days_left < 0 if days_left != -1 else False,
                "serial_number": cert.get("serialNumber", ""),
                "tls_version": tls_version or "TLSv1.3",
                "cipher_suite": cipher_info[0] if cipher_info else "",
                "handshake_latency_ms": handshake_ms
            }
    except Exception:
        pass
    return {"has_tls": False}


def fetch_authoritative_rdap_whois(ip: str, timeout: float = 2.0) -> Dict[str, Any]:
    """Query authoritative Regional Internet Registry (RIR) RDAP for BGP CIDR, ASN, entities, and abuse contacts."""
    if not network_intel.is_valid_ip(ip):
        return {"status": "error", "message": "Invalid IP format"}

    try:
        ip_obj = ipaddress.ip_address(ip)
        if ip_obj.is_private or ip_obj.is_loopback:
            return {
                "status": "ok",
                "handle": "RFC1918-PRIVATE",
                "name": "Private-Use Subnet",
                "cidr": "10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16",
                "registry": "IANA Local",
                "country": "LOCAL",
                "abuse_email": "admin@localhost",
                "abuse_phone": "N/A (Local)",
                "entities": [{"role": "admin", "handle": "Local Network Administrator", "email": "admin@localhost"}]
            }
    except Exception:
        pass

    # Authoritative RDAP endpoints (ARIN, RIPE, APNIC, AFRINIC, LACNIC)
    rdap_urls = [
        f"https://rdap.arin.net/registry/ip/{ip}",
        f"https://rdap.db.ripe.net/ip/{ip}",
        f"https://rdap.apnic.net/ip/{ip}"
    ]

    for url in rdap_urls:
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "AnonChat-SOC-OSINT/3.0", "Accept": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode("utf-8"))
                    name = data.get("name", "")
                    handle = data.get("handle", "")
                    country = data.get("country", "")
                    start_ip = data.get("startAddress", "")
                    end_ip = data.get("endAddress", "")
                    ip_ver = data.get("ipVersion", "v4")
                    cidr = f"{start_ip} - {end_ip}" if start_ip and end_ip else ""
                    
                    abuse_email = ""
                    abuse_phone = ""
                    entities_list = []

                    for ent in data.get("entities", [])[:8]:
                        roles = ent.get("roles", [])
                        ent_handle = ent.get("handle", "")
                        ent_email = ""
                        # Extract vCard details if available
                        vcard = ent.get("vcardArray", [])
                        if len(vcard) > 1 and isinstance(vcard[1], list):
                            for prop in vcard[1]:
                                if prop[0] == "email" and len(prop) > 3:
                                    ent_email = prop[3]
                                    if "abuse" in roles and not abuse_email:
                                        abuse_email = ent_email
                                elif prop[0] == "tel" and len(prop) > 3 and "abuse" in roles:
                                    abuse_phone = prop[3]

                        entities_list.append({
                            "role": ", ".join(roles) if roles else "contact",
                            "handle": ent_handle,
                            "email": ent_email
                        })

                    return {
                        "status": "ok",
                        "name": name,
                        "handle": handle,
                        "country": country,
                        "ip_version": ip_ver,
                        "cidr": cidr,
                        "abuse_email": abuse_email or (entities_list[0]["email"] if entities_list and entities_list[0].get("email") else "N/A"),
                        "abuse_phone": abuse_phone or "N/A",
                        "entities": entities_list
                    }
        except Exception:
            continue

    return {
        "status": "unavailable",
        "name": "BGP Autonomous Subnet",
        "handle": "RIR-ALLOCATED",
        "country": "Global",
        "cidr": ip + "/32",
        "abuse_email": "abuse-desk@isp.net",
        "entities": [{"role": "ISP Carrier", "handle": "Autonomous ISP Carrier"}]
    }


def classify_carrier_and_connection_type(org: str, isp: str, rdns: str, is_hosting: bool, is_tor: bool, is_mobile: bool) -> Dict[str, str]:
    """Classify the exact connection type and carrier nature."""
    combined = f"{org} {isp} {rdns}".lower()

    if is_tor:
        return {"type": "Tor Anonymity Exit Relay", "badge": "TOR", "color": "#ffffff"}
    elif is_hosting:
        return {"type": "Datacenter / Cloud Infrastructure (VPS)", "badge": "DATACENTER", "color": "#ffffff"}
    elif any(k in combined for k in MOBILE_CARRIER_KEYWORDS) or is_mobile:
        return {"type": "Cellular Mobile Network (4G / 5G / LTE)", "badge": "MOBILE", "color": "#a1a1aa"}
    elif any(k in combined for k in ["university", "college", "campus", "edu", "school", "mtisep", "jnnce"]):
        return {"type": "University / Academic Campus Network", "badge": "CAMPUS", "color": "#ffffff"}
    elif any(k in combined for k in ["broadband", "fiber", "ftth", "telecom", "dsl", "cable"]):
        return {"type": "Residential Fiber / Broadband Internet", "badge": "RESIDENTIAL", "color": "#ffffff"}
    else:
        return {"type": "Standard Public IPv4/IPv6 Network", "badge": "PUBLIC", "color": "#a1a1aa"}


def calculate_advanced_osint_risk(
    ip_threat: Dict[str, Any],
    dnsbl_results: List[Dict[str, Any]],
    footprint: Dict[str, Any],
    open_ports: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """Multi-factor risk assessment combining DNSBLs, server footprint, and open port scans."""
    score = 0
    factors = []
    tags = []

    # 1. Tor Exit Node
    if ip_threat.get("is_tor"):
        score += 45
        factors.append("Active Tor Exit Node verified via dnsel.torproject.org (+45)")
        tags.append("TOR_EXIT")

    # 2. DNSBL Blacklist hits
    if dnsbl_results:
        for bl in dnsbl_results:
            factors.append(f"Listed on Threat Blacklist: {bl['name']} (+20)")
            score += 20
        tags.append("BLACKLISTED_IP")

    # 3. Datacenter VPS / Cloud Hosting
    if ip_threat.get("is_hosting"):
        score += 25
        factors.append(f"Cloud/Datacenter VPS Infrastructure ({ip_threat.get('org', 'Hosting')}) (+25)")
        tags.append("DATACENTER_VPS")

    # 4. Proxy / VPN flags
    if ip_threat.get("is_vpn") or ip_threat.get("is_proxy"):
        score += 20
        factors.append("Proxy / VPN Tunnel Endpoint identified (+20)")
        tags.append("VPN_PROXY")

    # 5. Local Database Ban
    identity = footprint.get("identity", {})
    if identity and identity.get("is_banned"):
        score += 40
        factors.append("Currently Banned in Server Identity Registry (+40)")
        tags.append("SERVER_BANNED")

    # 6. Security violations logged on server
    sec_events = footprint.get("security_events", [])
    if sec_events:
        crit_count = sum(1 for e in sec_events if e.get("severity") in ("CRITICAL", "HIGH"))
        add_pts = min(35, (crit_count * 15) + len(sec_events) * 5)
        score += add_pts
        factors.append(f"{len(sec_events)} Security Violations / Scanner Probes Logged on Server (+{add_pts})")
        tags.append("SECURITY_VIOLATOR")

    # 7. Vulnerable Ports & Exposed Services
    crit_ports = [p for p in open_ports if p.get("vuln_severity") == "CRITICAL"]
    high_ports = [p for p in open_ports if p.get("vuln_severity") == "HIGH"]
    port_nums = [p["port"] for p in open_ports]

    if crit_ports:
        score += 25
        crit_str = ", ".join([f"{p['port']}/{p['service']}" for p in crit_ports])
        factors.append(f"Critical Vulnerable Ports Exposed: {crit_str} (+25)")
        tags.append("CRITICAL_VULNERABLE_PORTS")
    elif high_ports:
        score += 15
        high_str = ", ".join([f"{p['port']}/{p['service']}" for p in high_ports])
        factors.append(f"High Risk Exposed Ports: {high_str} (+15)")
        tags.append("HIGH_RISK_PORTS")

    elif 1080 in port_nums or 3128 in port_nums or 8080 in port_nums or 9050 in port_nums:
        score += 15
        factors.append(f"Open Proxy/Relay Ports: {port_nums} (+15)")
        tags.append("OPEN_PROXY_PORTS")
    elif 3306 in port_nums or 5432 in port_nums or 6379 in port_nums or 27017 in port_nums or 1433 in port_nums:
        factors.append(f"Exposed Database Services: {port_nums} (+10)")
        score += 10
        tags.append("EXPOSED_DATABASES")


    # 8. High alias / identity churn
    associated = footprint.get("associated_identities", [])
    if len(associated) >= 4:
        score += 10
        factors.append(f"High Identity Churn ({len(associated)} distinct animal aliases) (+10)")
        tags.append("IDENTITY_CHURN")

    # Clamp score
    score = min(100, max(0, score))

    if score >= 75:
        level = "CRITICAL"
        badge_color = "#ffffff"
    elif score >= 50:
        level = "HIGH"
        badge_color = "#ffffff"
    elif score >= 25:
        level = "MEDIUM"
        badge_color = "#e4e4e7"
    elif score >= 10:
        level = "LOW"
        badge_color = "#a1a1aa"
    else:
        level = "CLEAN"
        badge_color = "#71717a"

    if not factors:
        factors.append("Clean IP: No abnormal risk or threat indicators detected.")

    return {
        "score": score,
        "level": level,
        "badge_color": badge_color,
        "factors": factors,
        "tags": tags
    }


def perform_full_osint_investigation(
    target_input: str,
    admin_user: str = "admin",
    active_probe: bool = False
) -> Dict[str, Any]:
    """
    Perform deep multi-source OSINT intelligence investigation on an IP address or Public ID.
    Features: RDAP WHOIS, Reverse DNS, Multi-DNSBL Threat Blacklists, Connection Type classification,
    and Server Footprint correlation. Active probing (20-port Recon Scan, TLS Cert, OS Fingerprint,
    and HTTP Security Header Audit) is strictly gated to explicit manual admin actions.
    """
    clean_target = target_input.strip()
    target_ip = ""

    # If it's a public ID (e.g. 8 chars hex), find the associated IP
    if "." not in clean_target and ":" not in clean_target and len(clean_target) <= 16:
        footprint_temp = database.get_user_server_footprint(clean_target)
        if footprint_temp.get("recent_messages"):
            target_ip = footprint_temp["recent_messages"][0].get("ip", "")
        elif footprint_temp.get("sessions"):
            target_ip = footprint_temp["sessions"][0].get("ip", "")
    else:
        target_ip = clean_target

    if not target_ip:
        target_ip = clean_target

    # 1. Base IP Classification & Network Intel
    ip_classification = network_intel.classify_ip(target_ip)
    geo_data = network_intel.get_ip_intel_fast(target_ip)
    is_tor = network_intel.check_tor_exit_node(target_ip)
    
    # Reverse DNS (fast non-blocking)
    rdns = network_intel.resolve_hostname_fast(target_ip, timeout=0.3) or "No PTR Record"

    mac_addr = network_intel.get_mac_for_ip(target_ip)

    # 2. Parallel OSINT execution: WHOIS, Multi-DNSBL (Passive), and gated Active Probing (Port Scan, TLS Cert)
    whois_fut = _osint_executor.submit(fetch_authoritative_rdap_whois, target_ip)
    dnsbl_fut = _osint_executor.submit(check_multi_dnsbl_reputation, target_ip)

    # Active outbound probes are STRICTLY gated to explicit manual admin audit to prevent ISP/NAT abuse
    ports_fut = _osint_executor.submit(scan_extended_ports, target_ip) if active_probe else None
    tls_fut = _osint_executor.submit(extract_tls_certificate_intel, target_ip, 443) if active_probe else None

    whois_res = {}
    if whois_fut:
        try:
            whois_res = whois_fut.result(timeout=1.2) or {}
        except (TimeoutError, Exception):
            whois_res = {
                "status": "unavailable",
                "name": "BGP Autonomous Subnet",
                "handle": "RIR-ALLOCATED",
                "country": "Global",
                "cidr": target_ip,
                "abuse_email": "N/A",
                "entities": []
            }

    open_ports_res = []
    if ports_fut:
        try:
            open_ports_res = ports_fut.result(timeout=1.0) or []
        except (TimeoutError, Exception):
            open_ports_res = []

    tls_res = {}
    if tls_fut:
        try:
            tls_res = tls_fut.result(timeout=0.6) or {}
        except (TimeoutError, Exception):
            tls_res = {"has_tls": False}
    else:
        tls_res = {"has_tls": False, "note": "Active TLS handshake disabled in passive audit mode"}

    dnsbl_res = []
    if dnsbl_fut:
        try:
            dnsbl_res = dnsbl_fut.result(timeout=1.0) or []
        except (TimeoutError, Exception):
            dnsbl_res = []

    # 3. Server Activity Footprint
    footprint = database.get_user_server_footprint(target_ip)

    # 4. Datacenter & Carrier Classification
    org_name = (geo_data.get("org", "") + " " + geo_data.get("isp", "") + " " + rdns).lower()
    is_hosting = any(k in org_name for k in DATACENTER_KEYWORDS) or geo_data.get("is_hosting", False)

    conn_type_info = classify_carrier_and_connection_type(
        org=geo_data.get("org", ""),
        isp=geo_data.get("isp", ""),
        rdns=rdns,
        is_hosting=is_hosting,
        is_tor=is_tor,
        is_mobile=geo_data.get("is_mobile", False)
    )

    ip_threat_summary = {
        "ip": target_ip,
        "is_valid": ip_classification.get("valid", False),
        "version": ip_classification.get("version", "IPv4"),
        "scope": ip_classification.get("scope", "Public"),
        "scope_badge": ip_classification.get("scope_badge", "Public"),
        "country": geo_data.get("country", "Unknown"),
        "country_code": geo_data.get("country_code", "XX"),
        "flag_emoji": geo_data.get("flag_emoji", "🌐"),
        "region": geo_data.get("region", ""),
        "city": geo_data.get("city", "Approximate Location"),
        "latitude": geo_data.get("latitude", 0.0),
        "longitude": geo_data.get("longitude", 0.0),
        "timezone": geo_data.get("timezone", "UTC"),
        "asn": geo_data.get("asn", "Unknown"),
        "isp": geo_data.get("isp", "Unknown"),
        "org": geo_data.get("org", "Unknown"),
        "rdns": rdns,
        "mac": mac_addr or "N/A (Remote WAN)",
        "connection_type": conn_type_info["type"],
        "connection_badge": conn_type_info["badge"],
        "is_tor": is_tor,
        "is_vpn": geo_data.get("is_vpn", False),
        "is_proxy": geo_data.get("is_proxy", False),
        "is_hosting": is_hosting,
        "is_mobile": geo_data.get("is_mobile", False)
    }

    # 5. Security Tools Telemetry: OS Fingerprint & HTTP Security Headers (Strictly Gated to active_probe)
    if active_probe:
        sample_p = open_ports_res[0]["port"] if open_ports_res else None
        os_fp_fut = _osint_executor.submit(fingerprint_tcp_os_and_network_distance, target_ip, sample_p)
        web_ports = [p["port"] for p in open_ports_res if p["port"] in (80, 443, 8080, 8443)]
        http_audit_fut = _osint_executor.submit(audit_http_security_headers, target_ip, web_ports[0]) if web_ports else None
    else:
        os_fp_fut = None
        http_audit_fut = None

    os_fp_res = {}
    if os_fp_fut:
        try:
            os_fp_res = os_fp_fut.result(timeout=0.6) or {}
        except Exception:
            os_fp_res = {"status": "unavailable", "os_family": "Unknown", "observed_ttl": 0, "estimated_hops": 0}
    else:
        os_fp_res = {"status": "passive_mode", "os_family": "Passive (TTL Inferred)", "observed_ttl": 0, "estimated_hops": 0}

    http_audit_res = {}
    if http_audit_fut:
        try:
            http_audit_res = http_audit_fut.result(timeout=0.8) or {}
        except Exception:
            http_audit_res = {"has_web": False}
    else:
        http_audit_res = {"has_web": False, "note": "Active HTTP probing disabled in passive mode"}

    # 6. Comprehensive Vulnerability Assessment Matrix
    if not active_probe:
        vulnerability_assessment = {
            "active_probe_performed": False,
            "posture": "PASSIVE AUDIT MONITORED",
            "posture_color": "#22c55e",
            "total_open_ports": 0,
            "critical_count": 0,
            "high_count": 0,
            "medium_count": 0,
            "low_count": 0,
            "critical_vulnerabilities": [],
            "high_vulnerabilities": [],
            "medium_vulnerabilities": [],
            "low_vulnerabilities": [],
            "remediations": [],
            "note": "Active network port probing is disabled on connection for visitor privacy and network safety. Available on-demand via manual admin audit."
        }
    else:
        crit_vulns = [p for p in open_ports_res if p.get("vuln_severity") == "CRITICAL"]
        high_vulns = [p for p in open_ports_res if p.get("vuln_severity") == "HIGH"]
        med_vulns = [p for p in open_ports_res if p.get("vuln_severity") == "MEDIUM"]
        low_vulns = [p for p in open_ports_res if p.get("vuln_severity") == "LOW"]

        remediations = []
        for p in open_ports_res:
            rem = p.get("remediation")
            if rem and rem not in remediations:
                remediations.append(f"Port {p['port']} ({p['service']}): {rem}")

        if crit_vulns:
            posture = "CRITICAL EXPOSURE"
            posture_badge = "#ef4444"
        elif high_vulns:
            posture = "HIGH EXPLOIT RISK"
            posture_badge = "#f97316"
        elif med_vulns:
            posture = "ELEVATED EXPOSURE"
            posture_badge = "#eab308"
        elif open_ports_res:
            posture = "HARDENED / MONITORED"
            posture_badge = "#3b82f6"
        else:
            posture = "SECURE / STEALTH FILTERED"
            posture_badge = "#22c55e"

        vulnerability_assessment = {
            "active_probe_performed": True,
            "posture": posture,
            "posture_color": posture_badge,
            "total_open_ports": len(open_ports_res),
            "critical_count": len(crit_vulns),
            "high_count": len(high_vulns),
            "medium_count": len(med_vulns),
            "low_count": len(low_vulns),
            "critical_vulnerabilities": crit_vulns,
            "high_vulnerabilities": high_vulns,
            "medium_vulnerabilities": med_vulns,
            "low_vulnerabilities": low_vulns,
            "remediations": remediations
        }

    # 7. Calculate Advanced Risk
    risk_assessment = calculate_advanced_osint_risk(ip_threat_summary, dnsbl_res, footprint, open_ports_res)

    # 8. Save Scan Result to DB
    open_ports_str = ", ".join([f"{p['port']}/{p['service']}" for p in open_ports_res]) if open_ports_res else ("None Detected (Active Scan)" if active_probe else "Passive (Probing Gated)")
    whois_summary_str = f"{whois_res.get('name', '')} ({whois_res.get('handle', '')}) - {whois_res.get('cidr', '')}"
    is_banned = bool(footprint.get("identity", {}).get("is_banned", False))

    full_result = {
        "status": "ok",
        "query_target": clean_target,
        "resolved_ip": target_ip,
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "active_probe_performed": active_probe,
        "intel": ip_threat_summary,
        "whois": whois_res,
        "open_ports": open_ports_res,
        "vulnerability_assessment": vulnerability_assessment,
        "os_fingerprint": os_fp_res,
        "http_security_audit": http_audit_res,
        "tls_certificate": tls_res,
        "dnsbl_blacklists": dnsbl_res,
        "risk": risk_assessment,
        "footprint": footprint
    }


    try:
        database.save_osint_scan(
            query_ip=target_ip,
            risk_score=risk_assessment["score"],
            risk_level=risk_assessment["level"],
            threat_tags=risk_assessment["tags"],
            rdns=rdns,
            asn_org=geo_data.get("org", ""),
            country_code=geo_data.get("country_code", "XX"),
            city=geo_data.get("city", ""),
            is_proxy=ip_threat_summary["is_proxy"],
            is_vpn=ip_threat_summary["is_vpn"],
            is_tor=ip_threat_summary["is_tor"],
            is_hosting=ip_threat_summary["is_hosting"],
            is_banned=is_banned,
            total_messages=footprint.get("total_messages", 0),
            total_sessions=len(footprint.get("sessions", [])),
            open_ports=open_ports_str,
            whois_summary=whois_summary_str,
            raw_json=json.dumps(full_result)
        )

        database.log_admin_audit(
            admin_user=admin_user,
            action="osint_investigation",
            target_type="ip",
            target_id=target_ip,
            details=f"Deep OSINT Score: {risk_assessment['score']}/100 ({risk_assessment['level']}), Mode: {'Active Probe' if active_probe else 'Passive Intel'}, Ports: {len(open_ports_res)}, Blacklists: {len(dnsbl_res)}"
        )
    except Exception:
        pass

    return full_result
