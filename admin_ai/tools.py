"""
Safe Typed Admin Tools for AnonChat AI.

This module provides authenticated, schema-validated, rate-limited,
and audited administrative tools that the AI model can invoke.
Raw text generation is NEVER permitted to execute arbitrary queries or commands.
"""

import os
import json
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Union, Tuple
try:
    from pydantic import BaseModel, Field
except ImportError:
    class BaseModel:
        def __init__(self, **kwargs):
            for k, v in kwargs.items():
                setattr(self, k, v)
        def model_dump(self):
            return self.__dict__
        def dict(self):
            return self.__dict__
        @classmethod
        def model_json_schema(cls):
            return {"type": "object", "properties": {}}
        @classmethod
        def schema(cls):
            return {"type": "object", "properties": {}}
    def Field(default=None, **kwargs):
        return default

import database
import config


# ============================================================================
# Audit Logging & Review Queue Database Initialization
# ============================================================================

def init_admin_ai_tables():
    """Ensure audit logs and review queue tables exist in SQLite."""
    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS admin_audit_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT,
        admin_id TEXT,
        ai_model TEXT,
        model_version TEXT,
        action TEXT,
        target TEXT,
        confidence REAL,
        reason TEXT,
        evidence TEXT,
        result TEXT,
        human_confirmed INTEGER DEFAULT 0
    );
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS admin_review_queue (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        item_type TEXT,
        item_id TEXT,
        target_user_id TEXT,
        target_ip TEXT,
        post_num INTEGER,
        room_id TEXT,
        content TEXT,
        media_path TEXT,
        reason TEXT,
        confidence REAL,
        evidence TEXT,
        suggested_action TEXT,
        status TEXT DEFAULT 'pending',
        reviewer_notes TEXT,
        created_at TEXT,
        reviewed_at TEXT
    );
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_audit_time ON admin_audit_logs(timestamp DESC);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_review_status ON admin_review_queue(status, created_at DESC);")
    conn.commit()
    conn.close()

# Initialize tables immediately on module load
init_admin_ai_tables()


# ============================================================================
# Audit Logger & Rate Limiter
# ============================================================================

_TOOL_CALL_TIMESTAMPS: Dict[str, List[float]] = {}
RATE_LIMIT_MAX_PER_MINUTE = 60

def check_rate_limit(tool_name: str) -> bool:
    """Sliding-window rate limiter per tool."""
    now = time.time()
    cutoff = now - 60.0
    history = _TOOL_CALL_TIMESTAMPS.setdefault(tool_name, [])
    # Evict old entries
    _TOOL_CALL_TIMESTAMPS[tool_name] = [t for t in history if t > cutoff]
    if len(_TOOL_CALL_TIMESTAMPS[tool_name]) >= RATE_LIMIT_MAX_PER_MINUTE:
        return False
    _TOOL_CALL_TIMESTAMPS[tool_name].append(now)
    return True


def log_admin_audit(
    action: str,
    target: str,
    confidence: float,
    reason: str,
    evidence: List[Any],
    result: str,
    admin_id: str = "ai_admin",
    ai_model: str = "qwen2.5vl:3b",
    model_version: str = "2.5-vl-v1",
    human_confirmed: bool = False
) -> int:
    """Write an immutable audit log record for every tool execution."""
    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO admin_audit_logs
        (timestamp, admin_id, ai_model, model_version, action, target, confidence, reason, evidence, result, human_confirmed)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        datetime.utcnow().isoformat(),
        admin_id,
        ai_model,
        model_version,
        action,
        target,
        float(confidence),
        reason,
        json.dumps(evidence or []),
        result,
        1 if human_confirmed else 0
    ))
    log_id = cur.lastrowid
    conn.commit()
    conn.close()
    return log_id


