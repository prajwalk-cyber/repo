"""
Feedback Collector & Privacy Filter for AnonChat Continuous Learning.

Safely captures moderation feedback, user reports, and administrative corrections.
Applies automated PII detection, deduplication, and staging into the human review queue.
Never feeds raw, unvalidated chats directly into training corpora.
"""

import re
import json
import hashlib
from datetime import datetime, timezone
from typing import Dict, Any, Optional

import database

# Regex for PII detection and redaction
PHONE_RE = re.compile(r'(?:\+?\d{1,3}[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b|(?:\+?91[\s-]?)?[6-9]\d{9}\b')
IP_RE = re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}\b')
EMAIL_RE = re.compile(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b')


class FeedbackCollector:
    """Collects, anonymizes, and stages feedback for administrator review."""

    @staticmethod
    def redact_pii(text: str) -> str:
        """Strips sensitive identifiers to preserve privacy."""
        if not text:
            return ""
        redacted = PHONE_RE.sub("[REDACTED_PHONE]", text)
        redacted = IP_RE.sub("[REDACTED_IP]", redacted)
        redacted = EMAIL_RE.sub("[REDACTED_EMAIL]", redacted)
        return redacted

    @staticmethod
    def compute_hash(text: str) -> str:
        """Generates content hash for deduplication."""
        return hashlib.sha256(text.strip().lower().encode("utf-8")).hexdigest()

    @classmethod
    def record_moderation_event(
        cls,
        post_num: int,
        content: str,
        media_path: Optional[str],
        room_id: str,
        ai_verdict: Dict[str, Any],
        language: str = "en"
    ) -> int:
        """
        Stages an AI moderation event into the Admin Review Queue.
        """
        clean_content = cls.redact_pii(content)
        category = ai_verdict.get("category", "SAFE")
        severity = ai_verdict.get("severity", "NONE")
        confidence = float(ai_verdict.get("confidence", 1.0))
        reason = ai_verdict.get("reason", "Automated scan")

        conn = database.get_db_connection()
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO admin_review_queue
            (item_type, item_id, post_num, room_id, content, media_path, reason, confidence, suggested_action, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
        """, (
            "message",
            str(post_num),
            post_num,
            room_id,
            clean_content,
            media_path,
            reason,
            confidence,
            category,
            datetime.now(timezone.utc).isoformat()
        ))
        queue_id = cur.lastrowid
        conn.commit()
        conn.close()
        return queue_id

    @classmethod
    def record_admin_correction(
        cls,
        post_num: int,
        original_content: str,
        ai_category: str,
        human_corrected_category: str,
        human_notes: str,
        language: str = "en"
    ) -> Dict[str, Any]:
        """
        Records an explicit admin correction (e.g., False Positive fix or missed violation).
        This becomes candidate training data.
        """
        clean_content = cls.redact_pii(original_content)
        sample = {
            "language": language,
            "task": "moderation",
            "input": clean_content,
            "post_num": post_num,
            "ai_prediction": ai_category,
            "human_label": human_corrected_category,
            "human_notes": human_notes,
            "confidence": 1.0,
            "source": "admin_correction",
            "timestamp": datetime.now(timezone.utc).isoformat()
        }

        # Save to reviewed candidate dataset
        candidate_file = database.config.BASE_DIR / "datasets" / "feedback" / "admin_corrections.jsonl"
        candidate_file.parent.mkdir(parents=True, exist_ok=True)
        with open(candidate_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(sample, ensure_ascii=False) + "\n")

        return {"status": "ok", "message": "Correction recorded for continuous learning pipeline."}
