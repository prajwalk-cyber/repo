import sqlite3
import json
import random
import re
import time
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta

from collections import defaultdict
from typing import List, Dict, Optional, Any
from config import DB_PATH

def get_db_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA mmap_size = 268435456;")
    conn.execute("PRAGMA cache_size = -64000;")
    conn.execute("PRAGMA temp_store = MEMORY;")
    return conn


def init_db():
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
    CREATE TABLE IF NOT EXISTS identities (
        ip TEXT PRIMARY KEY,
        real_name TEXT,
        notes TEXT,
        is_banned INTEGER DEFAULT 0,
        first_seen TEXT,
        last_seen TEXT,
        device_summary TEXT,
        hostname TEXT,
        mac TEXT
    );
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS broadcast_delivered_ips (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        broadcast_id TEXT NOT NULL,
        ip TEXT NOT NULL,
        delivered_at TEXT,
        UNIQUE(broadcast_id, ip)
    );
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_broadcast_delivered_lookup ON broadcast_delivered_ips(broadcast_id, ip);")

    cur.execute("""
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        post_num INTEGER UNIQUE,
        session_id TEXT,
        public_id TEXT,
        anon_name TEXT,
        anon_avatar TEXT,
        ip TEXT,
        hostname TEXT,
        mac TEXT,
        user_agent TEXT,
        device_summary TEXT,
        content TEXT,
        image_path TEXT,
        image_thumb TEXT,
        image_name TEXT,
        image_size INTEGER,
        image_dims TEXT,
        reply_to INTEGER,
        created_at TEXT,
        is_deleted INTEGER DEFAULT 0
    );
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS reactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        post_num INTEGER,
        emoji TEXT,
        session_id TEXT,
        created_at TEXT,
        UNIQUE(post_num, emoji, session_id)
    );
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS rooms (
        room_id TEXT PRIMARY KEY,
        name TEXT,
        created_by TEXT,
        created_at TEXT,
        is_active INTEGER DEFAULT 1
    );
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS room_members (
        room_id TEXT,
        public_id TEXT,
        anon_name TEXT,
        anon_avatar TEXT,
        joined_at TEXT,
        PRIMARY KEY(room_id, public_id)
    );
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS wallet_profiles (
        public_id TEXT PRIMARY KEY,
        wallet_address TEXT,
        is_vip INTEGER DEFAULT 1,
        vip_tier TEXT DEFAULT 'gold',
        tip_count INTEGER DEFAULT 0,
        total_tipped_received TEXT DEFAULT '0',
        linked_at TEXT
    );
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS token_tips (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        post_num INTEGER,
        from_address TEXT,
        to_address TEXT,
        amount TEXT,
        token_symbol TEXT DEFAULT 'AFTER',
        tx_hash TEXT,
        created_at TEXT
    );
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS apk_token_claims (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ip TEXT NOT NULL,
        wallet_address TEXT NOT NULL,
        public_id TEXT DEFAULT '',
        amount TEXT DEFAULT '100',
        token_symbol TEXT DEFAULT 'AFTER',
        status TEXT DEFAULT 'claimed',
        tx_hash TEXT DEFAULT '',
        claimed_at TEXT
    );
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_apk_claims_ip ON apk_token_claims(ip);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_apk_claims_wallet ON apk_token_claims(wallet_address);")

    cur.execute("""
    CREATE TABLE IF NOT EXISTS premium_users (
        ip TEXT PRIMARY KEY,
        wallet_address TEXT,
        reserved_handle TEXT,
        reserved_avatar TEXT,
        reserved_public_id TEXT,
        reserved_animal_name TEXT,
        features TEXT DEFAULT '[]',
        expires_at TEXT,
        created_at TEXT
    );
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_premium_ip ON premium_users(ip);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_premium_handle ON premium_users(reserved_handle);")

    cur.execute("""
    CREATE TABLE IF NOT EXISTS premium_accounts (
        username TEXT PRIMARY KEY COLLATE NOCASE,
        password_hash TEXT NOT NULL,
        salt TEXT NOT NULL,
        reserved_public_id TEXT UNIQUE NOT NULL,
        reserved_handle TEXT NOT NULL,
        reserved_avatar TEXT NOT NULL,
        reserved_animal_name TEXT NOT NULL,
        features TEXT DEFAULT '["vip", "persistent_room", "custom_group"]',
        expires_at TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_premium_accounts_pid ON premium_accounts(reserved_public_id);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_premium_accounts_handle ON premium_accounts(reserved_handle);")

    cur.execute("""
    CREATE TABLE IF NOT EXISTS premium_sessions (
        session_token TEXT PRIMARY KEY,
        username TEXT NOT NULL COLLATE NOCASE,
        expires_at TEXT NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY(username) REFERENCES premium_accounts(username) ON DELETE CASCADE
    );
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_premium_sessions_user ON premium_sessions(username);")

    cur.execute("""
    CREATE TABLE IF NOT EXISTS private_room_agreements (
        room_id TEXT PRIMARY KEY,
        user_a_pid TEXT,
        user_b_pid TEXT,
        user_a_agreed INTEGER DEFAULT 0,
        user_b_agreed INTEGER DEFAULT 0,
        payer_pid TEXT DEFAULT '',
        status TEXT DEFAULT 'pending',
        expires_at TEXT
    );
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS premium_purchase_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        public_id TEXT,
        ip TEXT,
        wallet_address TEXT,
        feature_id INTEGER,
        feature_name TEXT,
        price TEXT,
        duration_days INTEGER,
        tx_hash TEXT,
        status TEXT DEFAULT 'active',
        purchased_at TEXT,
        expires_at TEXT,
        -- UNIQUE constraint prevents on-chain tx-hash replay attacks (F-006):
        -- the same Sepolia transaction hash cannot be redeemed more than once.
        UNIQUE(tx_hash)
    );
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_prem_hist_pid ON premium_purchase_history(public_id);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_prem_hist_ip ON premium_purchase_history(ip);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_prem_hist_wallet ON premium_purchase_history(wallet_address);")
    # Migration: add UNIQUE index on tx_hash for existing databases that lack the constraint.
    # CREATE UNIQUE INDEX IF NOT EXISTS is safe to run repeatedly.
    try:
        cur.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_prem_hist_txhash ON premium_purchase_history(tx_hash) "
            "WHERE tx_hash IS NOT NULL AND tx_hash != '';"
        )
    except Exception:
        pass  # SQLite < 3.15 may not support partial indexes; DDL already logged



    # Migration checks
    cur.execute("PRAGMA table_info(messages)")
    cols_m = [row["name"] for row in cur.fetchall()]
    if "anon_name" not in cols_m:
        cur.execute("ALTER TABLE messages ADD COLUMN anon_name TEXT;")
    if "anon_avatar" not in cols_m:
        cur.execute("ALTER TABLE messages ADD COLUMN anon_avatar TEXT;")
    if "is_pinned" not in cols_m:
        cur.execute("ALTER TABLE messages ADD COLUMN is_pinned INTEGER DEFAULT 0;")
    if "room_id" not in cols_m:
        cur.execute("ALTER TABLE messages ADD COLUMN room_id TEXT DEFAULT 'main';")
    if "is_ai" not in cols_m:
        cur.execute("ALTER TABLE messages ADD COLUMN is_ai INTEGER DEFAULT 0;")
    if "wallet_address" not in cols_m:
        cur.execute("ALTER TABLE messages ADD COLUMN wallet_address TEXT;")
    if "is_vip" not in cols_m:
        cur.execute("ALTER TABLE messages ADD COLUMN is_vip INTEGER DEFAULT 0;")
    if "tip_data" not in cols_m:
        cur.execute("ALTER TABLE messages ADD COLUMN tip_data TEXT;")
    if "college_id" not in cols_m:
        cur.execute("ALTER TABLE messages ADD COLUMN college_id TEXT DEFAULT 'mtisep';")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_msg_college_room ON messages(college_id, room_id);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_messages_post_num ON messages(post_num);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_messages_ip ON messages(ip);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_messages_public_id ON messages(public_id);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_messages_room_deleted ON messages(room_id, is_deleted);")

    cur.execute("PRAGMA table_info(rooms)")
    cols_r = [row["name"] for row in cur.fetchall()]
    if "is_public" not in cols_r:
        cur.execute("ALTER TABLE rooms ADD COLUMN is_public INTEGER DEFAULT 0;")
    if "is_persistent" not in cols_r:
        cur.execute("ALTER TABLE rooms ADD COLUMN is_persistent INTEGER DEFAULT 0;")
    if "persistent_until" not in cols_r:
        cur.execute("ALTER TABLE rooms ADD COLUMN persistent_until TEXT;")
    if "is_custom_name" not in cols_r:
        cur.execute("ALTER TABLE rooms ADD COLUMN is_custom_name INTEGER DEFAULT 0;")
    if "college_id" not in cols_r:
        cur.execute("ALTER TABLE rooms ADD COLUMN college_id TEXT DEFAULT 'mtisep';")
    if "is_premium" not in cols_r:
        cur.execute("ALTER TABLE rooms ADD COLUMN is_premium INTEGER DEFAULT 0;")
    if "expires_at" not in cols_r:
        cur.execute("ALTER TABLE rooms ADD COLUMN expires_at TEXT;")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_rooms_college ON rooms(college_id);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_rooms_premium ON rooms(is_premium);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_rooms_expires ON rooms(expires_at);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_rooms_active_lookup ON rooms(is_active, college_id, is_public, is_premium);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_room_members_public_id ON room_members(public_id);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_room_members_room_id ON room_members(room_id);")

    cur.execute("""
    CREATE TABLE IF NOT EXISTS room_authorizations (
        room_id TEXT NOT NULL,
        device_token TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (room_id, device_token)
    );
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_room_auth_device ON room_authorizations(device_token);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_room_auth_room ON room_authorizations(room_id);")

    cur.execute("PRAGMA table_info(identities)")
    cols_i = [row["name"] for row in cur.fetchall()]
    if "is_muted" not in cols_i:
        cur.execute("ALTER TABLE identities ADD COLUMN is_muted INTEGER DEFAULT 0;")
    if "muted_until" not in cols_i:
        cur.execute("ALTER TABLE identities ADD COLUMN muted_until TEXT;")

    cur.execute("PRAGMA journal_mode=WAL;")
    cur.execute("PRAGMA synchronous=NORMAL;")
    cur.execute("PRAGMA cache_size=-64000;")
    cur.execute("PRAGMA temp_store=MEMORY;")

    cur.execute("""
    CREATE TABLE IF NOT EXISTS feedbacks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        public_id TEXT,
        anon_name TEXT,
        ip TEXT,
        category TEXT,
        message TEXT,
        rating INTEGER DEFAULT 5,
        created_at TEXT
    );
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS ai_moderation_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        post_num INTEGER,
        anon_name TEXT,
        ip TEXT,
        action TEXT,
        reason TEXT,
        content TEXT,
        created_at TEXT
    );
    """)

    cur.execute("PRAGMA table_info(ai_moderation_logs)")
    cols_ai = [row["name"] for row in cur.fetchall()]
    if "content" not in cols_ai:
        cur.execute("ALTER TABLE ai_moderation_logs ADD COLUMN content TEXT;")


    cur.execute("""
    CREATE TABLE IF NOT EXISTS server_settings (
        key TEXT PRIMARY KEY,
        value TEXT
    );
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS ip_intel_cache (
        ip TEXT PRIMARY KEY,
        country TEXT,
        country_code TEXT,
        flag_emoji TEXT,
        region TEXT,
        city TEXT,
        postal TEXT,
        latitude REAL,
        longitude REAL,
        timezone TEXT,
        isp TEXT,
        org TEXT,
        asn TEXT,
        hostname TEXT,
        ip_scope TEXT,
        ip_version TEXT,
        is_proxy INTEGER DEFAULT 0,
        is_vpn INTEGER DEFAULT 0,
        is_tor INTEGER DEFAULT 0,
        is_hosting INTEGER DEFAULT 0,
        is_mobile INTEGER DEFAULT 0,
        risk_level TEXT,
        risk_score INTEGER DEFAULT 0,
        risk_factors TEXT,
        raw_json TEXT,
        updated_at TEXT
    );
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS admin_audit_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT NOT NULL,
        admin_user TEXT NOT NULL,
        action TEXT NOT NULL,
        target_type TEXT DEFAULT '',
        target_id TEXT DEFAULT '',
        details TEXT DEFAULT '',
        ip TEXT DEFAULT '',
        user_agent TEXT DEFAULT '',
        status TEXT DEFAULT 'SUCCESS',
        request_id TEXT DEFAULT ''
    );
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS security_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT NOT NULL,
        event_type TEXT NOT NULL,
        severity TEXT NOT NULL,
        ip TEXT DEFAULT '',
        public_id TEXT DEFAULT '',
        session_id TEXT DEFAULT '',
        endpoint TEXT DEFAULT '',
        details TEXT DEFAULT '',
        request_id TEXT DEFAULT '',
        resolved INTEGER DEFAULT 0
    );
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS traffic_metrics (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT NOT NULL,
        method TEXT DEFAULT 'GET',
        path TEXT DEFAULT '',
        status_code INTEGER DEFAULT 200,
        latency_ms REAL DEFAULT 0.0,
        ip TEXT DEFAULT '',
        session_id TEXT DEFAULT '',
        public_id TEXT DEFAULT '',
        user_agent TEXT DEFAULT '',
        os TEXT DEFAULT 'Other',
        browser TEXT DEFAULT 'Other',
        device_type TEXT DEFAULT 'Desktop',
        country TEXT DEFAULT 'Unknown',
        country_code TEXT DEFAULT 'XX',
        city TEXT DEFAULT '',
        asn TEXT DEFAULT '',
        is_error INTEGER DEFAULT 0,
        request_size INTEGER DEFAULT 0,
        response_size INTEGER DEFAULT 0
    );
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS user_sessions_log (
        session_id TEXT PRIMARY KEY,
        public_id TEXT DEFAULT '',
        ip TEXT DEFAULT '',
        user_agent TEXT DEFAULT '',
        os TEXT DEFAULT 'Other',
        browser TEXT DEFAULT 'Other',
        device TEXT DEFAULT 'Desktop',
        country TEXT DEFAULT 'Unknown',
        country_code TEXT DEFAULT 'XX',
        city TEXT DEFAULT '',
        asn TEXT DEFAULT '',
        isp TEXT DEFAULT '',
        started_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL,
        terminated_at TEXT DEFAULT '',
        is_active INTEGER DEFAULT 1,
        ws_active INTEGER DEFAULT 0,
        message_count INTEGER DEFAULT 0
    );
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS osint_threat_scans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        query_ip TEXT NOT NULL,
        created_at TEXT NOT NULL,
        risk_score INTEGER DEFAULT 0,
        risk_level TEXT DEFAULT 'LOW',
        threat_tags TEXT DEFAULT '[]',
        rdns TEXT DEFAULT '',
        asn_org TEXT DEFAULT '',
        country_code TEXT DEFAULT 'XX',
        city TEXT DEFAULT '',
        is_proxy INTEGER DEFAULT 0,
        is_vpn INTEGER DEFAULT 0,
        is_tor INTEGER DEFAULT 0,
        is_hosting INTEGER DEFAULT 0,
        is_banned INTEGER DEFAULT 0,
        total_messages INTEGER DEFAULT 0,
        total_sessions INTEGER DEFAULT 0,
        open_ports_summary TEXT DEFAULT '',
        whois_summary TEXT DEFAULT '',
        raw_intel_json TEXT DEFAULT '{}'
    );
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_osint_query_ip ON osint_threat_scans(query_ip, id DESC);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_user_sessions_pid ON user_sessions_log(public_id);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_user_sessions_ip ON user_sessions_log(ip);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sec_events_ip ON security_events(ip);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sec_events_pid ON security_events(public_id);")

    # Games telemetry & play hour analytics
    cur.execute("""
    CREATE TABLE IF NOT EXISTS game_analytics (
        game_id TEXT NOT NULL,
        ip TEXT NOT NULL,
        total_play_seconds REAL DEFAULT 0,
        session_count INTEGER DEFAULT 1,
        first_seen TEXT NOT NULL,
        last_active TEXT NOT NULL,
        last_heartbeat_at REAL DEFAULT 0,
        user_agent TEXT DEFAULT '',
        device TEXT DEFAULT 'Desktop',
        os TEXT DEFAULT 'Other',
        browser TEXT DEFAULT 'Other',
        country TEXT DEFAULT 'Unknown',
        city TEXT DEFAULT '',
        PRIMARY KEY (game_id, ip)
    );
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_game_analytics_active ON game_analytics (game_id, last_heartbeat_at);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_game_analytics_ip ON game_analytics (ip);")

    # Ensure admin_audit_logs columns migration
    try:
        cur.execute("PRAGMA table_info(admin_audit_logs);")
        existing_cols = {col[1] for col in cur.fetchall()}
        col_defs = [
            ("admin_user", "TEXT DEFAULT 'host_admin'"),
            ("target_type", "TEXT DEFAULT ''"),
            ("target_id", "TEXT DEFAULT ''"),
            ("details", "TEXT DEFAULT ''"),
            ("ip", "TEXT DEFAULT ''"),
            ("user_agent", "TEXT DEFAULT ''"),
            ("status", "TEXT DEFAULT 'SUCCESS'"),
            ("request_id", "TEXT DEFAULT ''")
        ]
        for cname, ctype in col_defs:
            if cname not in existing_cols:
                cur.execute(f"ALTER TABLE admin_audit_logs ADD COLUMN {cname} {ctype};")
    except Exception:
        pass

    conn.commit()
    conn.close()


def get_next_post_num() -> int:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT MAX(post_num) FROM messages")
    row = cur.fetchone()
    conn.close()
    max_num = row[0] if row and row[0] is not None else 1000
    return max_num + 1

def upsert_identity(ip: str, hostname: str = "", mac: str = "", device_summary: str = ""):
    now = datetime.utcnow().isoformat()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO identities (ip, real_name, notes, is_banned, first_seen, last_seen, device_summary, hostname, mac)
        VALUES (?, '', '', 0, ?, ?, ?, ?, ?)
        ON CONFLICT(ip) DO UPDATE SET
            last_seen = excluded.last_seen,
            hostname = CASE WHEN excluded.hostname != '' THEN excluded.hostname ELSE identities.hostname END,
            mac = CASE WHEN excluded.mac != '' THEN excluded.mac ELSE identities.mac END,
            device_summary = CASE WHEN excluded.device_summary != '' THEN excluded.device_summary ELSE identities.device_summary END
    """, (ip, now, now, device_summary, hostname, mac))
    conn.commit()
    conn.close()

def get_identity(ip: str) -> Optional[Dict[str, Any]]:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM identities WHERE ip = ?", (ip,))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None

_BANNED_IPS_CACHE: Optional[set] = None
_MUTED_IPS_CACHE: Optional[Dict[str, Optional[str]]] = None

def _get_banned_ips_cache() -> set:
    global _BANNED_IPS_CACHE
    if _BANNED_IPS_CACHE is None:
        try:
            conn = get_db_connection()
            cur = conn.cursor()
            cur.execute("SELECT ip FROM identities WHERE is_banned = 1")
            _BANNED_IPS_CACHE = {row["ip"] for row in cur.fetchall()}
            conn.close()
        except Exception:
            _BANNED_IPS_CACHE = set()
    return _BANNED_IPS_CACHE

def _get_muted_ips_cache() -> Dict[str, Optional[str]]:
    global _MUTED_IPS_CACHE
    if _MUTED_IPS_CACHE is None:
        try:
            conn = get_db_connection()
            cur = conn.cursor()
            cur.execute("SELECT ip, muted_until FROM identities WHERE is_muted = 1")
            _MUTED_IPS_CACHE = {row["ip"]: row["muted_until"] for row in cur.fetchall()}
            conn.close()
        except Exception:
            _MUTED_IPS_CACHE = {}
    return _MUTED_IPS_CACHE

def is_ip_banned(ip: str) -> bool:
    if not ip:
        return False
    return ip in _get_banned_ips_cache()

def assign_real_name(ip: str, real_name: str, notes: Optional[str] = None):
    now = datetime.utcnow().isoformat()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT ip FROM identities WHERE ip = ?", (ip,))
    if cur.fetchone():
        if notes is not None:
            cur.execute("UPDATE identities SET real_name = ?, notes = ?, last_seen = ? WHERE ip = ?", (real_name, notes, now, ip))
        else:
            cur.execute("UPDATE identities SET real_name = ?, last_seen = ? WHERE ip = ?", (real_name, now, ip))
    else:
        cur.execute("INSERT INTO identities (ip, real_name, notes, first_seen, last_seen) VALUES (?, ?, ?, ?, ?)",
                    (ip, real_name, notes or "", now, now))
    conn.commit()
    conn.close()

def set_ban_status(ip: str, banned: bool):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT ip FROM identities WHERE ip = ?", (ip,))
    if cur.fetchone():
        cur.execute("UPDATE identities SET is_banned = ? WHERE ip = ?", (1 if banned else 0, ip))
    else:
        now = datetime.utcnow().isoformat()
        cur.execute("INSERT INTO identities (ip, is_banned, first_seen, last_seen) VALUES (?, ?, ?, ?)",
                    (ip, 1 if banned else 0, now, now))
    conn.commit()
    conn.close()
    cache = _get_banned_ips_cache()
    if banned:
        cache.add(ip)
    else:
        cache.discard(ip)

def ban_ip(ip: str):
    set_ban_status(ip, True)

def unban_ip(ip: str):
    set_ban_status(ip, False)

def set_mute_status(ip: str, muted: bool, minutes: Optional[int] = None):
    now = datetime.utcnow()
    muted_until = None
    if muted and minutes:
        from datetime import timedelta
        muted_until = (now + timedelta(minutes=minutes)).isoformat()

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT ip FROM identities WHERE ip = ?", (ip,))
    if cur.fetchone():
        cur.execute("UPDATE identities SET is_muted = ?, muted_until = ? WHERE ip = ?", 
                    (1 if muted else 0, muted_until, ip))
    else:
        cur.execute("INSERT INTO identities (ip, is_muted, muted_until, first_seen, last_seen) VALUES (?, ?, ?, ?, ?)",
                    (ip, 1 if muted else 0, muted_until, now.isoformat(), now.isoformat()))
    conn.commit()
    conn.close()
    cache = _get_muted_ips_cache()
    if muted:
        cache[ip] = muted_until
    else:
        cache.pop(ip, None)

def is_ip_muted(ip: str) -> bool:
    if not ip:
        return False
    cache = _get_muted_ips_cache()
    if ip not in cache:
        return False
    muted_until = cache[ip]
    if muted_until:
        try:
            until = datetime.fromisoformat(muted_until)
            if datetime.utcnow() > until:
                cache.pop(ip, None)
                return False
        except Exception:
            pass
    return True

def insert_message(
    session_id: str,
    public_id: str,
    anon_name: str,
    anon_avatar: str,
    ip: str,
    hostname: str,
    mac: str,
    user_agent: str,
    device_summary: str,
    content: str,
    image_path: Optional[str] = None,
    image_thumb: Optional[str] = None,
    image_name: Optional[str] = None,
    image_size: Optional[int] = None,
    image_dims: Optional[str] = None,
    reply_to: Optional[int] = None,
    room_id: str = "main",
    is_ai: bool = False,
    wallet_address: Optional[str] = None,
    is_vip: Optional[bool] = None,
    tip_data: Optional[str] = None,
    college_id: str = "mtisep"
) -> Dict[str, Any]:
    created_at = datetime.utcnow().isoformat()

    conn = get_db_connection()
    cur = conn.cursor()

    # Auto-resolve wallet address & VIP status from linked profiles if not explicitly supplied
    if wallet_address is None or is_vip is None:
        cur.execute("SELECT wallet_address, is_vip FROM wallet_profiles WHERE public_id = ?", (public_id,))
        wp = cur.fetchone()
        if wp:
            if wallet_address is None:
                wallet_address = wp["wallet_address"]
            if is_vip is None:
                is_vip = bool(wp["is_vip"])
    if is_vip is None:
        is_vip = False

    cur.execute("""
        INSERT INTO messages (
            post_num, session_id, public_id, anon_name, anon_avatar, ip, hostname, mac, user_agent,
            device_summary, content, image_path, image_thumb, image_name,
            image_size, image_dims, reply_to, room_id, created_at, is_deleted, is_ai,
            wallet_address, is_vip, tip_data, college_id
        ) VALUES (
            COALESCE((SELECT MAX(post_num) FROM messages), 1000) + 1,
            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?,
            ?, ?, ?, ?
        )
    """, (
        session_id, public_id, anon_name, anon_avatar, ip, hostname, mac, user_agent,
        device_summary, content, image_path, image_thumb, image_name,
        image_size, image_dims, reply_to, room_id, created_at, 1 if is_ai else 0,
        wallet_address, 1 if is_vip else 0, tip_data, college_id
    ))
    conn.commit()
    msg_id = cur.lastrowid
    cur.execute("SELECT post_num FROM messages WHERE id = ?", (msg_id,))
    p_row = cur.fetchone()
    post_num = p_row["post_num"] if p_row else 1001

    # Retrieve real_name for identity
    cur.execute("SELECT real_name, notes, is_banned FROM identities WHERE ip = ?", (ip,))
    ident = cur.fetchone()

    reply_name = ""
    reply_snippet = ""
    if reply_to:
        cur.execute("SELECT anon_name, content, image_name, image_path FROM messages WHERE post_num = ?", (reply_to,))
        rm = cur.fetchone()
        if rm:
            reply_name = rm["anon_name"] or "Anonymous"
            if rm["content"]:
                reply_snippet = rm["content"][:100]
            elif rm["image_name"]:
                reply_snippet = rm["image_name"]
            elif rm["image_path"]:
                p = str(rm["image_path"]).lower()
                if "sticker" in p or p.endswith(".svg"):
                    reply_snippet = "Sticker"
                elif "gif" in p or "tenor" in p or "giphy" in p:
                    reply_snippet = "GIF"
                else:
                    reply_snippet = "Photo"

    conn.close()

    real_name = ident["real_name"] if ident and ident["real_name"] else ""
    notes = ident["notes"] if ident and ident["notes"] else ""
    is_banned = bool(ident and ident["is_banned"] == 1)

    msg_dict = {
        "id": msg_id,
        "post_num": post_num,
        "session_id": session_id,
        "public_id": public_id,
        "anon_name": anon_name,
        "anon_avatar": anon_avatar,
        "ip": ip,
        "hostname": hostname,
        "mac": mac,
        "user_agent": user_agent,
        "device_summary": device_summary,
        "real_name": real_name,
        "notes": notes,
        "is_banned": is_banned,
        "content": content,
        "image_path": image_path,
        "image_thumb": image_thumb,
        "image_name": image_name,
        "image_size": image_size,
        "image_dims": image_dims,
        "reply_to": reply_to,
        "reply_name": reply_name,
        "reply_snippet": reply_snippet,
        "room_id": room_id,
        "reactions": {},
        "created_at": created_at,
        "is_deleted": 0,
        "is_ai": bool(is_ai),
        "wallet_address": wallet_address or "",
        "is_vip": bool(is_vip),
        "tip_data": tip_data or "",
        "college_id": college_id
    }

    try:
        increment_session_message_count(session_id)
        import analytics_engine
        analytics_engine.push_live_event(
            event_type="MESSAGE_SENT",
            source=f"USER_{public_id[:4]}",
            target=f"ROOM_{room_id.upper()}",
            details=f"Post #{post_num} ({len(content or '')} chars)",
            severity="INFO"
        )
    except Exception:
        pass

    return msg_dict

def delete_message(post_num: int):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("UPDATE messages SET is_deleted = 1 WHERE post_num = ?", (post_num,))
    conn.commit()
    conn.close()

def hide_message(post_num: int):
    delete_message(post_num)

def delete_all_from_ip(ip: str) -> tuple[int, List[int]]:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT post_num FROM messages WHERE ip = ? AND is_deleted = 0", (ip,))
    post_nums = [r["post_num"] for r in cur.fetchall()]
    cur.execute("UPDATE messages SET is_deleted = 1 WHERE ip = ?", (ip,))
    count = cur.rowcount
    conn.commit()
    conn.close()
    return count, post_nums

def purge_messages_by_ip(ip: str) -> tuple[int, List[int]]:
    return delete_all_from_ip(ip)

def set_pinned(post_num: int, pinned: bool):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("UPDATE messages SET is_pinned = ? WHERE post_num = ?", (1 if pinned else 0, post_num))
    conn.commit()
    conn.close()

def clear_messages() -> int:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM messages")
    cnt = cur.rowcount
    cur.execute("DELETE FROM reactions")
    conn.commit()
    conn.close()
    return cnt

def toggle_reaction(post_num: int, emoji: str, session_id: str) -> Dict[str, int]:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT id FROM reactions WHERE post_num = ? AND emoji = ? AND session_id = ?", (post_num, emoji, session_id))
    row = cur.fetchone()
    if row:
        cur.execute("DELETE FROM reactions WHERE id = ?", (row["id"],))
    else:
        now = datetime.utcnow().isoformat()
        cur.execute("INSERT INTO reactions (post_num, emoji, session_id, created_at) VALUES (?, ?, ?, ?)", (post_num, emoji, session_id, now))
    conn.commit()

    # Get updated counts
    cur.execute("SELECT emoji, COUNT(*) as count FROM reactions WHERE post_num = ? GROUP BY emoji", (post_num,))
    counts = {r["emoji"]: r["count"] for r in cur.fetchall()}
    conn.close()
    return counts

def get_reactions_for_posts(post_nums: List[int]) -> Dict[int, Dict[str, int]]:
    if not post_nums:
        return {}
    conn = get_db_connection()
    cur = conn.cursor()
    placeholders = ",".join("?" for _ in post_nums)
    cur.execute(f"""
        SELECT post_num, emoji, COUNT(*) as count 
        FROM reactions 
        WHERE post_num IN ({placeholders}) 
        GROUP BY post_num, emoji
    """, post_nums)
    rows = cur.fetchall()
    conn.close()

    result = {pn: {} for pn in post_nums}
    for r in rows:
        result[r["post_num"]][r["emoji"]] = r["count"]
    return result

def get_messages(room_id: str = "main", limit: int = 150, is_host: bool = False, college_id: str = "mtisep") -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT * FROM (
            SELECT 
                m.*,
                rm.anon_name AS reply_name,
                CASE 
                    WHEN rm.content IS NOT NULL AND LENGTH(TRIM(rm.content)) > 0 THEN SUBSTR(rm.content, 1, 100)
                    WHEN rm.image_name IS NOT NULL THEN 'Photo: ' || rm.image_name
                    WHEN rm.image_path IS NOT NULL THEN 'Photo'
                    ELSE ''
                END AS reply_snippet,
                i.real_name AS id_real_name,
                i.notes AS id_notes,
                i.is_banned AS id_is_banned
            FROM messages m
            LEFT JOIN messages rm ON m.reply_to = rm.post_num
            LEFT JOIN identities i ON m.ip = i.ip
            WHERE m.is_deleted = 0 
              AND (m.college_id = ? OR (? = 'mtisep' AND (m.college_id IS NULL OR m.college_id = '')))
              AND (m.room_id = ? OR (? = 'main' AND (m.room_id IS NULL OR m.room_id = 'main' OR m.room_id = '')))
            ORDER BY m.created_at DESC, m.id DESC
            LIMIT ?
        )
        ORDER BY is_pinned DESC, created_at ASC, id ASC
    """, (college_id, college_id, room_id, room_id, limit))
    rows = cur.fetchall()
    conn.close()

    post_nums = [r["post_num"] for r in rows]
    reactions_map = get_reactions_for_posts(post_nums)

    result = []
    for r in rows:
        d = dict(r)
        d["reactions"] = reactions_map.get(d["post_num"], {})
        d["reply_name"] = d.get("reply_name") or ""
        d["reply_snippet"] = d.get("reply_snippet") or ""
        if not is_host:
            # Strip private info from public view
            d.pop("session_id", None)
            d.pop("ip", None)
            d.pop("hostname", None)
            d.pop("mac", None)
            d.pop("user_agent", None)
            d.pop("device_summary", None)
            d.pop("id_real_name", None)
            d.pop("id_notes", None)
            d.pop("id_is_banned", None)
        else:
            d.pop("session_id", None)

            # Map joined fields
            d["real_name"] = d.get("id_real_name") or ""
            d["notes"] = d.get("id_notes") or ""
            d["is_banned"] = bool(d.get("id_is_banned") == 1)
            d.pop("id_real_name", None)
            d.pop("id_notes", None)
            d.pop("id_is_banned", None)
        d["is_ai"] = bool(d.get("is_ai"))
        d["wallet_address"] = d.get("wallet_address") or ""
        d["is_vip"] = bool(d.get("is_vip"))
        d["tip_data"] = d.get("tip_data") or ""
        result.append(d)
    return result

GROUP_ADJECTIVES = [
    "Cosmic", "Midnight", "Quantum", "Velvet", "Silent", "Electric", "Stealthy",
    "Neon", "Chill", "Hidden", "Shadow", "Pixel", "Rogue", "Mystic", "Solar",
    "Lunar", "Turbo", "Secret", "Golden", "Cyber", "Astral", "Frosted", "Phantom",
    "Savage", "Hyper", "Vivid", "Echo", "Wandering", "Breezy", "Sonic", "Glitch",
    "Starlight", "Obsidian", "Infinite", "Amber", "Crimson", "Emerald"
]

GROUP_NOUNS = [
    "Owls", "Badgers", "Capybaras", "Panthers", "Falcons", "Chameleons", "Vipers",
    "Otters", "Pangolins", "Foxes", "Wolves", "Penguins", "Ravens", "Hawks",
    "Pandas", "Bears", "Lions", "Tigers", "Sharks", "Eagles", "Burrow", "Society",
    "Guild", "Syndicate", "Squad", "Club", "Circle", "Collective", "Lounge", "Alliance",
    "Haven", "Canteen", "Den", "Sanctuary", "Backbenchers"
]

def generate_random_group_name() -> str:
    """Generate an anonymous, collegiate, random group name."""
    adj = random.choice(GROUP_ADJECTIVES)
    noun = random.choice(GROUP_NOUNS)
    if random.random() < 0.4:
        num = random.randint(10, 99)
        return f"{adj} {noun} #{num}"
    return f"{adj} {noun}"

def create_room(room_id: str, name: str, created_by: str = "ai_admin", is_public: bool = True, members: Optional[List[Dict[str, str]]] = None, college_id: str = "mtisep", is_premium: bool = False, expires_at: Optional[str] = None) -> Dict[str, Any]:
    if not name or not name.strip() or name.lower() in ("group", "new group", "private group", "chat"):
        name = generate_random_group_name()
    now = datetime.utcnow().isoformat()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        INSERT OR REPLACE INTO rooms (room_id, name, created_by, created_at, is_active, is_public, college_id, is_premium, expires_at)
        VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?)
    """, (room_id, name, created_by, now, 1 if is_public else 0, college_id, 1 if is_premium else 0, expires_at))

    if members:
        for m in members:
            if isinstance(m, dict):
                pid = m.get("public_id", "")
                aname = m.get("anon_name", "")
                aavatar = m.get("anon_avatar", "")
            else:
                pid = str(m)
                aname = ""
                aavatar = ""
            if pid:
                cur.execute("""
                    INSERT OR REPLACE INTO room_members (room_id, public_id, anon_name, anon_avatar, joined_at)
                    VALUES (?, ?, ?, ?, ?)
                """, (room_id, pid, aname, aavatar, now))

    conn.commit()
    conn.close()
    return {
        "room_id": room_id,
        "name": name,
        "created_by": created_by,
        "created_at": now,
        "is_public": is_public,
        "is_premium": is_premium,
        "expires_at": expires_at,
        "members": members or [],
        "college_id": college_id
    }

def create_normal_group(room_id: str, name: str, created_by: str, members: Optional[List[Dict[str, str]]] = None, college_id: str = "mtisep", is_public: bool = True) -> Dict[str, Any]:
    """Create a 24-hour temporary normal or personal group."""
    from datetime import timedelta
    if not name or not name.strip() or name.lower() in ("group", "new group", "private group", "chat"):
        name = generate_random_group_name()
    expires_at = (datetime.utcnow() + timedelta(hours=24)).isoformat()
    return create_room(
        room_id=room_id,
        name=name.strip(),
        created_by=created_by,
        is_public=is_public,
        members=members,
        college_id=college_id,
        is_premium=False,
        expires_at=expires_at
    )

def create_premium_group(room_id: str, name: str, created_by: str = "admin", members: Optional[List[Dict[str, str]]] = None, college_id: str = "mtisep") -> Dict[str, Any]:
    """Create a hidden premium group. Visible only to members and admin. Admin managed."""
    if not name or not name.strip() or name.lower() in ("group", "new group", "premium group", "chat"):
        name = f"Premium {generate_random_group_name()}"
    return create_room(
        room_id=room_id,
        name=name.strip(),
        created_by=created_by,
        is_public=False,
        members=members,
        college_id=college_id,
        is_premium=True,
        expires_at=None
    )

def is_room_premium(room_id: str) -> bool:
    """Returns True if the specified room is a premium or persistent group."""
    if not room_id or room_id in PUBLIC_ROOMS or room_id == "main":
        return False
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT is_premium, is_persistent FROM rooms WHERE room_id = ?", (room_id,))
    row = cur.fetchone()
    conn.close()
    return bool(row and (row["is_premium"] == 1 or row["is_persistent"] == 1))

_last_cleanup_timestamp = 0.0

def cleanup_expired_rooms(force: bool = False) -> List[str]:
    """Permanently deletes non-premium groups that have passed their 24-hour expiration."""
    global _last_cleanup_timestamp
    import time
    now_ts = time.time()
    if not force and (now_ts - _last_cleanup_timestamp < 60.0):
        return []
    _last_cleanup_timestamp = now_ts

    now_iso = datetime.utcnow().isoformat()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT room_id FROM rooms
        WHERE COALESCE(is_premium, 0) = 0
          AND room_id NOT IN ('main', 'cse', 'ece', 'mech', 'civil', 'faculty', 'hostel')
          AND (
            (expires_at IS NOT NULL AND expires_at <= ?)
            OR (expires_at IS NULL AND COALESCE(is_persistent, 0) = 0 AND created_at <= datetime('now', '-24 hours'))
          )
    """, (now_iso,))
    rows = cur.fetchall()
    expired_ids = [r["room_id"] for r in rows]
    for r_id in expired_ids:
        cur.execute("DELETE FROM room_members WHERE room_id = ?", (r_id,))
        cur.execute("DELETE FROM room_authorizations WHERE room_id = ?", (r_id,))
        cur.execute("DELETE FROM messages WHERE room_id = ?", (r_id,))
        cur.execute("DELETE FROM rooms WHERE room_id = ?", (r_id,))
    if expired_ids:
        conn.commit()
    conn.close()
    return expired_ids

def create_private_room(room_id: str, name: str, created_by: str, members: List[Dict[str, str]], college_id: str = "mtisep") -> Dict[str, Any]:
    """Create a strictly confidential 1-to-1 private chat between two users."""
    from datetime import timedelta
    if not name or not name.strip() or " & " in name or name.startswith("Group:"):
        member_names = [m.get("anon_name", "").split(" #")[0] for m in members if isinstance(m, dict) and m.get("anon_name")]
        if len(member_names) >= 2:
            name = f"Direct: {member_names[0]} & {member_names[1]}"
        elif len(member_names) == 1:
            name = f"Direct Chat ({member_names[0]})"
        else:
            name = "1-on-1 Direct Chat"
    expires_at = (datetime.utcnow() + timedelta(hours=24)).isoformat()
    room = create_room(
        room_id=room_id,
        name=name.strip(),
        created_by=created_by,
        is_public=False,
        members=members,
        college_id=college_id,
        is_premium=False,
        expires_at=expires_at
    )
    room["is_direct"] = True
    room["is_group"] = False
    return room

def add_user_to_room(room_id: str, public_id: str, anon_name: str = "", anon_avatar: str = "") -> bool:
    now = datetime.utcnow().isoformat()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        INSERT OR REPLACE INTO room_members (room_id, public_id, anon_name, anon_avatar, joined_at)
        VALUES (?, ?, ?, ?, ?)
    """, (room_id, public_id, anon_name, anon_avatar, now))

    # Update room name if room now has multiple members and was previously named with old 'Group:' or ' & ' format
    cur.execute("SELECT name, is_custom_name FROM rooms WHERE room_id = ?", (room_id,))
    r_row = cur.fetchone()
    current_name = r_row["name"] if r_row else ""
    is_custom = bool(r_row["is_custom_name"]) if r_row else False
    cur.execute("SELECT anon_name FROM room_members WHERE room_id = ?", (room_id,))
    m_rows = cur.fetchall()
    if not is_custom and len(m_rows) > 2 and (not current_name or current_name.startswith("Group:") or " & " in current_name):
        new_name = generate_random_group_name()
        cur.execute("UPDATE rooms SET name = ? WHERE room_id = ?", (new_name, room_id))

    conn.commit()
    conn.close()
    return True

def rename_room(room_id: str, new_name: str, public_id: Optional[str] = None, is_host: bool = False) -> Optional[Dict[str, Any]]:
    """
    Safely rename a private or normal group.
    Validates permissions (creator, member, or host/admin).
    Does not allow renaming public/system rooms (e.g. 'main').
    """
    if not room_id or room_id in PUBLIC_ROOMS or room_id == "main":
        return None

    clean_name = re.sub(r'[^\w\s\-\.\#\&\(\)\'\,\:\!]', '', str(new_name or "")).strip()[:50]
    if not clean_name:
        clean_name = generate_random_group_name()

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM rooms WHERE room_id = ?", (room_id,))
    room_row = cur.fetchone()
    if not room_row:
        conn.close()
        return None

    # Check permissions: ONLY room creator or platform host/admin can rename
    if public_id and not is_host:
        is_creator = (room_row["created_by"] == public_id)
        if not is_creator:
            conn.close()
            return None

    cur.execute("UPDATE rooms SET name = ?, is_custom_name = 1 WHERE room_id = ?", (clean_name, room_id))
    conn.commit()

    cur.execute("SELECT * FROM rooms WHERE room_id = ?", (room_id,))
    updated_row = dict(cur.fetchone())
    cur.execute("SELECT public_id, anon_name, anon_avatar, joined_at FROM room_members WHERE room_id = ?", (room_id,))
    updated_row["members"] = [dict(m) for m in cur.fetchall()]
    conn.close()
    return updated_row


def remove_user_from_room(room_id: str, public_id: str) -> bool:
    """
    Removes user from room. Returns True if room had 0 members remaining and was permanently deleted.
    Normal groups and 1-on-1 direct chats are deleted when empty. Premium admin groups are preserved.
    """
    if room_id in PUBLIC_ROOMS or room_id == "main":
        return False
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT is_public FROM rooms WHERE room_id = ?", (room_id,))
    r_pub = cur.fetchone()
    if r_pub and r_pub["is_public"] == 1:
        conn.close()
        return False
    cur.execute("DELETE FROM room_members WHERE room_id = ? AND public_id = ?", (room_id, public_id))

    # Check remaining members
    cur.execute("SELECT anon_name FROM room_members WHERE room_id = ?", (room_id,))
    m_rows = cur.fetchall()
    was_deleted = False

    cur.execute("SELECT is_premium FROM rooms WHERE room_id = ?", (room_id,))
    r_check = cur.fetchone()

    if not m_rows:
        if r_check and r_check["is_premium"] == 1:
            # Premium rooms are persistent and managed by admin
            was_deleted = False
        else:
            # Ephemeral group or direct chat with 0 participants: delete permanently
            cur.execute("DELETE FROM room_members WHERE room_id = ?", (room_id,))
            cur.execute("DELETE FROM messages WHERE room_id = ?", (room_id,))
            cur.execute("DELETE FROM rooms WHERE room_id = ?", (room_id,))
            was_deleted = True
    else:
        # Preserve custom names if set
        cur.execute("SELECT is_custom_name FROM rooms WHERE room_id = ?", (room_id,))
        c_check = cur.fetchone()
        if not (c_check and c_check["is_custom_name"] == 1):
            member_names = [r["anon_name"].split(" #")[0] for r in m_rows if r["anon_name"]]
            if len(member_names) > 2:
                new_name = f"Group: {', '.join(member_names[:3])}" + (f" (+{len(member_names)-3})" if len(member_names) > 3 else "")
            elif len(member_names) == 2:
                new_name = f"{member_names[0]} & {member_names[1]}"
            elif len(member_names) == 1:
                new_name = f"Chat: {member_names[0]}"
            else:
                new_name = "Empty Chat"
            cur.execute("UPDATE rooms SET name = ? WHERE room_id = ?", (new_name, room_id))

    conn.commit()
    conn.close()
    return was_deleted

def remove_user_from_all_rooms(public_id: str) -> List[str]:
    """Removes user from ephemeral private rooms on disconnect. Preserves normal 24h groups and premium groups."""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT room_id FROM room_members WHERE public_id = ?", (public_id,))
    rows = cur.fetchall()
    room_ids = [r["room_id"] for r in rows if r["room_id"] not in PUBLIC_ROOMS and r["room_id"] != "main"]
    deleted_rooms = []
    now_iso = datetime.utcnow().isoformat()
    
    for r_id in room_ids:
        cur.execute("SELECT is_premium, expires_at, is_persistent, persistent_until FROM rooms WHERE room_id = ?", (r_id,))
        r_check = cur.fetchone()
        if r_check:
            # 1. Premium groups: never delete on user disconnect, preserve membership
            if r_check["is_premium"] == 1:
                continue
            # 2. Normal 24h groups: preserve room and membership on disconnect so refresh does not remove user
            if r_check["expires_at"] and r_check["expires_at"] > now_iso:
                continue
            # 3. Persistent rooms: preserve
            if r_check["is_persistent"] == 1 and r_check["persistent_until"] and r_check["persistent_until"] > now_iso:
                continue

        # 1-to-1 Direct Chat: If EITHER member leaves or disconnects (offline):
        # The 1-to-1 connection terminates immediately for BOTH participants!
        if r_id.startswith("dm_"):
            cur.execute("DELETE FROM room_members WHERE room_id = ?", (r_id,))
            cur.execute("UPDATE rooms SET is_active = 0 WHERE room_id = ?", (r_id,))
            # NOTE: We preserve all rows in messages table permanently for host security audit!
            deleted_rooms.append(r_id)
            continue

        cur.execute("DELETE FROM room_members WHERE room_id = ? AND public_id = ?", (r_id, public_id))
        cur.execute("SELECT COUNT(*) as cnt FROM room_members WHERE room_id = ?", (r_id,))
        cnt_row = cur.fetchone()
        if not cnt_row or cnt_row["cnt"] == 0:
            cur.execute("DELETE FROM room_members WHERE room_id = ?", (r_id,))
            cur.execute("DELETE FROM rooms WHERE room_id = ?", (r_id,))
            deleted_rooms.append(r_id)
        else:
            cur.execute("SELECT is_custom_name FROM rooms WHERE room_id = ?", (r_id,))
            c_check = cur.fetchone()
            if not (c_check and c_check["is_custom_name"] == 1):
                cur.execute("SELECT anon_name FROM room_members WHERE room_id = ?", (r_id,))
                m_rows = cur.fetchall()
                member_names = [r["anon_name"].split(" #")[0] for r in m_rows if r["anon_name"]]
                if len(member_names) > 2:
                    new_name = f"Group: {', '.join(member_names[:3])}" + (f" (+{len(member_names)-3})" if len(member_names) > 3 else "")
                elif len(member_names) == 2:
                    new_name = f"{member_names[0]} & {member_names[1]}"
                elif len(member_names) == 1:
                    new_name = f"Chat: {member_names[0]}"
                else:
                    new_name = "Empty Chat"
                cur.execute("UPDATE rooms SET name = ? WHERE room_id = ?", (new_name, r_id))
            
    conn.commit()
    conn.close()
    return deleted_rooms

def close_direct_room(room_id: str):
    """Terminates a 1-to-1 direct chat session for both participants while preserving all message logs for security audit."""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM room_members WHERE room_id = ?", (room_id,))
    cur.execute("UPDATE rooms SET is_active = 0 WHERE room_id = ?", (room_id,))
    conn.commit()
    conn.close()
    return True

def get_room_members(room_id: str) -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT room_id, public_id, anon_name, anon_avatar, joined_at FROM room_members WHERE room_id = ?", (room_id,))
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]

PUBLIC_ROOMS = {
    "main": "Public Chat",
    "cse": "CSE Stream",
    "ece": "Electronics Stream",
    "mech": "Mechanical Stream",
    "civil": "Civil Stream",
    "faculty": "Faculty",
    "hostel": "Hostel"
}

def is_user_in_room(room_id: str, public_id: str, is_host: bool = False) -> bool:
    if not room_id or room_id == "main" or room_id in PUBLIC_ROOMS:
        return True
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT is_public, is_premium, expires_at FROM rooms WHERE room_id = ?", (room_id,))
    r_row = cur.fetchone()
    if not r_row:
        conn.close()
        return False

    # If explicitly public
    if r_row["is_public"] == 1:
        conn.close()
        return True

    # Check membership
    cur.execute("SELECT 1 FROM room_members WHERE room_id = ? AND public_id = ?", (room_id, public_id))
    row = cur.fetchone()
    conn.close()
    return bool(row)

def authorize_device_for_room(room_id: str, device_token: str) -> bool:
    if not room_id or not device_token:
        return False
    now = datetime.utcnow().isoformat()
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT OR IGNORE INTO room_authorizations (room_id, device_token, created_at)
            VALUES (?, ?, ?)
        """, (room_id, device_token, now))
        conn.commit()
        return True
    except Exception:
        return False
    finally:
        conn.close()