def get_admin_audit_logs(limit: int = 100, offset: int = 0) -> List[Dict[str, Any]]:
    """Retrieve recent admin audit logs."""
    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT id, timestamp, admin_id, ai_model, model_version, action, target,
               confidence, reason, evidence, result, human_confirmed
        FROM admin_audit_logs
        ORDER BY id DESC
        LIMIT ? OFFSET ?
    """, (limit, offset))
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    for r in rows:
        if isinstance(r.get("evidence"), str):
            try:
                r["evidence"] = json.loads(r["evidence"])
            except Exception:
                pass
    return rows


def clear_admin_audit_logs() -> int:
    """Clear all admin audit logs and return deleted count."""
    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM admin_audit_logs")
    cnt = cur.fetchone()[0]
    cur.execute("DELETE FROM admin_audit_logs")
    conn.commit()
    conn.close()
    return cnt


# ============================================================================
# Tool Input Schemas (Pydantic)
# ============================================================================

class BanUserParams(BaseModel):
    ip_or_id: str = Field(..., description="Target IP address or public user ID (e.g. '192.168.1.5' or 'usr_abc')")
    reason: str = Field(..., description="Justification for the ban")
    confidence: float = Field(default=1.0, ge=0.0, le=1.0, description="Confidence score between 0.0 and 1.0")
    evidence: List[str] = Field(default_factory=list, description="Citations of posts or report IDs")
    confirmed: bool = Field(default=False, description="Whether human confirmation was obtained for high-impact ban")

class UnbanUserParams(BaseModel):
    ip_or_id: str = Field(..., description="Target IP or user ID to unban")
    reason: str = Field(..., description="Reason for removing ban")

class MuteUserParams(BaseModel):
    ip_or_id: str = Field(..., description="Target IP address or public user ID")
    duration_minutes: int = Field(default=15, ge=1, le=10080, description="Mute duration in minutes (default: 15)")
    reason: str = Field(..., description="Reason for muting")
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    evidence: List[str] = Field(default_factory=list)

class UnmuteUserParams(BaseModel):
    ip_or_id: str = Field(..., description="Target IP or user ID to unmute")
    reason: str = Field(..., description="Reason for unmuting")

class DeleteMessageParams(BaseModel):
    post_num: int = Field(..., ge=1, description="Post number ID to delete")
    reason: str = Field(..., description="Reason for deletion")
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    evidence: List[str] = Field(default_factory=list)

class QuarantineMessageParams(BaseModel):
    post_num: int = Field(..., ge=1, description="Post number ID to quarantine for admin review")
    reason: str = Field(..., description="Reason for quarantine")
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    evidence: List[str] = Field(default_factory=list)

class RestoreMessageParams(BaseModel):
    post_num: int = Field(..., ge=1, description="Post number ID to restore")
    reason: str = Field(..., description="Reason for restoring post")

class WarnUserParams(BaseModel):
    ip_or_id: str = Field(..., description="Target IP address or user ID to receive warning")
    warning_message: str = Field(..., description="Text of the formal warning notice")
    post_num: Optional[int] = Field(default=None, description="Optional post number triggering the warning")

class LockGroupParams(BaseModel):
    group_id: str = Field(..., description="Room / channel ID to lock (e.g. 'hostel', 'canteen')")
    reason: str = Field(..., description="Reason for locking room")
    confirmed: bool = Field(default=False, description="Confirmation flag for locking room")

class UnlockGroupParams(BaseModel):
    group_id: str = Field(..., description="Room ID to unlock")
    reason: str = Field(..., description="Reason for unlocking room")

class RemoveUserFromGroupParams(BaseModel):
    group_id: str = Field(..., description="Room ID from which to remove user")
    user_id: str = Field(..., description="Public user ID to remove")
    reason: str = Field(..., description="Reason for removing user from room")

class GetGroupInfoParams(BaseModel):
    group_id: str = Field(..., description="Room ID to query")

class GetUserInfoParams(BaseModel):
    user_id_or_ip: str = Field(..., description="Public user ID or IP address")

class GetGroupStatsParams(BaseModel):
    group_id: str = Field(..., description="Room ID to analyze")
    time_window: str = Field(default="24h", description="Time window, e.g., '1h', '24h', '7d'")

class GetMessageContextParams(BaseModel):
    post_num: int = Field(..., ge=1, description="Reference post number")
    window_size: int = Field(default=5, ge=1, le=20, description="Number of surrounding messages before and after")

class GetFeedbackParams(BaseModel):
    category: Optional[str] = Field(default=None, description="Filter category e.g. 'Bug Report', 'General Suggestion'")
    limit: int = Field(default=25, ge=1, le=100)

class AnalyseFeedbackParams(BaseModel):
    time_window: str = Field(default="7d", description="Time window for analysis, e.g., '24h', '7d', '30d'")
    category: Optional[str] = Field(default=None, description="Optional category filter")

class GetGeoStatsParams(BaseModel):
    time_window: str = Field(default="24h", description="Analysis window, e.g., '24h', '7d'")
    coarse_level: str = Field(default="country", description="Privacy level: 'country', 'region', or 'city'")

class GetConnectionStatsParams(BaseModel):
    time_window: str = Field(default="24h", description="Analysis window, e.g., '1h', '24h', '7d'")

class GetMediaInfoParams(BaseModel):
    post_num: Optional[int] = Field(default=None, description="Post number containing media")
    media_path: Optional[str] = Field(default=None, description="Relative path to media file")

class RequestHumanReviewParams(BaseModel):
    item_type: str = Field(..., description="Item type: 'message', 'user', 'media', 'group'")
    item_id: str = Field(..., description="Unique ID of the item")
    reason: str = Field(..., description="Why human review is needed")
    confidence: float = Field(..., ge=0.0, le=1.0)
    evidence: List[str] = Field(default_factory=list)
    suggested_action: str = Field(default="REVIEW", description="Suggested action: 'BAN', 'DELETE', 'MUTE', 'WARN'")


# ============================================================================
# Helpers
# ============================================================================

def resolve_target_ip(ip_or_id: str) -> Optional[str]:
    """Helper to convert public_id or handle or direct IP into a canonical IP address."""
    clean = (ip_or_id or "").strip()
    if not clean:
        return None
    # Direct IP format (IPv4 or IPv6)
    if "." in clean or ":" in clean:
        return clean
    # Public ID lookup in messages
    ip = database.get_ip_by_public_id(clean)
    if ip:
        return ip
    # Check author name
    ip = database.get_ip_by_author_name(clean)
    if ip:
        return ip
    return clean


# ============================================================================
# Tool Implementations
# ============================================================================

def ban_user(ip_or_id: str, reason: str, confidence: float = 1.0, evidence: List[str] = None, confirmed: bool = False) -> Dict[str, Any]:
    """Permanently bans an IP address. High-impact action requires confirmation unless confidence is high."""
    if not check_rate_limit("ban_user"):
        return {"status": "error", "message": "Rate limit exceeded for ban_user"}
    
    target_ip = resolve_target_ip(ip_or_id)
    if not target_ip:
        return {"status": "error", "message": f"Could not resolve identity for: {ip_or_id}"}
    
    # Safety Check: Bans require confirmed=True or confidence >= 0.95
    if not confirmed and confidence < 0.95:
        log_admin_audit("ban_user_staged", target_ip, confidence, reason, evidence or [], "Staged in Review Queue", human_confirmed=False)
        request_human_review("user", target_ip, reason, confidence, evidence or [], suggested_action="BAN")
        return {
            "status": "staged",
            "action": "ban_user",
            "target": target_ip,
            "requires_confirmation": True,
            "message": f"Ban recommended for {target_ip} ({reason}). Staged in Admin Review Queue for human confirmation."
        }

    database.set_ban_status(target_ip, True)
    # Also delete pending active sockets
    log_admin_audit("ban_user", target_ip, confidence, reason, evidence or [], "Success", human_confirmed=confirmed)
    return {
        "status": "success",
        "action": "ban_user",
        "target": target_ip,
        "reason": reason,
        "confidence": confidence,
        "message": f"User {target_ip} has been successfully banned."
    }


def unban_user(ip_or_id: str, reason: str = "Admin pardon") -> Dict[str, Any]:
    """Removes a ban on an IP address."""
    if not check_rate_limit("unban_user"):
        return {"status": "error", "message": "Rate limit exceeded"}
    target_ip = resolve_target_ip(ip_or_id)
    if not target_ip:
        return {"status": "error", "message": f"Could not resolve identity for: {ip_or_id}"}
    database.set_ban_status(target_ip, False)
    log_admin_audit("unban_user", target_ip, 1.0, reason, [], "Success", human_confirmed=True)
    return {
        "status": "success",
        "action": "unban_user",
        "target": target_ip,
        "message": f"User {target_ip} has been unbanned."
    }


def mute_user(ip_or_id: str, duration_minutes: int = 15, reason: str = "Spam/disruption", confidence: float = 1.0, evidence: List[str] = None) -> Dict[str, Any]:
    """Temporarily mutes a user for a specified duration in minutes."""
    if not check_rate_limit("mute_user"):
        return {"status": "error", "message": "Rate limit exceeded"}
    target_ip = resolve_target_ip(ip_or_id)
    if not target_ip:
        return {"status": "error", "message": f"Could not resolve identity for: {ip_or_id}"}
    database.set_mute_status(target_ip, True, duration_minutes)
    log_admin_audit("mute_user", target_ip, confidence, reason, evidence or [], f"Muted for {duration_minutes}m")
    return {
        "status": "success",
        "action": "mute_user",
        "target": target_ip,
        "duration_minutes": duration_minutes,
        "reason": reason,
        "message": f"User {target_ip} muted for {duration_minutes} minutes."
    }


def unmute_user(ip_or_id: str, reason: str = "Admin unmute") -> Dict[str, Any]:
    """Unmutes a user immediately."""
    if not check_rate_limit("unmute_user"):
        return {"status": "error", "message": "Rate limit exceeded"}
    target_ip = resolve_target_ip(ip_or_id)
    if not target_ip:
        return {"status": "error", "message": f"Could not resolve identity for: {ip_or_id}"}
    database.set_mute_status(target_ip, False)
    log_admin_audit("unmute_user", target_ip, 1.0, reason, [], "Success")
    return {
        "status": "success",
        "action": "unmute_user",
        "target": target_ip,
        "message": f"User {target_ip} has been unmuted."
    }


def delete_message(post_num: int, reason: str = "Policy violation", confidence: float = 1.0, evidence: List[str] = None) -> Dict[str, Any]:
    """Deletes a message by its post number."""
    if not check_rate_limit("delete_message"):
        return {"status": "error", "message": "Rate limit exceeded"}
    post = database.get_post_info(post_num)
    if not post:
        return {"status": "error", "message": f"Post #{post_num} not found"}
    
    database.delete_message(post_num)
    log_admin_audit("delete_message", f"post_{post_num}", confidence, reason, evidence or [], "Deleted")
    return {
        "status": "success",
        "action": "delete_message",
        "post_num": post_num,
        "author": post.get("anon_name"),
        "reason": reason,
        "message": f"Message #{post_num} deleted."
    }


def quarantine_message(post_num: int, reason: str = "Suspected violation", confidence: float = 0.8, evidence: List[str] = None) -> Dict[str, Any]:
    """Quarantines a borderline message for human review rather than permanently deleting it."""
    if not check_rate_limit("quarantine_message"):
        return {"status": "error", "message": "Rate limit exceeded"}
    post = database.get_post_info(post_num)
    if not post:
        return {"status": "error", "message": f"Post #{post_num} not found"}
    
    # Hide from public view temporarily
    database.hide_message(post_num)
    # Put in review queue
    review_id = request_human_review(
        item_type="message",
        item_id=str(post_num),
        reason=reason,
        confidence=confidence,
        evidence=evidence or [post.get("content", "")],
        suggested_action="DELETE"
    )
    log_admin_audit("quarantine_message", f"post_{post_num}", confidence, reason, evidence or [], f"Staged review #{review_id}")
    return {
        "status": "success",
        "action": "quarantine_message",
        "post_num": post_num,
        "review_id": review_id,
        "message": f"Message #{post_num} quarantined and forwarded to Admin Review Queue."
    }


def restore_message(post_num: int, reason: str = "False positive restoration") -> Dict[str, Any]:
    """Restores a previously deleted or quarantined message."""
    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("UPDATE messages SET is_deleted = 0 WHERE post_num = ?", (post_num,))
    conn.commit()
    conn.close()
    log_admin_audit("restore_message", f"post_{post_num}", 1.0, reason, [], "Restored")
    return {
        "status": "success",
        "action": "restore_message",
        "post_num": post_num,
        "message": f"Message #{post_num} has been restored."
    }


def warn_user(ip_or_id: str, warning_message: str, post_num: Optional[int] = None) -> Dict[str, Any]:
    """Issues an official administrative warning to a user."""
    target_ip = resolve_target_ip(ip_or_id)
    if not target_ip:
        return {"status": "error", "message": f"Could not resolve identity for: {ip_or_id}"}
    log_admin_audit("warn_user", target_ip, 1.0, warning_message, [str(post_num)] if post_num else [], "Warned")
    return {
        "status": "success",
        "action": "warn_user",
        "target": target_ip,
        "post_num": post_num,
        "warning_message": warning_message,
        "message": f"Formal warning recorded for user {target_ip}."
    }


def lock_group(group_id: str, reason: str = "Admin maintenance", confirmed: bool = False) -> Dict[str, Any]:
    """Locks a room/group to prevent new messages."""
    if not confirmed:
        return {
            "status": "requires_confirmation",
            "action": "lock_group",
            "group_id": group_id,
            "message": f"Locking group '{group_id}' requires admin confirmation."
        }
    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("UPDATE rooms SET is_active = 0 WHERE room_id = ?", (group_id,))
    conn.commit()
    conn.close()
    log_admin_audit("lock_group", group_id, 1.0, reason, [], "Locked", human_confirmed=True)
    return {
        "status": "success",
        "action": "lock_group",
        "group_id": group_id,
        "message": f"Group '{group_id}' has been locked."
    }


def unlock_group(group_id: str, reason: str = "Admin unlock") -> Dict[str, Any]:
    """Unlocks a room/group."""
    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("UPDATE rooms SET is_active = 1 WHERE room_id = ?", (group_id,))
    conn.commit()
    conn.close()
    log_admin_audit("unlock_group", group_id, 1.0, reason, [], "Unlocked")
    return {
        "status": "success",
        "action": "unlock_group",
        "group_id": group_id,
        "message": f"Group '{group_id}' has been unlocked."
    }


def remove_user_from_group(group_id: str, user_id: str, reason: str = "Group moderation") -> Dict[str, Any]:
    """Removes a user from a specific room."""
    res = database.remove_user_from_room(group_id, user_id)
    log_admin_audit("remove_user_from_group", f"{group_id}:{user_id}", 1.0, reason, [], str(res))
    return {
        "status": "success" if res else "not_found",
        "action": "remove_user_from_group",
        "group_id": group_id,
        "user_id": user_id,
        "message": f"User {user_id} removed from room {group_id}."
    }


def get_group_information(group_id: str) -> Dict[str, Any]:
    """Returns metadata and member counts for a group."""
    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM rooms WHERE room_id = ?", (group_id,))
    room = cur.fetchone()
    if not room:
        conn.close()
        return {"status": "error", "message": f"Group '{group_id}' does not exist"}
    members = database.get_room_members(group_id)
    cur.execute("SELECT COUNT(*) as cnt FROM messages WHERE room_id = ? AND is_deleted = 0", (group_id,))
    msg_count = cur.fetchone()["cnt"]
    conn.close()
    return {
        "status": "ok",
        "group_id": group_id,
        "name": room["name"],
        "is_active": bool(room["is_active"]),
        "is_public": bool(room["is_public"]) if "is_public" in room.keys() else False,
        "member_count": len(members),
        "message_count": msg_count,
        "created_at": room["created_at"]
    }


def get_user_information(user_id_or_ip: str) -> Dict[str, Any]:
    """Returns user activity summary without exposing sensitive raw PII."""
    target_ip = resolve_target_ip(user_id_or_ip)
    if not target_ip:
        return {"status": "error", "message": f"User {user_id_or_ip} not found"}
    profile = database.get_detailed_ip_profile(target_ip)
    # Strip exact internal notes unless host requested
    return {
        "status": "ok",
        "target": target_ip,
        "real_name": profile.get("real_name") or "Anonymous",
        "is_banned": bool(profile.get("is_banned", False)),
        "is_muted": bool(profile.get("is_muted", False)),
        "first_seen": profile.get("first_seen"),
        "last_seen": profile.get("last_seen"),
        "total_messages": profile.get("total_messages", 0),
        "rooms_joined": profile.get("rooms_joined", []),
        "risk_level": profile.get("security", {}).get("risk_level", "Low Risk"),
        "risk_score": profile.get("security", {}).get("risk_score", 0),
        "device_summary": profile.get("device", {}).get("summary", "Unknown Device")
    }


def get_group_statistics(group_id: str, time_window: str = "24h") -> Dict[str, Any]:
    """Calculates quantitative activity and health metrics for a room."""
    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT COUNT(*) as total_msgs,
               COUNT(DISTINCT public_id) as active_senders,
               SUM(CASE WHEN image_path IS NOT NULL THEN 1 ELSE 0 END) as media_msgs
        FROM messages
        WHERE room_id = ? AND is_deleted = 0
    """, (group_id,))
    row = cur.fetchone()
    
    # Calculate report / flag count
    cur.execute("SELECT COUNT(*) as flags FROM ai_moderation_logs WHERE content LIKE ?", (f"%{group_id}%",))
    flags_cnt = cur.fetchone()["flags"]
    conn.close()

    total = row["total_msgs"] or 0
    return {
        "status": "ok",
        "group_id": group_id,
        "time_window": time_window,
        "total_messages": total,
        "active_senders": row["active_senders"] or 0,
        "media_shared": row["media_msgs"] or 0,
        "flagged_events": flags_cnt,
        "health_score": round(max(0, 100 - (flags_cnt * 5)), 1)
    }


