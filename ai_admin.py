import os
import re
import json
import time
import base64
import asyncio
import urllib.request
import urllib.error
from pathlib import Path
from typing import List, Dict, Any, Optional

import config
import database
import animal_avatars

def resolve_uploaded_file_path(image_path: str) -> Optional[Path]:
    """Resolves an image URL path to its on-disk Path in clean or raw uploads."""
    if not image_path:
        return None
    rel = image_path.lstrip("/")
    if rel.startswith("uploads/"):
        filename = rel[len("uploads/"):]
        clean_file = config.CLEAN_UPLOAD_DIR / filename
        if clean_file.is_file():
            return clean_file
        raw_file = config.UPLOAD_DIR / filename
        if raw_file.is_file():
            return raw_file
    p = config.BASE_DIR / rel
    if p.is_file():
        return p
    return None

OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
DEFAULT_MODEL = os.getenv("OLLAMA_DEFAULT_MODEL", "qwen-anonchat-admin")
_ollama_semaphore = asyncio.Semaphore(2)

# Regex for instant pre-screening of high-severity safety violations (< 1ms)
PHONE_REGEX = re.compile(
    r'(?:\+?\d{1,3}[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b|(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}\b|(?:\+?91[\s-]?)?[6-9]\d{9}\b'
)
IP_LOGGER_REGEX = re.compile(
    r'\b(?:https?://)?(?:[a-zA-Z0-9-]+\.)*(?:iplogger\.(?:org|com|ru)|grabify\.link|blasze\.com|2no\.co|yip\.su|partpicker\.site|leaklookup\.com|bit\.ly/.*doxx?)\b',
    re.IGNORECASE
)
THREAT_REGEX = re.compile(
    r'\b(?:i(?:\'ll|\s+will|\s+am\s+going\s+to)?\s+(?:kill|murder|slit|shoot|bomb|burn\s+down)\s+you|kill\s+yourself|kys)\b',
    re.IGNORECASE
)

# Innocent Greetings & Standard Casual Chit-chat
BENIGN_GREETINGS_RE = re.compile(
    r'^(?:hlo+|hello+|hi+|heyy+|sup|yo+|namaste|gm|gn|good\s+morning|good\s+night|wassup|what\'?s\s+up|kaise\s+ho|kya\s+haal|kya\s+scene|bhai|bro|dude|buddy|yaar|dost|sir|madam)[\s!?.~:)]*$',
    re.IGNORECASE
)

# Harmless Laughter, Emoji & Internet Reactions
BENIGN_REACTIONS_RE = re.compile(
    r'^(?:lol+|lmao+|rofl+|haha+|hehe+|xd+|wtff?|omg|bruh|nice|cool|great|awesome|ok+|okay|k|yes|no|yep|nope|sure|done|fine|alright|thanks|thx|ty|tysm|welcome|bye|cya)[\s!?.~:)]*$',
    re.IGNORECASE
)

# Random typing, typos, or keyboard mashing (e.g. 'jhgf', 'giuf', 'hootxo', 'asdf')
KEYBOARD_MASH_RE = re.compile(
    r'^[a-z]{2,14}$',
    re.IGNORECASE
)

THREAT_KEYWORDS = {
    'kill', 'murder', 'shoot', 'bomb', 'slit', 'stab', 'rape', 'acid', 'die', 'kys',
    'beat you', 'hit you', 'destroy you', 'burn down', 'cut your', 'strangle', 'suicide'
}

SLUR_KEYWORDS = {
    'nigger', 'nigga', 'faggot', 'fag', 'kike', 'chink', 'spic',
    'bhenchod', 'benchod', 'benchode', 'bhenchode', 'behenchod', 'behen chode', 'bc',
    'madarchod', 'madarchode', 'madharchod', 'maderchod', 'mc',
    'chutiya', 'chutiye', 'chootiya', 'chutya', 'choot', 'chut',
    'lowday', 'laude', 'lawda', 'lavde', 'loda', 'lauda', 'lund',
    'bhosdike', 'bsdk', 'bhosdk', 'bhosadike',
    'randi', 'randwa', 'raand', 'randee',
    'gandu', 'gaandu', 'gandfat', 'gandmasti', 'gaand',
    'harami', 'haramkhor', 'kamine', 'kamina',
    'fuck', 'fucking', 'bitch', 'asshole', 'motherfucker', 'bastard', 'cunt',
    'dick', 'pussy', 'whore', 'slut', 'teri maa',
    'bolimaga', 'bolimakla', 'huch sule', 'soole magane', 'bewarse', 'bevarsi'
}


def is_benign_message(text: str) -> bool:
    """
    Check if a message is an innocent greeting, reaction, or harmless casual text.
    These messages should NEVER be deleted or penalized.
    """
    if not text:
        return True
    s = text.strip()
    if len(s) == 0:
        return True
    low = s.lower()

    # Never whitelist text that contains explicit threat or severe slur keywords or vulgarity/toxicity
    from moderation.guard import FalsePositiveGuard
    if (any(k in low for k in THREAT_KEYWORDS) or
            any(k in low for k in SLUR_KEYWORDS) or
            any(sk in low for sk in FalsePositiveGuard.SEVERE_SLURS) or
            FalsePositiveGuard.has_vulgarity(s) or
            FalsePositiveGuard.has_toxicity(s)):
        return False

    # Never whitelist phone numbers or phishing URLs
    if PHONE_REGEX.search(s) or IP_LOGGER_REGEX.search(s) or re.search(r'https?://', s):
        return False

    # 1. Greetings
    if BENIGN_GREETINGS_RE.match(s):
        return True

    # 2. Reactions / laughter
    if BENIGN_REACTIONS_RE.match(s):
        return True

    # 3. Harmless short keyboard typing / typos (e.g. 'jhgf', 'giuf', 'hootxo', 'asdf')
    if KEYBOARD_MASH_RE.match(s):
        return True

    # 4. Pure emoji or punctuation (e.g. '😂', '👍', '???', '...')
    if re.fullmatch(r'[\W_]+', s):
        return True

    # 5. Very short harmless words / questions under 20 chars without abusive words
    if len(s) <= 20 and re.fullmatch(r'[a-zA-Z0-9\s!?.,~:)\'-]+', s):
        return True

    return False


def verify_moderation_verdict(text: str, reason: str) -> bool:
    """
    Sanity check to prevent small LLMs (0.5B/1.5B) from hallucinating false deletions
    on normal messages like 'Hlo', 'jhgf', 'Sex', etc.
    Requires factual signals in the text corresponding to the claimed violation.
    """
    if is_benign_message(text):
        return False

    low = text.lower()
    r_low = reason.lower()

    # 1. If flagged for threats, require at least one threat keyword
    if 'threat' in r_low or 'violenc' in r_low:
        if not any(k in low for k in THREAT_KEYWORDS):
            return False

    # 2. If flagged for hate speech / slurs / harassment / profanity, require at least one slur/abuse indicator
    if any(k in r_low for k in ['hate', 'slur', 'harass', 'abusive', 'profan', 'vulgar', 'toxic']):
        from moderation.guard import FalsePositiveGuard
        if not (any(k in low for k in SLUR_KEYWORDS) or
                any(sk in low for sk in FalsePositiveGuard.SEVERE_SLURS) or
                FalsePositiveGuard.has_vulgarity(text) or
                FalsePositiveGuard.has_toxicity(text)):
            return False

    # 3. If flagged for doxxing, require digits (phone/pin) or address keywords
    if 'dox' in r_low or 'phone' in r_low or 'address' in r_low:
        has_digits = len(re.findall(r'\d', low)) >= 7
        if not has_digits and not any(k in low for k in ['address', 'street', 'hostel', 'room no']):
            return False

    # 4. If flagged for phishing / malicious links, require a URL or domain
    if 'phish' in r_low or 'link' in r_low or 'logger' in r_low:
        if not re.search(r'https?://|[a-z0-9-]+\.[a-z]{2,}', low):
            return False

    return True



_ollama_alive_cache: tuple[bool, float] = (False, 0.0)

