import os
import time
import socket
import re
import subprocess
import urllib.request
import urllib.error
import json
import ipaddress
from datetime import datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Any, Optional

_dns_executor = ThreadPoolExecutor(max_workers=8)
_intel_cache: Dict[str, tuple] = {}
IP_GEO_API_KEY = os.getenv("IP_GEO_API_KEY", "").strip()


def get_lan_ip() -> str:
    """Find the best local LAN IP address of this host machine."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if not ip.startswith("127."):
            return ip
    except Exception:
        pass
    finally:
        try:
            s.close()
        except Exception:
            pass

    try:
        host_name = socket.gethostname()
        ip = socket.gethostbyname(host_name)
        if not ip.startswith("127."):
            return ip
    except Exception:
        pass

    return "127.0.0.1"


def is_valid_ip(ip: str) -> bool:
    """Check if string is a valid IPv4 or IPv6 address."""
    if not ip or not isinstance(ip, str):
        return False
    try:
        ipaddress.ip_address(ip.strip())
        return True
    except ValueError:
        return False


def is_private_ip(ip: str) -> bool:
    """Check if string is a valid private/RFC1918 IPv4 or IPv6 address."""
    if not is_valid_ip(ip):
        return False
    try:
        return ipaddress.ip_address(ip.strip()).is_private
    except Exception:
        return False


def is_loopback_ip(ip: str) -> bool:
    """Check if string is a valid loopback IP address."""
    if not is_valid_ip(ip):
        return False
    try:
        return ipaddress.ip_address(ip.strip()).is_loopback
    except Exception:
        return False


def classify_ip(ip: str) -> dict:
    """Classify IP address version, scope (Public, LAN, Localhost, CGNAT), and nature."""
    if not is_valid_ip(ip):
        return {
            "valid": False,
            "ip": ip,
            "version": "Unknown",
            "scope": "Invalid IP",
            "scope_badge": "Invalid",
            "is_public": False,
            "is_private": False,
            "is_loopback": False,
            "is_cgnat": False
        }

    clean_ip = ip.strip()
    obj = ipaddress.ip_address(clean_ip)
    is_loop = obj.is_loopback
    is_priv = obj.is_private
    is_link = obj.is_link_local
    
    # Check Carrier-Grade NAT (100.64.0.0/10)
    is_cgnat = False
    if obj.version == 4:
        cgnat_net = ipaddress.ip_network("100.64.0.0/10")
        is_cgnat = obj in cgnat_net

    is_pub = not (is_loop or is_priv or is_link or is_cgnat or obj.is_multicast or obj.is_reserved)

    scope = "Public Internet"
    scope_badge = "Public"
    if is_loop:
        scope = "Localhost / Loopback"
        scope_badge = "Localhost"
    elif is_priv:
        scope = "Private LAN (RFC 1918)"
        scope_badge = "LAN"
    elif is_cgnat:
        scope = "Carrier-Grade NAT (CGNAT)"
        scope_badge = "CGNAT"
    elif is_link:
        scope = "Link-Local"
        scope_badge = "Link-Local"

    return {
        "valid": True,
        "ip": clean_ip,
        "version": f"IPv{obj.version}",
        "scope": scope,
        "scope_badge": scope_badge,
        "is_public": is_pub,
        "is_private": is_priv,
        "is_loopback": is_loop,
        "is_cgnat": is_cgnat
    }


def country_code_to_flag(code: str) -> str:
    """Convert a two-letter ISO country code into Unicode flag emoji."""
    if not code or len(code) != 2:
        return "🌐"
    code = code.upper()
    if code in ("LAN", "LO"):
        return "🏠"
    try:
        return "".join(chr(127397 + ord(c)) for c in code)
    except Exception:
        return "🌐"


_hostname_cache: Dict[str, tuple[str, float]] = {}
_mac_cache: Dict[str, tuple[str, float]] = {}

def resolve_hostname_fast(ip: str, timeout: float = 0.4) -> str:
    """Attempt fast reverse DNS lookup with timeout and TTL cache."""
    if not is_valid_ip(ip):
        return ""
    ip = ip.strip()
    if ip in ("127.0.0.1", "::1", "localhost"):
        return "localhost"

    now = time.time()
    if ip in _hostname_cache:
        cached_val, exp = _hostname_cache[ip]
        if now < exp:
            return cached_val

    def _lookup():
        try:
            return socket.gethostbyaddr(ip)[0]
        except Exception:
            return ""

    try:
        future = _dns_executor.submit(_lookup)
        res = future.result(timeout=timeout) or ""
        _hostname_cache[ip] = (res, now + 300.0)
        return res
    except Exception:
        _hostname_cache[ip] = ("", now + 60.0)
        return ""


def get_mac_for_ip(ip: str) -> str:
    """Look up MAC address from /proc/net/arp or ip neigh for local LAN devices with TTL cache."""
    if not is_valid_ip(ip):
        return ""
    ip = ip.strip()
    if ip in ("127.0.0.1", "::1", "localhost"):
        return "Local Host"

    try:
        ip_obj = ipaddress.ip_address(ip)
        if not ip_obj.is_private:
            return ""
    except Exception:
        return ""

    now = time.time()
    if ip in _mac_cache:
        cached_val, exp = _mac_cache[ip]
        if now < exp:
            return cached_val

    # 1. Check ARP cache
    try:
        with open("/proc/net/arp", "r") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 4 and parts[0] == ip:
                    mac = parts[3]
                    if mac != "00:00:00:00:00:00":
                        res = mac.upper()
                        _mac_cache[ip] = (res, now + 300.0)
                        return res
    except Exception:
        pass

    # 2. Check ip neigh
    try:
        output = subprocess.check_output(["ip", "neigh", "show", ip], stderr=subprocess.DEVNULL, text=True, timeout=0.8)
        match = re.search(r"lladdr\s+([0-9a-fA-F:]{17})", output)
        if match:
            res = match.group(1).upper()
            _mac_cache[ip] = (res, now + 300.0)
            return res
    except Exception:
        pass

    _mac_cache[ip] = ("", now + 60.0)
    return ""


def check_tor_exit_node(ip: str) -> bool:
    """Check if IPv4 address is an active Tor exit node using Tor Project official DNSBL."""
    if not is_valid_ip(ip):
        return False
    try:
        obj = ipaddress.ip_address(ip.strip())
        if obj.version != 4 or obj.is_private or obj.is_loopback:
            return False
        parts = ip.strip().split(".")
        rev = ".".join(reversed(parts))
        res = socket.gethostbyname(f"{rev}.dnsel.torproject.org")
        return res == "127.0.0.2"
    except Exception:
        return False


def format_local_time(offset_sec: int) -> tuple:
    """Calculate formatted local time and UTC offset string from seconds offset."""
    try:
        tz = timezone(timedelta(seconds=offset_sec))
        now_dt = datetime.now(tz)
        offset_hrs = offset_sec // 3600
        offset_mins = abs(offset_sec % 3600) // 60
        sign = "+" if offset_sec >= 0 else "-"
        offset_str = f"UTC{sign}{abs(offset_hrs):02d}:{offset_mins:02d}"
        return now_dt.strftime("%Y-%m-%d %I:%M:%S %p"), offset_str
    except Exception:
        return "", "UTC"


KNOWN_HOSTING_KEYWORDS = (
    "amazon", "aws", "digitalocean", "hetzner", "linode", "ovh", "vultr",
    "choopa", "leaseweb", "contabo", "oracle", "microsoft", "azure",
    "google cloud", "alibaba", "fastly", "cloudflare", "scaleway", "kamatera"
)

def fetch_external_geo_intel(ip: str, timeout: float = 3.5) -> dict:
    """Fetch rich IP Geolocation, ASN, ISP, and proxy signals from external APIs with fallback."""
    result = {
        "success": False,
        "country": "Unknown",
        "country_code": "",
        "flag_emoji": "🌐",
        "region": "",
        "city": "",
        "postal": "",
        "latitude": None,
        "longitude": None,
        "timezone": "",
        "local_time": "",
        "utc_offset": "",
        "isp": "",
        "org": "",
        "asn": "",
        "as_name": "",
        "is_proxy": False,
        "is_hosting": False,
        "is_mobile": False,
        "reverse_dns": "",
        "raw": {}
    }

    # Primary Provider: ip-api.com (free public endpoint or pro key)
    try:
        fields = "status,message,continent,country,countryCode,regionName,city,district,zip,lat,lon,timezone,offset,currency,isp,org,as,asname,reverse,mobile,proxy,hosting,query"
        if IP_GEO_API_KEY:
            url = f"https://pro.ip-api.com/json/{ip}?key={IP_GEO_API_KEY}&fields={fields}"
        else:
            url = f"http://ip-api.com/json/{ip}?fields={fields}"
        req = urllib.request.Request(url, headers={"User-Agent": "AnonChatSecurityIntel/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        if data.get("status") == "success":
            offset_sec = data.get("offset", 0)
            local_time_str, utc_offset_str = format_local_time(offset_sec)
            cc = data.get("countryCode", "")

            is_hosting = bool(data.get("hosting", False))
            as_text = (data.get("as") or "").lower()
            org_text = (data.get("org") or "").lower()
            isp_text = (data.get("isp") or "").lower()
            if not is_hosting:
                for kw in KNOWN_HOSTING_KEYWORDS:
                    if kw in as_text or kw in org_text or kw in isp_text:
                        is_hosting = True
                        break

            result.update({
                "success": True,
                "country": data.get("country") or "Unknown",
                "country_code": cc,
                "flag_emoji": country_code_to_flag(cc),
                "region": data.get("regionName") or "",
                "city": data.get("city") or "",
                "postal": data.get("zip") or "",
                "latitude": data.get("lat"),
                "longitude": data.get("lon"),
                "timezone": data.get("timezone") or "",
                "local_time": local_time_str,
                "utc_offset": utc_offset_str,
                "isp": data.get("isp") or "",
                "org": data.get("org") or "",
                "asn": data.get("as") or "",
                "as_name": data.get("asname") or "",
                "is_proxy": bool(data.get("proxy", False)),
                "is_hosting": is_hosting,
                "is_mobile": bool(data.get("mobile", False)),
                "reverse_dns": data.get("reverse") or "",
                "raw": data
            })
            return result
    except Exception:
        pass

    # Fallback Provider: ipwho.is
    try:
        url = f"https://ipwho.is/{ip}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        if data.get("success"):
            tz_info = data.get("timezone") or {}
            offset_sec = tz_info.get("offset", 0)
            local_time_str, utc_offset_str = format_local_time(offset_sec)
            cc = data.get("country_code", "")
            flag_info = data.get("flag") or {}
            emoji = flag_info.get("emoji") or country_code_to_flag(cc)
            conn = data.get("connection") or {}

            as_text = f"{conn.get('asn', '')} {conn.get('org', '')} {conn.get('isp', '')}".lower()
            is_hosting = any(kw in as_text for kw in KNOWN_HOSTING_KEYWORDS)

            result.update({
                "success": True,
                "country": data.get("country") or "Unknown",
                "country_code": cc,
                "flag_emoji": emoji,
                "region": data.get("region") or "",
                "city": data.get("city") or "",
                "postal": data.get("postal") or "",
                "latitude": data.get("latitude"),
                "longitude": data.get("longitude"),
                "timezone": tz_info.get("id") or "",
                "local_time": local_time_str,
                "utc_offset": utc_offset_str or tz_info.get("utc", ""),
                "isp": conn.get("isp") or "",
                "org": conn.get("org") or "",
                "asn": f"AS{conn.get('asn', '')} {conn.get('org', '')}".strip(),
                "as_name": conn.get("org") or "",
                "is_proxy": False,
                "is_hosting": is_hosting,
                "is_mobile": False,
                "reverse_dns": "",
                "raw": data
            })
            return result
    except Exception:
        pass

    return result


def calculate_risk_assessment(
    is_local: bool,
    is_tor: bool,
    is_proxy: bool,
    is_hosting: bool,
    is_mobile: bool,
    is_banned: bool = False,
    is_muted: bool = False,
    flagged_count: int = 0
) -> dict:
    """Calculate comprehensive security threat score (0-100), risk level, and explanations."""
    score = 0
    factors = []

    if is_local:
        return {
            "risk_score": 0,
            "risk_level": "Low",
            "risk_badge_class": "risk-low",
            "is_vpn": False,
            "threat_summary": "Safe: Direct Local Area Network (LAN) / Intranet Device",
            "risk_factors": ["Internal Network Device (RFC 1918 / Loopback)"]
        }

    # Tor Exit Node
    if is_tor:
        score += 55
        factors.append("Active Tor Project Exit Node (Anonymizing network)")

    # Public Proxy / SOCKS
    if is_proxy:
        score += 45
        factors.append("Public HTTP/SOCKS/Web Proxy Detected")

    # Datacenter / Cloud Server / Hosting
    if is_hosting:
        score += 35
        factors.append("Cloud Datacenter / Hosting IP (Likely VPN, Proxy, or Bot Scraper)")

    # Site Moderation History
    if is_banned:
        score += 30
        factors.append("Currently Banned on this Server")
    if is_muted:
        score += 15
        factors.append("Currently Muted on this Server")
    if flagged_count > 0:
        score += min(flagged_count * 10, 25)
        factors.append(f"Previously Flagged by AI Moderator ({flagged_count} violations)")

    # Mobile Network mitigation (legitimate carrier dynamic IPs)
    if is_mobile and not (is_tor or is_proxy or is_hosting):
        factors.append("Verified Cellular / Mobile Carrier IP (Dynamic CGNAT)")

    if not factors:
        factors.append("Residential or Commercial Broadband IP (Clean)")

    # Clamp score to 0..100
    score = max(0, min(100, score))

    if score >= 60:
        risk_level = "High Risk"
        badge_class = "risk-high"
        summary = "High Threat Level: Anonymized / Datacenter / Banned Origin"
    elif score >= 25:
        risk_level = "Medium Risk"
        badge_class = "risk-medium"
        summary = "Elevated Risk: Potential VPN, Datacenter Relay, or Prior Warnings"
    else:
        risk_level = "Low Risk"
        badge_class = "risk-low"
        summary = "Clean / Trusted: Standard Visitor Connection"

    is_vpn = bool(is_proxy or is_tor or (is_hosting and not is_mobile))

    return {
        "risk_score": score,
        "risk_level": risk_level,
        "risk_badge_class": badge_class,
        "is_vpn": is_vpn,
        "threat_summary": summary,
        "risk_factors": factors
    }


def get_ip_intel_fast(ip: str) -> dict:
    """Fast non-blocking IP intelligence lookup using memory cache with fallback."""
    if not is_valid_ip(ip):
        return {"country": "Unknown", "country_code": "XX", "city": "", "asn": "", "isp": "", "org": "", "flag_emoji": "🌐"}
    clean_ip = ip.strip()
    if clean_ip in _intel_cache:
        cached_entry, exp = _intel_cache[clean_ip]
        if datetime.utcnow().timestamp() < exp:
            return cached_entry
    cls = classify_ip(clean_ip)
    if cls["is_loopback"] or cls["is_private"]:
        return {
            "country": "Localhost / LAN",
            "country_code": "LO",
            "flag_emoji": "🏠",
            "city": "Internal Subnet",
            "asn": "RFC1918-LAN",
            "isp": "Private Network",
            "org": "Localhost Infrastructure",
            "is_proxy": False,
            "is_vpn": False,
            "is_tor": False,
            "is_hosting": False,
            "is_mobile": False
        }
    return fetch_external_geo_intel(clean_ip, timeout=1.2)


def get_full_ip_security_intel(
    ip: str,
    user_agent: str = "",
    is_banned: bool = False,
    is_muted: bool = False,
    flagged_count: int = 0,
    force_refresh: bool = False
) -> dict:
    """Master engine to gather every available piece of security, network, and geolocation data for an IP."""
    if not is_valid_ip(ip):
        return {
            "valid": False,
            "ip": ip,
            "error": "Invalid IP Address format"
        }

    clean_ip = ip.strip()

    # Memory cache check (10 min TTL)
    now_ts = datetime.utcnow().timestamp()
    if not force_refresh and clean_ip in _intel_cache:
        cached_entry, exp = _intel_cache[clean_ip]
        if now_ts < exp:
            return cached_entry

    classification = classify_ip(clean_ip)
    is_local = classification["is_loopback"] or classification["is_private"]
    hostname = resolve_hostname_fast(clean_ip)
    mac = get_mac_for_ip(clean_ip)
    device_intel = parse_device_intel(user_agent)

    if is_local:
        # Local Intranet Intelligence
        risk_data = calculate_risk_assessment(
            is_local=True,
            is_tor=False,
            is_proxy=False,
            is_hosting=False,
            is_mobile=False,
            is_banned=is_banned,
            is_muted=is_muted,
            flagged_count=flagged_count
        )

        full_intel = {
            "valid": True,
            "ip": clean_ip,
            "ip_version": classification["version"],
            "ip_scope": classification["scope"],
            "scope_badge": classification["scope_badge"],
            "is_local": True,
            "hostname": hostname or ("localhost" if classification["is_loopback"] else "Local Network Device"),
            "mac": mac or ("Local Host" if classification["is_loopback"] else "Direct Intranet"),
            "geo": {
                "country": "Local Network",
                "country_code": "LAN",
                "flag_emoji": "🏠",
                "region": "Intranet",
                "city": "Local Area Network",
                "postal": "Local",
                "latitude": None,
                "longitude": None,
                "maps_url": None,
                "osm_url": None,
                "timezone": "Local System",
                "local_time": datetime.now().strftime("%Y-%m-%d %I:%M:%S %p"),
                "utc_offset": "Local"
            },
            "network": {
                "isp": "Local Router / Wi-Fi Gateway",
                "org": "Internal Network (RFC 1918)",
                "asn": "N/A (Private)",
                "asn_number": None,
                "as_name": "Local Subnet",
                "reverse_dns": hostname,
                "connection_type": "Direct LAN / Wi-Fi"
            },
            "security": {
                **risk_data,
                "is_proxy": False,
                "is_tor": False,
                "is_hosting": False,
                "is_mobile": False
            },
            "device": device_intel,
            "retrieved_at": datetime.utcnow().isoformat(),
            "raw": {}
        }
    else:
        # Public Internet Intelligence
        geo_data = fetch_external_geo_intel(clean_ip)
        is_tor = check_tor_exit_node(clean_ip)
        is_proxy = geo_data["is_proxy"] or is_tor
        is_hosting = geo_data["is_hosting"]
        is_mobile = geo_data["is_mobile"]

        risk_data = calculate_risk_assessment(
            is_local=False,
            is_tor=is_tor,
            is_proxy=is_proxy,
            is_hosting=is_hosting,
            is_mobile=is_mobile,
            is_banned=is_banned,
            is_muted=is_muted,
            flagged_count=flagged_count
        )

        lat = geo_data["latitude"]
        lon = geo_data["longitude"]
        maps_url = f"https://www.google.com/maps?q={lat},{lon}" if lat is not None and lon is not None else None
        osm_url = f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=12/{lat}/{lon}" if lat is not None and lon is not None else None

        conn_type = "Fixed / Broadband"
        if is_mobile:
            conn_type = "Cellular / Mobile 4G/5G"
        elif is_hosting:
            conn_type = "Datacenter / Cloud Server"

        full_intel = {
            "valid": True,
            "ip": clean_ip,
            "ip_version": classification["version"],
            "ip_scope": classification["scope"],
            "scope_badge": classification["scope_badge"],
            "is_local": False,
            "hostname": hostname or geo_data["reverse_dns"] or "No PTR Record",
            "mac": mac or "Remote (Over WAN/Internet)",
            "geo": {
                "country": geo_data["country"],
                "country_code": geo_data["country_code"],
                "flag_emoji": geo_data["flag_emoji"],
                "region": geo_data["region"],
                "city": geo_data["city"],
                "postal": geo_data["postal"],
                "latitude": lat,
                "longitude": lon,
                "maps_url": maps_url,
                "osm_url": osm_url,
                "timezone": geo_data["timezone"],
                "local_time": geo_data["local_time"],
                "utc_offset": geo_data["utc_offset"]
            },
            "network": {
                "isp": geo_data["isp"] or "Unknown ISP",
                "org": geo_data["org"] or "Unknown Org",
                "asn": geo_data["asn"] or "Unknown ASN",
                "asn_number": None,
                "as_name": geo_data["as_name"] or "",
                "reverse_dns": hostname or geo_data["reverse_dns"],
                "connection_type": conn_type
            },
            "security": {
                **risk_data,
                "is_proxy": is_proxy,
                "is_tor": is_tor,
                "is_hosting": is_hosting,
                "is_mobile": is_mobile
            },
            "device": device_intel,
            "retrieved_at": datetime.utcnow().isoformat(),
            "raw": geo_data.get("raw", {})
        }

    # Cache for 10 minutes
    _intel_cache[clean_ip] = (full_intel, now_ts + 600)
    return full_intel


def parse_device_intel(user_agent: str) -> dict:
    """Parse User-Agent into a clean OS, Browser, and Device summary."""
    ua = user_agent or ""

    # OS detection
    os_name = "Unknown OS"
    if "iPhone" in ua:
        os_name = "Apple iPhone"
    elif "iPad" in ua:
        os_name = "Apple iPad"
    elif "Android" in ua:
        m = re.search(r"Android\s+([0-9\.]+)", ua)
        os_name = f"Android {m.group(1)}" if m else "Android"
    elif "Windows NT 10.0" in ua:
        os_name = "Windows 10/11"
    elif "Windows NT 6.3" in ua:
        os_name = "Windows 8.1"
    elif "Windows NT 6.1" in ua:
        os_name = "Windows 7"
    elif "Macintosh" in ua or "Mac OS X" in ua:
        os_name = "macOS"
    elif "Linux" in ua:
        os_name = "Linux"
    elif "CrOS" in ua:
        os_name = "ChromeOS"

    # Browser detection
    browser_name = "Unknown Browser"
    if "Edg/" in ua or "Edge/" in ua:
        browser_name = "Microsoft Edge"
    elif "OPR/" in ua or "Opera/" in ua:
        browser_name = "Opera"
    elif "SamsungBrowser/" in ua:
        browser_name = "Samsung Browser"
    elif "Chrome/" in ua and "Safari/" in ua:
        browser_name = "Google Chrome"
    elif "Firefox/" in ua:
        browser_name = "Mozilla Firefox"
    elif "Safari/" in ua and "Chrome/" not in ua:
        browser_name = "Apple Safari"
    elif "curl/" in ua:
        browser_name = "curl"

    # Device category
    is_mobile = bool(re.search(r"Mobile|Android|iPhone", ua))
    device_type = "Mobile" if is_mobile else "Desktop / Laptop"
    if "iPad" in ua or "Tablet" in ua:
        device_type = "Tablet"

    summary = f"{device_type} • {os_name} • {browser_name}"
    return {
        "os": os_name,
        "browser": browser_name,
        "device_type": device_type,
        "summary": summary,
        "raw_user_agent": ua
    }

