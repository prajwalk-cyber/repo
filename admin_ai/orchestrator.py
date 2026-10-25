"""
Admin AI Orchestrator for AnonChat.

Coordinates intent recognition across multilingual/mixed-language inputs,
coreference resolution, policy evaluation, and safe typed tool execution.
"""

import re
import os
import json
import urllib.request
import urllib.error
from typing import Dict, Any, List, Optional, Tuple

from admin_ai.tools import execute_tool, resolve_target_ip
from context.reference_resolver import ReferenceResolver
from context.manager import ContextManager
from admin_ai.policy_engine import PolicyEngine
from vision.pipeline import MediaPipeline

OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
DEFAULT_MODEL = os.getenv("OLLAMA_DEFAULT_MODEL", "qwen2.5vl:3b")


class AdminAIOrchestrator:
    """Master reasoning and execution pipeline for the AnonChat Admin AI."""

    @classmethod
    def parse_intent(cls, prompt: str) -> Dict[str, Any]:
        """
        Extracts semantic intent, candidate tool, and extracted arguments from English,
        Indian native scripts (Kannada, Hindi, Telugu, Tamil, Malayalam, Bengali),
        or mixed Romanized phrasing (Hinglish, Kanglish, Tanglish).
        """
        p = prompt.strip().lower()

        # Helper argument extractors
        match_ip = re.search(r'\b(?:\d{1,3}\.){3}\d{1,3}\b', prompt)
        extracted_ip = match_ip.group(0) if match_ip else None

        match_post = re.search(r'#?(\d{2,7})\b', prompt)
        extracted_post_num = int(match_post.group(1)) if match_post else None

        match_min = re.search(r'(\d+)\s*(?:min|minute)', p)
        extracted_minutes = int(match_min.group(1)) if match_min else 15

        extracted_room = "main"
        for r in ["cse", "hostel", "mech", "canteen", "main"]:
            if r in p:
                extracted_room = r
                break

        # ====================================================================
        # 1. Geographic Analytics Intents
        # ====================================================================
        if any(w in p for w in [
            "where are most users", "where is the most user", "connected from", "geographic",
            "country has the most", "top countries", "user location", "spatial",
            "top cities", "connection map", "outside visitors connecting",
            "kaha se connect", "elli inda connect", "yenga irundhu",
            "ಎಲ್ಲಿಂದ ಸಂಪರ್ಕ", "ಕहाँ से जुड़े", "कहाँ से", "उपयोगकर्ता कहाँ", "ఎక్కడి నుండి కనెక్ట్", "எங்கிருந்து இணை"
        ]):
            return {
                "intent": "GET_GEOGRAPHIC_STATISTICS",
                "tool": "get_geographic_statistics",
                "confidence": 0.98,
                "args": {"time_window": "24h", "coarse_level": "country"}
            }

        # ====================================================================
        # 2. Connection / Device Behaviour Intents
        # ====================================================================
        if any(w in p for w in [
            "connection statistics", "connection stats", "vpn", "proxy", "datacenter",
            "suspicious behaviour", "suspicious behavior", "bot traffic", "mobile vs wifi",
            "network stats", "device behaviour", "flood patterns", "automated", "bots"
        ]):
            return {
                "intent": "GET_CONNECTION_STATISTICS",
                "tool": "get_connection_statistics",
                "confidence": 0.96,
                "args": {"time_window": "24h"}
            }

        # ====================================================================
        # 3. Feedback Analytics Intents
        # ====================================================================
        if ("feedback" in p and any(w in p for w in ["analys", "analyz", "summary", "statistic", "stats", "rating", "report", "breakdown", "check", "bol", "review", "student"])) or any(w in p for w in [
            "analyse feedback", "analyze feedback", "feedback summary", "feedback statistics",
            "what are students saying", "user ratings", "feedback ratings", "feedback report",
            "average feedback rating", "feedback breakdown", "feedback check", "feedback kya bol"
        ]):
            return {
                "intent": "ANALYSE_FEEDBACK",
                "tool": "analyse_feedback",
                "confidence": 0.97,
                "args": {"time_window": "7d"}
            }

        if any(w in p for w in ["get feedback", "show feedback", "list feedback", "read feedback", "feedback nodi", "recent feedback", "show recent feedback"]):
            return {
                "intent": "GET_FEEDBACK",
                "tool": "get_feedback",
                "confidence": 0.96,
                "args": {"limit": 25}
            }

        # ====================================================================
        # 4. Group / Room Analytics & Moderation Intents
        # ====================================================================
        # Check UNLOCK before LOCK
        if any(w in p for w in [
            "unlock group", "unlock room", "unlock the room", "open group", "group unlock maadi",
            "room unlock karo", "unlock this group", "ಅನ್‌ಲಾಕ್", "खोलें"
        ]):
            return {
                "intent": "UNLOCK_GROUP",
                "tool": "unlock_group",
                "confidence": 0.97,
                "args": {"group_id": extracted_room, "reason": "Admin unlock"}
            }

        if any(w in p for w in [
            "lock group", "lock this group", "lock room", "lock the room", "lock the hostel", "close group",
            "group lock maadi", "room lock karo", "room lock", "lock maadi", "ಲಾಕ್ ಮಾಡಿ", "बंद करें"
        ]):
            return {
                "intent": "LOCK_GROUP",
                "tool": "lock_group",
                "confidence": 0.95,
                "args": {"group_id": extracted_room, "reason": "Administrative lockdown", "confirmed": False}
            }

        if any(w in p for w in [
            "analyse this group", "analyze this group", "analyze group", "group stats", "group statistics",
            "room statistics", "who is causing problems in this group", "group health",
            "is the group becoming toxic", "room health", "handle groups efficiently",
            "ಗುಂಪನ್ನು ವಿಶ್ಲೇಷಿಸಿ", "ವಿಶ್ಲೇಷಿಸಿ", "विश्लेषण", "ಗ್ರುಪ್ ಕಾ ವಿಶ್ಲೇಷಣ", "group stats check"
        ]) or (("group" in p or "room" in p) and any(w in p for w in ["stats", "statistic", "health", "efficiently"])):
            return {
                "intent": "GET_GROUP_STATISTICS",
                "tool": "get_group_statistics",
                "confidence": 0.96,
                "args": {"group_id": extracted_room, "time_window": "24h"}
            }

        if any(w in p for w in ["group info", "group information", "room info", "about this group", "how many members in this group"]):
            return {
                "intent": "GET_GROUP_INFORMATION",
                "tool": "get_group_information",
                "confidence": 0.97,
                "args": {"group_id": extracted_room}
            }

        # ====================================================================
        # 5. Media (Image / Sticker / GIF) Inspection Intents
        # ====================================================================
        if any(w in p for w in [
            "check this gif", "check that gif", "inspect gif", "analyse this image", "analyze this image",
            "look at the attached image", "is this sticker inappropriate", "scan image", "scan this photo",
            "check this sticker", "photo check", "image check karo", "sticker nodi", "gif parikshe"
        ]):
            return {
                "intent": "INSPECT_MEDIA",
                "tool": "get_media_information",
                "confidence": 0.95,
                "args": {}
            }

        # ====================================================================
        # 6. User Moderation Intents (Unban / Ban / Unmute / Mute / Warn)
        # ====================================================================
        # Check UNBAN before BAN
        if any(w in p for w in [
            "unban", "remove ban", "ban thegiri", "ban hatao", "pardon", "ಬ್ಯಾನ್ ತೆಗೆಯಿರಿ", "बैन हटाओ"
        ]):
            args = {"reason": "Admin pardon"}
            if extracted_ip:
                args["ip_or_id"] = extracted_ip
            return {
                "intent": "UNBAN_USER",
                "tool": "unban_user",
                "confidence": 0.98,
                "args": args
            }

        # Check BAN
        if any(w in p for w in [
            "ban user", "ban this user", "permanently ban", "ban him", "ban her", "ban them", "ban that user",
            "ban this guy", "isko ban", "usko ban", "ivanige ban", "avanige ban", "ee user na ban",
            "eeyanni ban", "ivana ban", "ivane ban", "ban karo", "ban haki", "ban pannu", "ban cheyyi",
            "ನಿಷೇಧಿಸಿ", "ಬ್ಯಾನ್", "बैन करें", "बैन करो", "నిషేధించండి", "தடை செய்", "നിരോധിക്കുക", "ব্যান করুন"
        ]) or (p == "ban" or p.startswith("ban ")):
            args = {"reason": "Violation of community standards", "confirmed": False}
            if extracted_ip:
                args["ip_or_id"] = extracted_ip
            return {
                "intent": "BAN_USER",
                "tool": "ban_user",
                "confidence": 0.96,
                "args": args
            }

        # Check UNMUTE before MUTE
        if any(w in p for w in ["unmute", "unmute karo", "unmute maadi", "ಅನ್‌ಮ್ಯೂಟ್"]):
            args = {"reason": "Admin unmute"}
            if extracted_ip:
                args["ip_or_id"] = extracted_ip
            return {
                "intent": "UNMUTE_USER",
                "tool": "unmute_user",
                "confidence": 0.98,
                "args": args
            }

        # Check MUTE
        if any(w in p for w in [
            "mute user", "mute this user", "mute him", "mute her", "mute them", "mute that user", "mute this guy",
            "silence user", "silence", "isko mute", "usko mute", "ivanige mute", "avanige mute", "ivanannu mute",
            "mute karo", "mute maadi", "mute pannu", "mute pannunga", "mute cheyyi", "silent karo",
            "ಮ್ಯೂಟ್ ಹಾಕಿ", "ಮ್ಯೂಟ್ ಮಾಡಿ", "म्यूट करो", "మ్యూట్ చేయండి", "மியூட் செய்"
        ]) or (p == "mute" or p.startswith("mute ")):
            args = {"duration_minutes": extracted_minutes, "reason": "Spam/disruption"}
            if extracted_ip:
                args["ip_or_id"] = extracted_ip
            return {
                "intent": "MUTE_USER",
                "tool": "mute_user",
                "confidence": 0.95,
                "args": args
            }

        if any(w in p for w in ["warn user", "warn this user", "warn him", "send warning", "warn karo", "hecharike kodi"]) or (p == "warn"):
            args = {"warning_message": "Please observe campus guidelines and respectful communication."}
            if extracted_ip:
                args["ip_or_id"] = extracted_ip
            return {
                "intent": "WARN_USER",
                "tool": "warn_user",
                "confidence": 0.95,
                "args": args
            }

        # ====================================================================
        # 7. Message Moderation Intents (Restore / Quarantine / Delete)
        # ====================================================================
        if any(w in p for w in ["restore message", "restore post", "undo delete", "restore maadi", "restore"]):
            args = {"reason": "Admin restored"}
            if extracted_post_num:
                args["post_num"] = extracted_post_num
            return {
                "intent": "RESTORE_MESSAGE",
                "tool": "restore_message",
                "confidence": 0.97,
                "args": args
            }

        if any(w in p for w in ["quarantine message", "quarantine", "quarantine that", "stage post", "stage for review", "stage for admin review"]):
            args = {"reason": "Suspected infraction pending review"}
            if extracted_post_num:
                args["post_num"] = extracted_post_num
            return {
                "intent": "QUARANTINE_MESSAGE",
                "tool": "quarantine_message",
                "confidence": 0.92,
                "args": args
            }

        if any(w in p for w in [
            "delete message", "delete post", "delete this message", "delete that message", "delete that", "delete it",
            "remove message", "remove that message", "remove post", "ye message delete", "ee message na delete",
            "intha message ah delete", "delete karo", "ಅಳಿಸಿ", "हटाएं", "डिलीट करो", "తొలగించండి", "நீக்கு"
        ]) or (p in ("delete", "remove") or p.startswith("delete ")):
            args = {"reason": "Content violation"}
            if extracted_post_num:
                args["post_num"] = extracted_post_num
            return {
                "intent": "DELETE_MESSAGE",
                "tool": "delete_message",
                "confidence": 0.95,
                "args": args
            }

        # ====================================================================
        # 8. User Investigation Intents
        # ====================================================================
        if any(w in p for w in [
            "check this user", "user info", "who is this user", "investigate user", "look up user",
            "profile of", "user details", "ee user yaaru", "ye banda kaun hai"
        ]):
            args = {}
            if extracted_ip:
                args["user_id_or_ip"] = extracted_ip
            return {
                "intent": "GET_USER_INFORMATION",
                "tool": "get_user_information",
                "confidence": 0.95,
                "args": args
            }

        # ====================================================================
        # 9. Bot System / Hardware Inquiries
        # ====================================================================
        if any(w in p for w in [
            "device you are operating", "device are you operating", "what device are you on",
            "which device are you running", "hardware specs", "system specs", "operating system",
            "are you running on laptop", "what machine is this", "device specs", "gpu info"
        ]):
            return {
                "intent": "QUERY_BOT_SYSTEM_INFO",
                "tool": "get_bot_system_info",
                "confidence": 0.98,
                "args": {}
            }

        # ====================================================================
        # 10. Presence & Active Users Inquiries
        # ====================================================================
        if any(w in p for w in [
            "is someone online", "is anyone online", "who is online", "anyone here",
            "koi online hai", "koi hai", "yaaru online idira", "online members"
        ]):
            return {
                "intent": "QUERY_ONLINE_MEMBERS",
                "tool": "get_online_members_summary",
                "confidence": 0.98,
                "args": {"room_id": extracted_room}
            }

        # ====================================================================
        # 11. User Lookup / Status Inquiries (e.g. "what happen to arun")
        # ====================================================================
        match_user_query = re.search(r'(?:what happen(?:ed)? to|where is|who is|kaha gaya|yelli hodha)\s+([a-zA-Z0-9_-]+)', p)
        if match_user_query:
            target_name = match_user_query.group(1).lower()
            if target_name not in ("the", "this", "my", "your", "a", "an", "all", "our", "device", "server", "group", "room", "most", "user", "users"):
                return {
                    "intent": "RESOLVE_USER_STATUS",
                    "tool": "resolve_user_status",
                    "confidence": 0.95,
                    "args": {"target_name": target_name, "room_id": extracted_room}
                }

        # ====================================================================
        # 12. Direct Abusive Attack or Vulgarity Directed at Admin / Board
        # ====================================================================
        if any(w in p for w in ["fuck you", "stfu", "shut up", "fuck off", "teri maa", "madarchod", "bhenchod", "chutiya", "gandu", "get lost"]):
            return {
                "intent": "DIRECT_ABUSE",
                "tool": "warn_user",
                "confidence": 0.99,
                "args": {"warning_message": "Personal attacks and abusive language violate AnonChat guidelines."}
            }

        # Semantic abuse & threat check using Laya Fast Decision Engine (100+ languages)
        try:
            from moderation.laya_engine import LayaModerator, is_laya_available
            if is_laya_available():
                l_res = LayaModerator.evaluate_text(prompt)
                if l_res and l_res.get("violation_detected"):
                    cat = l_res.get("category", "")
                    if cat in ("HARASSMENT", "THREATS", "HATE_SPEECH"):
                        return {
                            "intent": "DIRECT_ABUSE",
                            "tool": "warn_user",
                            "confidence": l_res.get("confidence", 0.90),
                            "args": {"warning_message": "Personal attacks and abusive language violate AnonChat guidelines."}
                        }
        except Exception:
            pass

        # Default conversational intent
        return {
            "intent": "CONVERSATION",
            "tool": None,
            "confidence": 0.90,
            "args": {}
        }

    @classmethod
    def process_command(
        cls,
        command_text: str,
        current_room: str = "main",
        history: List[Dict[str, Any]] = None,
        confirmed: bool = False
    ) -> Dict[str, Any]:
        """
        End-to-end processing: Intent Parsing -> Coreference Resolution -> Tool Dispatch -> Casual Explanation.
        """
        if history is None:
            history = ContextManager.get_room_context(current_room, limit=10)["history"]

        parsed = cls.parse_intent(command_text)
        intent = parsed["intent"]
        tool_name = parsed["tool"]
        tool_args = parsed["args"].copy()
        confidence = parsed["confidence"]

        # If pure conversation, return without tool invocation
        if intent == "CONVERSATION" or not tool_name:
            return {
                "intent": "CONVERSATION",
                "tool_executed": None,
                "result": None,
                "reply": cls.generate_casual_chat_reply(command_text, history),
                "needs_clarification": False
            }

        # Check if bare command without required targets and without context (e.g. "ban", "mute", "delete")
        has_direct_arg = any(k in tool_args for k in ("ip_or_id", "post_num"))
        if not has_direct_arg and not history and intent in ("BAN_USER", "MUTE_USER", "DELETE_MESSAGE", "WARN_USER", "QUARANTINE_MESSAGE"):
            return {
                "intent": intent,
                "tool_executed": None,
                "result": None,
                "reply": f"Which user or message would you like me to take action on? Please specify the username, post number, or IP.",
                "needs_clarification": True
            }

        # Coreference & Entity Resolution
        resolution = ReferenceResolver.resolve_reference(command_text, history, current_room)
        if resolution["needs_clarification"] and not has_direct_arg:
            return {
                "intent": intent,
                "tool_executed": None,
                "result": None,
                "reply": resolution["clarification_prompt"],
                "needs_clarification": True
            }

        # Inject resolved entities into tool arguments if missing
        if resolution["resolved"]:
            target_type = resolution["target_type"]
            target_id = resolution["target_id"]
            if target_type == "user" and "ip_or_id" not in tool_args:
                tool_args["ip_or_id"] = str(target_id)
            elif target_type == "message" and "post_num" not in tool_args:
                tool_args["post_num"] = int(target_id)
            elif target_type == "group" and "group_id" not in tool_args:
                tool_args["group_id"] = str(target_id)
            elif target_type == "media":
                tool_args["media_path"] = str(target_id)
                if resolution.get("post_num"):
                    tool_args["post_num"] = resolution.get("post_num")

        # Execute safe typed tool
        execution_result = execute_tool(tool_name, tool_args, confirmed=confirmed)

        # Generate natural, friendly response explaining what was done
        casual_reply = cls.format_casual_response(intent, tool_name, tool_args, execution_result)

        return {
            "intent": intent,
            "tool_executed": tool_name,
            "tool_args": tool_args,
            "confidence": confidence,
            "result": execution_result,
            "reply": casual_reply,
            "needs_clarification": False
        }

    @staticmethod
    def format_casual_response(intent: str, tool_name: str, args: Dict[str, Any], result: Dict[str, Any]) -> str:
        """Formats the tool result into a natural, conversational response."""
        if result.get("status") == "error":
            return f"Heads up, I ran into an issue: {result.get('message')}"

        if result.get("status") == "staged" or result.get("requires_confirmation"):
            return f"Got it. I've staged this action ({tool_name}) in the Admin Review Queue so you can review the evidence before confirming."

        if intent == "GET_GEOGRAPHIC_STATISTICS":
            top = result.get("top_regions", [])
            total = result.get("total_visitors", 0)
            if not top:
                return f"Currently all active users are connected from our direct local campus network."
            top_str = ", ".join([f"{r['name']} ({r['percentage']}%)" for r in top[:3]])
            return f"Looking at the network map right now: we've got {total} total connections. The majority are from {top_str}."

        if intent == "GET_CONNECTION_STATISTICS":
            tot = result.get("total_connections", 0)
            mob = result.get("cellular_mobile_pct", 0)
            vpn = result.get("vpn_proxy_pct", 0)
            return f"Checked connection telemetry: across {tot} visitors, {mob}% are on mobile data (4G/5G) and {vpn}% are routed via VPN/proxy."

        if intent == "ANALYSE_FEEDBACK":
            avg = result.get("average_rating", 5.0)
            tot = result.get("total_submissions", 0)
            pos = int(result.get("positive_ratio", 1.0) * 100)
            return f"Analyzed student feedback ({tot} responses): overall rating sits at {avg}/5 stars, with {pos}% positive reviews."

        if intent == "GET_GROUP_STATISTICS":
            msgs = result.get("total_messages", 0)
            senders = result.get("active_senders", 0)
            score = result.get("health_score", 100)
            return f"Here's the pulse on group '{args.get('group_id')}': {msgs} messages across {senders} active participants. Channel health score is {score}/100."

        if intent == "BAN_USER":
            return f"Done. Banned user {result.get('target')} from the board ({args.get('reason', 'Policy violation')})."

        if intent == "MUTE_USER":
            return f"All set. Muted user {result.get('target')} for {result.get('duration_minutes', 15)} minutes."

        if intent == "DELETE_MESSAGE":
            return f"Message #{result.get('post_num')} has been removed from the board."

        if intent == "LOCK_GROUP":
            return f"Group '{args.get('group_id')}' is now locked. Visitors cannot post until unlocked."

        if intent == "QUERY_BOT_SYSTEM_INFO":
            return "AnonChat AI community moderator is running with standard acceleration, monitoring room traffic and community safety live."

        if intent == "QUERY_ONLINE_MEMBERS":
            cnt = result.get("recent_active_count", 1)
            senders = result.get("recent_senders", [])
            sender_str = f" Recent chatter includes: {', '.join(senders[:3])}." if senders else ""
            return f"Yes! There are active participants chatting on AnonChat right now.{sender_str} Feel free to join in!"

        if intent == "RESOLVE_USER_STATUS":
            t_name = args.get("target_name", "that user").capitalize()
            if result.get("found"):
                p_num = result.get("last_post_num")
                return f"{t_name} was active earlier in the room (recent post #{p_num})."
            return f"{t_name} hasn't posted in this room recently — you can check the other rooms (CSE, Hostel) or ask around!"

        if intent == "DIRECT_ABUSE":
            return "⚠️ Please keep discussions respectful. Abusive language and personal attacks violate AnonChat guidelines."

        # Default friendly confirmation
        return result.get("message") or f"Action {tool_name} completed successfully."

    @staticmethod
    def generate_casual_chat_reply(prompt: str, history: List[Dict[str, Any]]) -> str:
        """Generates friendly, human-like chat reply when no tool invocation is needed."""
        low = prompt.lower().strip()

        # Hindi / Hinglish casual banter
        if "kya karna" in low or "kya kare" in low:
            return "Kuch khas nahi bhai, chill chal raha hai! College ke updates dekh lo ya dosto ke sath chat karo."
        if any(w in low for w in ["kya scene", "kya haal", "kya chal"]):
            return "Sab chill chal raha hai bhai! Tu bata, college aur padhai kaisi chal rahi hai?"
        if any(w in low for w in ["bhai", "yaar", "suno", "arre"]) and len(low) < 25:
            return "Haan bhai, bolo! Kya chal raha hai?"

        # Kannada / Kanglish casual banter
        if any(w in low for w in ["hegidya", "hegidira", "chennagid"]):
            return "Chennagiddini guru! Neevu hegidira? Exam tension yenu ilva?"
        if any(w in low for w in ["yeno guru", "enu samachara", "macha"]):
            return "Yenu illa macha, full chill! Neevu yenu madtidira?"

        # Telugu / Tamil greetings
        if any(w in low for w in ["ela unnaru", "bagunnara", "enti bro"]):
            return "Antha baagane undi bro! Meeru ela unnaru?"
        if any(w in low for w in ["epdi irukkeenga", "vanakkam", "enna bro"]):
            return "Nalla irukken bro! Neenga epdi irukkeenga?"

        # Standard greetings
        if any(w in low for w in ["hi", "hello", "hlo", "hey", "sup", "yo", "namaste"]):
            return "Hey there! How's your day going?"

        if "thank" in low or "ty" in low or "tysm" in low:
            return "Anytime! Let me know if you need anything else."

        return "Doing great! Feel free to chat or let me know if you need anything managed on the board."