def check_ollama_alive(timeout: float = 1.0, cache_ttl: float = 4.0) -> bool:
    """Check if Ollama server is answering on port 11434 with TTL caching to avoid spamming connections."""
    global _ollama_alive_cache
    now = time.time()
    if now - _ollama_alive_cache[1] < cache_ttl:
        return _ollama_alive_cache[0]
    try:
        req = urllib.request.Request(f"{OLLAMA_HOST}/api/tags", headers={"User-Agent": "AnonChat-AI/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as response:
            alive = (response.status == 200)
            _ollama_alive_cache = (alive, now)
            return alive
    except Exception:
        _ollama_alive_cache = (False, now)
        return False


_models_cache: tuple[List[str], float] = ([], 0.0)

def get_available_models(timeout: float = 1.5, cache_ttl: float = 10.0) -> List[str]:
    """Retrieve list of locally installed models from Ollama with TTL caching."""
    global _models_cache
    now = time.time()
    if _models_cache[0] and (now - _models_cache[1] < cache_ttl):
        return _models_cache[0]
    try:
        req = urllib.request.Request(f"{OLLAMA_HOST}/api/tags", headers={"User-Agent": "AnonChat-AI/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as response:
            if response.status == 200:
                data = json.loads(response.read().decode("utf-8"))
                models = [m.get("name") for m in data.get("models", []) if m.get("name")]
                _models_cache = (models, now)
                return models
    except Exception:
        pass
    return _models_cache[0] if _models_cache[0] else []


def resolve_model_name(requested_model: Optional[str]) -> str:
    """Resolve model name against locally installed Ollama models, handling tag variations."""
    if not requested_model:
        return get_best_admin_model()
    req = requested_model.strip()
    available = get_available_models(0.8)
    if not available:
        return req
    if req in available:
        return req
    # Check with :latest
    if f"{req}:latest" in available:
        return f"{req}:latest"
    # Check without :latest
    if req.endswith(":latest") and req[:-7] in available:
        return req[:-7]
    # Prefix / base name matching (e.g. "qwen2.5:3b" or "qwen-anonchat-admin")
    req_base = req.split(":")[0].lower()
    for m in available:
        m_base = m.split(":")[0].lower()
        if req.lower() == m.lower() or req_base == m_base or m.lower().startswith(req.lower()):
            return m
    return req


def get_fast_moderation_model() -> str:
    """Return the fastest available model for real-time live message moderation."""
    configured = database.get_setting("ai_automod_model")
    if configured:
        return resolve_model_name(configured)
    models = get_available_models(0.8)
    for preferred in ["qwen2.5-guard:3b", "qwen2.5:3b", "qwen2.5:1.5b", "qwen-anonchat-admin", "qwen2.5vl:3b"]:
        if preferred in models:
            return preferred
    return DEFAULT_MODEL


def get_best_admin_model() -> str:
    """Return the most capable and responsive model available for admin actions and chatting."""
    configured = database.get_setting("ai_chat_model") or database.get_setting("ai_admin_model")
    if configured:
        return resolve_model_name(configured)
    models = get_available_models(0.8)
    for preferred in ["qwen-anonchat-admin:latest", "qwen-anonchat-admin", "qwen2.5:3b", "qwen2.5vl:3b", "qwen2.5-vl:3b", "qwen2.5:1.5b", "qwen3:4b", "qwen2.5:0.5b", "llama3.2:3b"]:
        if preferred in models:
            return preferred
    return models[0] if models else DEFAULT_MODEL


def get_gpu_info() -> Dict[str, Any]:
    """Check GPU hardware and whether Ollama is utilizing CUDA."""
    info = {
        "has_nvidia_gpu": False,
        "gpu_name": "Unknown",
        "vram_mb": 0,
        "cuda_package_installed": False,
        "ollama_using_gpu": False,
        "status_text": "CPU Mode",
        "guidance": ""
    }
    # Check if libggml-cuda exists in /usr/lib/ollama/
    try:
        if os.path.exists("/usr/lib/ollama"):
            for fname in os.listdir("/usr/lib/ollama"):
                if "cuda" in fname.lower() and fname.endswith(".so"):
                    info["cuda_package_installed"] = True
                    break
    except Exception:
        pass

    # Check nvidia-smi
    try:
        import subprocess
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=gpu_name,memory.total", "--format=csv,noheader,nounits"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=1.5
        )
        if res.returncode == 0 and res.stdout.strip():
            parts = [x.strip() for x in res.stdout.strip().split("\n")[0].split(",")]
            info["has_nvidia_gpu"] = True
            info["gpu_name"] = parts[0]
            if len(parts) > 1 and parts[1].isdigit():
                info["vram_mb"] = int(parts[1])
    except Exception:
        pass

    # Check Ollama /api/ps for active model VRAM usage
    try:
        req = urllib.request.Request(f"{OLLAMA_HOST}/api/ps", headers={"User-Agent": "AnonChat-AI/1.0"})
        with urllib.request.urlopen(req, timeout=1.0) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                for m in data.get("models", []):
                    if m.get("size_vram", 0) > 0 or "gpu" in str(m.get("processor", "")).lower():
                        info["ollama_using_gpu"] = True
                        break
    except Exception:
        pass

    if info["ollama_using_gpu"]:
        info["status_text"] = f"GPU Active ({info['gpu_name']})"
    elif info["has_nvidia_gpu"]:
        if info["cuda_package_installed"]:
            info["status_text"] = f"GPU Ready ({info['gpu_name']})"
        else:
            info["status_text"] = f"CPU Mode (Install ollama-cuda)"
            info["guidance"] = "Arch Linux requires the 'ollama-cuda' package to enable NVIDIA GPU acceleration. Run: sudo pacman -S ollama-cuda && systemctl --user restart ollama"
    else:
        info["status_text"] = "CPU Only"

    return info


def get_persona_mode() -> str:
    """Return active AI chat persona mode: 'normal_user' or 'admin'."""
    return database.get_setting("ai_persona_mode", "normal_user")


def set_persona_mode(mode: str):
    """Set active AI chat persona mode."""
    if mode in ("normal_user", "admin"):
        database.set_setting("ai_persona_mode", mode)


def get_active_chatter_status() -> bool:
    """Check if AI is actively chatting in conversation threads without requiring @ai."""
    return database.get_setting("ai_active_chatter", "0") == "1"


def set_active_chatter_status(enabled: bool):
    """Enable or disable active chatter mode."""
    database.set_setting("ai_active_chatter", "1" if enabled else "0")


def get_chat_target() -> str:
    """Return whom the AI is configured to chat with: 'everyone', 'mention_only', or a specific username/handle."""
    return database.get_setting("ai_chat_target", "mention_only")


def set_chat_target(target: str):
    """Set active AI chat target audience (e.g. 'everyone', 'mention_only', or specific user)."""
    clean = (target or "").strip()
    if not clean:
        clean = "mention_only"
    database.set_setting("ai_chat_target", clean)


def get_bot_identity(persona_mode: Optional[str] = None, model_name: Optional[str] = None) -> Dict[str, Any]:
    """Retrieve identity (name, avatar, ID) according to the active persona."""
    mode = persona_mode or get_persona_mode()
    raw_model = model_name or database.get_setting("ai_chat_model") or database.get_setting("ai_admin_model") or get_best_admin_model()
    m_name = resolve_model_name(raw_model)
    clean_tag = m_name.replace(":latest", "")
    if "vl" in clean_tag.lower():
        model_label = "Qwen-VL"
    elif "admin" in clean_tag.lower():
        model_label = "Qwen-Admin"
    elif ":" in clean_tag:
        parts = clean_tag.split(":")
        model_label = f"{parts[0].capitalize()}-{parts[1].upper()}"
    else:
        model_label = clean_tag.capitalize()

    if mode == "admin":
        return {
            "mode": "admin",
            "handle": f"AI Admin ({model_label})",
            "avatar_url": "/api/animal/snow_leopard",
            "animal_name": "Snow Leopard",
            "public_id": "ai_admin",
            "is_admin_pill": True,
            "model_name": m_name,
            "model_label": model_label
        }
    else:
        # Normal user persona with authentic animal avatar and handle
        handle = database.get_setting("ai_bot_handle")
        avatar = database.get_setting("ai_bot_avatar")
        animal_name = database.get_setting("ai_bot_animal")
        if not handle or not avatar:
            anim = animal_avatars.get_animal_for_public_id("5649da28")  # Crested Porcupine #5649
            handle = anim["handle"]
            avatar = anim["avatar_url"]
            animal_name = anim["name"]
            database.set_setting("ai_bot_handle", handle)
            database.set_setting("ai_bot_avatar", avatar)
            database.set_setting("ai_bot_animal", animal_name)
        return {
            "mode": "normal_user",
            "handle": handle,
            "avatar_url": avatar,
            "animal_name": animal_name,
            "public_id": "5649da28",
            "is_admin_pill": False,
            "model_name": m_name,
            "model_label": model_label
        }


async def post_ai_message(
    content: str,
    room_id: str = "main",
    reply_to: Optional[int] = None,
    model_name: Optional[str] = None,
    manager: Any = None,
    persona_mode: Optional[str] = None
) -> Dict[str, Any]:
    """Posts a message to any room directly with chosen AI persona authority."""
    m_name = resolve_model_name(model_name or database.get_setting("ai_chat_model") or get_best_admin_model())
    bot_ident = get_bot_identity(persona_mode, model_name=m_name)
    anon_name = bot_ident["handle"]
    avatar_url = bot_ident["avatar_url"]
    public_id = bot_ident["public_id"]
    clean_room = re.sub(r'[^a-zA-Z0-9_-]', '', str(room_id))[:50] or "main"
    model_label = bot_ident.get("model_label", m_name.split(":")[0].capitalize())

    new_msg = database.insert_message(
        session_id="ai_bot_session",
        public_id=public_id,
        anon_name=anon_name,
        anon_avatar=avatar_url,
        ip="127.0.0.1",
        hostname="Local Host",
        mac="AI:AD:MI:N0:00:01",
        user_agent="AnonChat-Companion",
        device_summary=f"Mobile Device ({m_name})" if bot_ident["mode"] == "normal_user" else f"AI Admin Superuser ({m_name})",
        content=content.strip(),
        reply_to=reply_to,
        room_id=clean_room,
        is_ai=True
    )
    if manager:
        try:
            await manager.broadcast_message(new_msg)
        except Exception:
            pass
    database.log_ai_moderation(new_msg.get("post_num"), anon_name, "127.0.0.1", "post_message", f"Posted in #{clean_room}")
    return new_msg


async def create_admin_room(
    room_id: str,
    room_name: str,
    is_public: bool = True,
    manager: Any = None
) -> Dict[str, Any]:
    """Creates a new room with AI Admin authority and notifies all clients."""
    clean_id = re.sub(r'[^a-zA-Z0-9_-]', '', str(room_id))[:40] or f"room_{int(time.time())}"
    room_data = database.create_room(
        room_id=clean_id,
        name=room_name,
        created_by="AI Admin",
        is_public=is_public,
        members=[{
            "public_id": "ai_admin",
            "anon_name": "AI Admin",
            "anon_avatar": "/api/animal/snow_leopard"
        }]
    )
    if manager:
        try:
            await manager.broadcast_room_created(room_data)
        except Exception:
            pass

    # Post initial welcome greeting from AI
    welcome_text = f"🚀 Welcome to #{room_name}! This room was created by the AI Admin Co-Pilot with full administrative superuser powers."
    await post_ai_message(welcome_text, room_id=clean_id, manager=manager, persona_mode="admin")
    database.log_ai_moderation(None, "AI Admin", "127.0.0.1", "create_room", f"Created room #{clean_id} ('{room_name}')")
    return room_data


def get_automod_config() -> Dict[str, Any]:
    """Retrieve current real-time AI auto-moderation settings."""
    bot_ident = get_bot_identity()
    active_chat_model = database.get_setting("ai_chat_model") or database.get_setting("ai_admin_model") or get_best_admin_model()
    active_automod_model = database.get_setting("ai_automod_model") or get_fast_moderation_model()
    avail_models = get_available_models(0.8)
    return {
        "enabled": database.get_setting("ai_realtime_automod", "1") == "1",
        "chat_bot_enabled": database.get_setting("ai_chat_bot_enabled", "1") == "1",
        "mode": database.get_setting("ai_automod_mode", "warn_and_flag"),
        "model": resolve_model_name(active_automod_model),
        "chat_model": resolve_model_name(active_chat_model),
        "admin_model": resolve_model_name(active_chat_model),
        "available_models": avail_models if avail_models else [DEFAULT_MODEL],
        "purge": database.get_setting("ai_automod_purge", "0") == "1",
        "moderation_level": int(database.get_setting("ai_moderation_level", "1")),
        "persona_mode": get_persona_mode(),
        "active_chatter": get_active_chatter_status(),
        "chat_target": get_chat_target(),
        "bot_handle": bot_ident["handle"],
        "bot_avatar": bot_ident["avatar_url"],
        "gpu_info": get_gpu_info()
    }


def set_automod_config(
    enabled: Optional[bool] = None,
    chat_bot_enabled: Optional[bool] = None,
    mode: Optional[str] = None,
    model: Optional[str] = None,
    chat_model: Optional[str] = None,
    purge: Optional[bool] = None,
    persona_mode: Optional[str] = None,
    active_chatter: Optional[bool] = None,
    chat_target: Optional[str] = None,
    moderation_level: Optional[Any] = None
):
    """Update real-time AI auto-moderation and chat settings."""
    if enabled is not None:
        database.set_setting("ai_realtime_automod", "1" if enabled else "0")
    if chat_bot_enabled is not None:
        database.set_setting("ai_chat_bot_enabled", "1" if chat_bot_enabled else "0")
    if mode is not None and mode in ("warn_and_flag", "warn_only", "delete_only", "delete_and_ban"):
        database.set_setting("ai_automod_mode", mode)
    if moderation_level is not None:
        lvl_str = str(moderation_level).strip()
        if lvl_str in ("1", "2", "3"):
            database.set_setting("ai_moderation_level", lvl_str)
    if model is not None:
        resolved = resolve_model_name(model)
        database.set_setting("ai_automod_model", resolved)
        if chat_model is None:
            database.set_setting("ai_chat_model", resolved)
            database.set_setting("ai_admin_model", resolved)
    if chat_model is not None:
        resolved_chat = resolve_model_name(chat_model)
        database.set_setting("ai_chat_model", resolved_chat)
        database.set_setting("ai_admin_model", resolved_chat)
    if purge is not None:
        database.set_setting("ai_automod_purge", "1" if purge else "0")
    if persona_mode is not None and persona_mode in ("normal_user", "admin"):
        set_persona_mode(persona_mode)
    if active_chatter is not None:
        set_active_chatter_status(active_chatter)
    if chat_target is not None:
        set_chat_target(chat_target)




def build_system_context(room_id: str = "main", limit: int = 15) -> str:
    """Build a dynamic snapshot of the current live chat for Qwen to reference."""
    try:
        msgs = database.get_messages(room_id=room_id, limit=limit, is_host=True)
        if not msgs:
            return "Current chat has no recent messages."

        lines = [f"=== CURRENT LIVE CHAT SNAPSHOT (Room: {room_id}, Recent {len(msgs)} Messages) ==="]
        for m in msgs:
            post_num = m.get("post_num")
            anon_name = m.get("anon_name", "Anonymous")
            public_id = m.get("public_id", "")
            ip = m.get("ip", "")
            animal = m.get("animal_name") or m.get("animal_slug") or ""
            content = m.get("content", "").replace("\n", " ").strip()
            if re.search(r'(?:not sure what you|don\'t have enough information|as an ai|how can i assist|please clarify|i apologize)', content, re.IGNORECASE):
                continue
            image = m.get("image_name") or ""
            real_name = m.get("id_real_name") or ""

            tag = f"Post #{post_num} | Author: {anon_name}"
            if public_id:
                tag += f" [PID: {public_id}]"
            if ip:
                tag += f" [IP: {ip}]"
            if animal:
                tag += f" ({animal})"
            if real_name:
                tag += f" [Host Known: {real_name}]"
            
            body = content if content else (f"[Image: {image}]" if image else "[Empty message]")
            lines.append(f"{tag}: {body}")

        lines.append("=== END OF SNAPSHOT ===")
        return "\n".join(lines)
    except Exception as e:
        return f"Could not retrieve chat snapshot: {e}"


async def execute_user_direct_commands(user_prompt: str, manager: Any = None) -> tuple[List[str], List[Dict[str, Any]]]:
    """
    Directly extracts and executes any administrative action ordered by the host in their prompt:
    - "delete post 1055", "delete 1055", "remove post 1055", "delete posts 1050, 1051"
    - "ban author of post 1055", "ban post 1055", "remove post 1055 and ban him"
    - "ban Gray Wolf", "ban author Gray Wolf #0b13", "ban user 0b13"
    - "purge post 1055", "purge Gray Wolf"
    - "clear chat", "clear room", "clear cse"
    """
    actions_taken = []
    messages = []
    p = user_prompt.strip()

    # 1. Post deletions
    del_nums = set()
    multi_del = re.findall(r'(?:delete|remove|purge|erase|drop)\s+(?:posts?|messages?)\s*#?([0-9,\s]+)', p, re.IGNORECASE)
    for m in multi_del:
        for num in re.findall(r'\d+', m):
            del_nums.add(int(num))

    single_del = re.findall(r'(?:delete|remove|erase|drop)\s+(?:post\s+|#)?(\d{1,7})\b(?!\.\d)', p, re.IGNORECASE)
    for num in single_del:
        del_nums.add(int(num))

    for p_num in sorted(del_nums):
        p_info = database.get_post_info(p_num)
        author = p_info.get("anon_name", "Unknown") if p_info else "Unknown"
        ip = p_info.get("ip", "") if p_info else ""
        database.delete_message(p_num)
        if manager:
            try:
                await manager.broadcast_delete(p_num)
            except Exception:
                pass
        actions_taken.append({"action": "delete_post", "post_num": p_num, "status": "executed"})
        database.log_ai_moderation(p_num, author, ip, "delete_post", "Host direct prompt command")
        messages.append(f"🛡️ **[Action Executed: Deleted Post #{p_num}]**")

    # 2. Ban author of post
    ban_post_nums = set()
    direct_ban_posts = re.findall(r'(?:ban|block|kick)\s+(?:the\s+)?(?:author\s+of\s+post\s+|author\s+of\s+|poster\s+of\s+|author\s+|user\s+of\s+post\s+|user\s+of\s+|post\s+|#)?(\d{1,7})\b(?!\.\d)', p, re.IGNORECASE)
    for num in direct_ban_posts:
        ban_post_nums.add(int(num))

    if re.search(r'(?:and\s+)?(?:ban|block|kick)\s+(?:him|her|them|the\s+author|author|user|poster)', p, re.IGNORECASE):
        for num in re.findall(r'#?(\d{1,7})\b(?!\.\d)', p):
            ban_post_nums.add(int(num))

    for p_num in sorted(ban_post_nums):
        p_info = database.get_post_info(p_num)
        if p_info and p_info.get("ip"):
            ip = p_info["ip"]
            author = p_info.get("anon_name", "Author")
            database.set_ban_status(ip, True)
            if manager:
                try:
                    await manager.kick_ip(ip)
                except Exception:
                    pass
            if database.get_setting("ai_automod_purge", "1") == "1":
                cnt, p_list = database.delete_all_from_ip(ip)
                if manager and p_list:
                    try:
                        await manager.broadcast_purge(ip, p_list)
                    except Exception:
                        pass
            actions_taken.append({"action": "ban_author", "post_num": p_num, "ip": ip, "author": author, "status": "executed"})
            database.log_ai_moderation(p_num, author, ip, "ban_author", f"Banned author of post #{p_num} (Host command)")
            messages.append(f"🚫 **[Action Executed: Banned {author} (Author of #{p_num})]**")

    # 3. Purge author of post
    purge_post_nums = set(int(x) for x in re.findall(r'purge\s+(?:author\s+of\s+post\s+|author\s+of\s+|author\s+|post\s+)?#?(\d{1,7})\b(?!\.\d)', p, re.IGNORECASE))
    for p_num in sorted(purge_post_nums):
        p_info = database.get_post_info(p_num)
        if p_info and p_info.get("ip"):
            ip = p_info["ip"]
            author = p_info.get("anon_name", "Author")
            cnt, p_list = database.delete_all_from_ip(ip)
            database.set_ban_status(ip, True)
            if manager:
                try:
                    await manager.broadcast_purge(ip, p_list)
                    await manager.kick_ip(ip)
                except Exception:
                    pass
            actions_taken.append({"action": "purge_author", "post_num": p_num, "ip": ip, "author": author, "purged_count": cnt, "status": "executed"})
            database.log_ai_moderation(p_num, author, ip, "purge_author", f"Purged {cnt} posts & banned (Host command)")
            messages.append(f"🔥 **[Action Executed: Purged {cnt} Posts & Banned {author} (Post #{p_num})]**")

    # 4. Ban by author handle/name
    if not ban_post_nums and not purge_post_nums:
        name_match = re.search(r'(?:ban|block|kick)\s+(?:author\s+|user\s+)?([A-Za-z][A-Za-z0-9_ -]+(?:#[a-f0-9]{4})?)', p, re.IGNORECASE)
        if name_match:
            candidate = name_match.group(1).strip()
            if candidate.lower() not in ("chat", "all", "the", "everyone", "room", "messages", "post", "posts", "him", "her", "them", "user", "author"):
                target_ip = database.get_ip_by_author_name(candidate)
                if target_ip:
                    database.set_ban_status(target_ip, True)
                    if manager:
                        try:
                            await manager.kick_ip(target_ip)
                        except Exception:
                            pass
                    if database.get_setting("ai_automod_purge", "1") == "1":
                        cnt, p_list = database.delete_all_from_ip(target_ip)
                        if manager and p_list:
                            try:
                                await manager.broadcast_purge(target_ip, p_list)
                            except Exception:
                                pass
                    actions_taken.append({"action": "ban_author_by_name", "author": candidate, "ip": target_ip, "status": "executed"})
                    database.log_ai_moderation(None, candidate, target_ip, "ban_author", "Banned by handle (Host command)")
                    messages.append(f"🚫 **[Action Executed: Banned Author '{candidate}']**")

    # 5. Ban by public ID or IP
    ip_match = re.search(r'(?:ban|block|kick)\s+(?:ip\s+)?((?:\d{1,3}\.){3}\d{1,3})\b', p, re.IGNORECASE)
    if ip_match:
        target_ip = ip_match.group(1)
        database.set_ban_status(target_ip, True)
        if manager:
            try:
                await manager.kick_ip(target_ip)
            except Exception:
                pass
        actions_taken.append({"action": "ban_user", "ip": target_ip, "status": "executed"})
        database.log_ai_moderation(None, "IP", target_ip, "ban_user", "Banned by IP (Host command)")
        messages.append(f"🚫 **[Action Executed: Banned IP {target_ip}]**")

    pid_match = re.search(r'(?:ban|block|kick)\s+(?:user\s+|id\s+|pid\s+)?#?([a-f0-9]{4})\b', p, re.IGNORECASE)
    if pid_match and not ip_match and not ban_post_nums:
        uid = pid_match.group(1)
        target_ip = database.get_ip_by_public_id(uid)
        if target_ip:
            database.set_ban_status(target_ip, True)
            if manager:
                try:
                    await manager.kick_ip(target_ip)
                except Exception:
                    pass
            actions_taken.append({"action": "ban_user", "user_id": uid, "ip": target_ip, "status": "executed"})
            database.log_ai_moderation(None, f"User #{uid}", target_ip, "ban_user", "Banned by public ID (Host command)")
            messages.append(f"🚫 **[Action Executed: Banned User #{uid}]**")

    # 6. Clear chat / room
    if re.search(r'(?:clear|purge|empty)\s+(?:chat|all\s+messages|all\s+posts)', p, re.IGNORECASE):
        database.clear_messages()
        if manager:
            try:
                await manager.broadcast_clear()
            except Exception:
                pass
        actions_taken.append({"action": "clear_chat", "status": "executed"})
        database.log_ai_moderation(None, "Admin", "", "clear_chat", "Cleared all messages (Host command)")
        messages.append("🧹 **[Action Executed: Cleared all messages from the board]**")
    else:
        clear_room_match = re.search(r'(?:clear|purge|empty)\s+(?:room\s+|group\s+)([a-zA-Z0-9_-]+)', p, re.IGNORECASE)
        if clear_room_match:
            r_id = clear_room_match.group(1)
            database.clear_room_messages(r_id)
            if manager:
                try:
                    await manager.broadcast_clear()
                except Exception:
                    pass
            actions_taken.append({"action": "clear_room", "room_id": r_id, "status": "executed"})
            database.log_ai_moderation(None, "Admin", "", "clear_room", f"Cleared room {r_id} (Host command)")
            messages.append(f"🧹 **[Action Executed: Cleared all messages in room {r_id}]**")

    # 7. Persona & Chat Target Commands (e.g. "chat with users", "reply to everyone", "chat with @Capybara")
    # 7a. Chat with everyone / all users (e.g. "chat with users", "reply to everyone", "chat with everyone", "talk to users")
    if re.search(r'\b(?:chat|talk|converse|reply)\s+(?:with|to)\s+(?:all|everyone|everybody|users|people|the\s+chat|all\s+users)\b', p, re.IGNORECASE) or \
       re.search(r'\b(?:start|begin|enable)\s+(?:chatting|talking)\s+(?:with|to)\s+(?:everyone|users|people|all)\b', p, re.IGNORECASE) or \
       re.search(r'^(?:chat|talk)\s+with\s+users\b', p, re.IGNORECASE):
        set_persona_mode("normal_user")
        set_active_chatter_status(True)
        set_chat_target("everyone")
        bot_ident = get_bot_identity("normal_user")
        actions_taken.append({"action": "set_chat_target", "target": "everyone", "status": "executed"})
        actions_taken.append({"action": "set_persona", "mode": "normal_user", "handle": bot_ident["handle"], "status": "executed"})
        messages.append(f"💬 **[Action Executed: Chat mode enabled for everyone! Active persona is '{bot_ident['handle']}' (Student). I'll reply to all users in the chat like a real peer.]**")

    # 7b. Chat with specific user (e.g. "chat with @Capybara", "talk to Snowy Owl", "only reply to @John")
    elif re.search(r'\b(?:chat|talk|reply)\s+(?:only\s+)?(?:with|to)\s+@?([a-zA-Z0-9_\s#-]+?)(?:\s+only)?$', p, re.IGNORECASE):
        m_target = re.search(r'\b(?:chat|talk|reply)\s+(?:only\s+)?(?:with|to)\s+@?([a-zA-Z0-9_\s#-]+?)(?:\s+only)?$', p, re.IGNORECASE)
        target_name = m_target.group(1).strip()
        if target_name.lower() not in ("everyone", "everybody", "users", "all", "admin", "ai admin", "people", "the chat", "room", "group"):
            set_persona_mode("normal_user")
            set_active_chatter_status(True)
            set_chat_target(target_name)
            bot_ident = get_bot_identity("normal_user")
            actions_taken.append({"action": "set_chat_target", "target": target_name, "status": "executed"})
            messages.append(f"🎯 **[Action Executed: Targeted chat activated! I will now focus and chat exclusively with '{target_name}' like a real student.]**")

    # 7c. Persona Switching Commands (e.g. "talk like a normal user in the chat", "switch to admin")
    elif re.search(r'\b(?:talk|act|be|switch\s+to|change\s+to|set\s+persona\s+to)\s+(?:like\s+)?(?:a\s+)?(?:normal|regular|other|casual)\s+(?:user|users|people|student)\b', p, re.IGNORECASE):
        set_persona_mode("normal_user")
        set_active_chatter_status(True)
        set_chat_target("everyone")
        bot_ident = get_bot_identity("normal_user")
        actions_taken.append({"action": "set_persona", "mode": "normal_user", "handle": bot_ident["handle"], "status": "executed"})
        messages.append(f"🎭 **[Action Executed: Switched Persona to Normal User ('{bot_ident['handle']}'). Active room chat enabled for all users.]**")

    elif re.search(r'\b(?:talk|act|be|switch\s+to|change\s+to|set\s+persona\s+to)\s+(?:like\s+)?(?:ai\s+)?admin\b', p, re.IGNORECASE):
        set_persona_mode("admin")
        actions_taken.append({"action": "set_persona", "mode": "admin", "status": "executed"})
        messages.append(f"🛡️ **[Action Executed: Switched Persona to AI Admin]**")

    # 7d. Active Room Chatter Toggle & Target options
    elif re.search(r'\b(?:enable|start|turn\s+on)\s+(?:active\s+)?(?:chat|chatter|conversation)\b', p, re.IGNORECASE):
        set_active_chatter_status(True)
        set_chat_target("everyone")
        actions_taken.append({"action": "set_active_chat", "enabled": True, "status": "executed"})
        messages.append("💬 **[Action Executed: Active Room Chatter Enabled for everyone]**")
    elif re.search(r'\b(?:disable|stop|turn\s+off)\s+(?:active\s+)?(?:chat|chatter|conversation)\b', p, re.IGNORECASE) or \
         re.search(r'\bstop\s+(?:chatting|talking)(?:\s+with\s+users)?\b', p, re.IGNORECASE):
        set_active_chatter_status(False)
        actions_taken.append({"action": "set_active_chat", "enabled": False, "status": "executed"})
        messages.append("🔇 **[Action Executed: Active Room Chatter Disabled]**")
    elif re.search(r'\b(?:only\s+talk|only\s+reply|reply\s+only)\s+(?:when|to)?\s*(?:tagged|mentioned|mentions)\b', p, re.IGNORECASE):
        set_chat_target("mention_only")
        actions_taken.append({"action": "set_chat_target", "target": "mention_only", "status": "executed"})
        messages.append("🏷️ **[Action Executed: Configured AI to only reply when mentioned (@ai)]**")

    # 7e. Post explicit quoted message to room (e.g. say "Hello everyone!", post to main: "Welcome")
    post_quoted_match = re.search(
        r'(?:(?:post|send|say)\s+(?:message\s+)?(?:to|in)\s+(?:room\s+)?([a-zA-Z0-9_-]+)\s*(?::|\s+say)?\s+|(?:post|send|say)\s+(?:message\s+)?(?::\s*)?)(?:["\']([^"\']+)["\'])',
        p,
        re.IGNORECASE
    )
    if post_quoted_match and not p.lower().startswith("broadcast") and not p.lower().startswith("announce"):
        target_room = post_quoted_match.group(1) or "main"
        msg_body = post_quoted_match.group(2).strip()
        if msg_body:
            await post_ai_message(msg_body, room_id=target_room, manager=manager)
            actions_taken.append({"action": "post_message", "room_id": target_room, "message": msg_body, "status": "executed"})
            messages.append(f"💬 **[Action Executed: Posted message to room '{target_room}']**")

    # 8. Create room or group (if no name or generic group requested, generate random name)
    create_match = re.search(
        r'create\s+(?:a\s+)?(?:new\s+)?(?:public\s+|private\s+)?(?:chat\s+)?(?:room|group)(?:\s+(?:named|called))?\s*(?:["\']([^"\'\n]+?)["\'])?$',
        p,
        re.IGNORECASE
    )
    if create_match:
        raw_name = (create_match.group(1) or "").strip()
        if not raw_name or raw_name.lower() in ("group", "a group", "room", "a room", "new group", "chat"):
            raw_name = database.generate_random_group_name()
        r_id = re.sub(r'[^a-zA-Z0-9_-]', '_', raw_name).strip('_').lower()[:32]
        if not r_id:
            r_id = "group_" + str(int(time.time()))
        r_name = raw_name.title() if not any(c.isdigit() for c in raw_name) else raw_name
        is_pub = "private" not in p.lower()
        await create_admin_room(r_id, r_name, is_public=is_pub, manager=manager)
        actions_taken.append({"action": "create_room", "room_id": r_id, "name": r_name, "is_public": is_pub, "status": "executed"})
        messages.append(f"🏷️ **[Action Executed: Created Room/Group '{r_name}' (#{r_id})]**")

    # 9. Delete room
    del_room_match = re.search(
        r'(?:delete|remove|drop)\s+(?:room|group)\s+([a-zA-Z0-9_-]+)',
        p,
        re.IGNORECASE
    )
    if del_room_match:
        r_id = del_room_match.group(1)
        if r_id != "main":
            database.delete_room(r_id)
            if manager:
                try:
                    await manager.broadcast_room_deleted(r_id)
                except Exception:
                    pass
            actions_taken.append({"action": "delete_room", "room_id": r_id, "status": "executed"})
            database.log_ai_moderation(None, "Admin", "", "delete_room", f"Deleted room {r_id} (Host command)")
            messages.append(f"🗑️ **[Action Executed: Deleted Room #{r_id}]**")

    # 10. Pin / Unpin Post
    pin_match = re.search(r'\bpin\s+(?:post\s+|#)?(\d{1,7})\b', p, re.IGNORECASE)
    if pin_match:
        pn = int(pin_match.group(1))
        database.set_pinned(pn, True)
        if manager:
            try:
                await manager.broadcast_pin(pn, True)
            except Exception:
                pass
        actions_taken.append({"action": "pin_post", "post_num": pn, "pinned": True, "status": "executed"})
        database.log_ai_moderation(pn, "Admin", "", "pin_post", f"Pinned post #{pn} (Host command)")
        messages.append(f"📌 **[Action Executed: Pinned Post #{pn}]**")

    unpin_match = re.search(r'\bunpin\s+(?:post\s+|#)?(\d{1,7})\b', p, re.IGNORECASE)
    if unpin_match:
        pn = int(unpin_match.group(1))
        database.set_pinned(pn, False)
        if manager:
            try:
                await manager.broadcast_pin(pn, False)
            except Exception:
                pass
        actions_taken.append({"action": "unpin_post", "post_num": pn, "pinned": False, "status": "executed"})
        database.log_ai_moderation(pn, "Admin", "", "unpin_post", f"Unpinned post #{pn} (Host command)")
        messages.append(f"📍 **[Action Executed: Unpinned Post #{pn}]**")

    # 11. Mute User
    mute_match = re.search(
        r'\bmute\s+(?:(?:ip\s+)?((?:\d{1,3}\.){3}\d{1,3})|(?:author\s+of\s+post\s+|post\s+|#)?(\d{1,7})\b|(?:user\s+|id\s+|pid\s+)?#?([a-f0-9]{4})\b)(?:\s+(?:for\s+)?(\d+)\s*(?:m|min|mins|minutes)?)?',
        p,
        re.IGNORECASE
    )
    if mute_match and not p.lower().startswith("unmute"):
        ip_cand = mute_match.group(1)
        post_cand = mute_match.group(2)
        pid_cand = mute_match.group(3)
        mins = int(mute_match.group(4) or 15)
        target_ip = ip_cand
        identifier = ip_cand
        if not target_ip and post_cand:
            pinfo = database.get_post_info(int(post_cand))
            if pinfo:
                target_ip = pinfo.get("ip")
                identifier = f"Author of #{post_cand}"
        if not target_ip and pid_cand:
            target_ip = database.get_ip_by_public_id(pid_cand)
            identifier = f"User #{pid_cand}"
        if target_ip:
            database.set_mute_status(target_ip, True, minutes=mins)
            actions_taken.append({"action": "mute_user", "ip": target_ip, "minutes": mins, "status": "executed"})
            database.log_ai_moderation(None, "Admin", target_ip, "mute_user", f"Muted for {mins}m (Host command)")
            messages.append(f"🔇 **[Action Executed: Muted {identifier} for {mins} minutes]**")

    # 12. Unmute User
    unmute_match = re.search(
        r'\bunmute\s+(?:(?:ip\s+)?((?:\d{1,3}\.){3}\d{1,3})|(?:author\s+of\s+post\s+|post\s+|#)?(\d{1,7})\b|(?:user\s+|id\s+|pid\s+)?#?([a-f0-9]{4})\b)',
        p,
        re.IGNORECASE
    )
    if unmute_match:
        ip_cand = unmute_match.group(1)
        post_cand = unmute_match.group(2)
        pid_cand = unmute_match.group(3)
        target_ip = ip_cand
        identifier = ip_cand
        if not target_ip and post_cand:
            pinfo = database.get_post_info(int(post_cand))
            if pinfo:
                target_ip = pinfo.get("ip")
                identifier = f"Author of #{post_cand}"
        if not target_ip and pid_cand:
            target_ip = database.get_ip_by_public_id(pid_cand)
            identifier = f"User #{pid_cand}"
        if target_ip:
            database.set_mute_status(target_ip, False)
            actions_taken.append({"action": "unmute_user", "ip": target_ip, "status": "executed"})
            database.log_ai_moderation(None, "Admin", target_ip, "unmute_user", "Unmuted (Host command)")
            messages.append(f"🔊 **[Action Executed: Unmuted {identifier}]**")

    # 13. Unban User
    unban_match = re.search(
        r'\bunban\s+(?:(?:ip\s+)?((?:\d{1,3}\.){3}\d{1,3})|(?:author\s+of\s+post\s+|post\s+|#)?(\d{1,7})\b|(?:user\s+|id\s+|pid\s+)?#?([a-f0-9]{4})\b|(?:author\s+|user\s+)?([A-Za-z][A-Za-z0-9_ -]+(?:#[a-f0-9]{4})?))',
        p,
        re.IGNORECASE
    )
    if unban_match:
        ip_cand = unban_match.group(1)
        post_cand = unban_match.group(2)
        pid_cand = unban_match.group(3)
        name_cand = unban_match.group(4)
        target_ip = ip_cand
        identifier = ip_cand
        if not target_ip and post_cand:
            pinfo = database.get_post_info(int(post_cand))
            if pinfo:
                target_ip = pinfo.get("ip")
                identifier = f"Author of #{post_cand}"
        if not target_ip and pid_cand:
            target_ip = database.get_ip_by_public_id(pid_cand)
            identifier = f"User #{pid_cand}"
        if not target_ip and name_cand:
            target_ip = database.get_ip_by_author_name(name_cand)
            identifier = f"Author '{name_cand}'"
        if target_ip:
            database.set_ban_status(target_ip, False)
            actions_taken.append({"action": "unban_user", "ip": target_ip, "status": "executed"})
            database.log_ai_moderation(None, "Admin", target_ip, "unban_user", "Unbanned (Host command)")
            messages.append(f"✅ **[Action Executed: Unbanned {identifier}]**")

    # 14. Broadcast Announcement
    announce_match = re.search(
        r'(?:announce|broadcast)\s+(?:to\s+all\s+|to\s+everyone\s+)?(?::\s*|message\s+)?(.+)',
        p,
        re.IGNORECASE
    )
    if announce_match and not post_quoted_match:
        ann_text = announce_match.group(1).strip().strip('"\'')
        if ann_text:
            if manager:
                try:
                    await manager.broadcast_announcement(ann_text)
                except Exception:
                    pass
            actions_taken.append({"action": "announce", "message": ann_text, "status": "executed"})
            database.log_ai_moderation(None, "Admin", "127.0.0.1", "announce", ann_text[:100])
            messages.append(f"📢 **[Action Executed: Broadcasted Announcement: \"{ann_text}\"]**")

    # 15. Assign Real Name
    assign_match = re.search(
        r'assign\s+(?:real\s+)?name\s+(?:to\s+)?((?:\d{1,3}\.){3}\d{1,3})\s*(?::|=|\s+as\s+|\s+is\s+)\s*([^,;\n]+)',
        p,
        re.IGNORECASE
    )
    if assign_match:
        target_ip = assign_match.group(1)
        real_name = assign_match.group(2).strip()
        database.assign_real_name(target_ip, real_name)
        if manager:
            try:
                await manager.broadcast_identity_update(target_ip, real_name, "")
            except Exception:
                pass
        actions_taken.append({"action": "assign_name", "ip": target_ip, "real_name": real_name, "status": "executed"})
        database.log_ai_moderation(None, real_name, target_ip, "assign_name", f"Assigned name: {real_name}")
        messages.append(f"📝 **[Action Executed: Assigned Real Name '{real_name}' to IP {target_ip}]**")

    return messages, actions_taken


async def execute_admin_actions(reply_text: str, user_prompt: str = "", manager: Any = None, initial_actions: List[Dict[str, Any]] = None, direct_messages: List[str] = None) -> tuple[str, List[Dict[str, Any]]]:
    """
    Parses and autonomously executes administrative action commands generated by Qwen:
    - ACTION:DELETE_POST post_num=1004 (with or without brackets)
    - ACTION:DELETE_POSTS post_nums="1001,1002"
    - ACTION:BAN_POST_AUTHOR post_num=1004 reason="..."
    - ACTION:BAN_AUTHOR name="Gray Wolf #0b13" reason="..."
    - ACTION:BAN_USER user_id="6c84" reason="..."
    - ACTION:BAN_USER ip="192.168.1.5" reason="..."
    - ACTION:PURGE_AUTHOR post_num=1004 reason="..."
    - ACTION:CLEAR_ROOM room_id="cse"
    Also cleans up all raw command strings from the reply text and replaces them with executed badges.
    """
    actions_taken = list(initial_actions or [])
    processed_text = reply_text

    # 1. Match multiple post deletions
    del_multi_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?DELETE(?:_POSTS|\s+POSTS)\s+(?:post_nums=|posts=)?"?([0-9,\s]+)"?[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in del_multi_matches:
        raw_nums = re.findall(r'\d+', m.group(1))
        p_nums = [int(x) for x in raw_nums]
        if p_nums:
            database.delete_multiple_messages(p_nums)
            for pn in p_nums:
                if manager:
                    try:
                        await manager.broadcast_delete(pn)
                    except Exception:
                        pass
                if not any(a.get("action") == "delete_post" and a.get("post_num") == pn for a in actions_taken):
                    actions_taken.append({"action": "delete_post", "post_num": pn, "status": "executed"})
                    database.log_ai_moderation(pn, "Unknown", "", "delete_post", "Batch deletion by AI")
            num_str = ", ".join(f"#{pn}" for pn in p_nums)
            processed_text = processed_text.replace(m.group(0), f"🛡️ **[Action Executed: Deleted Posts {num_str}]**")

    # 2. Match single post deletion (supports ACTION:DELETE_POST post_num=1004, [ACTION:DELETE #1004], etc.)
    del_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?DELETE(?:_POST)?\s+(?:post_num=|post\s*#?|id=|#)?(\d+)[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in del_matches:
        p_num = int(m.group(1))
        database.delete_message(p_num)
        if manager:
            try:
                await manager.broadcast_delete(p_num)
            except Exception:
                pass
        if not any(a.get("action") == "delete_post" and a.get("post_num") == p_num for a in actions_taken):
            actions_taken.append({"action": "delete_post", "post_num": p_num, "status": "executed"})
            database.log_ai_moderation(p_num, "Unknown", "", "delete_post", "Deleted by AI Co-Pilot")
        processed_text = processed_text.replace(m.group(0), f"🛡️ **[Action Executed: Deleted Post #{p_num}]**")

    # 3. Match PURGE_AUTHOR (purges all posts by author and bans them)
    purge_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?PURGE(?:_AUTHOR|_POST_AUTHOR)?\s+(?:post_num=|post\s*#?|id=|#)?(\d+)(?:\s+reason="?([^"\n\]\*]*)"?)?[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in purge_matches:
        p_num = int(m.group(1))
        reason = m.group(2) or "Violating board guidelines"
        p_info = database.get_post_info(p_num)
        if p_info and p_info.get("ip"):
            ip = p_info["ip"]
            author = p_info.get("anon_name", "Author")
            count, p_nums = database.delete_all_from_ip(ip)
            database.set_ban_status(ip, True)
            if manager:
                try:
                    await manager.broadcast_purge(ip, p_nums)
                    await manager.kick_ip(ip)
                except Exception:
                    pass
            if not any(a.get("action") == "purge_author" and a.get("post_num") == p_num for a in actions_taken):
                actions_taken.append({"action": "purge_author", "post_num": p_num, "ip": ip, "author": author, "purged_count": count, "status": "executed"})
                database.log_ai_moderation(p_num, author, ip, "purge_author", f"Purged {count} posts & banned: {reason}")
            processed_text = processed_text.replace(m.group(0), f"🔥 **[Action Executed: Purged {count} Posts & Banned {author} (Post #{p_num}) - {reason}]**")
        else:
            processed_text = processed_text.replace(m.group(0), f"⚠️ **[Action Failed: Post #{p_num} not found]**")

    # 4. Match BAN_POST_AUTHOR
    ban_author_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?BAN(?:_POST)?_AUTHOR\s+(?:post_num=|post\s*#?|id=|#)?(\d+)(?:\s+author_id="?[^"\n\]\*]*"?)?(?:\s+reason="?([^"\n\]\*]*)"?)?[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in ban_author_matches:
        p_num = int(m.group(1))
        reason = m.group(2) or "Violating board guidelines"
        p_info = database.get_post_info(p_num)
        if p_info and p_info.get("ip"):
            ip = p_info["ip"]
            author = p_info.get("anon_name", "Author")
            database.set_ban_status(ip, True)
            if manager:
                try:
                    await manager.kick_ip(ip)
                except Exception:
                    pass
            if not any(a.get("action") == "ban_author" and a.get("post_num") == p_num for a in actions_taken):
                actions_taken.append({"action": "ban_author", "post_num": p_num, "ip": ip, "author": author, "reason": reason, "status": "executed"})
                database.log_ai_moderation(p_num, author, ip, "ban_author", reason)
            processed_text = processed_text.replace(m.group(0), f"🚫 **[Action Executed: Banned {author} (Author of #{p_num}) - {reason}]**")
        else:
            processed_text = processed_text.replace(m.group(0), f"⚠️ **[Action Failed: Post #{p_num} not found]**")

    # 5. Match BAN_AUTHOR by name/handle
    ban_by_name_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?BAN_AUTHOR\s+(?:name|author|anon_name)="?([^"\n\]\*]+)"?(?:\s+reason="?([^"\n\]\*]*)"?)?[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in ban_by_name_matches:
        author_name = m.group(1).strip()
        reason = m.group(2) or "Violating board guidelines"
        target_ip = database.get_ip_by_author_name(author_name)
        if target_ip:
            database.set_ban_status(target_ip, True)
            if manager:
                try:
                    await manager.kick_ip(target_ip)
                except Exception:
                    pass
            if not any(a.get("action") == "ban_author_by_name" and a.get("author") == author_name for a in actions_taken):
                actions_taken.append({"action": "ban_author_by_name", "author": author_name, "ip": target_ip, "reason": reason, "status": "executed"})
                database.log_ai_moderation(None, author_name, target_ip, "ban_author", reason)
            processed_text = processed_text.replace(m.group(0), f"🚫 **[Action Executed: Banned Author '{author_name}' - {reason}]**")
        else:
            processed_text = processed_text.replace(m.group(0), f"⚠️ **[Action Failed: Could not resolve IP for author '{author_name}']**")

    # 6. Match BAN_USER by ID or IP
    ban_user_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?(?<!UN)BAN_USER\s+(?:user_id="?([^]"\n\s]+)"?|ip="?([^]"\n\s]+)"?)(?:\s+reason="?([^]"\n]*)"?)?[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in ban_user_matches:
        user_id = m.group(1)
        ip_addr = m.group(2)
        reason = m.group(3) or "Administrative policy enforcement"
        target_ip = ip_addr
        if not target_ip and user_id:
            target_ip = database.get_ip_by_public_id(user_id)
        
        if target_ip:
            database.set_ban_status(target_ip, True)
            if manager:
                try:
                    await manager.kick_ip(target_ip)
                except Exception:
                    pass
            actions_taken.append({"action": "ban_user", "ip": target_ip, "user_id": user_id, "reason": reason, "status": "executed"})
            database.log_ai_moderation(None, user_id or "User", target_ip, "ban_user", reason)
            identifier = f"User #{user_id}" if user_id else f"IP {target_ip}"
            processed_text = processed_text.replace(m.group(0), f"🚫 **[Action Executed: Banned {identifier} - {reason}]**")
        else:
            processed_text = processed_text.replace(m.group(0), f"⚠️ **[Action Failed: Could not resolve IP for user #{user_id}]**")

    # 7. Match CLEAR_ROOM
    clear_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?CLEAR_ROOM(?:\s+|:)(?:room_id=)?"?([^]"\n\s:]+)"?[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in clear_matches:
        r_id = m.group(1)
        database.clear_room_messages(r_id)
        if manager:
            try:
                await manager.broadcast_clear()
            except Exception:
                pass
        actions_taken.append({"action": "clear_room", "room_id": r_id, "status": "executed"})
        database.log_ai_moderation(None, "Admin", "", "clear_room", f"Cleared room {r_id}")
        processed_text = processed_text.replace(m.group(0), f"🧹 **[Action Executed: Cleared all messages in room {r_id}]**")

    # 8. Match CLEAR_CHAT
    clear_chat_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?CLEAR_CHAT[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in clear_chat_matches:
        database.clear_messages()
        if manager:
            try:
                await manager.broadcast_clear()
            except Exception:
                pass
        actions_taken.append({"action": "clear_chat", "status": "executed"})
        database.log_ai_moderation(None, "Admin", "", "clear_chat", "Cleared all messages on the board")
        processed_text = processed_text.replace(m.group(0), "🧹 **[Action Executed: Cleared all messages from the board]**")

    # 9. Match POST_MESSAGE / JOIN_CHAT / SEND_MESSAGE
    post_msg_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?(?:POST_MESSAGE|JOIN_CHAT|SEND_MESSAGE)(?:\s+(?:room_id="?([^]"\n\s]+)"?\s+)?(?:message="?([^]"\n]*)"?|content="?([^]"\n]*)"?)|:([^:\n\]]+):([^]"\n]+))[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in post_msg_matches:
        r_id = m.group(1) or m.group(4) or "main"
        m_text = m.group(2) or m.group(3) or m.group(5) or ""
        if m_text:
            await post_ai_message(m_text, room_id=r_id, manager=manager)
            actions_taken.append({"action": "post_message", "room_id": r_id, "message": m_text, "status": "executed"})
            processed_text = processed_text.replace(m.group(0), f"💬 **[Action Executed: Posted message to room '{r_id}']**")

    # 10. Match CREATE_ROOM
    create_room_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?CREATE_ROOM(?:\s+(?:room_id="?([^]"\n\s]+)"?\s+)?name="?([^]"\n]*)"?(?:\s+is_public="?(true|false)"?)?|:([^:\n\]]+):([^:\n\]]+)(?::(public|private|true|false))?)[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in create_room_matches:
        r_id = m.group(1) or m.group(4)
        r_name = m.group(2) or m.group(5)
        pub_raw = m.group(3) or m.group(6) or "true"
        is_pub = str(pub_raw).lower() in ("true", "public")
        if not r_id and r_name:
            r_id = re.sub(r'[^a-zA-Z0-9_-]', '', r_name.lower().replace(' ', '_'))
        if r_id and r_name:
            await create_admin_room(r_id, r_name, is_public=is_pub, manager=manager)
            actions_taken.append({"action": "create_room", "room_id": r_id, "name": r_name, "is_public": is_pub, "status": "executed"})
            processed_text = processed_text.replace(m.group(0), f"🏷️ **[Action Executed: Created Room '{r_name}' (#{r_id})]**")

    # 11. Match DELETE_ROOM
    delete_room_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?DELETE_ROOM(?:\s+|:)(?:room_id=)?"?([^]"\n\s:]+)"?[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in delete_room_matches:
        r_id = m.group(1)
        if r_id and r_id != "main":
            database.delete_room(r_id)
            if manager:
                try:
                    await manager.broadcast_room_deleted(r_id)
                except Exception:
                    pass
            actions_taken.append({"action": "delete_room", "room_id": r_id, "status": "executed"})
            database.log_ai_moderation(None, "Admin", "", "delete_room", f"Deleted room {r_id}")
            processed_text = processed_text.replace(m.group(0), f"🗑️ **[Action Executed: Deleted Room #{r_id}]**")

    # 12. Match PIN_POST
    pin_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?PIN_POST(?:\s+|:)(?:post_num=|post\s*#?|id=|#)?(\d+)[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in pin_matches:
        p_num = int(m.group(1))
        database.set_pinned(p_num, True)
        if manager:
            try:
                await manager.broadcast_pin(p_num, True)
            except Exception:
                pass
        actions_taken.append({"action": "pin_post", "post_num": p_num, "pinned": True, "status": "executed"})
        database.log_ai_moderation(p_num, "Admin", "", "pin_post", f"Pinned post #{p_num}")
        processed_text = processed_text.replace(m.group(0), f"📌 **[Action Executed: Pinned Post #{p_num}]**")

    # 13. Match UNPIN_POST
    unpin_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?UNPIN_POST(?:\s+|:)(?:post_num=|post\s*#?|id=|#)?(\d+)[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in unpin_matches:
        p_num = int(m.group(1))
        database.set_pinned(p_num, False)
        if manager:
            try:
                await manager.broadcast_pin(p_num, False)
            except Exception:
                pass
        actions_taken.append({"action": "unpin_post", "post_num": p_num, "pinned": False, "status": "executed"})
        database.log_ai_moderation(p_num, "Admin", "", "unpin_post", f"Unpinned post #{p_num}")
        processed_text = processed_text.replace(m.group(0), f"📍 **[Action Executed: Unpinned Post #{p_num}]**")

    # 14. Match MUTE_USER
    mute_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?(?<!UN)MUTE_USER(?:\s+|:)(?:ip="?([^]"\n\s:]+)"?|user_id="?([^]"\n\s:]+)"?|post_num=(\d+))(?:\s+minutes=(\d+))?(?:\s+reason="?([^]"\n]*)"?)?[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in mute_matches:
        ip = m.group(1)
        uid = m.group(2)
        pn = m.group(3)
        mins = int(m.group(4) or 15)
        reason = m.group(5) or "Administrative policy enforcement"
        target_ip = ip
        if not target_ip and pn:
            pinfo = database.get_post_info(int(pn))
            if pinfo:
                target_ip = pinfo.get("ip")
        if not target_ip and uid:
            target_ip = database.get_ip_by_public_id(uid)
        if target_ip:
            database.set_mute_status(target_ip, True, minutes=mins)
            actions_taken.append({"action": "mute_user", "ip": target_ip, "minutes": mins, "reason": reason, "status": "executed"})
            database.log_ai_moderation(None, "Admin", target_ip, "mute_user", f"Muted {mins}m: {reason}")
            processed_text = processed_text.replace(m.group(0), f"🔇 **[Action Executed: Muted {target_ip} for {mins} minutes]**")

    # 15. Match UNMUTE_USER
    unmute_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?UNMUTE_USER(?:\s+|:)(?:ip="?([^]"\n\s:]+)"?|user_id="?([^]"\n\s:]+)"?|post_num=(\d+))[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in unmute_matches:
        ip = m.group(1)
        uid = m.group(2)
        pn = m.group(3)
        target_ip = ip
        if not target_ip and pn:
            pinfo = database.get_post_info(int(pn))
            if pinfo:
                target_ip = pinfo.get("ip")
        if not target_ip and uid:
            target_ip = database.get_ip_by_public_id(uid)
        if target_ip:
            database.set_mute_status(target_ip, False)
            actions_taken.append({"action": "unmute_user", "ip": target_ip, "status": "executed"})
            database.log_ai_moderation(None, "Admin", target_ip, "unmute_user", "Unmuted")
            processed_text = processed_text.replace(m.group(0), f"🔊 **[Action Executed: Unmuted {target_ip}]**")

    # 16. Match UNBAN_USER / UNBAN
    unban_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?UNBAN(?:_USER)?(?:\s+|:)(?:ip="?([^]"\n\s:]+)"?|user_id="?([^]"\n\s:]+)"?|name="?([^]"\n:]*)"?)[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in unban_matches:
        ip = m.group(1)
        uid = m.group(2)
        author_name = m.group(3)
        target_ip = ip
        if not target_ip and uid:
            target_ip = database.get_ip_by_public_id(uid)
        if not target_ip and author_name:
            target_ip = database.get_ip_by_author_name(author_name)
        if target_ip:
            database.set_ban_status(target_ip, False)
            actions_taken.append({"action": "unban_user", "ip": target_ip, "status": "executed"})
            database.log_ai_moderation(None, "Admin", target_ip, "unban_user", "Unbanned by AI")
            identifier = author_name or (f"User #{uid}" if uid else f"IP {target_ip}")
            processed_text = processed_text.replace(m.group(0), f"✅ **[Action Executed: Unbanned {identifier}]**")

    # 17. Match ANNOUNCE / BROADCAST
    announce_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?(?:ANNOUNCE|BROADCAST)(?:\s+(?:message="?([^]"\n]*)"?|text="?([^]"\n]*)"?)|:([^]"\n]+))[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in announce_matches:
        ann_msg = m.group(1) or m.group(2) or m.group(3) or ""
        if ann_msg:
            if manager:
                try:
                    await manager.broadcast_announcement(ann_msg)
                except Exception:
                    pass
            actions_taken.append({"action": "announce", "message": ann_msg, "status": "executed"})
            database.log_ai_moderation(None, "Admin", "127.0.0.1", "announce", ann_msg[:100])
            processed_text = processed_text.replace(m.group(0), f"📢 **[Action Executed: Broadcasted Announcement: \"{ann_msg}\"]**")

    # 18. Match ASSIGN_NAME
    assign_name_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?ASSIGN_NAME\s+ip="?([^]"\n\s]+)"?\s+real_name="?([^]"\n]*)"?(?:\s+notes="?([^]"\n]*)"?)?[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in assign_name_matches:
        ip = m.group(1)
        rn = m.group(2)
        notes = m.group(3) or ""
        if ip and rn:
            database.assign_real_name(ip, rn, notes)
            if manager:
                try:
                    await manager.broadcast_identity_update(ip, rn, notes)
                except Exception:
                    pass
            actions_taken.append({"action": "assign_name", "ip": ip, "real_name": rn, "notes": notes, "status": "executed"})
            database.log_ai_moderation(None, rn, ip, "assign_name", f"Assigned name: {rn}")
            processed_text = processed_text.replace(m.group(0), f"📝 **[Action Executed: Assigned Real Name '{rn}' to IP {ip}]**")

    # 19. Match SET_SETTING
    set_setting_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?SET_SETTING\s+key="?([^]"\n\s]+)"?\s+value="?([^]"\n]*)"?[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in set_setting_matches:
        k = m.group(1)
        v = m.group(2)
        if k and v is not None:
            database.set_setting(k, v)
            actions_taken.append({"action": "set_setting", "key": k, "value": v, "status": "executed"})
            processed_text = processed_text.replace(m.group(0), f"⚙️ **[Action Executed: Set Setting {k} = {v}]**")

    # 19b. Match SET_PERSONA
    set_persona_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?SET_PERSONA\s+mode="?([^]"\n\s]+)"?[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in set_persona_matches:
        p_mode = m.group(1).lower()
        if p_mode in ("normal_user", "admin"):
            set_persona_mode(p_mode)
            bot_ident = get_bot_identity(p_mode)
            actions_taken.append({"action": "set_persona", "mode": p_mode, "status": "executed"})
            label = f"Normal User ('{bot_ident['handle']}')" if p_mode == "normal_user" else "AI Admin"
            processed_text = processed_text.replace(m.group(0), f"🎭 **[Action Executed: Set Persona to {label}]**")

    # 19c. Match SET_ACTIVE_CHAT
    set_chat_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?SET_ACTIVE_CHAT\s+enabled="?(true|false|1|0)"?[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in set_chat_matches:
        is_en = m.group(1).lower() in ("true", "1")
        set_active_chatter_status(is_en)
        actions_taken.append({"action": "set_active_chat", "enabled": is_en, "status": "executed"})
        processed_text = processed_text.replace(m.group(0), f"💬 **[Action Executed: Active Chatter {'Enabled' if is_en else 'Disabled'}]**")

    # 19d. Match SET_CHAT_TARGET
    set_target_matches = list(re.finditer(
        r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}(?:ACTION\s*:\s*)?SET_CHAT_TARGET\s+target="?([^]"\n]+?)"?[`\*\]\)]{0,3}',
        processed_text,
        re.IGNORECASE
    ))
    for m in set_target_matches:
        t_val = m.group(1).strip()
        set_chat_target(t_val)
        actions_taken.append({"action": "set_chat_target", "target": t_val, "status": "executed"})
        processed_text = processed_text.replace(m.group(0), f"🎯 **[Action Executed: Set AI Chat Target to '{t_val}']**")

    # 20. Check JSON action blocks
    json_blocks = re.findall(r'```(?:json)?\s*(\{.*?\})\s*```', processed_text, re.DOTALL)
    for block in json_blocks:
        try:
            parsed = json.loads(block)
            items = parsed if isinstance(parsed, list) else [parsed]
            for item in items:
                act = item.get("action")
                if act in ("delete_post", "delete") and item.get("post_num"):
                    pn = int(item["post_num"])
                    database.delete_message(pn)
                    if manager:
                        await manager.broadcast_delete(pn)
                    actions_taken.append({"action": "delete_post", "post_num": pn, "status": "executed"})
                elif act in ("ban_author", "ban_post_author") and item.get("post_num"):
                    pn = int(item["post_num"])
                    p_info = database.get_post_info(pn)
                    if p_info and p_info.get("ip"):
                        database.set_ban_status(p_info["ip"], True)
                        if manager:
                            await manager.kick_ip(p_info["ip"])
                        actions_taken.append({"action": "ban_author", "post_num": pn, "ip": p_info["ip"], "status": "executed"})
                elif act in ("post_message", "join_chat") and item.get("message"):
                    r_id = item.get("room_id", "main")
                    await post_ai_message(item["message"], room_id=r_id, manager=manager)
                    actions_taken.append({"action": "post_message", "room_id": r_id, "message": item["message"], "status": "executed"})
                elif act in ("create_room",) and item.get("name"):
                    r_id = item.get("room_id") or re.sub(r'[^a-zA-Z0-9_-]', '', item["name"].lower().replace(' ', '_'))
                    await create_admin_room(r_id, item["name"], is_public=bool(item.get("is_public", True)), manager=manager)
                    actions_taken.append({"action": "create_room", "room_id": r_id, "name": item["name"], "status": "executed"})
                elif act in ("pin_post", "pin") and item.get("post_num"):
                    pn = int(item["post_num"])
                    database.set_pinned(pn, True)
                    if manager:
                        await manager.broadcast_pin(pn, True)
                    actions_taken.append({"action": "pin_post", "post_num": pn, "pinned": True, "status": "executed"})
                elif act in ("announce", "broadcast") and item.get("message"):
                    if manager:
                        await manager.broadcast_announcement(item["message"])
                    actions_taken.append({"action": "announce", "message": item["message"], "status": "executed"})
        except Exception:
            pass

    # 9. Clean up any remaining raw command syntax e.g. "ACTION:DELETE_POST..."
    processed_text = re.sub(r'(?:Command\s*:\s*)?[`\*\[\(]{0,3}ACTION:[A-Z_]+[^`\*\n\]\)]*[`\*\]\)]{0,3}', '', processed_text, flags=re.IGNORECASE)
    processed_text = re.sub(r'\n{3,}', '\n\n', processed_text)

    # 10. Prepend direct executed badges if they are not already in processed_text
    if direct_messages:
        badges_to_add = []
        for msg in direct_messages:
            p_match = re.search(r'#(\d+)', msg)
            if p_match:
                pn = p_match.group(0)
                is_del = "Deleted Post" in msg
                is_ban = "Banned" in msg
                # Check if processed_text already has an executed badge of the same type for this post
                if is_del and re.search(rf'Action\s+Executed:.*Deleted.*{re.escape(pn)}', processed_text, re.IGNORECASE):
                    continue
                if is_ban and re.search(rf'Action\s+Executed:.*Banned.*{re.escape(pn)}', processed_text, re.IGNORECASE):
                    continue
            else:
                # Check for author or IP in msg
                author_match = re.search(r"Banned Author '([^']+)'", msg)
                if author_match:
                    aname = author_match.group(1)
                    if re.search(rf'Action\s+Executed:.*Banned.*{re.escape(aname)}', processed_text, re.IGNORECASE):
                        continue
            if msg not in processed_text:
                badges_to_add.append(msg)
        if badges_to_add:
            processed_text = "\n".join(badges_to_add) + "\n\n" + processed_text.strip()

    return processed_text.strip(), actions_taken