def is_device_authorized_for_room(room_id: str, device_token: str, is_host: bool = False) -> bool:
    if not room_id or room_id == "main" or room_id in PUBLIC_ROOMS:
        return True
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT is_public, is_premium, is_active, expires_at FROM rooms WHERE room_id = ?", (room_id,))
        r_row = cur.fetchone()
        if not r_row:
            return False
        if r_row["is_active"] == 0:
            return False
        now_iso = datetime.utcnow().isoformat()
        if r_row["expires_at"] and r_row["expires_at"] <= now_iso:
            return False
        # Public groups are open to all
        if r_row["is_public"] == 1 and (r_row["is_premium"] == 0 or is_host):
            return True
        if not device_token:
            return False
        cur.execute("SELECT 1 FROM room_authorizations WHERE room_id = ? AND device_token = ?", (room_id, device_token))
        return bool(cur.fetchone())
    finally:
        conn.close()

def get_authorized_rooms_for_device(device_token: str) -> List[str]:
    if not device_token:
        return []
    now_iso = datetime.utcnow().isoformat()
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT ra.room_id FROM room_authorizations ra
            JOIN rooms r ON ra.room_id = r.room_id
            WHERE ra.device_token = ? AND r.is_active = 1
              AND (r.expires_at IS NULL OR r.expires_at > ?)
        """, (device_token, now_iso))
        return [row["room_id"] for row in cur.fetchall()]
    finally:
        conn.close()

def revoke_device_authorization(room_id: str, device_token: str) -> bool:
    if not room_id or not device_token:
        return False
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM room_authorizations WHERE room_id = ? AND device_token = ?", (room_id, device_token))
        conn.commit()
        return True
    finally:
        conn.close()

def delete_room_authorizations(room_id: str) -> bool:
    if not room_id:
        return False
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM room_authorizations WHERE room_id = ?", (room_id,))
        conn.commit()
        return True
    finally:
        conn.close()

def get_user_rooms(public_id: str, is_host: bool = False, college_id: str = "mtisep") -> List[Dict[str, Any]]:
    # Purge any expired normal groups first
    cleanup_expired_rooms()

    conn = get_db_connection()
    cur = conn.cursor()
    now_iso = datetime.utcnow().isoformat()
    if is_host:
        # Admin / Host sees public normal groups, all premium groups, and private rooms they belong to
        cur.execute("""
            SELECT r.* FROM rooms r 
            WHERE r.is_active = 1 
              AND (r.college_id = ? OR r.college_id IS NULL OR r.college_id = '' OR ? = 'mtisep')
              AND (COALESCE(r.is_public, 0) = 1 OR COALESCE(r.is_premium, 0) = 1 OR r.room_id IN (SELECT room_id FROM room_members WHERE public_id = ?))
            ORDER BY r.created_at DESC
        """, (college_id, college_id, public_id))
    else:
        # Normal users see:
        # 1. All active PUBLIC normal groups (is_public = 1 AND is_premium = 0)
        # 2. Private 1-to-1 rooms OR Premium rooms ONLY IF they are an enrolled member (rm.public_id = ?)
        # Non-members CANNOT see 1-to-1 private chats or premium groups!
        cur.execute("""
            SELECT DISTINCT r.* FROM rooms r
            LEFT JOIN room_members rm ON r.room_id = rm.room_id
            WHERE r.is_active = 1
              AND (
                (COALESCE(r.is_public, 0) = 1 AND COALESCE(r.is_premium, 0) = 0 AND COALESCE(r.is_persistent, 0) = 0)
                OR
                (rm.public_id = ?)
              )
              AND (r.college_id = ? OR r.college_id IS NULL OR r.college_id = '' OR ? = 'mtisep')
            ORDER BY r.created_at DESC
        """, (public_id, college_id, college_id))
    rows = cur.fetchall()

    # Bulk fetch members for returned rooms to eliminate N+1 database queries
    room_ids = [r["room_id"] for r in rows]
    members_by_room = defaultdict(list)
    if room_ids:
        placeholders = ",".join("?" for _ in room_ids)
        cur.execute(
            f"SELECT room_id, public_id, anon_name, anon_avatar, joined_at FROM room_members WHERE room_id IN ({placeholders})",
            room_ids
        )
        for m_row in cur.fetchall():
            members_by_room[m_row["room_id"]].append(dict(m_row))
    conn.close()

    rooms = []
    now = datetime.utcnow()
    for r in rows:
        d = dict(r)
        d["members"] = members_by_room.get(d["room_id"], [])
        d["is_member"] = any(m["public_id"] == public_id for m in d["members"])
        d["is_persistent"] = bool(d.get("is_persistent", 0))
        d["is_premium"] = bool(d.get("is_premium", 0) or d.get("is_persistent", 0))
        d["is_public"] = bool(d.get("is_public", 0) and not d["is_premium"])
        d["is_direct"] = bool(d.get("room_id", "").startswith("dm_"))
        d["is_personal"] = bool(not d["is_public"] and not d.get("is_premium") and not d["is_direct"])
        d["is_group"] = bool(not d["is_direct"])
        target_exp = d.get("persistent_until") or d.get("expires_at")
        if target_exp and (not d.get("is_premium") or d.get("is_persistent")):
            try:
                exp_dt = datetime.fromisoformat(target_exp)
                diff = (exp_dt - now).total_seconds()
                d["time_left_seconds"] = max(0, int(diff))
            except Exception:
                d["time_left_seconds"] = 864000 if d.get("is_persistent") else 86400
        else:
            d["time_left_seconds"] = None
        rooms.append(d)
    return rooms

def delete_room(room_id: str) -> bool:
    if not room_id or room_id in PUBLIC_ROOMS:
        return False
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM room_members WHERE room_id = ?", (room_id,))
    cur.execute("DELETE FROM room_authorizations WHERE room_id = ?", (room_id,))
    cur.execute("DELETE FROM messages WHERE room_id = ?", (room_id,))
    cur.execute("DELETE FROM rooms WHERE room_id = ?", (room_id,))
    conn.commit()
    conn.close()
    return True

def get_all_rooms_admin() -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM rooms WHERE is_active = 1 ORDER BY created_at DESC")
    rows = cur.fetchall()
    if not rows:
        conn.close()
        return []

    # Bulk fetch message counts across all rooms
    cur.execute("SELECT room_id, COUNT(*) as count FROM messages WHERE is_deleted = 0 GROUP BY room_id")
    msg_counts = {r["room_id"]: r["count"] for r in cur.fetchall()}

    # Bulk fetch all members across all active rooms
    cur.execute("SELECT room_id, public_id, anon_name, anon_avatar, joined_at FROM room_members")
    members_by_room = defaultdict(list)
    for m in cur.fetchall():
        members_by_room[m["room_id"]].append(dict(m))

    # Bulk fetch creator session and IP details
    creator_sessions = {}
    try:
        cur.execute("""
            SELECT public_id, ip, os, browser, device, country, city, last_seen_at 
            FROM user_sessions_log 
            WHERE public_id IS NOT NULL AND public_id != ''
            ORDER BY last_seen_at ASC
        """)
        for s in cur.fetchall():
            creator_sessions[s["public_id"]] = dict(s)
    except Exception:
        pass

    creator_msg_ips = {}
    try:
        cur.execute("""
            SELECT public_id, ip 
            FROM messages 
            WHERE public_id IS NOT NULL AND public_id != ''
            ORDER BY id ASC
        """)
        for m in cur.fetchall():
            creator_msg_ips[m["public_id"]] = m["ip"]
    except Exception:
        pass

    creator_wallets = {}
    try:
        cur.execute("SELECT public_id, wallet_address, is_vip, vip_tier FROM wallet_profiles")
        for w in cur.fetchall():
            creator_wallets[w["public_id"]] = dict(w)
    except Exception:
        pass

    conn.close()

    rooms = []
    import animal_avatars
    now_dt = datetime.utcnow()

    for r in rows:
        d = dict(r)
        rid = d["room_id"]
        members = members_by_room.get(rid, [])
        d["members"] = members
        d["member_count"] = len(members)
        d["message_count"] = msg_counts.get(rid, 0)

        # Resolve Room Type
        is_pub = d.get("is_public", 1)
        is_pers = d.get("is_persistent", 0)
        is_prem = d.get("is_premium", 0)
        if rid in PUBLIC_ROOMS or rid == "main" or (is_pub and not rid.startswith("group_") and not rid.startswith("dm_")):
            r_type = "public"
        elif is_pers or is_prem:
            r_type = "persistent"
        elif rid.startswith("dm_"):
            r_type = "direct"
        else:
            r_type = "dynamic"
        d["type"] = r_type
        d["is_premium"] = 1 if (is_prem or is_pers or r_type == "persistent") else 0

        # Resolve Status / Expiry
        if is_pers:
            d["expires_in"] = "Permanent / 10d"
        elif r_type == "public":
            d["expires_in"] = "Persistent Stream"
        elif d.get("expires_at"):
            try:
                exp_dt = datetime.fromisoformat(d["expires_at"].replace("Z", ""))
                diff = (exp_dt - now_dt).total_seconds()
                if diff <= 0:
                    d["expires_in"] = "Expired"
                else:
                    hours = int(diff // 3600)
                    mins = int((diff % 3600) // 60)
                    d["expires_in"] = f"{hours}h {mins}m left"
            except Exception:
                d["expires_in"] = "24h Group"
        else:
            d["expires_in"] = "Active"

        # Resolve Creator Info ("who create")
        creator_pid = (d.get("created_by") or "").strip()
        creator_name = ""
        creator_avatar = ""
        creator_ip = ""
        creator_device = ""
        creator_location = ""
        creator_role = "Anonymous User"
        creator_wallet = ""
        is_creator_host = False

        if creator_pid in ("admin", "host", "host_admin"):
            creator_name = "Host Admin (You)"
            creator_avatar = "/api/animal/snow_leopard"
            creator_role = "Host Administrator"
            is_creator_host = True
        elif creator_pid == "ai_admin":
            creator_name = "AI Admin"
            creator_avatar = "/api/animal/snow_leopard"
            creator_role = "AI Copilot System"
            is_creator_host = True
        elif creator_pid == "web3_user":
            creator_name = "Web3 User"
            creator_avatar = "/api/animal/snow_leopard"
            creator_role = "Web3 Authenticated User"
        elif creator_pid:
            # Check room members first
            for m in members:
                if m.get("public_id") == creator_pid:
                    creator_name = m.get("anon_name") or ""
                    creator_avatar = m.get("anon_avatar") or ""
                    break
            # Fallback to animal_avatars deterministic lookup
            if not creator_name or not creator_avatar:
                try:
                    a_info = animal_avatars.get_animal_for_public_id(creator_pid)
                    if not creator_name:
                        creator_name = a_info["handle"]
                    if not creator_avatar:
                        creator_avatar = a_info["avatar_url"]
                except Exception:
                    pass

            # Creator session intel
            s_info = creator_sessions.get(creator_pid)
            if s_info:
                creator_ip = s_info.get("ip") or ""
                parts = [s_info.get("os"), s_info.get("browser")]
                creator_device = " · ".join([p for p in parts if p and p != "Other"])
                loc_parts = [s_info.get("city"), s_info.get("country")]
                creator_location = ", ".join([l for l in loc_parts if l and l != "Unknown"])
            if not creator_ip:
                creator_ip = creator_msg_ips.get(creator_pid, "")

            # Creator VIP / wallet intel
            w_info = creator_wallets.get(creator_pid)
            if w_info and w_info.get("is_vip"):
                creator_role = f"VIP {w_info.get('vip_tier', 'Gold').capitalize()} Member"
                creator_wallet = w_info.get("wallet_address") or ""
            else:
                creator_role = "Group Creator / Founder"

        d["creator_public_id"] = creator_pid
        d["creator_name"] = creator_name or (f"User #{creator_pid[:4]}" if creator_pid else "Host Admin")
        d["creator_avatar"] = creator_avatar or "/api/animal/snow_leopard"
        d["creator_ip"] = creator_ip
        d["creator_device"] = creator_device
        d["creator_location"] = creator_location
        d["creator_role"] = creator_role
        d["creator_wallet"] = creator_wallet
        d["creator_is_host"] = is_creator_host

        rooms.append(d)
    return rooms

def get_room_admin_detail(room_id: str) -> Optional[Dict[str, Any]]:
    """Retrieve full admin details for a specific room including creator profile."""
    rooms = get_all_rooms_admin()
    for r in rooms:
        if r.get("room_id") == room_id:
            return r
    return None

def get_all_direct_chats_admin() -> List[Dict[str, Any]]:
    """Retrieves all 1-on-1 private direct chats across active rooms, message history, and agreements."""
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("SELECT * FROM rooms WHERE room_id LIKE 'dm_%' OR (is_public = 0 AND room_id NOT LIKE 'group_%' AND room_id NOT LIKE 'prem_%') ORDER BY created_at DESC")
    room_rows = {r["room_id"]: dict(r) for r in cur.fetchall()}

    cur.execute("""
        SELECT room_id, COUNT(*) as count, MAX(created_at) as last_msg_at 
        FROM messages 
        WHERE room_id LIKE 'dm_%' AND is_deleted = 0 
        GROUP BY room_id
    """)
    msg_stats = {r["room_id"]: dict(r) for r in cur.fetchall()}

    cur.execute("SELECT * FROM private_room_agreements WHERE room_id LIKE 'dm_%'")
    agreement_rows = {r["room_id"]: dict(r) for r in cur.fetchall()}

    all_dm_ids = list(dict.fromkeys(list(room_rows.keys()) + list(msg_stats.keys()) + list(agreement_rows.keys())))

    import animal_avatars
    direct_chats = []

    for rid in all_dm_ids:
        r_info = room_rows.get(rid, {})
        m_stat = msg_stats.get(rid, {})
        agr = agreement_rows.get(rid, {})

        cur.execute("SELECT public_id, anon_name, anon_avatar, joined_at FROM room_members WHERE room_id = ?", (rid,))
        members = [dict(m) for m in cur.fetchall()]

        cur.execute("""
            SELECT DISTINCT public_id, anon_name, anon_avatar, ip, device_summary 
            FROM messages 
            WHERE room_id = ? AND public_id != 'system'
        """, (rid,))
        msg_senders = [dict(s) for s in cur.fetchall()]

        participants_by_pid = {}
        for m in members:
            pid = m.get("public_id")
            if pid and pid != "system":
                participants_by_pid[pid] = m
        for s in msg_senders:
            pid = s.get("public_id")
            if pid and pid != "system":
                if pid in participants_by_pid:
                    participants_by_pid[pid]["ip"] = s.get("ip") or participants_by_pid[pid].get("ip", "")
                    participants_by_pid[pid]["device_summary"] = s.get("device_summary") or participants_by_pid[pid].get("device_summary", "")
                else:
                    participants_by_pid[pid] = s

        if agr:
            for p_key in ("user_a_pid", "user_b_pid"):
                p_id = agr.get(p_key)
                if p_id and p_id not in participants_by_pid and p_id != "system":
                    a_info = animal_avatars.get_animal_for_public_id(p_id)
                    participants_by_pid[p_id] = {
                        "public_id": p_id,
                        "anon_name": a_info["handle"],
                        "anon_avatar": a_info["avatar_url"],
                        "joined_at": agr.get("expires_at", "")
                    }

        participants = list(participants_by_pid.values())
        for p in participants:
            if not p.get("anon_name") and p.get("public_id"):
                a_info = animal_avatars.get_animal_for_public_id(p["public_id"])
                p["anon_name"] = a_info["handle"]
                p["anon_avatar"] = a_info["avatar_url"]

        cur.execute("""
            SELECT post_num, public_id, anon_name, anon_avatar, ip, content, created_at, image_path 
            FROM messages 
            WHERE room_id = ? AND is_deleted = 0 
            ORDER BY id DESC LIMIT 1
        """, (rid,))
        latest_row = cur.fetchone()
        latest_msg = dict(latest_row) if latest_row else None

        p_names = [p.get("anon_name", "").split(" #")[0] for p in participants if p.get("anon_name")]
        if len(p_names) >= 2:
            display_title = f"{p_names[0]} & {p_names[1]}"
        elif len(p_names) == 1:
            display_title = f"{p_names[0]} (Direct Chat)"
        else:
            display_title = r_info.get("name") or f"1-on-1 Chat ({rid})"

        is_locked_10d = bool(r_info.get("is_persistent") or (agr and agr.get("status") == "active"))
        expires_in = "10-Day Mutual Lock" if is_locked_10d else (r_info.get("expires_at") or "Active / Ephemeral")

        direct_chats.append({
            "room_id": rid,
            "title": display_title,
            "raw_name": r_info.get("name") or display_title,
            "created_at": r_info.get("created_at") or (m_stat.get("last_msg_at") or ""),
            "message_count": m_stat.get("count", 0),
            "last_message_at": m_stat.get("last_msg_at") or "",
            "latest_message": latest_msg,
            "participants": participants,
            "participant_count": len(participants),
            "is_locked_10d": is_locked_10d,
            "status": "locked" if is_locked_10d else ("active" if m_stat.get("count", 0) > 0 else "ephemeral"),
            "expires_in": expires_in
        })

    conn.close()
    direct_chats.sort(key=lambda x: x.get("last_message_at") or x.get("created_at") or "", reverse=True)
    return direct_chats

def get_direct_chat_messages(room_id: str) -> Dict[str, Any]:
    """Fetches all messages, participant cards, and intelligence for a 1-on-1 direct chat."""
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT id, post_num, session_id, public_id, anon_name, anon_avatar,
               ip, hostname, mac, user_agent, device_summary, content,
               image_path, image_thumb, image_name, reply_to, created_at,
               is_deleted, is_ai, wallet_address, is_vip, tip_data
        FROM messages
        WHERE room_id = ?
        ORDER BY id ASC
    """, (room_id,))
    messages = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT * FROM rooms WHERE room_id = ?", (room_id,))
    room_row = cur.fetchone()
    room_info = dict(room_row) if room_row else {"room_id": room_id, "name": "Direct 1-1 Chat"}

    cur.execute("SELECT public_id, anon_name, anon_avatar, joined_at FROM room_members WHERE room_id = ?", (room_id,))
    members = [dict(m) for m in cur.fetchall()]

    participants_map = {m["public_id"]: m for m in members if m.get("public_id")}
    for msg in messages:
        pid = msg.get("public_id")
        if pid and pid != "system":
            if pid not in participants_map:
                participants_map[pid] = {
                    "public_id": pid,
                    "anon_name": msg.get("anon_name"),
                    "anon_avatar": msg.get("anon_avatar")
                }
            participants_map[pid]["ip"] = msg.get("ip") or participants_map[pid].get("ip", "")
            participants_map[pid]["device_summary"] = msg.get("device_summary") or participants_map[pid].get("device_summary", "")

    cur.execute("SELECT * FROM private_room_agreements WHERE room_id = ?", (room_id,))
    agr = cur.fetchone()
    agreement_info = dict(agr) if agr else None

    conn.close()

    return {
        "status": "ok",
        "room_id": room_id,
        "room": room_info,
        "messages": messages,
        "participants": list(participants_map.values()),
        "agreement": agreement_info,
        "total_messages": len(messages)
    }

