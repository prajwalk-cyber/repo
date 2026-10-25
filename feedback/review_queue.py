"""
Human-in-the-Loop Admin Review Queue.

Provides administrator adjudication operations:
- Approve: Confirms the AI verdict and action
- Reject: Reverses the AI verdict (records a False Positive correction)
- Modify: Updates the classification or assigned severity
- Escalate: Flags item for higher-level dean/proctor review
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, List, Optional

import database

BASE_DIR = Path(__file__).resolve().parent.parent
REVIEWED_DATASET_FILE = BASE_DIR / "datasets" / "feedback" / "reviewed_training_pool.jsonl"


class ReviewQueueManager:
    """Manages pending review items and extracts labeled continuous-learning data."""

    @staticmethod
    def get_pending_items(limit: int = 50) -> List[Dict[str, Any]]:
        """Retrieves items awaiting administrator review."""
        return ReviewQueueManager.get_items(status="pending", limit=limit)

    @staticmethod
    def get_items(status: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        """Retrieves items from the review queue with optional status filter."""
        conn = database.get_db_connection()
        cur = conn.cursor()
        if status:
            cur.execute("""
                SELECT id, item_type, item_id, target_user_id, target_ip, post_num, room_id, content, media_path,
                       reason, confidence, evidence, suggested_action, status, reviewer_notes, created_at, reviewed_at
                FROM admin_review_queue
                WHERE status = ?
                ORDER BY id DESC
                LIMIT ?
            """, (status.lower(), limit))
        else:
            cur.execute("""
                SELECT id, item_type, item_id, target_user_id, target_ip, post_num, room_id, content, media_path,
                       reason, confidence, evidence, suggested_action, status, reviewer_notes, created_at, reviewed_at
                FROM admin_review_queue
                ORDER BY id DESC
                LIMIT ?
            """, (limit,))
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    @staticmethod
    def get_stats() -> Dict[str, Any]:
        """Get summary counts of review queue items."""
        conn = database.get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT status, COUNT(*) FROM admin_review_queue GROUP BY status")
        counts = dict(cur.fetchall())
        conn.close()
        return {
            "pending": counts.get("pending", 0),
            "approved": counts.get("approve", 0) + counts.get("approved", 0),
            "rejected": counts.get("reject", 0) + counts.get("rejected", 0),
            "modified": counts.get("modify", 0) + counts.get("modified", 0),
            "escalated": counts.get("escalate", 0) + counts.get("escalated", 0),
            "total": sum(counts.values())
        }

    @classmethod
    def resolve_item(
        cls,
        queue_id: int,
        admin_action: str,  # 'APPROVE', 'REJECT', 'MODIFY', 'ESCALATE'
        human_label: str = "",
        reviewer_notes: str = "",
        language: str = "en"
    ) -> Dict[str, Any]:
        """
        Resolves an item and creates a high-quality human-verified training sample.
        """
        action = admin_action.upper().strip()
        conn = database.get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT * FROM admin_review_queue WHERE id = ?", (queue_id,))
        item = cur.fetchone()
        if not item:
            conn.close()
            return {"status": "error", "message": f"Review item #{queue_id} not found"}

        now_str = datetime.now(timezone.utc).isoformat()
        cur.execute("""
            UPDATE admin_review_queue
            SET status = ?, reviewer_notes = ?, reviewed_at = ?
            WHERE id = ?
        """, (action.lower(), f"{human_label}: {reviewer_notes}", now_str, queue_id))
        conn.commit()
        conn.close()

        # Determine authoritative label
        final_label = human_label if human_label else item["suggested_action"]
        if action == "REJECT":
            final_label = "SAFE"  # Administrative pardon indicates item was actually safe

        # Append to human-labeled training dataset
        sample = {
            "language": language,
            "task": "moderation",
            "input": item["content"],
            "media_path": item["media_path"],
            "context": f"room:{item['room_id']}",
            "expected_output": final_label,
            "human_label": final_label,
            "reviewer_action": action,
            "notes": reviewer_notes,
            "confidence": 1.0,
            "source": "admin_review",
            "timestamp": now_str
        }

        REVIEWED_DATASET_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(REVIEWED_DATASET_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(sample, ensure_ascii=False) + "\n")

        return {
            "status": "success",
            "queue_id": queue_id,
            "action": action,
            "final_label": final_label,
            "message": f"Item #{queue_id} adjudicated as {final_label}. Training sample recorded."
        }