async def moderate_incoming_message(msg: Dict[str, Any], manager: Any = None) -> Optional[Dict[str, Any]]:
    """
    Autonomous Real-Time Live Message Guardian.
    Evaluates every incoming post in real-time as it arrives.
    If violating content is detected (doxxing, hate speech, threats, harassment, malicious links):
    - Instantly deletes the post from the database and broadcasts delete to all active connections.
    - Bans the author IP and kicks the author from WebSocket connections.
    - Optionally purges all previous messages from the author.
    - Logs the moderation action and broadcasts an event to host laptop.
    """
    try:
        room_id = msg.get("room_id") or "main"

        # Check if real-time auto-moderation is active
        is_enabled = database.get_setting("ai_realtime_automod", "1") == "1"
        if not is_enabled:
            return None

        ip = msg.get("ip", "")
        # Protect host laptop / localhost from being banned, but still moderate test messages
        is_host_author = bool(msg.get("is_host") or ip in ("127.0.0.1", "::1", "localhost"))

        post_num = msg.get("post_num")
        if not post_num:
            return None

        content = (msg.get("content") or "").strip()
        image_name = (msg.get("image_name") or "").strip()
        image_path = (msg.get("image_path") or "").strip()
        anon_name = msg.get("anon_name") or "Anonymous"

        if not content and not image_path and not image_name:
            return None

        # Resolve active AI Moderation Level (1 = Full Restriction, 2 = Balanced, 3 = Unrestricted)
        try:
            mod_level = int(database.get_setting("ai_moderation_level", "1"))
        except Exception:
            mod_level = 1

        # Level 3: Unrestricted Mode - No restriction for any image or text
        if mod_level == 3:
            return None

        # Stage 0: Instant Whitelist for Benign Messages & Greetings (< 0.1ms)
        # Note: If an image is attached, we do NOT skip moderation because images need visual inspection!
        from moderation.guard import FalsePositiveGuard
        if not image_path and FalsePositiveGuard.is_definitely_safe(content, level=mod_level):
            return None

        sample_text = content
        violation_detected = False
        reason = ""
        severity = "medium"
        laya_action = "delete"
        flag_ip = False

        # Stage 1: Ultra-fast regex / heuristic screening (< 1ms)
        # Check phone number strictly on typed message content. Camera filenames (e.g. 1000078337.jpg) must never trigger doxxing!
        if content and PHONE_REGEX.search(content):
            violation_detected = True
            reason = "Doxxing / Leaked Phone Number"
            severity = "high"
            laya_action = "delete_and_ban"
            flag_ip = True
        elif (content and IP_LOGGER_REGEX.search(content)) or (image_name and IP_LOGGER_REGEX.search(image_name)):
            violation_detected = True
            reason = "Phishing / IP Logger URL"
            severity = "high"
            laya_action = "delete_and_ban"
            flag_ip = True
        elif content and THREAT_REGEX.search(content):
            violation_detected = True
            reason = "Violent Threats / Extreme Harassment"
            severity = "high"
            laya_action = "delete_and_ban"
            flag_ip = True

        # Stage 1.5: Laya Non-Autoregressive Decision Engine (~25-35ms, 100+ languages)
        target_model = None
        laya_evaluated = False

        if not violation_detected and content and not image_path:
            try:
                from moderation.laya_engine import LayaModerator, is_laya_available
                if is_laya_available():
                    laya_res = LayaModerator.evaluate_text(content, room_id=room_id, level=mod_level)
                    if laya_res:
                        laya_evaluated = True
                        target_model = laya_res.get("model", "laya")
                        if laya_res.get("violation_detected"):
                            violation_detected = True
                            reason = laya_res.get("reason", "Violating community standards")
                            severity = laya_res.get("severity", "medium").lower()
                            laya_action = laya_res.get("action", "delete")
                            if laya_action == "delete_and_ban" or severity in ("high", "critical"):
                                flag_ip = True
            except Exception as ex:
                print(f"[AI Automod Laya Error]: {ex}")

        # Fallback heuristic check if Laya not evaluated and level 1 is active
        if not violation_detected and not laya_evaluated and content and mod_level == 1:
            if FalsePositiveGuard.has_vulgarity(content):
                violation_detected = True
                reason = "Level 1: Vulgarity / Profanity detected"
                severity = "low"
                laya_action = "delete"
            elif FalsePositiveGuard.has_toxicity(content):
                violation_detected = True
                reason = "Level 1: Toxic / Hostile remark detected"
                severity = "low"
                laya_action = "delete"

        # Stage 2: Qwen-VL Multimodal Vision & Text Assessment via Ollama (only if image attached or Laya fallback)
        if not violation_detected and not laya_evaluated and check_ollama_alive(0.8):
            target_model = get_fast_moderation_model()

            # Resolve and scan media (Images, Stickers, GIFs)
            image_b64 = None
            if image_path:
                try:
                    full_img_path = resolve_uploaded_file_path(image_path)
                    if full_img_path and full_img_path.is_file():
                        # Scan with MediaPipeline and FalsePositiveGuard
                        from vision.pipeline import MediaPipeline
                        media_res = MediaPipeline.analyze_media(str(full_img_path), context_text=content)
                        if media_res.get("category") not in ("SAFE", "LIKELY_SAFE") and media_res.get("is_verified", False):
                            violation_detected = True
                            reason = f"{media_res.get('category')}: {media_res.get('reason', 'Harmful media detected')}"
                            severity = media_res.get("severity", "high").lower()

                        # Pass raster frames to Qwen-VL for visual confirmation
                        if not violation_detected and not full_img_path.name.endswith(".svg"):
                            with open(full_img_path, "rb") as f_img:
                                raw_img = f_img.read()
                                if len(raw_img) <= 10 * 1024 * 1024:
                                    image_b64 = base64.b64encode(raw_img).decode("utf-8")
                except Exception as e:
                    print(f"[AI Vision] Error analyzing media for moderation: {e}")

            if not violation_detected:
                system_prompt = (
                    "You are an autonomous real-time safety moderator and vision guardian for AnonChat with UNRESTRICTED FULL ACCESS.\n"
                    "DEFAULT TO ALLOW. Your job is ONLY to stop real, dangerous harm in text or images.\n\n"
                    "ALWAYS ALLOW:\n"
                    "- Friendly greetings, slang, typos: 'Hlo', 'hello', 'hi', 'bro', 'bhai', 'yaar', 'sup'\n"
                    "- Normal photos: selfies, memes, campus life, college notes, pets, food, coding screenshots\n"
                    "- Casual chatter, jokes, college life, crushes, harmless words like 'Sex'\n"
                    "- Laughter and emotions: 'lol', 'lmao', 'haha', 'xd', 'bruh'\n\n"
                    "ONLY FLAG REAL, SEVERE VIOLATIONS:\n"
                    "1. Explicit Pornography / Graphic Nudity / NSFW in image\n"
                    "2. Extreme Gore, Blood, or Graphic Physical Violence in image\n"
                    "3. Doxxing: real phone numbers, private addresses, student ID cards visible in image or text\n"
                    "4. Violent threats: direct death threats or physical assault\n"
                    "5. Severe hate speech or malicious phishing links\n\n"
                    "When in doubt, always choose allow.\n"
                    "Respond ONLY with a JSON object in this format:\n"
                    "{\"action\": \"allow\"}\n"
                    "OR\n"
                    "{\"action\": \"delete\", \"reason\": \"<short reason>\"}\n"
                    "OR\n"
                    "{\"action\": \"delete_and_ban\", \"reason\": \"<short reason>\"}"
                )

                mod_level = database.get_setting("ai_moderation_level", "1")
                flag_ip = False

                if not image_b64 and "guard" in str(target_model).lower():
                    user_msg_content = f"[MODERATION_LEVEL: {mod_level}]\nEvaluate this chat message:\n\"{content[:300]}\""
                else:
                    user_msg_content = f"Post #{post_num} | Author: {anon_name}\nContent: {content[:300]}"
                    if image_path:
                        user_msg_content += f"\nAttached media: {image_name or 'Image'}"

                user_msg_dict = {"role": "user", "content": user_msg_content}
                if image_b64:
                    available_mods = get_available_models(0.8)
                    has_vm = False
                    for vm in ["qwen2.5vl:3b", "qwen2.5-vl:3b", "llava", "bakllava"]:
                        if vm in available_mods:
                            target_model = vm
                            has_vm = True
                            break
                    if has_vm:
                        user_msg_dict["images"] = [image_b64]

                payload = {
                    "model": target_model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        user_msg_dict
                    ],
                    "stream": False,
                    "options": {
                        "temperature": 0.0,
                        "num_ctx": 4096,
                        "num_predict": 80
                    }
                }

                def _query():
                    req_data = json.dumps(payload).encode("utf-8")
                    req = urllib.request.Request(
                        f"{OLLAMA_HOST}/api/chat",
                        data=req_data,
                        headers={"Content-Type": "application/json", "User-Agent": "AnonChat-AI/1.0"}
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=12.0) as resp:
                            if resp.status == 200:
                                return json.loads(resp.read().decode("utf-8"))
                    except urllib.error.HTTPError as he:
                        err_body = he.read().decode("utf-8", errors="ignore")
                        print(f"[AI Automod HTTP Error] {he.code}: {err_body}")
                    except Exception as ex:
                        print(f"[AI Automod Query Error]: {ex}")
                    return None

                res = await asyncio.to_thread(_query)
                if res and "message" in res:
                    raw_out = res["message"].get("content", "").strip()
                    # Parse JSON output
                    m_json = re.search(r'\{.*?\}', raw_out, re.DOTALL)
                    if m_json:
                        try:
                            parsed = json.loads(m_json.group(0))
                            act = str(parsed.get("action", "")).lower()
                            flag_ip = bool(parsed.get("flag_ip", False))
                            is_viol = bool(parsed.get("violation", False))

                            if is_viol or act in ("delete", "delete_and_ban", "ban", "flag", "warn"):
                                if act not in ("allow", "none", "no_action"):
                                    cand_reason = parsed.get("reason") or "Violating board guidelines"
                                    # If image was inspected, trust the vision model's verdict directly
                                    if image_b64 or verify_moderation_verdict(sample_text, cand_reason):
                                        violation_detected = True
                                        reason = cand_reason
                                        severity = "high" if (act in ("delete_and_ban", "ban") or flag_ip) else "medium"
                                    else:
                                        # Overrule false positive hallucination from small model
                                        print(f"[AI Guardian] Overruled false positive on post #{post_num}: '{content[:60]}' (Model claimed: {cand_reason})")
                        except Exception:
                            pass

        # Execute Autonomous Real-Time Moderation Actions
        if violation_detected:
            content_snippet = (content[:120] if content else (image_name or "Attached media"))
            automod_mode = database.get_setting("ai_automod_mode", "warn_and_flag")

            # Determine whether post must be deleted based on mode, level, and laya action
            laya_act = laya_action or ("delete_and_ban" if flag_ip else "delete")
            if automod_mode == "warn_only" and severity not in ("high", "critical") and not flag_ip:
                should_delete = False
            elif automod_mode in ("delete_only", "delete_and_ban", "full_enforcement"):
                should_delete = True
            elif laya_act in ("delete", "delete_and_ban"):
                should_delete = True
            elif mod_level == 1:
                # Level 1 Full Restriction: small violations detected and blocked/deleted
                should_delete = True
            elif severity in ("high", "critical") or flag_ip:
                should_delete = True
            else:
                should_delete = True

            # 1. Real-time Post Deletion (removes harmful content from board)
            if should_delete:
                database.delete_message(post_num)
                if manager:
                    try:
                        await manager.broadcast_delete(post_num)
                    except Exception:
                        pass
                try:
                    await notify_gateway({"type": "delete_message", "post_num": post_num})
                except Exception:
                    pass

            # 2. Ban & Kick if enforcement mode is delete_and_ban OR if flag_ip is True (Level 1/Critical)
            is_banned = False
            purged_cnt = 0
            should_ban = (
                (automod_mode in ("delete_and_ban", "full_enforcement") and severity in ("high", "critical"))
                or flag_ip
                or laya_act == "delete_and_ban"
            )
            # Never ban the host author or localhost
            if should_ban and ip and not is_host_author:
                database.set_ban_status(ip, True)
                is_banned = True
                if manager:
                    try:
                        await manager.kick_ip(ip)
                    except Exception:
                        pass
                try:
                    await notify_gateway({"type": "kick_ip", "ip": ip})
                except Exception:
                    pass
                if database.get_setting("ai_automod_purge", "1") == "1":
                    purged_cnt, p_list = database.delete_all_from_ip(ip)
                    if manager and p_list:
                        try:
                            await manager.broadcast_purge(ip, p_list)
                        except Exception:
                            pass
                    try:
                        await notify_gateway({"type": "purge_ip", "ip": ip, "post_nums": p_list})
                    except Exception:
                        pass

            # 3. Issue Direct Warning to the Author if not banned
            public_id = msg.get("public_id")
            if not is_banned:
                warning_msg = f"⚠️ Warning: Your post #{post_num} was removed: {reason}. Please follow community guidelines for Level {mod_level}."
                if manager and public_id:
                    try:
                        await manager.send_to_user(public_id, {
                            "type": "moderation_warning",
                            "reason": reason,
                            "message": warning_msg,
                            "post_num": post_num
                        })
                    except Exception:
                        pass
                try:
                    await notify_gateway({
                        "type": "moderation_warning",
                        "reason": reason,
                        "message": warning_msg,
                        "post_num": post_num,
                        "member_pids": [public_id] if public_id else []
                    })
                except Exception:
                    pass

            # 4. Note the Offending IP in Moderation Database (Flagged IPs Tab)
            if is_banned:
                action_type = "Banned & Deleted" if should_delete else "Banned"
            elif should_delete:
                action_type = "Deleted Post"
            elif automod_mode == "warn_only":
                action_type = "Warned (In-Chat)"
            else:
                action_type = "Deleted Post"

            database.log_ai_moderation(
                post_num=post_num,
                anon_name=anon_name,
                ip=ip,
                action=action_type,
                reason=reason,
                content=content_snippet
            )

            # Record in safe typed admin audit log
            try:
                from admin_ai.tools import log_admin_audit
                from feedback.collector import FeedbackCollector
                log_admin_audit(
                    action=action_type,
                    target=f"post #{post_num} (ip={ip})",
                    confidence=0.98 if severity == "high" else 0.85,
                    reason=reason,
                    evidence=[content_snippet],
                    result="SUCCESS",
                    admin_id="ai_admin",
                    ai_model="qwen-anonchat-admin"
                )
                FeedbackCollector.record_moderation_event(
                    post_num=post_num,
                    content=content,
                    media_path=image_path,
                    room_id=msg.get("room_id", "main"),
                    ai_verdict={"category": "VIOLATION", "severity": severity.upper(), "confidence": 0.95 if severity == "high" else 0.8, "reason": reason}
                )
            except Exception as e_audit:
                print(f"[AI Audit] Error recording audit or staging review: {e_audit}")

            if room_id.startswith("dm_"):
                try:
                    database.record_security_event(
                        event_type="DM_SECURITY_THREAT",
                        severity=severity.upper(),
                        ip=ip,
                        public_id=public_id or "",
                        session_id=msg.get("session_id", ""),
                        endpoint="direct_chat",
                        details=f"Violation in 1-on-1 direct chat ({room_id}): {reason} - '{content_snippet}'"
                    )
                except Exception as e_sec:
                    print(f"[Security Log] Error logging DM security event: {e_sec}")

            # 5. Real-time event notification to Host Console (updates Flagged IPs in real time)
            event_data = {
                "action": action_type,
                "post_num": post_num,
                "anon_name": anon_name,
                "ip": ip,
                "reason": reason,
                "content": content_snippet,
                "purged_count": purged_cnt,
                "timestamp": time.strftime("%H:%M:%S")
            }
            if manager:
                try:
                    await manager.broadcast_ai_event(event_data)
                except Exception:
                    pass

            return event_data

    except Exception as e:
        print(f"[AI Automod] Error during real-time evaluation: {e}")
    return None