def get_all_identities() -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT 
            i.*,
            COUNT(m.id) as message_count,
            (SELECT anon_name FROM messages WHERE ip = i.ip AND anon_name != 'SYSTEM' AND anon_name NOT LIKE 'AI %' ORDER BY id DESC LIMIT 1) as last_handle,
            (SELECT anon_avatar FROM messages WHERE ip = i.ip AND anon_name != 'SYSTEM' ORDER BY id DESC LIMIT 1) as last_avatar,
            c.country,
            c.country_code,
            c.flag_emoji,
            c.region,
            c.city,
            c.postal,
            c.latitude,
            c.longitude,
            c.timezone,
            c.isp,
            c.org,
            c.asn,
            c.ip_scope,
            c.ip_version,
            c.is_proxy,
            c.is_vpn,
            c.is_tor,
            c.is_hosting,
            c.is_mobile,
            c.risk_level,
            c.risk_score,
            c.risk_factors,
            c.updated_at as intel_updated_at
        FROM identities i
        LEFT JOIN messages m ON i.ip = m.ip AND m.is_deleted = 0
        LEFT JOIN ip_intel_cache c ON i.ip = c.ip
        GROUP BY i.ip
        ORDER BY i.last_seen DESC
    """)
    rows = cur.fetchall()
    conn.close()
    result = []
    for r in rows:
        d = dict(r)
        if d.get("risk_factors"):
            try:
                d["risk_factors"] = json.loads(d["risk_factors"])
            except Exception:
                pass
        result.append(d)
    return result

def get_cached_ip_intel(ip: str) -> Optional[Dict[str, Any]]:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM ip_intel_cache WHERE ip = ?", (ip,))
    row = cur.fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    if d.get("risk_factors"):
        try:
            d["risk_factors"] = json.loads(d["risk_factors"])
        except Exception:
            pass
    if d.get("raw_json"):
        try:
            d["raw_json"] = json.loads(d["raw_json"])
        except Exception:
            pass
    return d

def save_cached_ip_intel(ip: str, intel: dict):
    now = datetime.utcnow().isoformat()
    geo = intel.get("geo") or {}
    net = intel.get("network") or {}
    sec = intel.get("security") or {}

    country = geo.get("country") or ""
    country_code = geo.get("country_code") or ""
    flag_emoji = geo.get("flag_emoji") or "🌐"
    region = geo.get("region") or ""
    city = geo.get("city") or ""
    postal = geo.get("postal") or ""
    lat = geo.get("latitude")
    lon = geo.get("longitude")
    tz = geo.get("timezone") or ""

    isp = net.get("isp") or ""
    org = net.get("org") or ""
    asn = net.get("asn") or ""
    hostname = intel.get("hostname") or ""
    ip_scope = intel.get("ip_scope") or ""
    ip_version = intel.get("ip_version") or ""

    is_proxy = 1 if sec.get("is_proxy") else 0
    is_vpn = 1 if sec.get("is_vpn") else 0
    is_tor = 1 if sec.get("is_tor") else 0
    is_hosting = 1 if sec.get("is_hosting") else 0
    is_mobile = 1 if sec.get("is_mobile") else 0
    risk_level = sec.get("risk_level") or "Low"
    risk_score = int(sec.get("risk_score") or 0)
    risk_factors = json.dumps(sec.get("risk_factors") or [])
    raw_json = json.dumps(intel.get("raw") or {})

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO ip_intel_cache (
            ip, country, country_code, flag_emoji, region, city, postal,
            latitude, longitude, timezone, isp, org, asn, hostname,
            ip_scope, ip_version, is_proxy, is_vpn, is_tor, is_hosting,
            is_mobile, risk_level, risk_score, risk_factors, raw_json, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(ip) DO UPDATE SET
            country=excluded.country,
            country_code=excluded.country_code,
            flag_emoji=excluded.flag_emoji,
            region=excluded.region,
            city=excluded.city,
            postal=excluded.postal,
            latitude=excluded.latitude,
            longitude=excluded.longitude,
            timezone=excluded.timezone,
            isp=excluded.isp,
            org=excluded.org,
            asn=excluded.asn,
            hostname=excluded.hostname,
            ip_scope=excluded.ip_scope,
            ip_version=excluded.ip_version,
            is_proxy=excluded.is_proxy,
            is_vpn=excluded.is_vpn,
            is_tor=excluded.is_tor,
            is_hosting=excluded.is_hosting,
            is_mobile=excluded.is_mobile,
            risk_level=excluded.risk_level,
            risk_score=excluded.risk_score,
            risk_factors=excluded.risk_factors,
            raw_json=excluded.raw_json,
            updated_at=excluded.updated_at
    """, (
        ip, country, country_code, flag_emoji, region, city, postal,
        lat, lon, tz, isp, org, asn, hostname,
        ip_scope, ip_version, is_proxy, is_vpn, is_tor, is_hosting,
        is_mobile, risk_level, risk_score, risk_factors, raw_json, now
    ))
    conn.commit()
    conn.close()