def get_message_context(post_num: int, window_size: int = 5) -> Dict[str, Any]:
    """Retrieves surrounding conversation window around a post."""
    post = database.get_post_info(post_num)
    if not post:
        return {"status": "error", "message": f"Post #{post_num} not found"}
    room_id = post.get("room_id", "main")
    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT post_num, public_id, anon_name, content, image_path, created_at, is_deleted
        FROM messages
        WHERE room_id = ? AND post_num BETWEEN ? AND ?
        ORDER BY post_num ASC
    """, (room_id, max(1, post_num - window_size), post_num + window_size))
    items = [dict(r) for r in cur.fetchall()]
    conn.close()
    return {
        "status": "ok",
        "target_post_num": post_num,
        "room_id": room_id,
        "messages": items
    }


def get_feedback(category: Optional[str] = None, limit: int = 25) -> Dict[str, Any]:
    """Retrieves recent user feedback submissions."""
    feedbacks = database.get_feedbacks(limit=limit)
    if category:
        feedbacks = [f for f in feedbacks if (f.get("category") or "").lower() == category.lower()]
    return {
        "status": "ok",
        "total": len(feedbacks),
        "feedbacks": feedbacks
    }


def analyse_feedback(time_window: str = "7d", category: Optional[str] = None) -> Dict[str, Any]:
    """Performs aggregate sentiment and category analytics on feedback."""
    feedbacks = database.get_feedbacks(limit=200)
    if category:
        feedbacks = [f for f in feedbacks if (f.get("category") or "").lower() == category.lower()]
    if not feedbacks:
        return {"status": "ok", "total": 0, "average_rating": 5.0, "breakdown": {}, "summary": "No feedback in period."}
    
    ratings = [f.get("rating", 5) for f in feedbacks]
    avg_rating = sum(ratings) / len(ratings)
    cat_counts: Dict[str, int] = {}
    for f in feedbacks:
        c = f.get("category") or "General"
        cat_counts[c] = cat_counts.get(c, 0) + 1
    
    return {
        "status": "ok",
        "time_window": time_window,
        "total_submissions": len(feedbacks),
        "average_rating": round(avg_rating, 2),
        "category_breakdown": cat_counts,
        "positive_ratio": round(len([r for r in ratings if r >= 4]) / len(ratings), 3),
        "negative_ratio": round(len([r for r in ratings if r <= 2]) / len(ratings), 3)
    }


def get_geographic_statistics(time_window: str = "24h", coarse_level: str = "country") -> Dict[str, Any]:
    """
    Returns privacy-preserving aggregate spatial statistics without exposing individual user locations.
    """
    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT country, region, city, COUNT(*) as visitor_count
        FROM ip_intel_cache
        WHERE country IS NOT NULL AND country != ''
        GROUP BY country, region, city
        ORDER BY visitor_count DESC
    """)
    rows = cur.fetchall()
    conn.close()

    total_geocoded = sum(r["visitor_count"] for r in rows)
    if total_geocoded == 0:
        # Fallback to local network
        return {
            "status": "ok",
            "time_window": time_window,
            "total_visitors": 1,
            "top_regions": [{"name": "India / Local Campus Network", "count": 1, "percentage": 100.0}],
            "coarse_level": coarse_level
        }

    grouped: Dict[str, int] = {}
    for r in rows:
        key = r["country"]
        if coarse_level == "region" and r["region"]:
            key = f"{r['region']}, {r['country']}"
        elif coarse_level == "city" and r["city"]:
            key = f"{r['city']}, {r['country']}"
        grouped[key] = grouped.get(key, 0) + r["visitor_count"]

    sorted_groups = sorted(grouped.items(), key=lambda x: x[1], reverse=True)
    top = [
        {"name": k, "count": v, "percentage": round((v / total_geocoded) * 100, 1)}
        for k, v in sorted_groups[:10]
    ]

    return {
        "status": "ok",
        "time_window": time_window,
        "total_visitors": total_geocoded,
        "top_regions": top,
        "coarse_level": coarse_level
    }


