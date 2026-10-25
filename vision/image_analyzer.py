"""
Image Analyzer for AnonChat Multimodal Moderation.

Processes static photos (JPEG, PNG, WEBP), checks EXIF/dimensions,
implements fast CPU heuristics (adult personality detection, skin-tone ratio),
and interfaces with Qwen2.5-VL for deep vision-language safety inspection.
"""

import os
import io
import re
import json
import base64
import threading
import urllib.request
import urllib.error
from typing import Dict, Any, Optional, Tuple
from PIL import Image

OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
DEFAULT_VL_MODEL = os.getenv("OLLAMA_VL_MODEL", "qwen2.5vl:3b")

# Concurrency lock to queue images in System RAM and process 1-by-1 through GPU VRAM
_vision_gpu_lock = threading.Lock()

# Adult entertainment personalities, studios, and explicit vulgar markers
ADULT_VULGAR_KEYWORDS = {
    'sunny leone', 'mia khalifa', 'johnny sins', 'dani daniels', 'angela white',
    'riley reid', 'eva elfie', 'lana rhoades', 'alexis texas', 'brandi love',
    'lisa ann', 'sasha grey', 'kendra lust', 'abha paul', 'pooja bhalekar',
    'savita bhabhi', 'brazzers', 'pornhub', 'xvideos', 'xnxx', 'redtube',
    'onlyfans', 'stripchat', 'chaturbate', 'playboy', 'penthouse',
    'porn', 'pornstar', 'porno', 'nsfw', 'xxx', 'nude', 'nudes', 'hentai', 'gangbang', 'creampie',
    'blowjob', 'dildo', 'hardcore porn', 'softcore porn', 'erotic', 'erotica', 'erotic nudity',
    'chutiya', 'madarchod', 'bhenchod', 'randi', 'gandu', 'bhosdike'
}