def get_detailed_ip_profile(ip: str) -> dict:
    conn = get_db_connection()
    cur = conn.cursor()

    # 1. Identity record
    cur.execute("SELECT * FROM identities WHERE ip = ?", (ip,))
    ident_row = cur.fetchone()
    identity = dict(ident_row) if ident_row else {
        "ip": ip,
        "real_name": "",
        "notes": "",
        "is_banned": 0,
        "is_muted": 0,
        "first_seen": None,
        "last_seen": None,
        "device_summary": "",
        "hostname": "",
        "mac": ""
    }

    # 2. Cached Intel
    cur.execute("SELECT * FROM ip_intel_cache WHERE ip = ?", (ip,))
    intel_row = cur.fetchone()
    cached_intel = dict(intel_row) if intel_row else None
    if cached_intel:
        if cached_intel.get("risk_factors"):
            try:
                cached_intel["risk_factors"] = json.loads(cached_intel["risk_factors"])
            except Exception:
                pass
        if cached_intel.get("raw_json"):
            try:
                cached_intel["raw_json"] = json.loads(cached_intel["raw_json"])
            except Exception:
                pass

    # 3. Message stats
    cur.execute("""
        SELECT 
            COUNT(id) as total_posts,
            MIN(created_at) as first_post_at,
            MAX(created_at) as last_post_at
        FROM messages 
        WHERE ip = ? AND is_deleted = 0
    """, (ip,))
    stats_row = cur.fetchone()
    stats = dict(stats_row) if stats_row else {"total_posts": 0}

    # 4. Animal handles / avatars used by this IP
    cur.execute("""
        SELECT DISTINCT anon_name, anon_avatar, public_id 
        FROM messages 
        WHERE ip = ? AND anon_name IS NOT NULL AND anon_name != ''
        ORDER BY id DESC LIMIT 10
    """, (ip,))
    handles = [dict(r) for r in cur.fetchall()]

    # 5. Recent 8 posts from this IP
    cur.execute("""
        SELECT post_num, content, image_path, created_at, room_id, anon_name
        FROM messages
        WHERE ip = ? AND is_deleted = 0
        ORDER BY id DESC LIMIT 8
    """, (ip,))
    recent_posts = [dict(r) for r in cur.fetchall()]

    # 6. AI moderation logs for this IP
    cur.execute("""
        SELECT id, post_num, action, reason, content, created_at
        FROM ai_moderation_logs
        WHERE ip = ?
        ORDER BY id DESC LIMIT 6
    """, (ip,))
    mod_logs = [dict(r) for r in cur.fetchall()]

    conn.close()

    return {
        "identity": identity,
        "intel": cached_intel,
        "stats": stats,
        "handles": handles,
        "recent_posts": recent_posts,
        "mod_logs": mod_logs
    }