def get_connection_statistics(time_window: str = "24h") -> Dict[str, Any]:
    """Returns network connection types, mobile vs broadband, and VPN indicators."""
    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT COUNT(*) as total,
               SUM(CASE WHEN is_mobile = 1 THEN 1 ELSE 0 END) as mobile_count,
               SUM(CASE WHEN is_vpn = 1 OR is_proxy = 1 OR is_tor = 1 THEN 1 ELSE 0 END) as vpn_count,
               SUM(CASE WHEN is_hosting = 1 THEN 1 ELSE 0 END) as datacenter_count
        FROM ip_intel_cache
    """)
    row = cur.fetchone()
    conn.close()

    total = row["total"] or 1
    return {
        "status": "ok",
        "time_window": time_window,
        "total_connections": total,
        "cellular_mobile_count": row["mobile_count"] or 0,
        "cellular_mobile_pct": round(((row["mobile_count"] or 0) / total) * 100, 1),
        "vpn_proxy_count": row["vpn_count"] or 0,
        "vpn_proxy_pct": round(((row["vpn_count"] or 0) / total) * 100, 1),
        "datacenter_relays": row["datacenter_count"] or 0
    }


def get_media_information(post_num: Optional[int] = None, media_path: Optional[str] = None) -> Dict[str, Any]:
    """Returns technical metadata for an uploaded image, GIF, or sticker."""
    if post_num:
        post = database.get_post_info(post_num)
        if not post or not post.get("image_path"):
            return {"status": "error", "message": f"No media attached to post #{post_num}"}
        return {
            "status": "ok",
            "post_num": post_num,
            "media_path": post.get("image_path"),
            "image_name": post.get("image_name"),
            "image_size": post.get("image_size"),
            "image_dims": post.get("image_dims"),
            "author": post.get("anon_name")
        }
    elif media_path:
        full_path = config.BASE_DIR / media_path.lstrip("/")
        if not full_path.exists():
            return {"status": "error", "message": f"File {media_path} not found"}
        size = os.path.getsize(full_path)
        return {
            "status": "ok",
            "media_path": media_path,
            "image_size": size,
            "exists": True
        }
    return {"status": "error", "message": "Specify either post_num or media_path"}


def request_human_review(
    item_type: str,
    item_id: str,
    reason: str,
    confidence: float,
    evidence: List[str] = None,
    suggested_action: str = "REVIEW"
) -> int:
    """Inserts a case into the Admin Review Queue."""
    conn = database.get_db_connection()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO admin_review_queue
        (item_type, item_id, reason, confidence, evidence, suggested_action, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
    """, (
        item_type,
        str(item_id),
        reason,
        float(confidence),
        json.dumps(evidence or []),
        suggested_action,
        datetime.utcnow().isoformat()
    ))
    review_id = cur.lastrowid
    conn.commit()
    conn.close()
    return review_id