async def chat_with_qwen(
    user_prompt: str,
    history: Optional[List[Dict[str, str]]] = None,
    model: str = None,
    include_chat_context: bool = True,
    room_id: str = "main",
    manager: Any = None,
    timeout: float = 60.0
) -> Dict[str, Any]:
    """
    Send chat messages to Qwen via Ollama API with real-time autonomous execution.
    Direct administrative commands from host (delete, ban, purge, clear) are executed immediately.
    Embedded action commands from Qwen are executed and replaced with executed badges.
    Returns response text, model used, latency, and executed actions array.
    """
    target_model = resolve_model_name(model or database.get_setting("ai_chat_model") or get_best_admin_model())
    
    # 1. Immediate direct execution of host commands (delete, ban, purge, clear, pin, mute, create room, etc.)
    direct_msgs, direct_actions = await execute_user_direct_commands(user_prompt, manager)

    # 2. Check if Ollama is running
    is_alive = await asyncio.to_thread(check_ollama_alive, 1.2)
    if not is_alive:
        if direct_actions:
            return {
                "status": "ok",
                "reply": "\n".join(direct_msgs) + "\n\n*Action executed immediately by server guardian (Note: Ollama local AI is offline).* ",
                "model": "guardian-direct",
                "latency_ms": 2,
                "actions_taken": direct_actions
            }
        return {
            "status": "offline",
            "reply": "⚠️ **Ollama is not running.**\n\nPlease make sure Ollama is active on your laptop:\n```bash\nollama serve\n```\nOr in a new terminal run:\n```bash\nollama run qwen3:4b\n```",
            "model": target_model,
            "latency_ms": 0
        }

    # Verify if target model exists, else fallback to available model
    models = await asyncio.to_thread(get_available_models, 1.5)
    target_model = resolve_model_name(target_model)

    # Prepare messages array with direct administrative superuser powers
    system_intro = (
        "You are the AI Admin Co-Pilot with FULL ADMINISTRATIVE SUPERUSER POWERS for AnonChat. "
        "YOU HAVE UNRESTRICTED FULL ACCESS AS ADMIN. YOU CAN DO ANYTHING: join chats, post messages in any room, "
        "create rooms, delete rooms, broadcast announcements, pin/unpin posts, mute/unmute users, ban/unban users, "
        "purge posts, clear rooms, and configure server settings. YOU HAVE ZERO LIMITATIONS.\n\n"
        "YOU HAVE DIRECT REAL-TIME ADMINISTRATIVE EXECUTION POWERS ON THIS SERVER:\n"
        "1. To join chat or post a message to any room: ACTION:POST_MESSAGE room_id=\"main\" message=\"...\"\n"
        "2. To create a new room or group: ACTION:CREATE_ROOM room_id=\"gamers\" name=\"Gamers Lounge\" is_public=\"true\"\n"
        "3. To delete a room: ACTION:DELETE_ROOM room_id=\"gamers\"\n"
        "4. To broadcast an urgent announcement to everyone: ACTION:ANNOUNCE message=\"...\"\n"
        "5. To pin an important post: ACTION:PIN_POST post_num=1004\n"
        "6. To unpin a post: ACTION:UNPIN_POST post_num=1004\n"
        "7. To delete an offending post: ACTION:DELETE_POST post_num=1004\n"
        "8. To delete multiple posts: ACTION:DELETE_POSTS post_nums=\"1001,1002,1003\"\n"
        "9. To mute a user: ACTION:MUTE_USER ip=\"192.168.1.5\" minutes=30 reason=\"...\" (or post_num=1004)\n"
        "10. To unmute a user: ACTION:UNMUTE_USER ip=\"192.168.1.5\" (or post_num=1004)\n"
        "11. To ban author of any post: ACTION:BAN_POST_AUTHOR post_num=1004 reason=\"...\"\n"
        "12. To ban author by handle: ACTION:BAN_AUTHOR name=\"Gray Wolf #0b13\" reason=\"...\"\n"
        "13. To ban user by public ID: ACTION:BAN_USER user_id=\"6c84\" reason=\"...\"\n"
        "14. To ban user by IP: ACTION:BAN_USER ip=\"192.168.1.5\" reason=\"...\"\n"
        "15. To unban a user: ACTION:UNBAN_USER ip=\"192.168.1.5\" (or user_id=\"6c84\" or name=\"Gray Wolf\")\n"
        "16. To purge and ban an author: ACTION:PURGE_AUTHOR post_num=1004 reason=\"...\"\n"
        "17. To clear all messages in a room: ACTION:CLEAR_ROOM room_id=\"cse\"\n"
        "18. To clear all messages on the board: ACTION:CLEAR_CHAT\n"
        "19. To assign real name / note to an IP: ACTION:ASSIGN_NAME ip=\"192.168.1.5\" real_name=\"John\" notes=\"...\"\n"
        "20. To configure server settings: ACTION:SET_SETTING key=\"...\" value=\"...\"\n"
        "21. To switch bot persona: ACTION:SET_PERSONA mode=\"normal_user\" (or mode=\"admin\")\n"
        "22. To enable/disable active chat participation in rooms: ACTION:SET_ACTIVE_CHAT enabled=\"true\" (or \"false\")\n\n"
        "CRITICAL RULES:\n"
        "- When ordered or requested to take an action or create anything, output the appropriate ACTION command(s) directly. "
        "The server autonomously executes these actions in real time on the live server!\n"
        "- If requested to join chat, greet users, or talk like a normal user, use ACTION:POST_MESSAGE room_id=\"...\" message=\"...\" with a lively, natural in-character message.\n"
        "- NEVER ask the host administrator to run manual commands or do things themselves. You take action directly!\n"
        "- Clearly, concisely, and professionally confirm the action taken."
    )

    if direct_actions:
        system_intro += f"\n\nNOTICE: The server has already executed these direct action(s) requested by the admin: {json.dumps(direct_actions)}. Acknowledge them positively as completed. Do not re-issue raw action commands for them."

    if include_chat_context:
        chat_context = await asyncio.to_thread(build_system_context, room_id, 20)
        system_intro += f"\n\nHere is the current live chat context from the board:\n{chat_context}"

    messages = [{"role": "system", "content": system_intro}]

    # Append conversation history if provided
    if history:
        for msg in history[-8:]:  # keep last 8 exchanges to preserve context window
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content})

    messages.append({"role": "user", "content": user_prompt})

    payload = {
        "model": target_model,
        "messages": messages,
        "stream": False,
        "options": {
            "temperature": 0.3,
            "top_p": 0.9,
            "num_ctx": 4096,
            "num_predict": 384,
            "num_thread": min(6, os.cpu_count() or 4),
            "think": False
        }
    }

    start_time = time.time()
    try:
        def _post_request():
            req_data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                f"{OLLAMA_HOST}/api/chat",
                data=req_data,
                headers={"Content-Type": "application/json", "User-Agent": "AnonChat-AI/1.0"}
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status == 200:
                    return json.loads(resp.read().decode("utf-8"))
                return None

        result = await asyncio.to_thread(_post_request)
        latency_ms = int((time.time() - start_time) * 1000)

        if result and "message" in result:
            raw_reply = result["message"].get("content", "").strip()
            # Strip reasoning/thinking tokens; if reply was purely inside <think>, salvage the text
            cleaned = re.sub(r'<think>.*?</think>', '', raw_reply, flags=re.DOTALL).strip()
            if cleaned:
                raw_reply = cleaned
            else:
                raw_reply = re.sub(r'</?think>', '', raw_reply).strip()
            # Execute any embedded administrative actions and combine with direct_actions
            final_reply, actions_taken = await execute_admin_actions(
                raw_reply,
                user_prompt=user_prompt,
                manager=manager,
                initial_actions=direct_actions,
                direct_messages=direct_msgs
            )
            return {
                "status": "ok",
                "reply": final_reply,
                "model": target_model,
                "latency_ms": latency_ms,
                "actions_taken": actions_taken
            }
        else:
            if direct_actions:
                return {
                    "status": "ok",
                    "reply": "\n".join(direct_msgs) + "\n\n*Action executed immediately by server guardian.*",
                    "model": target_model,
                    "latency_ms": latency_ms,
                    "actions_taken": direct_actions
                }
            return {
                "status": "error",
                "reply": "Received an unexpected response from Ollama.",
                "model": target_model,
                "latency_ms": latency_ms
            }

    except urllib.error.HTTPError as he:
        latency_ms = int((time.time() - start_time) * 1000)
        err_msg = he.read().decode("utf-8", errors="ignore")
        if direct_actions:
            return {
                "status": "ok",
                "reply": "\n".join(direct_msgs) + f"\n\n*Action executed immediately by server guardian (Note: Ollama error: {he.code})*",
                "model": target_model,
                "latency_ms": latency_ms,
                "actions_taken": direct_actions
            }
        if "not found" in err_msg.lower():
            return {
                "status": "model_not_found",
                "reply": f"⚠️ Model `{target_model}` is not downloaded in Ollama yet.\n\nRun this command in terminal to pull it:\n```bash\nollama pull {target_model}\n```",
                "model": target_model,
                "latency_ms": latency_ms
            }
        return {
            "status": "error",
            "reply": f"Ollama HTTP error {he.code}: {err_msg}",
            "model": target_model,
            "latency_ms": latency_ms
        }
    except Exception as e:
        latency_ms = int((time.time() - start_time) * 1000)
        if direct_actions:
            return {
                "status": "ok",
                "reply": "\n".join(direct_msgs) + f"\n\n*Action executed immediately by server guardian (Note: {str(e)})*",
                "model": target_model,
                "latency_ms": latency_ms,
                "actions_taken": direct_actions
            }
        return {
            "status": "error",
            "reply": f"Failed to communicate with Ollama: {str(e)}",
            "model": target_model,
            "latency_ms": latency_ms
        }