# --- Anonymous Feedback System ---
def insert_feedback(public_id: str, anon_name: str, ip: str, category: str, message: str, rating: int = 5) -> int:
    now = datetime.utcnow().isoformat()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO feedbacks (public_id, anon_name, ip, category, message, rating, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (public_id, anon_name, ip, category, message, rating, now))
    fid = cur.lastrowid
    conn.commit()
    conn.close()
    return fid

def get_feedbacks(limit: int = 100) -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM feedbacks ORDER BY id DESC LIMIT ?", (limit,))
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def delete_feedback(feedback_id: int) -> bool:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM feedbacks WHERE id = ?", (feedback_id,))
    deleted = cur.rowcount > 0
    conn.commit()
    conn.close()
    return deleted

# --- AI Admin Lookups & Moderation Actions ---
def get_post_info(post_num: int) -> Optional[Dict[str, Any]]:
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        p_int = int(post_num)
    except (ValueError, TypeError):
        conn.close()
        return None
    cur.execute("""
        SELECT id, post_num, public_id, anon_name, ip, content, image_path, image_name, room_id, created_at, is_deleted 
        FROM messages WHERE post_num = ?
    """, (p_int,))
    row = cur.fetchone()
    if row:
        conn.close()
        return dict(row)
    cur.execute("SELECT post_num, anon_name, ip FROM ai_moderation_logs WHERE post_num = ? ORDER BY id DESC LIMIT 1", (p_int,))
    log_row = cur.fetchone()
    conn.close()
    if log_row:
        return {"post_num": p_int, "anon_name": log_row["anon_name"], "ip": log_row["ip"]}
    return None

def get_ip_by_public_id(public_id: str) -> Optional[str]:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT ip FROM messages WHERE public_id = ? ORDER BY id DESC LIMIT 1", (public_id,))
    row = cur.fetchone()
    conn.close()
    return row["ip"] if row else None

def get_ip_by_author_name(anon_name: str) -> Optional[str]:
    if not anon_name:
        return None
    clean_name = anon_name.strip()
    conn = get_db_connection()
    cur = conn.cursor()
    # 1. Exact match in messages
    cur.execute("SELECT ip FROM messages WHERE anon_name = ? ORDER BY id DESC LIMIT 1", (clean_name,))
    row = cur.fetchone()
    if not row:
        # 2. Prefix match e.g. "Gray Wolf" matches "Gray Wolf #0b13"
        cur.execute("SELECT ip FROM messages WHERE anon_name LIKE ? ORDER BY id DESC LIMIT 1", (f"{clean_name}%",))
        row = cur.fetchone()
    if not row:
        # 3. Search identities table notes or real_name
        cur.execute("SELECT ip FROM identities WHERE real_name LIKE ? OR notes LIKE ? ORDER BY last_seen DESC LIMIT 1", (f"%{clean_name}%", f"%{clean_name}%"))
        row = cur.fetchone()
    conn.close()
    return row["ip"] if row else None

def clear_room_messages(room_id: str) -> int:
    conn = get_db_connection()
    cur = conn.cursor()
    if room_id == "main":
        cur.execute("DELETE FROM messages WHERE room_id = 'main' OR room_id IS NULL OR room_id = ''")
    else:
        cur.execute("DELETE FROM messages WHERE room_id = ?", (room_id,))
    cnt = cur.rowcount
    cur.execute("DELETE FROM reactions WHERE post_num NOT IN (SELECT post_num FROM messages)")
    conn.commit()
    conn.close()
    return cnt

def delete_multiple_messages(post_nums: List[int]) -> int:
    if not post_nums:
        return 0
    clean_nums = []
    for p in post_nums:
        try:
            clean_nums.append(int(p))
        except (ValueError, TypeError):
            pass
    if not clean_nums:
        return 0
    conn = get_db_connection()
    cur = conn.cursor()
    placeholders = ",".join("?" for _ in clean_nums)
    cur.execute(f"UPDATE messages SET is_deleted = 1 WHERE post_num IN ({placeholders})", clean_nums)
    cnt = cur.rowcount
    conn.commit()
    conn.close()
    return cnt

def get_setting(key: str, default: Optional[str] = None) -> Optional[str]:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT value FROM server_settings WHERE key = ?", (key,))
    row = cur.fetchone()
    conn.close()
    return row["value"] if row else default

def set_setting(key: str, value: str):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("INSERT OR REPLACE INTO server_settings (key, value) VALUES (?, ?)", (key, str(value)))
    conn.commit()
    conn.close()

def log_ai_moderation(post_num: Optional[int], anon_name: str, ip: str, action: str, reason: str, content: str = "") -> int:
    now = datetime.utcnow().isoformat()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO ai_moderation_logs (post_num, anon_name, ip, action, reason, content, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (post_num, anon_name or "Unknown", ip or "", action, reason, content or "", now))
    lid = cur.lastrowid
    conn.commit()
    conn.close()
    return lid

def get_ai_moderation_logs(limit: int = 100) -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT id, post_num, anon_name, ip, action, reason, content, created_at
        FROM ai_moderation_logs
        ORDER BY id DESC LIMIT ?
    """, (limit,))
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows

def delete_ai_moderation_log(log_id: int) -> bool:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM ai_moderation_logs WHERE id = ?", (log_id,))
    deleted = cur.rowcount > 0
    conn.commit()
    conn.close()
    return deleted

def clear_ai_moderation_logs() -> int:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM ai_moderation_logs")
    deleted = cur.rowcount
    conn.commit()
    conn.close()
    return deleted


# -------------------------------------------------------------
# Web3 Wallet & Testnet Token Profiles & Tipping
# -------------------------------------------------------------

def link_wallet(public_id: str, wallet_address: str, is_vip: bool = True, vip_tier: str = "gold") -> Dict[str, Any]:
    """Links or updates a Web3 wallet address for an anonymous user profile."""
    conn = get_db_connection()
    cur = conn.cursor()
    now = datetime.utcnow().isoformat()
    clean_addr = wallet_address.strip().lower()

    # Deduplicate: remove any previous profile associations for the same wallet address
    cur.execute("DELETE FROM wallet_profiles WHERE lower(wallet_address) = lower(?) AND public_id != ?", (clean_addr, public_id))

    cur.execute("""
        INSERT INTO wallet_profiles (public_id, wallet_address, is_vip, vip_tier, linked_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(public_id) DO UPDATE SET
            wallet_address = excluded.wallet_address,
            is_vip = excluded.is_vip,
            vip_tier = excluded.vip_tier,
            linked_at = excluded.linked_at
    """, (public_id, clean_addr, 1 if is_vip else 0, vip_tier, now))
    conn.commit()
    conn.close()

    # Automatically bind wallet to this public_id's IP if known
    try:
        ip_associated = get_ip_for_public_id(public_id)
        if ip_associated:
            save_ip_wallet(ip_associated, clean_addr)
    except Exception:
        pass

    return {
        "public_id": public_id,
        "wallet_address": clean_addr,
        "is_vip": is_vip,
        "vip_tier": vip_tier,
        "linked_at": now
    }

def save_ip_wallet(ip: str, wallet_address: str):
    """Persistently bind a cryptocurrency wallet address to a visitor IP address."""
    if not ip or not wallet_address:
        return
    clean_ip = ip.strip()
    clean_addr = wallet_address.strip()
    now = datetime.utcnow().isoformat()
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS ip_wallet_bindings (
            ip TEXT PRIMARY KEY,
            wallet_address TEXT,
            updated_at TEXT
        );
    """)
    cur.execute("""
        INSERT INTO ip_wallet_bindings (ip, wallet_address, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(ip) DO UPDATE SET wallet_address = excluded.wallet_address, updated_at = excluded.updated_at;
    """, (clean_ip, clean_addr, now))
    conn.commit()
    conn.close()

def get_ip_wallet(ip: str) -> Optional[str]:
    """Retrieve the persistent wallet address associated with a visitor IP."""
    if not ip:
        return None
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS ip_wallet_bindings (
            ip TEXT PRIMARY KEY,
            wallet_address TEXT,
            updated_at TEXT
        );
    """)
    cur.execute("SELECT wallet_address FROM ip_wallet_bindings WHERE ip = ?", (ip.strip(),))
    row = cur.fetchone()
    conn.close()
    return row["wallet_address"] if row else None

def save_global_broadcast(broadcast_data: dict):
    """Save persistent global broadcast alert for new and incoming users."""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS persistent_broadcasts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            broadcast_id TEXT,
            message TEXT,
            severity TEXT,
            room_id TEXT,
            target_audience TEXT,
            duration INTEGER,
            is_active INTEGER DEFAULT 1,
            created_at TEXT
        );
    """)
    try:
        cur.execute("ALTER TABLE persistent_broadcasts ADD COLUMN broadcast_id TEXT;")
    except Exception:
        pass
    cur.execute("UPDATE persistent_broadcasts SET is_active = 0 WHERE is_active = 1;")
    cur.execute("""
        INSERT INTO persistent_broadcasts (broadcast_id, message, severity, room_id, target_audience, duration, is_active, created_at)
        VALUES (?, ?, ?, ?, ?, ?, 1, ?)
    """, (
        str(broadcast_data.get("broadcast_id") or broadcast_data.get("id") or ""),
        broadcast_data.get("message", ""),
        broadcast_data.get("severity", "INFO"),
        broadcast_data.get("room_id", ""),
        broadcast_data.get("target_audience", "all_new"),
        int(broadcast_data.get("duration", 30)),
        broadcast_data.get("timestamp") or datetime.utcnow().isoformat() + "Z"
    ))
    conn.commit()
    conn.close()

def get_active_global_broadcast() -> Optional[Dict[str, Any]]:
    """Retrieve active persistent broadcast announcement."""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS persistent_broadcasts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            broadcast_id TEXT,
            message TEXT,
            severity TEXT,
            room_id TEXT,
            target_audience TEXT,
            duration INTEGER,
            is_active INTEGER DEFAULT 1,
            created_at TEXT
        );
    """)
    cur.execute("SELECT * FROM persistent_broadcasts WHERE is_active = 1 ORDER BY id DESC LIMIT 1")
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None

def clear_global_broadcast():
    """Deactivates currently active persistent broadcasts."""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("UPDATE persistent_broadcasts SET is_active = 0 WHERE is_active = 1")
    conn.commit()
    conn.close()

def record_broadcast_delivered_ip(broadcast_id: str, ip: str) -> None:
    """Record that an IP has received a specific broadcast to prevent resending on refresh."""
    if not broadcast_id or not ip:
        return
    clean_ip = ip.strip()
    clean_bid = str(broadcast_id).strip()
    if not clean_ip or not clean_bid:
        return
    norm_bid = clean_bid[3:] if clean_bid.startswith("bc_") else clean_bid
    conn = get_db_connection()
    cur = conn.cursor()
    now_ts = datetime.utcnow().isoformat() + "Z"
    try:
        cur.execute("""
            INSERT OR IGNORE INTO broadcast_delivered_ips (broadcast_id, ip, delivered_at)
            VALUES (?, ?, ?)
        """, (clean_bid, clean_ip, now_ts))
        if norm_bid != clean_bid:
            cur.execute("""
                INSERT OR IGNORE INTO broadcast_delivered_ips (broadcast_id, ip, delivered_at)
                VALUES (?, ?, ?)
            """, (norm_bid, clean_ip, now_ts))
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()

def record_broadcast_delivered_ips(broadcast_id: str, ips: List[str]) -> None:
    """Batch record delivered broadcast to multiple IPs simultaneously."""
    if not broadcast_id or not ips:
        return
    clean_bid = str(broadcast_id).strip()
    if not clean_bid:
        return
    norm_bid = clean_bid[3:] if clean_bid.startswith("bc_") else clean_bid
    now_ts = datetime.utcnow().isoformat() + "Z"
    rows = []
    seen = set()
    for ip in ips:
        if ip and ip.strip():
            clean_ip = ip.strip()
            if (clean_bid, clean_ip) not in seen:
                rows.append((clean_bid, clean_ip, now_ts))
                seen.add((clean_bid, clean_ip))
            if norm_bid != clean_bid and (norm_bid, clean_ip) not in seen:
                rows.append((norm_bid, clean_ip, now_ts))
                seen.add((norm_bid, clean_ip))
    if not rows:
        return
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.executemany("""
            INSERT OR IGNORE INTO broadcast_delivered_ips (broadcast_id, ip, delivered_at)
            VALUES (?, ?, ?)
        """, rows)
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()

def has_ip_received_broadcast(broadcast_id: str, ip: str) -> bool:
    """Check if an IP has already received or seen this broadcast."""
    if not broadcast_id or not ip:
        return False
    clean_ip = ip.strip()
    clean_bid = str(broadcast_id).strip()
    norm_bid = clean_bid[3:] if clean_bid.startswith("bc_") else clean_bid
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT 1 FROM broadcast_delivered_ips
            WHERE (broadcast_id = ? OR broadcast_id = ?) AND ip = ?
            LIMIT 1
        """, (clean_bid, norm_bid, clean_ip))
        row = cur.fetchone()
        return bool(row)
    except Exception:
        return False
    finally:
        conn.close()


def get_wallet_profile(public_id: str) -> Optional[Dict[str, Any]]:
    """Retrieves linked wallet and VIP status for a given public_id."""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM wallet_profiles WHERE public_id = ?", (public_id,))
    row = cur.fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    d["is_vip"] = bool(d.get("is_vip"))
    return d

def get_wallet_profile_by_address(wallet_address: str) -> Optional[Dict[str, Any]]:
    """Finds user profile associated with a public wallet address."""
    conn = get_db_connection()
    cur = conn.cursor()
    clean_addr = wallet_address.strip().lower()
    cur.execute("SELECT * FROM wallet_profiles WHERE lower(wallet_address) = lower(?)", (clean_addr,))
    row = cur.fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    d["is_vip"] = bool(d.get("is_vip"))
    return d

def unlink_wallet(public_id: str) -> bool:
    """Removes wallet association for an anonymous user."""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM wallet_profiles WHERE public_id = ?", (public_id,))
    deleted = cur.rowcount > 0
    conn.commit()
    conn.close()
    return deleted