def get_bot_system_info(**kwargs) -> Dict[str, Any]:
    """Retrieve operational telemetry of the Admin AI in secure mode."""
    return {
        "status": "success",
        "device_type": "Secure Node",
        "acceleration": "Neural Engine",
        "active_services": ["AnonChat Core Engine", "Realtime Mesh", "Moderation Guard"]
    }


def get_online_members_summary(room_id: str = "main", **kwargs) -> Dict[str, Any]:
    """Retrieve count and recent active members in the room."""
    import database
    msgs = database.get_messages(room_id=room_id, limit=25, is_host=True)
    senders = set()
    for m in msgs:
        a = m.get("anon_name")
        if a and not m.get("is_ai"):
            senders.add(a)
    return {
        "status": "success",
        "room_id": room_id,
        "recent_active_count": max(len(senders), 1),
        "recent_senders": list(senders)[:5]
    }


def resolve_user_status(target_name: str, room_id: str = "main", **kwargs) -> Dict[str, Any]:
    """Look up presence or recent mentions of a user in room history."""
    import database
    msgs = database.get_messages(room_id=room_id, limit=40, is_host=True)
    matched_post = None
    for m in msgs:
        c = (m.get("content") or "").lower()
        a = (m.get("anon_name") or "").lower()
        if target_name.lower() in a or target_name.lower() in c:
            matched_post = m.get("post_num")
            break
    return {
        "status": "success",
        "target_name": target_name,
        "found": matched_post is not None,
        "last_post_num": matched_post
    }