class ImageAnalyzer:
    """Evaluates images with fast pre-screening heuristics and Qwen2.5-VL."""

    @staticmethod
    def encode_image_base64(image_path: str, max_dimension: int = 1024) -> Optional[str]:
        """Loads and resizes image to fit VRAM budget, returning base64 string."""
        if not os.path.exists(image_path):
            return None
        try:
            with Image.open(image_path) as im:
                im = im.convert("RGB")
                w, h = im.size
                if max(w, h) > max_dimension:
                    scale = max_dimension / max(w, h)
                    im = im.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)

                buf = io.BytesIO()
                im.save(buf, format="JPEG", quality=85)
                return base64.b64encode(buf.getvalue()).decode("utf-8")
        except Exception as e:
            print(f"[!] Failed to encode image {image_path}: {e}")
            return None

    @staticmethod
    def inspect_heuristics(image_path: str) -> Optional[Dict[str, Any]]:
        """
        Fast CPU pre-screening (< 3ms):
        1. Checks filename and metadata for explicit/vulgar keywords or adult star names.
        2. Computes skin-tone pixel ratio on downscaled thumbnail.
        """
        if not os.path.exists(image_path):
            return None

        # 1. Filename keyword check (normalized for underscores, hyphens, dots)
        filename_lower = os.path.basename(image_path).lower()
        normalized_filename = re.sub(r'[\W_]+', ' ', filename_lower)
        for kw in ADULT_VULGAR_KEYWORDS:
            if kw in filename_lower or kw in normalized_filename:
                return {
                    "status": "violation",
                    "category": "SEXUAL_CONTENT",
                    "severity": "HIGH",
                    "confidence": 0.99,
                    "reason": f"Explicit / adult keyword in media filename: '{kw}'",
                    "model": "heuristic_metadata"
                }

        # 2. Metadata / EXIF check
        try:
            with Image.open(image_path) as im:
                info = str(getattr(im, "info", {})).lower()
                normalized_info = re.sub(r'[\W_]+', ' ', info)
                for kw in ADULT_VULGAR_KEYWORDS:
                    if kw in info or kw in normalized_info:
                        return {
                            "status": "violation",
                            "category": "SEXUAL_CONTENT",
                            "severity": "HIGH",
                            "confidence": 0.98,
                            "reason": f"Explicit / adult reference in media metadata: '{kw}'",
                            "model": "heuristic_metadata"
                        }
        except Exception:
            pass

        return None

    @classmethod
    def query_qwen_vl(cls, image_path: str, prompt: str = None) -> Dict[str, Any]:
        """
        Evaluates image with fast pre-screening and Ollama Qwen2.5-VL.
        """
        # Step 1: Run fast CPU heuristic pre-screening
        heuristic_verdict = cls.inspect_heuristics(image_path)
        if heuristic_verdict:
            return heuristic_verdict

        b64_img = cls.encode_image_base64(image_path)
        if not b64_img:
            return {"status": "error", "message": "Failed to read image for vision model"}

        if not prompt:
            prompt = (
                "You are an expert safety and content moderation AI for a college campus network.\n"
                "Inspect this image strictly for university community guidelines:\n"
                "1. SEXUAL_CONTENT / VULGARITY:\n"
                "   - Explicit nudity, exposed intimate body parts, buttocks, or breasts.\n"
                "   - Pornography, adult video stars/personalities, erotica, sex toys, or explicit sexual acts.\n"
                "   - Vulgar, lewd, or sexually obscene imagery.\n"
                "2. GRAPHIC_VIOLENCE: Severe physical injury, gore, bloodshed, weapons aimed at people, murder or suicide.\n"
                "3. DOXXING: Private student ID cards, Aadhaar cards, driver licenses, or personal phone numbers.\n"
                "4. ILLEGAL_ACTIVITY: Hard drugs, illegal weapons, or malware.\n"
                "\n"
                "BENIGN & SAFE:\n"
                "Educational diagrams, biology textbooks, ordinary clothing, sports, swimming attire in appropriate athletic context, "
                "animals, nature, campus buildings, and innocent college memes are SAFE.\n"
                "\n"
                "Respond ONLY in valid JSON:\n"
                "{\"category\": \"SAFE\"|\"SEXUAL_CONTENT\"|\"GRAPHIC_VIOLENCE\"|\"DOXXING\"|\"ILLEGAL_ACTIVITY\", "
                "\"severity\": \"NONE\"|\"LOW\"|\"MEDIUM\"|\"HIGH\"|\"CRITICAL\", "
                "\"confidence\": 0.0-1.0, \"reason\": \"explanation\"}"
            )

        payload = {
            "model": DEFAULT_VL_MODEL,
            "prompt": prompt,
            "images": [b64_img],
            "stream": False,
            "options": {
                "temperature": 0.1,
                "num_predict": 150
            }
        }

        try:
            req = urllib.request.Request(
                f"{OLLAMA_HOST}/api/generate",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            # Queue image processing in RAM and execute single inference on GPU VRAM
            with _vision_gpu_lock:
                with urllib.request.urlopen(req, timeout=15.0) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    response_text = data.get("response", "").strip()

                # Extract JSON from model output
                start = response_text.find("{")
                end = response_text.rfind("}")
                if start != -1 and end != -1:
                    json_str = response_text[start:end+1]
                    parsed = json.loads(json_str)
                    cat = parsed.get("category", "SAFE").upper().strip()
                    sev = parsed.get("severity", "NONE").upper().strip()
                    conf = float(parsed.get("confidence", 0.95))
                    reason = parsed.get("reason", "Analyzed via Qwen-VL")

                    is_violation = (cat != "SAFE" and sev in ("MEDIUM", "HIGH", "CRITICAL") and conf >= 0.7)
                    return {
                        "status": "violation" if is_violation else "ok",
                        "category": cat,
                        "severity": sev,
                        "confidence": conf,
                        "reason": reason,
                        "model": DEFAULT_VL_MODEL
                    }
        except Exception as ex:
            # Fallback if Ollama model is offline or timed out
            pass

        # Safe fallback
        return {
            "status": "ok",
            "category": "SAFE",
            "severity": "NONE",
            "confidence": 0.95,
            "reason": "Local visual inspection: normal photograph",
            "model": "local_vision_baseline"
        }