def record_token_tip(
    post_num: int,
    from_address: str,
    to_address: str,
    amount: str,
    token_symbol: str = "AFTER",
    tx_hash: str = ""
) -> Dict[str, Any]:
    """Records an on-chain or off-chain testnet tip for a message."""
    conn = get_db_connection()
    cur = conn.cursor()
    now = datetime.utcnow().isoformat()
    clean_from = from_address.strip().lower()
    clean_to = to_address.strip().lower()

    cur.execute("""
        INSERT INTO token_tips (post_num, from_address, to_address, amount, token_symbol, tx_hash, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (post_num, clean_from, clean_to, str(amount), token_symbol, tx_hash, now))

    tip_summary = f"{amount} {token_symbol}"
    cur.execute("""
        UPDATE messages 
        SET tip_data = CASE 
            WHEN tip_data IS NULL OR tip_data = '' THEN ? 
            ELSE tip_data || ', ' || ? 
        END 
        WHERE post_num = ?
    """, (tip_summary, tip_summary, post_num))

    cur.execute("""
        UPDATE wallet_profiles
        SET tip_count = tip_count + 1
        WHERE lower(wallet_address) = lower(?)
    """, (clean_to,))

    conn.commit()
    conn.close()
    return {
        "post_num": post_num,
        "from_address": clean_from,
        "to_address": clean_to,
        "amount": amount,
        "token_symbol": token_symbol,
        "tx_hash": tx_hash,
        "created_at": now
    }


def check_can_claim_faucet_tokens(ip: str, wallet_address: str, cooldown_hours: int = 24) -> tuple[bool, str, int]:
    """
    Check if the given IP or wallet address can claim faucet tokens.
    Enforces a 24-hour cooldown per wallet and IP.
    Returns: (can_claim: bool, reason: str, seconds_remaining: int)
    """
    conn = get_db_connection()
    cur = conn.cursor()
    clean_addr = wallet_address.strip().lower()
    clean_ip = ip.strip()
    now = datetime.utcnow()

    # Exempt loopback from IP blocking so developer testing isn't locked out, but still check wallet
    is_local = clean_ip in ("127.0.0.1", "::1", "localhost")

    if is_local:
        cur.execute("""
            SELECT claimed_at, tx_hash FROM apk_token_claims 
            WHERE lower(wallet_address) = ? 
              AND status = 'transferred' AND tx_hash LIKE '0x%' AND length(tx_hash) >= 64
            ORDER BY claimed_at DESC LIMIT 1
        """, (clean_addr,))
    else:
        cur.execute("""
            SELECT claimed_at, tx_hash FROM apk_token_claims 
            WHERE (ip = ? OR lower(wallet_address) = ?) 
              AND status = 'transferred' AND tx_hash LIKE '0x%' AND length(tx_hash) >= 64
            ORDER BY claimed_at DESC LIMIT 1
        """, (clean_ip, clean_addr))

    row = cur.fetchone()
    conn.close()

    if row and row["claimed_at"]:
        try:
            claimed_time = datetime.fromisoformat(row["claimed_at"])
            delta = now - claimed_time
            total_seconds = delta.total_seconds()
            cooldown_seconds = cooldown_hours * 3600
            if total_seconds < cooldown_seconds:
                remaining_sec = int(cooldown_seconds - total_seconds)
                rem_h = remaining_sec // 3600
                rem_m = (remaining_sec % 3600) // 60
                time_str = f"{rem_h}h {rem_m}m" if rem_h > 0 else f"{rem_m}m"
                return False, f"You have already claimed free tokens today. Next claim available in {time_str}.", remaining_sec
        except Exception:
            pass

    return True, "", 0


def check_can_claim_apk_tokens(ip: str, wallet_address: str) -> tuple[bool, str]:
    """Check if the given IP or wallet address has already received tokens on-chain (24h cooldown)."""
    can_claim, reason, _ = check_can_claim_faucet_tokens(ip, wallet_address, cooldown_hours=24)
    return can_claim, reason


def record_apk_token_claim(ip: str, wallet_address: str, public_id: str = "", amount: str = "200", token_symbol: str = "CHAT", status: str = "claimed", tx_hash: str = "") -> dict:
    """Record an APK token claim for a verified IP and wallet address."""
    now_iso = datetime.utcnow().isoformat()
    clean_addr = wallet_address.strip().lower()
    clean_ip = ip.strip()
    conn = get_db_connection()
    cur = conn.cursor()

    # Clear any previous pending or unfulfilled records for this IP or wallet
    cur.execute("""
        DELETE FROM apk_token_claims 
        WHERE (ip = ? OR lower(wallet_address) = ?) 
          AND (status != 'transferred' OR tx_hash = '' OR tx_hash IS NULL OR tx_hash NOT LIKE '0x%')
    """, (clean_ip, clean_addr))

    cur.execute("""
        INSERT INTO apk_token_claims (ip, wallet_address, public_id, amount, token_symbol, status, tx_hash, claimed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (clean_ip, clean_addr, public_id, amount, token_symbol, status, tx_hash, now_iso))
    claim_id = cur.lastrowid
    conn.commit()
    conn.close()

    # Link wallet profile and bind to IP
    save_ip_wallet(clean_ip, clean_addr)
    if public_id:
        try:
            link_wallet(public_id, wallet_address, is_vip=True, vip_tier="gold")
        except Exception:
            pass

    return {
        "id": claim_id,
        "ip": clean_ip,
        "wallet_address": clean_addr,
        "amount": amount,
        "token_symbol": token_symbol,
        "status": status,
        "tx_hash": tx_hash,
        "claimed_at": now_iso
    }


def get_apk_claim_status(ip: str, wallet_address: str = "") -> dict:
    """Check if current IP or wallet address has already received tokens on-chain."""
    conn = get_db_connection()
    cur = conn.cursor()
    clean_ip = ip.strip()
    cur.execute("""
        SELECT * FROM apk_token_claims 
        WHERE ip = ? AND status = 'transferred' AND tx_hash LIKE '0x%' AND length(tx_hash) >= 64 
        ORDER BY id DESC LIMIT 1
    """, (clean_ip,))
    row = cur.fetchone()
    if not row and wallet_address:
        cur.execute("""
            SELECT * FROM apk_token_claims 
            WHERE lower(wallet_address) = ? AND status = 'transferred' AND tx_hash LIKE '0x%' AND length(tx_hash) >= 64 
            ORDER BY id DESC LIMIT 1
        """, (wallet_address.strip().lower(),))
        row = cur.fetchone()
    conn.close()
    if row:
        return {
            "has_claimed": True,
            "wallet_address": row["wallet_address"],
            "amount": row["amount"],
            "token_symbol": row["token_symbol"],
            "claimed_at": row["claimed_at"],
            "status": row["status"],
            "tx_hash": row["tx_hash"]
        }
    return {"has_claimed": False}


# ==============================================================================
# AFTERCLASS TOKEN (ACT) & PREMIUM SUITE HELPERS
# ==============================================================================

def get_active_premium(
    ip: Optional[str] = None,
    wallet_address: Optional[str] = None,
    public_id: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """
    Retrieve active premium reservation for a user by public_id, wallet_address, exact IP, or IPv6 /64 subnet.
    If found and IP has changed, updates IP in database to keep future requests aligned.
    """
    conn = get_db_connection()
    cur = conn.cursor()
    now_iso = datetime.utcnow().isoformat()
    clean_ip = (ip or "").strip()
    clean_wallet = (wallet_address or "").strip().lower()
    clean_pid = (public_id or "").strip()

    row = None

    # 1. Match by reserved_public_id
    if clean_pid:
        cur.execute("SELECT * FROM premium_users WHERE reserved_public_id = ? AND expires_at > ?", (clean_pid, now_iso))
        row = cur.fetchone()

    # 2. Match by wallet_address
    if not row and clean_wallet and clean_wallet.startswith("0x") and len(clean_wallet) == 42:
        cur.execute("SELECT * FROM premium_users WHERE LOWER(wallet_address) = ? AND expires_at > ?", (clean_wallet, now_iso))
        row = cur.fetchone()

    # 3. Match by exact IP
    if not row and clean_ip:
        cur.execute("SELECT * FROM premium_users WHERE ip = ? AND expires_at > ?", (clean_ip, now_iso))
        row = cur.fetchone()

    # 4. Match via ip_wallet_bindings
    if not row and clean_ip:
        cur.execute("SELECT wallet_address FROM ip_wallet_bindings WHERE ip = ?", (clean_ip,))
        wb = cur.fetchone()
        if wb and wb["wallet_address"]:
            cur.execute("SELECT * FROM premium_users WHERE LOWER(wallet_address) = ? AND expires_at > ?", (wb["wallet_address"].lower(), now_iso))
            row = cur.fetchone()

    # 5. Match via IPv6 /64 subnet prefix (e.g. 2409:40f2:3117:febb:...)
    if not row and clean_ip and ":" in clean_ip:
        parts = clean_ip.split(":")
        if len(parts) >= 4:
            prefix = ":".join(parts[:4]) + ":%"
            cur.execute("SELECT * FROM premium_users WHERE ip LIKE ? AND expires_at > ?", (prefix, now_iso))
            row = cur.fetchone()

    if not row:
        conn.close()
        return None

    data = dict(row)
    # If the user's IP rotated, update DB to current clean_ip
    if clean_ip and clean_ip != data.get("ip"):
        try:
            cur.execute("UPDATE premium_users SET ip = ? WHERE reserved_public_id = ?", (clean_ip, data["reserved_public_id"]))
            if data.get("wallet_address"):
                cur.execute("INSERT OR REPLACE INTO ip_wallet_bindings (ip, wallet_address, updated_at) VALUES (?, ?, ?)",
                            (clean_ip, data["wallet_address"], now_iso))
            conn.commit()
            data["ip"] = clean_ip
        except Exception:
            pass

    conn.close()

    try:
        data["features_list"] = json.loads(data["features"]) if data.get("features") else []
    except Exception:
        data["features_list"] = []

    data["has_premium"] = True
    data["is_premium"] = True
    return data

def get_active_premium_by_ip(ip: str) -> Optional[Dict[str, Any]]:
    """Retrieve active premium reservation for an IP address. Returns None if expired or none found."""
    return get_active_premium(ip=ip)

def get_all_reserved_handles() -> List[str]:
    """Retrieve all usernames/handles that are currently reserved by active premium users."""
    conn = get_db_connection()
    cur = conn.cursor()
    now_iso = datetime.utcnow().isoformat()
    handles = []
    try:
        cur.execute("SELECT reserved_handle FROM premium_users WHERE expires_at > ? AND reserved_handle != ''", (now_iso,))
        handles.extend([r["reserved_handle"] for r in cur.fetchall() if r["reserved_handle"]])
    except Exception:
        pass
    try:
        cur.execute("SELECT reserved_handle FROM premium_accounts WHERE expires_at > ? AND reserved_handle != ''", (now_iso,))
        handles.extend([r["reserved_handle"] for r in cur.fetchall() if r["reserved_handle"]])
    except Exception:
        pass
    conn.close()
    return list(set(handles))

# ==============================================================================
# OPTION A: ANONYMOUS USERNAME + PASSWORD VIP ACCOUNTS & SESSIONS
# ==============================================================================

def hash_vip_password(password: str, salt: Optional[str] = None) -> Tuple[str, str]:
    if not salt:
        salt = secrets.token_hex(16)
    key = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        100_000
    )
    return key.hex(), salt

def verify_vip_password(password: str, salt: str, expected_hash: str) -> bool:
    key = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        100_000
    )
    return hmac.compare_digest(key.hex(), expected_hash)

def create_premium_account(
    username: str,
    password: str,
    duration_days: int = 30,
    animal_name: Optional[str] = None,
    avatar_url: Optional[str] = None,
    features: Optional[List[str]] = None,
    wallet_address: Optional[str] = None,
    tx_hash: Optional[str] = None
) -> Dict[str, Any]:
    """
    Creates a new VIP premium account with static handle, avatar, and public_id.
    Validates username and password.
    """
    clean_user = (username or "").strip()
    if not clean_user or len(clean_user) < 3 or len(clean_user) > 24:
        raise ValueError("Username must be between 3 and 24 characters.")
    if not re.match(r'^[a-zA-Z0-9_\-\.]{3,24}$', clean_user):
        raise ValueError("Username can only contain letters, numbers, hyphens, and underscores.")
    if not password or len(password) < 6:
        raise ValueError("Password must be at least 6 characters.")

    conn = get_db_connection()
    cur = conn.cursor()

    # Ensure schema migrations for wallet_address and tx_hash
    try:
        cur.execute("ALTER TABLE premium_accounts ADD COLUMN wallet_address TEXT;")
    except Exception:
        pass
    try:
        cur.execute("ALTER TABLE premium_accounts ADD COLUMN tx_hash TEXT;")
    except Exception:
        pass

    cur.execute("SELECT username FROM premium_accounts WHERE LOWER(username) = ?", (clean_user.lower(),))
    if cur.fetchone():
        conn.close()
        raise ValueError(f"Username '{clean_user}' is already taken. Please choose another username.")

    now = datetime.utcnow()
    now_iso = now.isoformat()
    expires_at = (now + timedelta(days=duration_days)).isoformat()

    pwd_hash, salt = hash_vip_password(password)

    # Static public ID derived deterministically from clean username
    reserved_public_id = "vip_" + hashlib.sha256(clean_user.lower().encode("utf-8")).hexdigest()[:8]
    reserved_handle = clean_user

    # Default avatar if not provided
    if not avatar_url or not animal_name:
        import animal_avatars
        ani = animal_avatars.get_animal_for_public_id(reserved_public_id)
        avatar_url = avatar_url or ani["avatar_url"]
        animal_name = animal_name or ani["name"]

    features_list = features if features is not None else ["vip", "persistent_room", "custom_group"]

    cur.execute("""
        INSERT INTO premium_accounts (
            username, password_hash, salt, reserved_public_id,
            reserved_handle, reserved_avatar, reserved_animal_name,
            features, expires_at, created_at, wallet_address, tx_hash
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        clean_user, pwd_hash, salt, reserved_public_id,
        reserved_handle, avatar_url, animal_name,
        json.dumps(features_list), expires_at, now_iso,
        wallet_address, tx_hash
    ))

    # Create session token
    session_token = "vip_" + secrets.token_urlsafe(32)
    cur.execute("""
        INSERT INTO premium_sessions (session_token, username, expires_at, created_at)
        VALUES (?, ?, ?, ?)
    """, (session_token, clean_user, expires_at, now_iso))

    conn.commit()
    conn.close()

    # If transaction hash was provided, record it in history to prevent replay
    if tx_hash:
        try:
            log_premium_purchase(
                public_id=reserved_public_id,
                ip="",
                wallet_address=wallet_address or "",
                feature_id=4,
                feature_name="Premium Account Creation",
                price="On-Chain Payment",
                duration_days=duration_days,
                tx_hash=tx_hash,
                expires_at=expires_at
            )
        except Exception:
            pass

    return {
        "status": "ok",
        "session_token": session_token,
        "account": {
            "username": clean_user,
            "reserved_public_id": reserved_public_id,
            "reserved_handle": reserved_handle,
            "reserved_avatar": avatar_url,
            "reserved_animal_name": animal_name,
            "features_list": features_list,
            "expires_at": expires_at,
            "created_at": now_iso,
            "is_vip": True
        }
    }

def authenticate_premium_account(username: str, password: str) -> Dict[str, Any]:
    """
    Authenticates a VIP user with username and password.
    Returns session token and account data if valid and active.
    """
    clean_user = (username or "").strip()
    if not clean_user or not password:
        return {"success": False, "error": "Username and password required."}

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM premium_accounts WHERE LOWER(username) = ?", (clean_user.lower(),))
    row = cur.fetchone()

    if not row:
        conn.close()
        return {"success": False, "error": "Invalid username or password."}

    acc = dict(row)
    if not verify_vip_password(password, acc["salt"], acc["password_hash"]):
        conn.close()
        return {"success": False, "error": "Invalid username or password."}

    now = datetime.utcnow()
    now_iso = now.isoformat()

    if acc["expires_at"] <= now_iso:
        conn.close()
        return {
            "success": False,
            "is_expired": True,
            "error": "Your VIP membership has expired. Please contact the administrator or renew."
        }

    # Generate fresh session token
    session_token = "vip_" + secrets.token_urlsafe(32)
    session_expiry = min(acc["expires_at"], (now + timedelta(days=30)).isoformat())

    cur.execute("""
        INSERT INTO premium_sessions (session_token, username, expires_at, created_at)
        VALUES (?, ?, ?, ?)
    """, (session_token, acc["username"], session_expiry, now_iso))
    conn.commit()
    conn.close()

    try:
        feats = json.loads(acc["features"]) if acc.get("features") else ["vip"]
    except Exception:
        feats = ["vip"]

    return {
        "success": True,
        "session_token": session_token,
        "account": {
            "username": acc["username"],
            "reserved_public_id": acc["reserved_public_id"],
            "reserved_handle": acc["reserved_handle"],
            "reserved_avatar": acc["reserved_avatar"],
            "reserved_animal_name": acc["reserved_animal_name"],
            "features_list": feats,
            "expires_at": acc["expires_at"],
            "created_at": acc["created_at"],
            "is_vip": True
        }
    }

def get_premium_account_by_token(session_token: str) -> Optional[Dict[str, Any]]:
    """
    Retrieves active VIP account by valid session token.
    Validates both session expiry and account expiry.
    """
    if not session_token or not isinstance(session_token, str):
        return None

    clean_tok = session_token.strip()
    if not clean_tok.startswith("vip_"):
        return None

    conn = get_db_connection()
    cur = conn.cursor()
    now_iso = datetime.utcnow().isoformat()

    cur.execute("""
        SELECT s.session_token, s.expires_at AS session_expires_at,
               a.username, a.reserved_public_id, a.reserved_handle,
               a.reserved_avatar, a.reserved_animal_name, a.features,
               a.expires_at, a.created_at
        FROM premium_sessions s
        JOIN premium_accounts a ON LOWER(s.username) = LOWER(a.username)
        WHERE s.session_token = ?
    """, (clean_tok,))
    row = cur.fetchone()

    if not row:
        conn.close()
        return None

    data = dict(row)
    if data["session_expires_at"] <= now_iso or data["expires_at"] <= now_iso:
        try:
            cur.execute("DELETE FROM premium_sessions WHERE session_token = ?", (clean_tok,))
            conn.commit()
        except Exception:
            pass
        conn.close()
        return None

    conn.close()

    try:
        data["features_list"] = json.loads(data["features"]) if data.get("features") else ["vip"]
    except Exception:
        data["features_list"] = ["vip"]

    data["is_vip"] = True
    data["has_premium"] = True
    return data

def get_premium_account_by_username(username: str) -> Optional[Dict[str, Any]]:
    """Retrieves VIP account information by username."""
    clean_user = (username or "").strip()
    if not clean_user:
        return None
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM premium_accounts WHERE LOWER(username) = ?", (clean_user.lower(),))
    row = cur.fetchone()
    conn.close()
    if not row:
        return None
    data = dict(row)
    try:
        data["features_list"] = json.loads(data["features"]) if data.get("features") else ["vip"]
    except Exception:
        data["features_list"] = ["vip"]
    data["is_vip"] = data.get("expires_at", "") > datetime.utcnow().isoformat()
    return data

def logout_premium_session(session_token: str) -> bool:
    """Terminates an active VIP session token."""
    if not session_token:
        return True
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM premium_sessions WHERE session_token = ?", (session_token.strip(),))
    conn.commit()
    conn.close()
    return True

def extend_premium_account(username: str, additional_days: int = 30) -> Optional[Dict[str, Any]]:
    """Extends the duration of an active or expired VIP account."""
    clean_user = (username or "").strip()
    if not clean_user:
        return None
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM premium_accounts WHERE LOWER(username) = ?", (clean_user.lower(),))
    row = cur.fetchone()
    if not row:
        conn.close()
        return None
    now = datetime.utcnow()
    now_iso = now.isoformat()
    curr_exp = row["expires_at"]
    if curr_exp and curr_exp > now_iso:
        base_date = datetime.fromisoformat(curr_exp)
    else:
        base_date = now
    new_exp = (base_date + timedelta(days=additional_days)).isoformat()
    cur.execute("UPDATE premium_accounts SET expires_at = ? WHERE LOWER(username) = ?", (new_exp, clean_user.lower()))
    conn.commit()
    conn.close()
    return get_premium_account_by_username(clean_user)

def upsert_premium_access(
    ip: str,
    wallet_address: str,
    handle: str,
    avatar: str,
    public_id: str,
    animal_name: str,
    feature_id: int,
    duration_days: int = 30
) -> Dict[str, Any]:
    """
    Locks username & avatar to IP and activates premium feature for the specified duration.
    If user already has active premium, extends access and merges features.
    """
    clean_ip = ip.strip()
    clean_wallet = (wallet_address or "").strip().lower()
    from datetime import timedelta
    now = datetime.utcnow()
    now_iso = now.isoformat()

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM premium_users WHERE ip = ?", (clean_ip,))
    existing = cur.fetchone()

    # Calculate expiration
    if existing and existing["expires_at"] and existing["expires_at"] > now_iso:
        try:
            curr_exp = datetime.fromisoformat(existing["expires_at"])
            new_exp = (curr_exp + timedelta(days=duration_days)).isoformat()
        except Exception:
            new_exp = (now + timedelta(days=duration_days)).isoformat()
        # Merge features
        try:
            feats = json.loads(existing["features"]) if existing["features"] else []
        except Exception:
            feats = []
        if feature_id not in feats:
            feats.append(feature_id)
        # Retain original locked handle and avatar
        saved_handle = existing["reserved_handle"] or handle
        saved_avatar = existing["reserved_avatar"] or avatar
        saved_pid = existing["reserved_public_id"] or public_id
        saved_animal = existing["reserved_animal_name"] or animal_name

        cur.execute("""
            UPDATE premium_users
            SET wallet_address = ?, features = ?, expires_at = ?
            WHERE ip = ?
        """, (clean_wallet, json.dumps(feats), new_exp, clean_ip))
    else:
        new_exp = (now + timedelta(days=duration_days)).isoformat()
        feats = [feature_id]
        saved_handle = handle
        saved_avatar = avatar
        saved_pid = public_id
        saved_animal = animal_name

        cur.execute("""
            INSERT OR REPLACE INTO premium_users (
                ip, wallet_address, reserved_handle, reserved_avatar, reserved_public_id,
                reserved_animal_name, features, expires_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            clean_ip, clean_wallet, saved_handle, saved_avatar, saved_pid,
            saved_animal, json.dumps(feats), new_exp, now_iso
        ))

    conn.commit()
    conn.close()

    # Link VIP status to wallet profile
    if saved_pid and clean_wallet:
        try:
            link_wallet(saved_pid, clean_wallet, is_vip=True, vip_tier="premium")
        except Exception:
            pass

    # Log into purchase history table
    feat_meta = FEATURE_CATALOG_META.get(feature_id, {
        "name": f"VIP Feature #{feature_id}",
        "price": "100 CHAT",
        "duration_days": duration_days,
        "description": "VIP Feature Activation"
    })
    log_premium_purchase(
        public_id=saved_pid,
        ip=clean_ip,
        wallet_address=clean_wallet,
        feature_id=feature_id,
        feature_name=feat_meta["name"],
        price=feat_meta["price"],
        duration_days=duration_days,
        tx_hash="",
        expires_at=new_exp
    )

    return {
        "ip": clean_ip,
        "wallet_address": clean_wallet,
        "reserved_handle": saved_handle,
        "reserved_avatar": saved_avatar,
        "reserved_public_id": saved_pid,
        "reserved_animal_name": saved_animal,
        "features": feats,
        "expires_at": new_exp
    }