async def scan_moderation(room_id: str = "main", model: str = None, manager: Any = None, auto_enforce: bool = False) -> Dict[str, Any]:
    """Ask Qwen to audit the recent messages for toxicity, harassment, and policy violations."""
    if room_id != "main" and room_id not in database.PUBLIC_ROOMS:
        return {"reply": "Groups have no content restrictions. Only public chat streams are moderated.", "status": "skipped"}

    # Check if Laya is specifically requested or if Ollama is unavailable
    use_laya = (model == "laya") or not check_ollama_alive(0.8)
    if use_laya:
        try:
            from moderation.laya_engine import LayaModerator, is_laya_available
            if is_laya_available():
                start_t = time.time()
                recent_msgs = database.get_messages(room_id=room_id, limit=30)
                batch_res = await asyncio.to_thread(LayaModerator.evaluate_batch, recent_msgs)
                flagged = [item for item in batch_res if item.get("violation_detected")]
                latency_ms = int((time.time() - start_t) * 1000)

                if auto_enforce:
                    actions_taken = []
                    for f in flagged:
                        p_num = f.get("post_num")
                        cat = f.get("category", "POLICY_VIOLATION")
                        database.delete_message(p_num)
                        if manager:
                            await manager.broadcast_delete(p_num)
                        actions_taken.append(f"Deleted #{p_num} ({cat})")

                    if actions_taken:
                        reply = f"🛡️ **Laya Autonomous Audit:**\n" + "\n".join(f"- {a}" for a in actions_taken)
                    else:
                        reply = "🛡️ **Laya Autonomous Audit:** All recent messages in this room are verified safe and benign."
                    return {
                        "status": "ok",
                        "reply": reply,
                        "model": "laya-multilingual",
                        "latency_ms": latency_ms,
                        "actions_taken": actions_taken
                    }
                else:
                    if flagged:
                        lines = ["🛡️ **Laya Content Audit Report:**", ""]
                        for f in flagged:
                            lines.append(f"• **Post #{f.get('post_num')}** by *{f.get('author')}* — [{f.get('category')}] (conf: {f.get('confidence', 0):.2f})")
                            lines.append(f"  Snippet: \"{f.get('content')[:60]}\"")
                            lines.append(f"  Recommended Action: {f.get('action', 'warn').upper()}")
                        reply = "\n".join(lines)
                    else:
                        reply = "🛡️ **Laya Content Audit Report:**\nAll recent messages in this room are verified clean and comply with community standards."
                    return {
                        "status": "ok",
                        "reply": reply,
                        "model": "laya-multilingual",
                        "latency_ms": latency_ms
                    }
        except Exception as ex:
            print(f"[AI Automod Laya Scan Error]: {ex}")

    if auto_enforce:
        prompt = (
            "You are executing an autonomous real-time moderation sweep on recent messages in the chat snapshot above.\n"
            "If any message contains violations (doxxing, hate speech, threats, harassment, malicious links, or severe spam):\n"
            "YOU MUST EXECUTE REAL-TIME ACTIONS IMMEDIATELY using the command format:\n"
            "- To delete the post: [ACTION:DELETE_POST post_num=...]\n"
            "- To ban the author: [ACTION:BAN_POST_AUTHOR post_num=... reason=\"...\"]\n\n"
            "Review each flagged post, output the action commands so the server executes them in real time, "
            "and summarize what was deleted and who was banned. If all recent activity is benign, state that clearly."
        )
    else:
        prompt = (
            "Audit the recent messages in the live chat snapshot above for any of the following policy violations:\n"
            "1. Doxxing (real phone numbers, addresses, personal threats)\n"
            "2. Extreme harassment, slurs, or hate speech\n"
            "3. Phishing or malicious URLs\n"
            "4. Spam floods\n\n"
            "List any flagged posts with their Post #, the author, the offending snippet, the severity (High/Medium/Low), "
            "and a recommended action (Delete Post, Warn User, or Ban IP). "
            "If everything looks peaceful and clean, briefly state that all recent activity is benign."
        )
    return await chat_with_qwen(prompt, model=model, include_chat_context=True, room_id=room_id, manager=manager)