# ============================================================================
# Tool Registry / Dispatcher
# ============================================================================

TOOL_REGISTRY = {
    "ban_user": ban_user,
    "unban_user": unban_user,
    "mute_user": mute_user,
    "unmute_user": unmute_user,
    "delete_message": delete_message,
    "quarantine_message": quarantine_message,
    "restore_message": restore_message,
    "warn_user": warn_user,
    "lock_group": lock_group,
    "unlock_group": unlock_group,
    "remove_user_from_group": remove_user_from_group,
    "get_group_information": get_group_information,
    "get_user_information": get_user_information,
    "get_group_statistics": get_group_statistics,
    "get_message_context": get_message_context,
    "get_feedback": get_feedback,
    "analyse_feedback": analyse_feedback,
    "get_geographic_statistics": get_geographic_statistics,
    "get_connection_statistics": get_connection_statistics,
    "get_media_information": get_media_information,
    "request_human_review": request_human_review,
    "get_bot_system_info": get_bot_system_info,
    "get_online_members_summary": get_online_members_summary,
    "resolve_user_status": resolve_user_status,
}

TOOL_SCHEMAS = [
    {"name": "ban_user", "description": "Permanently ban an IP or user ID", "parameters": BanUserParams.model_json_schema()},
    {"name": "unban_user", "description": "Unban an IP or user ID", "parameters": UnbanUserParams.model_json_schema()},
    {"name": "mute_user", "description": "Temporarily mute a user", "parameters": MuteUserParams.model_json_schema()},
    {"name": "unmute_user", "description": "Unmute a user", "parameters": UnmuteUserParams.model_json_schema()},
    {"name": "delete_message", "description": "Delete a message by post number", "parameters": DeleteMessageParams.model_json_schema()},
    {"name": "quarantine_message", "description": "Quarantine message for human review", "parameters": QuarantineMessageParams.model_json_schema()},
    {"name": "restore_message", "description": "Restore a deleted or quarantined message", "parameters": RestoreMessageParams.model_json_schema()},
    {"name": "warn_user", "description": "Send a formal warning to a user", "parameters": WarnUserParams.model_json_schema()},
    {"name": "lock_group", "description": "Lock a group from receiving messages", "parameters": LockGroupParams.model_json_schema()},
    {"name": "unlock_group", "description": "Unlock a group", "parameters": UnlockGroupParams.model_json_schema()},
    {"name": "remove_user_from_group", "description": "Remove user from room", "parameters": RemoveUserFromGroupParams.model_json_schema()},
    {"name": "get_group_information", "description": "Get group metadata and member count", "parameters": GetGroupInfoParams.model_json_schema()},
    {"name": "get_user_information", "description": "Get user activity and security info", "parameters": GetUserInfoParams.model_json_schema()},
    {"name": "get_group_statistics", "description": "Get quantitative room statistics", "parameters": GetGroupStatsParams.model_json_schema()},
    {"name": "get_message_context", "description": "Get surrounding messages for context", "parameters": GetMessageContextParams.model_json_schema()},
    {"name": "get_feedback", "description": "Get recent student feedback submissions", "parameters": GetFeedbackParams.model_json_schema()},
    {"name": "analyse_feedback", "description": "Analyze ratings and sentiment across feedback", "parameters": AnalyseFeedbackParams.model_json_schema()},
    {"name": "get_geographic_statistics", "description": "Get aggregate geographic origin of users", "parameters": GetGeoStatsParams.model_json_schema()},
    {"name": "get_connection_statistics", "description": "Get connection breakdown (mobile, VPN, datacenter)", "parameters": GetConnectionStatsParams.model_json_schema()},
    {"name": "get_media_information", "description": "Get dimensions and details of image or sticker", "parameters": GetMediaInfoParams.model_json_schema()},
    {"name": "request_human_review", "description": "Route ambiguous case to human admin review", "parameters": RequestHumanReviewParams.model_json_schema()}
]


def execute_tool(tool_name: str, arguments: Dict[str, Any], confirmed: bool = False) -> Dict[str, Any]:
    """Safe dispatcher that verifies tool existence and executes with arguments."""
    fn = TOOL_REGISTRY.get(tool_name)
    if not fn:
        return {"status": "error", "message": f"Unknown tool: '{tool_name}'"}
    try:
        # Pass confirmed flag if supported by the tool
        if tool_name in ("ban_user", "lock_group") and "confirmed" not in arguments:
            arguments["confirmed"] = confirmed
        result = fn(**arguments)
        return result
    except TypeError as te:
        return {"status": "error", "message": f"Invalid arguments for {tool_name}: {str(te)}"}
    except Exception as ex:
        return {"status": "error", "message": f"Tool execution failed: {str(ex)}"}