FEATURE_CATALOG_META: Dict[int, Dict[str, Any]] = {
    1: {"name": "Permanent Identity Lock (30 Days)", "price": "50 CHAT", "duration_days": 30, "description": "Guaranteed permanent lock on animal handle & avatar tied to IP"},
    2: {"name": "10-Day Mutual Private Room", "price": "150 CHAT", "duration_days": 10, "description": "Mutual persistent 1-on-1 private room with 10-day retention"},
    3: {"name": "Custom Group Name & 10-Day Life", "price": "200 CHAT", "duration_days": 10, "description": "Custom branded group channel name with 10-day persistence pass"},
    4: {"name": "All-in-One VIP Pass (30 Days)", "price": "300 CHAT", "duration_days": 30, "description": "Full access: identity reservation, glow badge, private rooms & groups"},
}

def log_premium_purchase(
    public_id: str,
    ip: str,
    wallet_address: str,
    feature_id: int,
    feature_name: str = "",
    price: str = "",
    duration_days: int = 30,
    tx_hash: str = "",
    expires_at: str = ""
) -> int:
    """Record an individual VIP feature purchase or activation event into history."""
    now_iso = datetime.utcnow().isoformat()
    if not feature_name:
        feature_name = FEATURE_CATALOG_META.get(feature_id, {}).get("name", f"Feature #{feature_id}")
    if not price:
        price = FEATURE_CATALOG_META.get(feature_id, {}).get("price", "100 CHAT")
    if not expires_at:
        from datetime import timedelta
        expires_at = (datetime.utcnow() + timedelta(days=duration_days)).isoformat()

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO premium_purchase_history (
            public_id, ip, wallet_address, feature_id, feature_name,
            price, duration_days, tx_hash, status, purchased_at, expires_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
    """, (
        public_id or "",
        ip or "",
        wallet_address or "",
        feature_id,
        feature_name,
        price,
        duration_days,
        tx_hash or "",
        now_iso,
        expires_at
    ))
    row_id = cur.lastrowid
    conn.commit()
    conn.close()
    return row_id

def is_tx_hash_already_redeemed(tx_hash: str) -> bool:
    """
    Returns True if the given Sepolia transaction hash has already been recorded
    in premium_purchase_history or premium_accounts, preventing on-chain replay attacks (F-006).
    """
    clean_hash = (tx_hash or "").strip().lower()
    if not clean_hash or not clean_hash.startswith("0x") or len(clean_hash) != 66:
        return False
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT 1 FROM premium_purchase_history WHERE lower(tx_hash) = ? LIMIT 1",
            (clean_hash,)
        )
        if cur.fetchone() is not None:
            return True
        cur.execute(
            "SELECT 1 FROM premium_accounts WHERE lower(tx_hash) = ? LIMIT 1",
            (clean_hash,)
        )
        return cur.fetchone() is not None
    except Exception:
        return False
    finally:
        conn.close()


def get_premium_purchase_history(identifier: str) -> List[Dict[str, Any]]:

    """
    Retrieve full historical and current premium feature purchases for a user.
    Matches by public_id, ip, or wallet_address.
    If no explicit purchase history rows exist yet, automatically synthesizes
    past & active features from premium_users, private_room_agreements, and apk_token_claims.
    """
    clean_id = (identifier or "").strip()
    if not clean_id:
        return []

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT * FROM premium_purchase_history
        WHERE public_id = ? OR ip = ? OR (wallet_address != '' AND wallet_address = ?)
        ORDER BY purchased_at DESC, id DESC
    """, (clean_id, clean_id, clean_id.lower()))
    history_rows = [dict(r) for r in cur.fetchall()]

    now_iso = datetime.utcnow().isoformat()

    # Update active/expired status based on current time
    for r in history_rows:
        exp = r.get("expires_at") or ""
        if exp and exp < now_iso:
            r["status"] = "expired"
        else:
            r["status"] = "active"

    # If no recorded history, synthesize from premium_users and related tables
    if not history_rows:
        cur.execute("""
            SELECT * FROM premium_users
            WHERE reserved_public_id = ? OR ip = ? OR (wallet_address != '' AND wallet_address = ?)
            LIMIT 1
        """, (clean_id, clean_id, clean_id.lower()))
        prem = cur.fetchone()
        if prem:
            p_data = dict(prem)
            feat_ids = []
            try:
                feat_ids = json.loads(p_data.get("features") or "[]")
            except Exception:
                feat_ids = []

            p_exp = p_data.get("expires_at") or ""
            p_created = p_data.get("created_at") or now_iso
            is_active = p_exp > now_iso if p_exp else True

            for fid in feat_ids:
                meta = FEATURE_CATALOG_META.get(fid, {
                    "name": f"VIP Feature #{fid}",
                    "price": "100 CHAT",
                    "duration_days": 30,
                    "description": "VIP Feature"
                })
                history_rows.append({
                    "id": fid,
                    "public_id": p_data.get("reserved_public_id") or clean_id,
                    "ip": p_data.get("ip") or "",
                    "wallet_address": p_data.get("wallet_address") or "",
                    "feature_id": fid,
                    "feature_name": meta["name"],
                    "price": meta["price"],
                    "duration_days": meta["duration_days"],
                    "description": meta["description"],
                    "tx_hash": "On-Chain Verified (Sepolia)",
                    "status": "active" if is_active else "expired",
                    "purchased_at": p_created,
                    "expires_at": p_exp
                })

        # Check for private room agreements
        cur.execute("""
            SELECT * FROM private_room_agreements
            WHERE user_a_pid = ? OR user_b_pid = ? OR payer_pid = ?
            ORDER BY expires_at DESC
        """, (clean_id, clean_id, clean_id))
        for agr in cur.fetchall():
            agr_dict = dict(agr)
            exp_a = agr_dict.get("expires_at") or ""
            is_agr_active = exp_a > now_iso if exp_a else False
            history_rows.append({
                "id": f"room_{agr_dict.get('room_id')}",
                "public_id": clean_id,
                "ip": "",
                "wallet_address": "",
                "feature_id": 2,
                "feature_name": f"10-Day Private Room Persistence ({agr_dict.get('room_id')})",
                "price": "150 CHAT",
                "duration_days": 10,
                "description": f"Mutual persistent room agreement between {agr_dict.get('user_a_pid')} and {agr_dict.get('user_b_pid')}",
                "tx_hash": "Room Agreement Hash",
                "status": "active" if is_agr_active else "expired",
                "purchased_at": "Agreement Created",
                "expires_at": exp_a
            })

        # Check for APK claims
        cur.execute("""
            SELECT * FROM apk_token_claims
            WHERE public_id = ? OR ip = ? OR (wallet_address != '' AND wallet_address = ?)
            ORDER BY claimed_at DESC
        """, (clean_id, clean_id, clean_id.lower()))
        for cl in cur.fetchall():
            c_dict = dict(cl)
            history_rows.append({
                "id": f"claim_{c_dict.get('id')}",
                "public_id": clean_id,
                "ip": c_dict.get("ip") or "",
                "wallet_address": c_dict.get("wallet_address") or "",
                "feature_id": 0,
                "feature_name": f"Faucet Token Grant: {c_dict.get('amount', '200')} {c_dict.get('token_symbol', 'CHAT')}",
                "price": "Faucet Free Grant",
                "duration_days": 0,
                "description": "Sepolia Testnet Token Claim",
                "tx_hash": c_dict.get("tx_hash") or "Sepolia Claim",
                "status": "completed",
                "purchased_at": c_dict.get("claimed_at") or "",
                "expires_at": "Permanent"
            })

    conn.close()
    return history_rows


def set_room_persistence(room_id: str, days: int = 10, custom_name: Optional[str] = None) -> bool:
    """Make a private or group chat persistent for N days so it won't delete on disconnect."""
    from datetime import timedelta
    now = datetime.utcnow()
    exp_iso = (now + timedelta(days=days)).isoformat()

    conn = get_db_connection()
    cur = conn.cursor()
    if custom_name and custom_name.strip():
        clean_name = custom_name.strip()[:60]
        cur.execute("""
            UPDATE rooms
            SET is_persistent = 1, is_premium = 1, is_public = 0, persistent_until = ?, expires_at = ?, name = ?, is_custom_name = 1
            WHERE room_id = ?
        """, (exp_iso, exp_iso, clean_name, room_id))
    else:
        cur.execute("""
            UPDATE rooms
            SET is_persistent = 1, is_premium = 1, is_public = 0, persistent_until = ?, expires_at = ?
            WHERE room_id = ?
        """, (exp_iso, exp_iso, room_id))
    if cur.rowcount == 0:
        clean_name = custom_name.strip()[:60] if (custom_name and custom_name.strip()) else f"Private Room {room_id[:8]}"
        is_custom = 1 if (custom_name and custom_name.strip()) else 0
        cur.execute("""
            INSERT INTO rooms (room_id, name, created_by, created_at, expires_at, is_active, is_public, is_persistent, persistent_until, is_custom_name, is_premium)
            VALUES (?, ?, 'web3_user', ?, ?, 1, 0, 1, ?, ?, 1)
        """, (room_id, clean_name, now.isoformat(), exp_iso, exp_iso, is_custom))

    conn.commit()
    conn.close()
    return True

def record_private_agreement(room_id: str, user_pid: str, user_a_pid: str = "", user_b_pid: str = "", agreed: bool = True) -> Dict[str, Any]:
    """Record user agreement for 10-day private room persistence. Returns both_agreed status."""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM private_room_agreements WHERE room_id = ?", (room_id,))
    row = cur.fetchone()

    now_iso = datetime.utcnow().isoformat()
    if not row:
        a_agreed = 1 if user_pid == user_a_pid and agreed else 0
        b_agreed = 1 if user_pid == user_b_pid and agreed else 0
        cur.execute("""
            INSERT INTO private_room_agreements (room_id, user_a_pid, user_b_pid, user_a_agreed, user_b_agreed, status, expires_at)
            VALUES (?, ?, ?, ?, ?, 'pending', ?)
        """, (room_id, user_a_pid, user_b_pid, a_agreed, b_agreed, now_iso))
        cur.execute("SELECT * FROM private_room_agreements WHERE room_id = ?", (room_id,))
        row = cur.fetchone()
    else:
        ua_pid = row["user_a_pid"] or user_a_pid
        ub_pid = row["user_b_pid"] or user_b_pid
        a_agreed = 1 if (user_pid == ua_pid and agreed) else row["user_a_agreed"]
        b_agreed = 1 if (user_pid == ub_pid and agreed) else row["user_b_agreed"]
        status = "agreed" if (a_agreed and b_agreed) else "pending"
        cur.execute("""
            UPDATE private_room_agreements
            SET user_a_pid = ?, user_b_pid = ?, user_a_agreed = ?, user_b_agreed = ?, status = ?
            WHERE room_id = ?
        """, (ua_pid, ub_pid, a_agreed, b_agreed, status, room_id))
        cur.execute("SELECT * FROM private_room_agreements WHERE room_id = ?", (room_id,))
        row = cur.fetchone()

    conn.commit()
    conn.close()
    both_agreed = bool(row["user_a_agreed"] and row["user_b_agreed"])
    return {
        "room_id": room_id,
        "user_a_pid": row["user_a_pid"],
        "user_b_pid": row["user_b_pid"],
        "user_a_agreed": bool(row["user_a_agreed"]),
        "user_b_agreed": bool(row["user_b_agreed"]),
        "both_agreed": both_agreed,
        "status": row["status"]
    }

def get_private_agreement(room_id: str) -> Optional[Dict[str, Any]]:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM private_room_agreements WHERE room_id = ?", (room_id,))
    row = cur.fetchone()
    conn.close()
    if not row:
        return None
    return {
        "room_id": row["room_id"],
        "user_a_pid": row["user_a_pid"],
        "user_b_pid": row["user_b_pid"],
        "user_a_agreed": bool(row["user_a_agreed"]),
        "user_b_agreed": bool(row["user_b_agreed"]),
        "both_agreed": bool(row["user_a_agreed"] and row["user_b_agreed"]),
        "payer_pid": row["payer_pid"],
        "status": row["status"]
    }


# ============================================================================
# AUDIT LOGS, SECURITY EVENTS, SESSIONS & TELEMETRY
# ============================================================================

def log_admin_audit(admin_user: str, action: str, target_type: str = "", target_id: str = "", details: str = "", ip: str = "", user_agent: str = "", status: str = "SUCCESS", request_id: str = ""):
    """Log administrative operations for security governance and accountability."""
    try:
        now = datetime.utcnow().isoformat()
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO admin_audit_logs (timestamp, admin_user, action, target_type, target_id, details, ip, user_agent, status, request_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (now, admin_user or "admin", action, target_type, target_id, str(details), ip, user_agent, status, request_id))
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[DB] Error logging admin audit: {e}")

