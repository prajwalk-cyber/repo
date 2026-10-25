"""
Context Manager for AnonChat AI.

Maintains bounded conversation windows, message histories, and active room telemetry
without overwhelming model token budgets or violating data minimization rules.
"""

from typing import Dict, Any, List, Optional
import database


class ContextManager:
    """Manages short-term conversation context for room moderation and admin chats."""

    @staticmethod
    def get_room_context(room_id: str = "main", limit: int = 15) -> Dict[str, Any]:
        """
        Retrieves recent active messages, room metadata, and active speaker list.
        """
        messages = database.get_messages(room_id=room_id, limit=limit, is_host=True)
        # Format clean chronological history
        formatted_history: List[Dict[str, Any]] = []
        for m in reversed(messages):
            formatted_history.append({
                "post_num": m.get("post_num"),
                "public_id": m.get("public_id"),
                "anon_name": m.get("anon_name"),
                "content": m.get("content"),
                "image_path": m.get("image_path"),
                "created_at": m.get("created_at"),
                "reply_to": m.get("reply_to"),
                "ip": m.get("ip")
            })

        return {
            "room_id": room_id,
            "message_count": len(formatted_history),
            "history": formatted_history
        }

    @staticmethod
    def format_history_for_prompt(history: List[Dict[str, Any]]) -> str:
        """Formats conversation history into structured prompt context."""
        if not history:
            return "(No recent messages in this room)"
        lines = []
        for msg in history:
            num = msg.get("post_num")
            name = msg.get("anon_name", "Anonymous")
            txt = msg.get("content") or ""
            media = f" [Attached Media: {msg.get('image_path')}]" if msg.get("image_path") else ""
            reply = f" (in reply to #{msg.get('reply_to')})" if msg.get("reply_to") else ""
            lines.append(f"[Post #{num}] {name}{reply}: {txt}{media}")
        return "\n".join(lines)