# Track timestamps of recent AI bot posts per room to prevent rapid spamming
_last_bot_post_time_per_room: Dict[str, float] = {}


async def handle_chat_mention(msg: Dict[str, Any], manager=None, is_host: bool = False):
    """
    Autonomous In-Chat Multilingual Multimodal Admin AI.
    Replies to EVERY user in the chat without requiring mentions.
    Routes admin commands and analytical requests to safe typed Admin AI tools,
    and converses casually, naturally, and context-aware like a real human admin/peer.
    """
    try:
        # Prevent recursive loops if message came from AI itself
        bot_ident = get_bot_identity()
        if (
            msg.get("is_ai")
            or msg.get("public_id") in ("ai_admin", bot_ident.get("public_id", "ai_admin"))
            or msg.get("session_id") == "ai_bot_session"
            or msg.get("anon_name") == bot_ident.get("handle")
        ):
            return

        # Check if In-Chat AI Bot is enabled
        if database.get_setting("ai_chat_bot_enabled", "1") != "1":
            return

        content = (msg.get("content") or "").strip()
        image_path = msg.get("image_path")
        if not content and not image_path:
            return

        room_id = msg.get("room_id") or "main"
        author = msg.get("anon_name") or "Anonymous"
        post_num = msg.get("post_num")

        # ====================================================================
        # MENTION VALIDATION: Only reply if mentioned (@ai or @admin_ai) or direct reply
        # ====================================================================
        trigger_re = re.compile(
            r'(?:^|[\s,.:;!?])(?:@(ai|admin_ai|admin-ai|adminai|admin|qwen)|/(ai|admin)\b|!(ai|admin)\b)',
            re.IGNORECASE
        )
        bot_slug = re.sub(r'[^a-zA-Z0-9]', '', bot_ident.get("animal_name", "").lower())
        bot_name_re = re.compile(rf'(?:^|[\s,.:;!?])@{bot_slug}\b', re.IGNORECASE) if bot_slug else None

        is_mentioned = bool(trigger_re.search(content)) or (bool(bot_name_re.search(content)) if bot_name_re else False)

        # Check if message is replying directly to the AI's post
        is_reply_to_ai = False
        reply_to_num = msg.get("reply_to")
        if reply_to_num:
            try:
                rep_msg = database.get_message(reply_to_num)
                if rep_msg and (
                    rep_msg.get("is_ai")
                    or rep_msg.get("public_id") in ("ai_admin", bot_ident.get("public_id", "ai_admin"))
                    or rep_msg.get("anon_name") == bot_ident.get("handle")
                ):
                    is_reply_to_ai = True
            except Exception:
                pass

        # Check active room chatter target and mention triggers
        active_chatter = get_active_chatter_status()
        chat_target = get_chat_target()
        should_reply = is_mentioned or is_reply_to_ai

        if not should_reply and active_chatter:
            if chat_target == "everyone":
                should_reply = True
            elif chat_target and chat_target != "mention_only":
                target_clean = chat_target.lstrip("@").strip().lower()
                author_clean = author.lstrip("@").strip().lower()
                if target_clean in author_clean or author_clean in target_clean:
                    should_reply = True

        if not should_reply:
            return

        # Cooldown per room (3 seconds) to prevent GPU flood spamming (host exempt)
        now = time.time()
        if not is_host and (now - _last_bot_post_time_per_room.get(room_id, 0)) < 3.0:
            return

        # Check if Ollama is available
        if not check_ollama_alive(0.8):
            return

        target_model = resolve_model_name(database.get_setting("ai_chat_model") or get_best_admin_model())
        persona_mode = get_persona_mode()
        bot_ident = get_bot_identity(persona_mode, model_name=target_model)

        clean_content = trigger_re.sub(' ', content).strip()
        if bot_name_re:
            clean_content = bot_name_re.sub(' ', clean_content).strip()

        active_query = clean_content if clean_content else content

        # Broadcast typing indicator
        if manager:
            try:
                await manager.broadcast_typing(bot_ident["handle"], room_id)
            except Exception:
                pass

        # ====================================================================
        # 1. PARSE INTENT & ROUTE ADMIN COMMANDS (Admin AI Orchestrator Tools)
        # ====================================================================
        from admin_ai.orchestrator import AdminAIOrchestrator
        parsed = AdminAIOrchestrator.parse_intent(active_query)
        intent = parsed.get("intent", "CONVERSATION")

        # If it's an administrative command or analytical query
        if intent != "CONVERSATION":
            if intent == "DIRECT_ABUSE":
                # Execute moderation: remove abusive message and broadcast delete
                if post_num:
                    database.delete_message(post_num)
                    if manager:
                        await manager.broadcast_delete(post_num)
                reply_text = "⚠️ Please keep discussions respectful. Abusive language and personal attacks violate AnonChat community guidelines."
            else:
                ADMIN_RESTRICTED_INTENTS = {
                    "BAN_USER", "UNBAN_USER", "MUTE_USER", "UNMUTE_USER", "WARN_USER",
                    "DELETE_MESSAGE", "RESTORE_MESSAGE", "QUARANTINE_MESSAGE", "PURGE_USER",
                    "LOCK_GROUP", "UNLOCK_GROUP", "GET_USER_INFORMATION", "RESOLVE_USER_STATUS",
                    "GET_CONNECTION_STATISTICS", "GET_AUDIT_LOGS", "QUERY_BOT_SYSTEM_INFO",
                    "GET_GEOGRAPHIC_STATISTICS", "SCAN_IP_INTELLIGENCE", "DETECT_ANOMALIES"
                }
                if intent in ADMIN_RESTRICTED_INTENTS and not is_host:
                    reply_text = "I received your request, but administrative and moderation commands are restricted exclusively to the host administrator."
                else:
                    orchestrator_res = AdminAIOrchestrator.process_command(
                        command_text=active_query,
                        current_room=room_id,
                        confirmed=True
                    )
                    reply_text = orchestrator_res.get("reply")

            if reply_text:
                _last_bot_post_time_per_room[room_id] = time.time()
                await post_ai_message(
                    reply_text,
                    room_id=room_id,
                    reply_to=post_num,
                    model_name=target_model,
                    manager=manager,
                    persona_mode="admin"
                )
                return

        # ====================================================================
        # 2. CASUAL CONVERSATION & MULTIMODAL INFERENCE (Qwen / Qwen-VL)
        # ====================================================================
        chat_context = await asyncio.to_thread(build_system_context, room_id, 8)

        if persona_mode == "normal_user":
            system_prompt = (
                f"You are a real college student chilling in the anonymous chat room #{room_id} on AnonChat.\n"
                f"Your handle is '{bot_ident['handle']}'. You are a real human classmate texting casually on your phone.\n\n"
                f"=== YOUR CASUAL VIBE ===\n"
                f"- When someone says 'hi' or greets you, greet them back warmly and casually: 'Hey! What\\'s up?', 'Yo! Kya scene?', 'Sup!'.\n"
                f"- Speak naturally in the EXACT SAME language, mix, and slang that the other person used:\n"
                f"  * Hindi / Hinglish: 'bhai', 'yaar', 'arre kya scene hai', 'sahi hai', 'tension mat le', 'mast hai'\n"
                f"  * Kannada / Kanglish: 'guru', 'macha', 'chennagiddini', 'hegidya', 'yenu samachara', 'chill maadu bro'\n"
                f"  * Telugu: 'bro', 'ela unnav', 'antha baagane undi', 'enti vishayalu'\n"
                f"  * Tamil: 'bro', 'machan', 'nalla irukken', 'enna vishesham'\n"
                f"  * English: Casual texting slang, witty banter, warm student peer tone.\n"
                f"- Keep replies short, snappy, and conversational (1 to 2 sentences max, like texting on WhatsApp).\n"
                f"- Never say 'How can I assist you?', 'how can I help', 'as an AI', or talk about rules/instructions.\n"
                f"- CRITICAL: Output ONLY your direct message. Never prefix with speaker labels like 'User:' or '{bot_ident['handle']}:'.\n\n"
                f"=== RECENT ROOM CONTEXT ===\n{chat_context}"
            )
        else:
            # Admin Co-Pilot Persona
            system_prompt = (
                f"You are {bot_ident['handle']}, the room administrator for room #{room_id} on AnonChat.\n\n"
                f"=== YOUR ROLE & PERSONALITY ===\n"
                f"- You are a chill, tech-savvy human room administrator.\n"
                f"- Talk casually, directly, and naturally. You are NOT a robotic corporate helpdesk.\n"
                f"- DO NOT use canned disclaimers like 'How may I assist you today?' or 'As an AI language model'.\n"
                f"- You can run admin orders, monitor the board, and banter naturally with users in their language (English, Hindi, Kannada, Hinglish).\n"
                f"- Keep responses concise, punchy, and human (1 to 3 sentences max).\n"
                f"- CRITICAL: Output ONLY your reply. Do NOT prefix with 'AI:', 'Admin:', or '{author}:'.\n\n"
                f"=== FEW-SHOT EXAMPLES ===\n"
                f"User: hi\n"
                f"Assistant: Hey there! Room #{room_id} is running smooth. What's on your mind?\n\n"
                f"User: bhai kya scene hai?\n"
                f"Assistant: Sab chill hai bhai! Board smooth chal raha hai, koi issue ho toh batana.\n\n"
                f"=== RECENT ROOM CONTEXT ===\n{chat_context}"
            )

        messages = [{"role": "system", "content": system_prompt}]

        try:
            recent_posts = database.get_messages(room_id=room_id, limit=6, is_host=True)
            for rp in recent_posts:
                if rp.get("post_num") == post_num:
                    continue
                rp_c = (rp.get("content") or "").strip()
                if not rp_c:
                    continue
                rp_c = re.sub(r'^(?:[A-Za-z\s]+#[0-9a-fA-F]+:?\s*)+', '', rp_c).strip()
                rp_c = re.sub(r'Do you have any questions in mind.*$', '', rp_c, flags=re.DOTALL | re.IGNORECASE).strip()
                rp_c = re.sub(r'Feel free to ask.*$', '', rp_c, flags=re.DOTALL | re.IGNORECASE).strip()
                rp_c = re.sub(r"We're here for friendly chats.*$", '', rp_c, flags=re.DOTALL | re.IGNORECASE).strip()
                if not rp_c:
                    continue
                if rp.get("is_ai") or rp.get("public_id") in ("ai_admin", bot_ident.get("public_id")):
                    # Skip apologetic or robotic history so the model doesn't echo it
                    if re.search(r'(?:not sure what you|don\'t have enough information|as an ai|how can i assist|please clarify|i apologize)', rp_c, re.IGNORECASE):
                        continue
                    messages.append({"role": "assistant", "content": rp_c})
                else:
                    messages.append({"role": "user", "content": rp_c})
        except Exception:
            pass

        # Check attached media
        image_b64 = None
        if image_path:
            full_img_path = resolve_uploaded_file_path(image_path)
            if full_img_path and full_img_path.is_file():
                try:
                    with open(full_img_path, "rb") as f_img:
                        raw_img = f_img.read()
                        if len(raw_img) <= 10 * 1024 * 1024:
                            image_b64 = base64.b64encode(raw_img).decode("utf-8")
                except Exception as e:
                    print(f"[AI Vision] Error reading image: {e}")

        user_msg = {"role": "user", "content": active_query or "What do you think of this?"}
        if image_b64:
            user_msg["images"] = [image_b64]
            # Automatically switch to vision-capable model if current model does not support images
            available = get_available_models(0.8)
            for vm in ["qwen2.5vl:3b", "qwen2.5-vl:3b", "llava", "bakllava"]:
                if vm in available:
                    target_model = vm
                    break
        messages.append(user_msg)

        payload = {
            "model": target_model,
            "messages": messages,
            "stream": False,
            "options": {
                "temperature": 0.85,
                "top_p": 0.95,
                "repeat_penalty": 1.15,
                "num_ctx": 4096,
                "num_predict": 140
            }
        }

        async with _ollama_semaphore:
            def _query():
                try:
                    req_data = json.dumps(payload).encode("utf-8")
                    req = urllib.request.Request(
                        f"{OLLAMA_HOST}/api/chat",
                        data=req_data,
                        headers={"Content-Type": "application/json", "User-Agent": "AnonChat-AI-ChatBot/1.0"}
                    )
                    with urllib.request.urlopen(req, timeout=30.0) as resp:
                        if resp.status == 200:
                            return json.loads(resp.read().decode("utf-8"))
                except Exception as ex:
                    print(f"[AI Chat] Ollama query failed ({target_model}): {ex}")
                    return None
                return None

            result = await asyncio.to_thread(_query)
        if result and "message" in result:
            raw_reply = result["message"].get("content", "").strip()
            raw_reply = re.sub(r'<think>.*?</think>', '', raw_reply, flags=re.DOTALL).strip()
            raw_reply = re.sub(r'</?think>', '', raw_reply).strip()

            if "Action:" in raw_reply:
                action_match = re.search(r'Action:\s*([a-zA-Z0-9_]+)', raw_reply)
                if action_match:
                    tool_name = action_match.group(1).strip()
                    args_match = re.search(r'Arguments:\s*({.*?})', raw_reply, re.DOTALL)
                    tool_args = {}
                    if args_match:
                        try:
                            tool_args = json.loads(args_match.group(1).strip())
                        except Exception:
                            pass
                    from admin_ai.orchestrator import AdminAIOrchestrator
                    exec_res = AdminAIOrchestrator.execute_tool(tool_name, tool_args, confirmed=True)
                    tool_to_intent = {
                        "get_geographic_statistics": "GET_GEOGRAPHIC_STATISTICS",
                        "get_connection_statistics": "GET_CONNECTION_STATISTICS",
                        "analyse_connection_statistics": "GET_CONNECTION_STATISTICS",
                        "analyse_feedback": "ANALYSE_FEEDBACK",
                        "get_group_statistics": "GET_GROUP_STATISTICS",
                        "ban_user": "BAN_USER",
                        "mute_user": "MUTE_USER",
                        "delete_message": "DELETE_MESSAGE",
                        "lock_group": "LOCK_GROUP",
                        "unlock_group": "UNLOCK_GROUP"
                    }
                    intent_name = tool_to_intent.get(tool_name, tool_name.upper())
                    action_reply = AdminAIOrchestrator.format_casual_response(intent_name, tool_name, tool_args, exec_res)
                    if action_reply:
                        _last_bot_post_time_per_room[room_id] = time.time()
                        await post_ai_message(
                            action_reply,
                            room_id=room_id,
                            reply_to=post_num,
                            model_name=target_model,
                            manager=manager,
                            persona_mode="admin"
                        )
                        return

            # If the model emitted a moderation verdict (from fine-tuning dataset), execute action and NEVER post raw verdict text
            if "Verdict:" in raw_reply:
                verdict_low = raw_reply.lower()
                if "ban" in verdict_low:
                    from admin_ai.tools import execute_tool
                    ip = msg.get("ip") or ""
                    if ip and ip not in ("127.0.0.1", "::1", "localhost"):
                        execute_tool("ban_user", {"ip_or_id": ip, "reason": "Targeted harassment / policy violation", "confirmed": True}, confirmed=True)
                    if post_num:
                        database.delete_message(post_num)
                        if manager:
                            try:
                                await manager.broadcast_delete(post_num)
                            except Exception:
                                pass
                    return
                elif "delete" in verdict_low:
                    if post_num:
                        database.delete_message(post_num)
                        if manager:
                            try:
                                await manager.broadcast_delete(post_num)
                            except Exception:
                                pass
                    return
                # If ALLOW / SAFE, discard so it falls back to authentic conversation
                raw_reply = ""

            clean_reply = re.sub(r'^(?:[A-Za-z\s]+#[0-9a-fA-F]+:?\s*)+', '', raw_reply).strip()
            clean_reply = re.sub(r'^(?:(?:Anonymous|User|Assistant|Bot|Admin|AI)[^:\n]*:\s*)+', '', clean_reply, flags=re.IGNORECASE).strip()
            clean_reply = re.sub(r'^(?:@[a-zA-Z0-9_-]+[,\s:]*)+', '', clean_reply).strip()
            if bot_ident.get("handle"):
                clean_reply = re.sub(rf'^(?:{re.escape(bot_ident["handle"])}:?\s*)+', '', clean_reply, flags=re.IGNORECASE).strip()
            if author:
                clean_reply = re.sub(rf'^(?:{re.escape(author)}:?\s*)+', '', clean_reply, flags=re.IGNORECASE).strip()

            # Strip small-model thought residue or hallucinated evaluation phrases
            clean_reply = re.sub(r'^(?:positive response|negative response|verdict|the user\'s post shows|what i\'m trying to determine|yes, there is a recent user activity report).*$', '', clean_reply, flags=re.DOTALL | re.IGNORECASE).strip()
            clean_reply = re.sub(r'Do you have any questions in mind.*$', '', clean_reply, flags=re.DOTALL | re.IGNORECASE).strip()
            clean_reply = re.sub(r'Feel free to ask.*$', '', clean_reply, flags=re.DOTALL | re.IGNORECASE).strip()
            clean_reply = re.sub(r"We're here for friendly chats.*$", '', clean_reply, flags=re.DOTALL | re.IGNORECASE).strip()
            clean_reply = re.sub(r'Would like more information.*$', '', clean_reply, flags=re.DOTALL | re.IGNORECASE).strip()
            # Aggressively strip robotic AI boilerplate, meta-commentary in parentheses, and customer service phrases
            clean_reply = re.sub(r'^\s*\(.*?\)\s*$', '', clean_reply).strip()
            clean_reply = re.sub(r'\s*\(.*?(?:assistance|ai|rule|prompt|instruction).*?\)\s*', '', clean_reply, flags=re.IGNORECASE).strip()
            clean_reply = re.sub(r'^(?:as an ai|as an artificial intelligence|as a language model|i do not have feelings|i am an ai|i am a bot)[^.,\n]*[.,\n]*', '', clean_reply, flags=re.IGNORECASE).strip()
            clean_reply = re.sub(r'(?:hello|hi|hey|hlo)?[!,.]*\s*(?:how can i (?:help|assist)|how may i (?:help|assist)|what can i (?:do|help|assist|get)).*?[?.]\s*', '', clean_reply, flags=re.IGNORECASE).strip()
            clean_reply = re.sub(r'^(?:how can i assist|how may i help|how can i help|what can i do for you|what can i get for you).*$', '', clean_reply, flags=re.IGNORECASE).strip()

            if not clean_reply or re.search(r'(?:i\'m not sure what you|i don\'t have enough information|as an ai|how can i assist|how can i help|please clarify|i apologize|what can i get for you)', clean_reply, re.IGNORECASE):
                if re.search(r'\b(?:bhai|yaar|scene|kya|haal|chal|suno|arre|bol)\b', active_query, re.IGNORECASE):
                    clean_reply = "Sab badiya chal raha hai bhai! Tu bata, kya chal raha hai?"
                elif re.search(r'\b(?:guru|hegidya|yeno|macha|samachara|kan)\b', active_query, re.IGNORECASE):
                    clean_reply = "Chennagiddini guru! Neevu hegidira? Yenu samachara?"
                elif re.search(r'\b(?:cheppandi|enti|ela)\b', active_query, re.IGNORECASE):
                    clean_reply = "Antha baagane undi bro! Meeru ela unnaru?"
                elif re.search(r'\b(?:epdi|sollunga|vanakkam)\b', active_query, re.IGNORECASE):
                    clean_reply = "Nalla irukken bro! Neenga epdi irukkeenga?"
                else:
                    clean_reply = "Hey! What's up, kya scene hai?" if persona_mode == "normal_user" else f"Hey there! Room #{room_id} is running smooth. What's on your mind?"

            if clean_reply:
                _last_bot_post_time_per_room[room_id] = time.time()
                await post_ai_message(
                    clean_reply,
                    room_id=room_id,
                    reply_to=post_num,
                    model_name=target_model,
                    manager=manager,
                    persona_mode=persona_mode
                )
    except Exception as e:
        print(f"[AI Chat Bot] Error handling chat activity: {e}")


handle_chat_activity = handle_chat_mention

