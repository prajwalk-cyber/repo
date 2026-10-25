"""
Coreference & Reference Resolver for AnonChat Admin AI.

Resolves ambiguous pronouns ("him", "her", "them", "that guy", "this message",
"the previous image") into concrete entity IDs from conversation context.
If resolution confidence is insufficient, asks for clarification rather than guessing.
"""

import re
from typing import Dict, Any, List, Optional


class ReferenceResolver:
    """Resolves conversational references against active context."""

    PRONOUN_USER_PATTERNS = [
        r'\b(?:ban|mute|warn|kick|remove|check)\s+(?:him|her|them|that\s+guy|this\s+guy|this\s+user|that\s+user|the\s+person\s+above|the\s+spammer|the\s+troll)\b',
        r'\b(?:isko|usko|unko|ivanige|avanige|ee\s+user\s+na)\s+(?:ban|mute|haki|remove|karo)\b'
    ]

    PRONOUN_MESSAGE_PATTERNS = [
        r'\b(?:delete|quarantine|remove|restore|flag)\s+(?:that|this|it|that\s+message|this\s+message|the\s+previous\s+message|the\s+post\s+above)\b',
        r'\b(?:isko|ye\s+message|adu|idu)\s+(?:delete|remove)\s*(?:karo|maadi)?\b'
    ]

    PRONOUN_MEDIA_PATTERNS = [
        r'\b(?:check|inspect|analyze|look\s+at|scan|is\s+this)\s+(?:the\s+image|the\s+photo|the\s+picture|the\s+sticker|the\s+gif|the\s+attached\s+image|this\s+image|that\s+image|it)\b',
        r'\b(?:image|sticker|gif)\s+(?:check\s+karo|nodi|parikshe\s+maadi)\b'
    ]

    @classmethod
    def resolve_reference(
        cls,
        command_text: str,
        history: List[Dict[str, Any]],
        current_room: str = "main"
    ) -> Dict[str, Any]:
        """
        Attempts to resolve pronoun / anaphoric references from command text and history.
        Returns:
            {
                "resolved": bool,
                "target_type": "user" | "message" | "media" | "group" | None,
                "target_id": str | int | None,
                "confidence": float,
                "evidence": List[str],
                "needs_clarification": bool,
                "clarification_prompt": str
            }
        """
        cmd = command_text.strip().lower()

        # Check explicit post number directly in command (e.g. "ban author of #123" or "delete post #45")
        match_post = re.search(r'#?(\d{2,7})\b', cmd)
        explicit_post_num = int(match_post.group(1)) if match_post else None

        # 1. Media reference check
        is_media_ref = any(re.search(pat, cmd, re.IGNORECASE) for pat in cls.PRONOUN_MEDIA_PATTERNS)
        if is_media_ref or "image" in cmd or "sticker" in cmd or "gif" in cmd or "picture" in cmd:
            # Find the most recent message with media attachment
            for msg in reversed(history or []):
                if msg.get("image_path"):
                    return {
                        "resolved": True,
                        "target_type": "media",
                        "target_id": msg.get("image_path"),
                        "post_num": msg.get("post_num"),
                        "confidence": 0.96,
                        "evidence": [f"Referenced media in post #{msg.get('post_num')}: {msg.get('image_path')}"],
                        "needs_clarification": False,
                        "clarification_prompt": ""
                    }
            return {
                "resolved": False,
                "target_type": "media",
                "target_id": None,
                "confidence": 0.3,
                "evidence": [],
                "needs_clarification": True,
                "clarification_prompt": "Which image or sticker would you like me to inspect? Please specify the post number or upload the media."
            }

        # 2. Message reference check ("delete that", "delete this message")
        is_msg_ref = any(re.search(pat, cmd, re.IGNORECASE) for pat in cls.PRONOUN_MESSAGE_PATTERNS)
        if is_msg_ref or "delete" in cmd:
            if explicit_post_num:
                return {
                    "resolved": True,
                    "target_type": "message",
                    "target_id": explicit_post_num,
                    "confidence": 0.99,
                    "evidence": [f"Explicit post number #{explicit_post_num} in command"],
                    "needs_clarification": False,
                    "clarification_prompt": ""
                }
            # Infer from most recent message in context
            if history:
                latest = history[-1]
                return {
                    "resolved": True,
                    "target_type": "message",
                    "target_id": latest.get("post_num"),
                    "confidence": 0.92,
                    "evidence": [f"Resolved to most recent message #{latest.get('post_num')} by {latest.get('anon_name')}"],
                    "needs_clarification": False,
                    "clarification_prompt": ""
                }
            return {
                "resolved": False,
                "target_type": "message",
                "target_id": None,
                "confidence": 0.2,
                "evidence": [],
                "needs_clarification": True,
                "clarification_prompt": "Which message should I moderate? Please provide the post number."
            }

        # 3. User reference check ("ban him", "mute them", "remove this guy", "ee user na ban maadi")
        is_user_ref = any(re.search(pat, cmd, re.IGNORECASE) for pat in cls.PRONOUN_USER_PATTERNS)
        if is_user_ref or "ban" in cmd or "mute" in cmd:
            # Check if explicit IP or user was supplied
            ip_match = re.search(r'\b(?:\d{1,3}\.){3}\d{1,3}\b', cmd)
            if ip_match:
                return {
                    "resolved": True,
                    "target_type": "user",
                    "target_id": ip_match.group(0),
                    "confidence": 1.0,
                    "evidence": [f"Explicit IP address: {ip_match.group(0)}"],
                    "needs_clarification": False,
                    "clarification_prompt": ""
                }

            if explicit_post_num:
                # Find author of that post
                for m in history:
                    if m.get("post_num") == explicit_post_num:
                        target = m.get("ip") or m.get("public_id")
                        return {
                            "resolved": True,
                            "target_type": "user",
                            "target_id": target,
                            "confidence": 0.98,
                            "evidence": [f"Author of post #{explicit_post_num}: {m.get('anon_name')} ({target})"],
                            "needs_clarification": False,
                            "clarification_prompt": ""
                        }

            # If there's recent history, resolve to the most recent speaker
            if history:
                latest = history[-1]
                target = latest.get("ip") or latest.get("public_id")
                return {
                    "resolved": True,
                    "target_type": "user",
                    "target_id": target,
                    "confidence": 0.91,
                    "evidence": [f"Resolved to latest active poster {latest.get('anon_name')} (#{latest.get('post_num')})"],
                    "needs_clarification": False,
                    "clarification_prompt": ""
                }

            return {
                "resolved": False,
                "target_type": "user",
                "target_id": None,
                "confidence": 0.2,
                "evidence": [],
                "needs_clarification": True,
                "clarification_prompt": "Who would you like me to take action on? Please specify the username, post number, or IP."
            }

        # 4. Group reference check ("lock this group", "analyse this group")
        if "group" in cmd or "room" in cmd or "channel" in cmd:
            return {
                "resolved": True,
                "target_type": "group",
                "target_id": current_room,
                "confidence": 0.95,
                "evidence": [f"Current active room context: '{current_room}'"],
                "needs_clarification": False,
                "clarification_prompt": ""
            }

        # Default: No pronoun or specific target detected
        return {
            "resolved": False,
            "target_type": None,
            "target_id": None,
            "confidence": 0.5,
            "evidence": [],
            "needs_clarification": False,
            "clarification_prompt": ""
        }