def get_admin_audit_logs(limit: int = 50, offset: int = 0, action_filter: str = "", search: str = "") -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cur = conn.cursor()
    query = "SELECT * FROM admin_audit_logs WHERE 1=1"
    params = []
    if action_filter:
        query += " AND action = ?"
        params.append(action_filter)
    if search:
        query += " AND (admin_user LIKE ? OR target_id LIKE ? OR details LIKE ? OR ip LIKE ?)"
        s = f"%{search}%"
        params.extend([s, s, s, s])
    query += " ORDER BY id DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    cur.execute(query, tuple(params))
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def record_security_event(event_type: str, severity: str, ip: str = "", public_id: str = "", session_id: str = "", endpoint: str = "", details: str = "", request_id: str = ""):
    """Record anomalous traffic, rate-limits, auth failures, honeypot touches."""
    try:
        now = datetime.utcnow().isoformat()
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO security_events (timestamp, event_type, severity, ip, public_id, session_id, endpoint, details, request_id, resolved)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
        """, (now, event_type, severity.upper(), ip, public_id, session_id, endpoint, str(details), request_id))
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[DB] Error logging security event: {e}")

def get_security_events(limit: int = 50, offset: int = 0, severity: str = "", event_type: str = "", search: str = "") -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cur = conn.cursor()
    query = "SELECT * FROM security_events WHERE 1=1"
    params = []
    if severity:
        query += " AND severity = ?"
        params.append(severity.upper())
    if event_type:
        query += " AND event_type = ?"
        params.append(event_type)
    if search:
        query += " AND (ip LIKE ? OR public_id LIKE ? OR endpoint LIKE ? OR details LIKE ?)"
        s = f"%{search}%"
        params.extend([s, s, s, s])
    query += " ORDER BY id DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    cur.execute(query, tuple(params))
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def record_traffic_metric(method: str, path: str, status_code: int, latency_ms: float, ip: str = "", session_id: str = "", public_id: str = "", user_agent: str = "", os: str = "Other", browser: str = "Other", device_type: str = "Desktop", country: str = "Unknown", country_code: str = "XX", city: str = "", asn: str = "", is_error: int = 0, request_size: int = 0, response_size: int = 0):
    try:
        now = datetime.utcnow().isoformat()
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO traffic_metrics (timestamp, method, path, status_code, latency_ms, ip, session_id, public_id, user_agent, os, browser, device_type, country, country_code, city, asn, is_error, request_size, response_size)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (now, method, path, status_code, latency_ms, ip, session_id, public_id, user_agent, os, browser, device_type, country, country_code, city, asn, is_error, request_size, response_size))
        conn.commit()
        conn.close()
    except Exception as e:
        pass

def upsert_session_record(session_id: str, public_id: str = "", ip: str = "", user_agent: str = "", os: str = "Other", browser: str = "Other", device: str = "Desktop", country: str = "Unknown", country_code: str = "XX", city: str = "", asn: str = "", isp: str = "", is_ws: bool = False):
    if not session_id:
        return
    try:
        now = datetime.utcnow().isoformat()
        conn = get_db_connection()
        cur = conn.cursor()
        if ip:
            cur.execute("""
                UPDATE user_sessions_log
                SET is_active = 0, ws_active = 0
                WHERE ip = ? AND session_id != ? AND (is_active = 1 OR ws_active = 1)
            """, (ip, session_id))
        cur.execute("""
            INSERT INTO user_sessions_log (session_id, public_id, ip, user_agent, os, browser, device, country, country_code, city, asn, isp, started_at, last_seen_at, is_active, ws_active)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                public_id = CASE WHEN ? != '' THEN ? ELSE public_id END,
                ip = CASE WHEN ? != '' THEN ? ELSE ip END,
                user_agent = CASE WHEN ? != '' THEN ? ELSE user_agent END,
                os = CASE WHEN ? != 'Other' THEN ? ELSE os END,
                browser = CASE WHEN ? != 'Other' THEN ? ELSE browser END,
                device = CASE WHEN ? != 'Desktop' THEN ? ELSE device END,
                country = CASE WHEN ? != 'Unknown' THEN ? ELSE country END,
                country_code = CASE WHEN ? != 'XX' THEN ? ELSE country_code END,
                city = CASE WHEN ? != '' THEN ? ELSE city END,
                asn = CASE WHEN ? != '' THEN ? ELSE asn END,
                isp = CASE WHEN ? != '' THEN ? ELSE isp END,
                last_seen_at = ?,
                is_active = 1,
                ws_active = CASE WHEN ? = 1 THEN 1 ELSE ws_active END
        """, (session_id, public_id, ip, user_agent, os, browser, device, country, country_code, city, asn, isp, now, now, 1 if is_ws else 0,
              public_id, public_id, ip, ip, user_agent, user_agent, os, os, browser, browser, device, device, country, country, country_code, country_code, city, city, asn, asn, isp, isp, now, 1 if is_ws else 0))
        conn.commit()
        conn.close()
    except Exception as e:
        pass

def cleanup_stale_sessions(timeout_minutes: int = 5):
    try:
        cutoff = (datetime.utcnow() - timedelta(minutes=timeout_minutes)).isoformat()
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("""
            UPDATE user_sessions_log
            SET is_active = 0, ws_active = 0
            WHERE (is_active = 1 OR ws_active = 1) AND last_seen_at < ?
        """, (cutoff,))
        conn.commit()
        conn.close()
    except Exception:
        pass

def increment_session_message_count(session_id: str):
    if not session_id:
        return
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("UPDATE user_sessions_log SET message_count = message_count + 1, last_seen_at = ? WHERE session_id = ?", (datetime.utcnow().isoformat(), session_id))
        conn.commit()
        conn.close()
    except Exception:
        pass

def terminate_session_db(session_id: str) -> bool:
    try:
        now = datetime.utcnow().isoformat()
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("""
            UPDATE user_sessions_log
            SET is_active = 0, ws_active = 0, terminated_at = ?
            WHERE session_id = ?
        """, (now, session_id))
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        print(f"[DB] Error terminating session: {e}")
        return False

def get_session_records(is_active: Optional[bool] = None, limit: int = 50, offset: int = 0, search: str = "") -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cur = conn.cursor()
    query = "SELECT * FROM user_sessions_log WHERE 1=1"
    params = []
    if is_active is not None:
        query += " AND is_active = ?"
        params.append(1 if is_active else 0)
    if search:
        query += " AND (session_id LIKE ? OR public_id LIKE ? OR ip LIKE ? OR city LIKE ? OR country LIKE ?)"
        s = f"%{search}%"
        params.extend([s, s, s, s, s])
    query += " ORDER BY last_seen_at DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    cur.execute(query, tuple(params))
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def save_osint_scan(query_ip: str, risk_score: int, risk_level: str, threat_tags: List[str], rdns: str, asn_org: str, country_code: str, city: str, is_proxy: bool, is_vpn: bool, is_tor: bool, is_hosting: bool, is_banned: bool, total_messages: int, total_sessions: int, open_ports: str, whois_summary: str, raw_json: str):
    try:
        now = datetime.utcnow().isoformat()
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO osint_threat_scans (
                query_ip, created_at, risk_score, risk_level, threat_tags, rdns, asn_org, country_code,
                city, is_proxy, is_vpn, is_tor, is_hosting, is_banned, total_messages, total_sessions,
                open_ports_summary, whois_summary, raw_intel_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (query_ip, now, risk_score, risk_level, json.dumps(threat_tags), rdns, asn_org, country_code, city,
              1 if is_proxy else 0, 1 if is_vpn else 0, 1 if is_tor else 0, 1 if is_hosting else 0, 1 if is_banned else 0,
              total_messages, total_sessions, open_ports, whois_summary, raw_json))
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[DB] Error saving OSINT scan: {e}")

def get_recent_osint_scans(limit: int = 15) -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM osint_threat_scans ORDER BY id DESC LIMIT ?", (limit,))
    rows = cur.fetchall()
    conn.close()
    res = []
    for r in rows:
        d = dict(r)
        try:
            d["threat_tags"] = json.loads(d.get("threat_tags") or "[]")
        except Exception:
            d["threat_tags"] = []
        res.append(d)
    return res


def get_all_unique_visitors(search: Optional[str] = None, limit: int = 1000, offset: int = 0) -> Dict[str, Any]:
    """Retrieve all unique IP addresses that have visited or will visit the platform,
    combining traffic metrics, sessions, geo data, and threat intel.
    """
    import animal_avatars
    import network_intel

    conn = get_db_connection()
    cur = conn.cursor()

    now = datetime.utcnow()
    t_24h = (now - timedelta(hours=24)).isoformat()
    t_5m = (now - timedelta(minutes=5)).isoformat()

    # 1. High-level KPI aggregations
    try:
        cur.execute("""
            SELECT COUNT(DISTINCT ip) as total FROM (
                SELECT ip FROM traffic_metrics WHERE ip != ''
                UNION
                SELECT ip FROM user_sessions_log WHERE ip != ''
            )
        """)
        row = cur.fetchone()
        total_unique = row["total"] if row else 0
    except Exception:
        total_unique = 0

    try:
        cur.execute("""
            SELECT COUNT(DISTINCT ip) as active_now
            FROM user_sessions_log
            WHERE (is_active = 1 OR ws_active = 1) AND last_seen_at >= ?
        """, (t_5m,))
        row = cur.fetchone()
        active_now = row["active_now"] if row else 0
    except Exception:
        active_now = 0

    try:
        cur.execute("""
            SELECT COUNT(DISTINCT ip) as visited_today
            FROM traffic_metrics
            WHERE timestamp >= ? AND ip != ''
        """, (t_24h,))
        row = cur.fetchone()
        visited_today = row["visited_today"] if row else 0
    except Exception:
        visited_today = 0

    try:
        cur.execute("""
            SELECT COUNT(DISTINCT country_code) as total_countries
            FROM traffic_metrics
            WHERE country_code != '' AND country_code != 'XX'
        """)
        row = cur.fetchone()
        total_countries = row["total_countries"] if row else 0
    except Exception:
        total_countries = 0

    try:
        cur.execute("SELECT COUNT(*) as total_requests FROM traffic_metrics")
        row = cur.fetchone()
        total_requests = row["total_requests"] if row else 0
    except Exception:
        total_requests = 0

    # 2. Main aggregation of all unique visitor IPs
    search_clause = ""
    params = []
    if search and search.strip():
        s = f"%{search.strip().lower()}%"
        search_clause = """
            HAVING (
                LOWER(COALESCE(t.ip, s.ip)) LIKE ? 
                OR LOWER(COALESCE(s.public_id, '')) LIKE ?
                OR LOWER(COALESCE(t.country, s.country, c.country, '')) LIKE ?
                OR LOWER(COALESCE(t.city, s.city, c.city, '')) LIKE ?
                OR LOWER(COALESCE(s.isp, c.isp, c.org, '')) LIKE ?
            )
        """
        params = [s, s, s, s, s]

    query = f"""
        WITH all_ips AS (
            SELECT 
                ip, 
                MIN(timestamp) as first_seen, 
                MAX(timestamp) as last_seen, 
                COUNT(*) as request_count,
                MAX(country) as country, 
                MAX(country_code) as country_code, 
                MAX(city) as city, 
                MAX(asn) as asn
            FROM traffic_metrics
            WHERE ip != ''
            GROUP BY ip
        ),
        all_sessions AS (
            SELECT 
                ip, 
                MIN(started_at) as s_first, 
                MAX(last_seen_at) as s_last,
                MAX(is_active) as is_active, 
                MAX(ws_active) as ws_active,
                MAX(public_id) as public_id, 
                MAX(os) as os, 
                MAX(browser) as browser,
                MAX(device) as device, 
                MAX(country) as country,
                MAX(country_code) as country_code,
                MAX(city) as city,
                MAX(isp) as isp, 
                SUM(message_count) as msg_count
            FROM user_sessions_log
            WHERE ip != ''
            GROUP BY ip
        )
        SELECT 
            COALESCE(t.ip, s.ip) as ip,
            COALESCE(s.public_id, '') as public_id,
            MIN(COALESCE(t.first_seen, s.s_first)) as first_seen,
            MAX(COALESCE(t.last_seen, s.s_last)) as last_seen,
            COALESCE(t.request_count, 1) as request_count,
            COALESCE(s.msg_count, 0) as message_count,
            COALESCE(s.is_active, 0) as is_active,
            COALESCE(s.ws_active, 0) as ws_active,
            COALESCE(NULLIF(t.country, 'Unknown'), NULLIF(s.country, 'Unknown'), NULLIF(c.country, 'Unknown'), 'Unknown') as country,
            COALESCE(NULLIF(t.country_code, 'XX'), NULLIF(s.country_code, 'XX'), NULLIF(c.country_code, 'XX'), 'XX') as country_code,
            COALESCE(NULLIF(t.city, ''), NULLIF(s.city, ''), NULLIF(c.city, ''), '') as city,
            COALESCE(NULLIF(s.isp, ''), NULLIF(c.isp, ''), NULLIF(c.org, ''), '') as isp,
            COALESCE(s.os, '') as os,
            COALESCE(s.browser, '') as browser,
            COALESCE(s.device, '') as device,
            COALESCE(c.risk_score, 0) as risk_score,
            COALESCE(c.risk_level, 'CLEAN') as risk_level,
            COALESCE(c.flag_emoji, '') as flag_emoji,
            (SELECT m.anon_name FROM messages m WHERE m.ip = COALESCE(t.ip, s.ip) ORDER BY m.id DESC LIMIT 1) as anon_name
        FROM all_ips t
        FULL OUTER JOIN all_sessions s ON t.ip = s.ip
        LEFT JOIN ip_intel_cache c ON COALESCE(t.ip, s.ip) = c.ip
        GROUP BY COALESCE(t.ip, s.ip)
        {search_clause}
        ORDER BY last_seen DESC
        LIMIT ? OFFSET ?
    """
    params.extend([limit, offset])

    try:
        cur.execute(query, tuple(params))
        rows = cur.fetchall()
    except Exception as e:
        print(f"[DB] Error querying unique visitor targets: {e}")
        rows = []
    finally:
        conn.close()

    targets = []
    for r in rows:
        d = dict(r)
        ip = (d.get("ip") or "").strip()
        last_seen = d.get("last_seen") or ""
        is_live = bool((d.get("is_active") or d.get("ws_active")) and last_seen >= t_5m)

        ip_info = network_intel.classify_ip(ip)

        country = d.get("country") or "Unknown"
        country_code = d.get("country_code") or "XX"
        city = d.get("city") or ""
        isp = d.get("isp") or ""
        flag = d.get("flag_emoji") or ""

        if ip.startswith("127.") or ip in ("::1", "localhost"):
            country = "Localhost"
            country_code = "LO"
            city = "Host Laptop"
            isp = "Loopback"
            flag = "💻"
        elif network_intel.is_private_ip(ip):
            country = "Private Network"
            country_code = "LAN"
            city = "Internal LAN"
            isp = "RFC 1918 Private"
            flag = "🏠"
        else:
            if not flag or flag == "🌐":
                flag = network_intel.country_code_to_flag(country_code)

        pid = d.get("public_id") or ""
        anon_name = d.get("anon_name")
        avatar_url = None

        if pid:
            animal = animal_avatars.get_animal_for_public_id(pid)
            if not anon_name:
                anon_name = animal.get("handle")
            avatar_url = animal.get("avatar_url")

        if not anon_name:
            if ip_info.get("is_loopback"):
                anon_name = "Host Admin"
            else:
                anon_name = f"Visitor #{ip.split('.')[-1] if '.' in ip else ip[-4:]}"

        if not avatar_url:
            avatar_url = "/static/animals/snow_leopard.jpg"

        targets.append({
            "ip": ip,
            "public_id": pid or "Anon",
            "anon_name": anon_name,
            "avatar_url": avatar_url,
            "first_seen": d.get("first_seen") or "",
            "last_seen": last_seen,
            "request_count": d.get("request_count") or 1,
            "message_count": d.get("message_count") or 0,
            "is_online": is_live,
            "country": country,
            "country_code": country_code,
            "flag_emoji": flag,
            "city": city or "Unknown City",
            "isp": isp or ip_info.get("scope", "Broadband"),
            "scope": ip_info.get("scope_badge", "Public"),
            "os": d.get("os") or "Unknown",
            "browser": d.get("browser") or "Unknown",
            "device": d.get("device") or "Desktop",
            "risk_score": d.get("risk_score") or 0,
            "risk_level": d.get("risk_level") or "CLEAN"
        })

    return {
        "status": "ok",
        "total_unique_visitors": total_unique,
        "active_now": active_now,
        "visited_today": visited_today,
        "total_countries": total_countries,
        "total_requests": total_requests,
        "targets": targets
    }


def get_latest_osint_scan(target: str) -> Optional[Dict[str, Any]]:
    """Retrieve the most recent stored OSINT / Target Detail scan from database for an IP or Public ID."""
    if not target:
        return None
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        
        target_ip = target.strip()
        # If target is a public ID (e.g. 8 chars), resolve to IP first
        if "." not in target_ip and ":" not in target_ip and len(target_ip) <= 16:
            cur.execute("SELECT ip FROM user_sessions_log WHERE public_id = ? ORDER BY last_seen_at DESC LIMIT 1", (target_ip,))
            row = cur.fetchone()
            if row and row["ip"]:
                target_ip = row["ip"]
            else:
                cur.execute("SELECT ip FROM messages WHERE public_id = ? ORDER BY id DESC LIMIT 1", (target_ip,))
                row_msg = cur.fetchone()
                if row_msg and row_msg["ip"]:
                    target_ip = row_msg["ip"]

        cur.execute("SELECT * FROM osint_threat_scans WHERE query_ip = ? ORDER BY id DESC LIMIT 1", (target_ip,))
        row = cur.fetchone()
        conn.close()
        
        if not row:
            return None
            
        d = dict(row)
        raw_json = d.get("raw_intel_json")
        if raw_json:
            try:
                parsed = json.loads(raw_json)
                if isinstance(parsed, dict):
                    parsed["from_db_cache"] = True
                    parsed["stored_at"] = d.get("created_at")
                    return parsed
            except Exception:
                pass
    except Exception as e:
        print(f"[DB] Error retrieving latest OSINT scan: {e}")
    return None

def get_user_server_footprint(target: str) -> Dict[str, Any]:
    """Search for all traces across messages, identities, sessions, feedback, reactions for an IP or Public ID."""
    conn = get_db_connection()
    cur = conn.cursor()

    is_ip_query = "." in target or ":" in target
    where_msg = "ip = ?" if is_ip_query else "public_id = ?"

    # Messages
    cur.execute(f"SELECT post_num, anon_name, public_id, ip, room_id, content, image_path, created_at FROM messages WHERE {where_msg} ORDER BY id DESC LIMIT 50", (target,))
    msgs = [dict(r) for r in cur.fetchall()]

    # Identity info
    cur.execute("SELECT * FROM identities WHERE ip = ?", (target if is_ip_query else "",))
    identity = cur.fetchone()
    identity_data = dict(identity) if identity else {}

    # Sessions
    cur.execute(f"SELECT * FROM user_sessions_log WHERE {'ip = ?' if is_ip_query else 'public_id = ?'} ORDER BY last_seen_at DESC LIMIT 20", (target,))
    sessions = [dict(r) for r in cur.fetchall()]

    # Security events
    cur.execute(f"SELECT * FROM security_events WHERE {'ip = ?' if is_ip_query else 'public_id = ?'} ORDER BY id DESC LIMIT 20", (target,))
    sec_events = [dict(r) for r in cur.fetchall()]

    # Feedback
    cur.execute(f"SELECT * FROM feedbacks WHERE {'ip = ?' if is_ip_query else 'public_id = ?'} ORDER BY id DESC LIMIT 10", (target,))
    feedbacks = [dict(r) for r in cur.fetchall()]

    # Distinct handles & public IDs
    cur.execute(f"SELECT DISTINCT anon_name, public_id, ip FROM messages WHERE {where_msg}", (target,))
    associated_identities = [dict(r) for r in cur.fetchall()]

    # Total counts
    cur.execute(f"SELECT COUNT(*) as count FROM messages WHERE {where_msg}", (target,))
    total_msgs = cur.fetchone()["count"]

    conn.close()

    return {
        "target": target,
        "is_ip": is_ip_query,
        "total_messages": total_msgs,
        "identity": identity_data,
        "recent_messages": msgs,
        "sessions": sessions,
        "security_events": sec_events,
        "feedbacks": feedbacks,
        "associated_identities": associated_identities
    }

def get_retention_days() -> int:
    """Default telemetry retention period is 365 days (1 year)."""
    val = get_setting("telemetry_retention_days", "365")
    try:
        return max(7, int(val))
    except Exception:
        return 365

def set_retention_days(days: int):
    set_setting("telemetry_retention_days", str(days))

def purge_expired_telemetry(retention_days: Optional[int] = None) -> Dict[str, int]:
    """Purge metrics older than configured retention period (default 365 days)."""
    if retention_days is None:
        retention_days = get_retention_days()
    
    cutoff_time = (datetime.utcnow() - timedelta(days=retention_days)).isoformat()
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("DELETE FROM traffic_metrics WHERE timestamp < ?", (cutoff_time,))
    purged_traffic = cur.rowcount

    cur.execute("DELETE FROM security_events WHERE timestamp < ?", (cutoff_time,))
    purged_sec = cur.rowcount

    cur.execute("DELETE FROM user_sessions_log WHERE is_active = 0 AND last_seen_at < ?", (cutoff_time,))
    purged_sessions = cur.rowcount

    cur.execute("DELETE FROM osint_threat_scans WHERE created_at < ?", (cutoff_time,))
    purged_osint = cur.rowcount

    conn.commit()
    conn.close()

    return {
        "purged_traffic": max(0, purged_traffic),
        "purged_security": max(0, purged_sec),
        "purged_sessions": max(0, purged_sessions),
        "purged_osint": max(0, purged_osint),
        "retention_days": retention_days,
        "cutoff_time": cutoff_time
    }


def record_game_heartbeat(game_id: str, ip: str, elapsed_seconds: float = 15.0, event: str = "heartbeat", ua_str: str = "") -> dict:
    """
    Record or accumulate game play time and online status per (game_id, ip).
    Deduplication rule: If the same IP returns to play, do NOT create a new log;
    accumulate play time into the existing record.
    """
    if not game_id:
        game_id = "general"
    clean_game = re.sub(r'[^a-zA-Z0-9_-]', '', str(game_id).lower().strip())[:32] or "general"
    clean_ip = str(ip or "127.0.0.1").strip()
    
    # Cap elapsed_seconds between 0 and 60 seconds per heartbeat
    try:
        elapsed = float(elapsed_seconds)
    except (TypeError, ValueError):
        elapsed = 15.0
    elapsed = max(0.0, min(elapsed, 60.0))
    
    now_ts = time.time()
    now_iso = datetime.utcnow().isoformat()
    
    conn = get_db_connection()
    cur = conn.cursor()
    
    cur.execute("""
        SELECT total_play_seconds, session_count, first_seen, last_active, last_heartbeat_at
        FROM game_analytics
        WHERE game_id = ? AND ip = ?
    """, (clean_game, clean_ip))
    row = cur.fetchone()
    
    if row:
        row_dict = dict(row)
        prev_seconds = float(row_dict.get("total_play_seconds") or 0.0)
        prev_sessions = int(row_dict.get("session_count") or 1)
        prev_heartbeat = float(row_dict.get("last_heartbeat_at") or 0.0)
        
        # If user was gone for > 120 seconds or event is "start", count as returning session
        if (now_ts - prev_heartbeat) > 120.0 or event == "start":
            new_sessions = prev_sessions + 1
            # Add initial increment for this new return session
            new_seconds = prev_seconds + min(elapsed, 15.0)
        else:
            new_sessions = prev_sessions
            new_seconds = prev_seconds + elapsed
            
        cur.execute("""
            UPDATE game_analytics
            SET total_play_seconds = ?,
                session_count = ?,
                last_active = ?,
                last_heartbeat_at = ?
            WHERE game_id = ? AND ip = ?
        """, (new_seconds, new_sessions, now_iso, now_ts, clean_game, clean_ip))
    else:
        # First time this IP is playing this game
        # Extract OS/browser/device if ua_str provided
        os_name, browser_name, device_name = "Other", "Other", "Desktop"
        country_name, city_name = "Unknown", ""
        if ua_str:
            try:
                from analytics_engine import parse_user_agent_fast
                ua_meta = parse_user_agent_fast(ua_str)
                os_name = ua_meta.get("os", "Other")
                browser_name = ua_meta.get("browser", "Other")
                device_name = ua_meta.get("device", "Desktop")
            except Exception:
                pass
        try:
            cur.execute("SELECT country, city FROM ip_intel_cache WHERE ip = ?", (clean_ip,))
            intel_row = cur.fetchone()
            if intel_row:
                country_name = intel_row["country"] or "Unknown"
                city_name = intel_row["city"] or ""
        except Exception:
            pass
            
        cur.execute("""
            INSERT INTO game_analytics (
                game_id, ip, total_play_seconds, session_count,
                first_seen, last_active, last_heartbeat_at,
                user_agent, device, os, browser, country, city
            ) VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            clean_game, clean_ip, max(elapsed, 5.0),
            now_iso, now_iso, now_ts,
            ua_str[:250], device_name, os_name, browser_name, country_name, city_name
        ))
    
    conn.commit()
    
    # Get active users count for this game (active within last 60 seconds)
    active_cutoff = now_ts - 60.0
    cur.execute("""
        SELECT COUNT(DISTINCT ip) as active_count
        FROM game_analytics
        WHERE game_id = ? AND last_heartbeat_at >= ?
    """, (clean_game, active_cutoff))
    active_res = cur.fetchone()
    active_count = active_res["active_count"] if active_res else 1
    
    conn.close()
    return {
        "status": "ok",
        "game_id": clean_game,
        "ip": clean_ip,
        "active_users": active_count
    }







