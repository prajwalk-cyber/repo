"""
Unified Multimodal Moderation Pipeline.

Coordinates Image, Sticker, and GIF inspection, aggregating OCR, visual classifications,
and hard-negative guardrails into structured policy verdicts.
"""

import os
from typing import Dict, Any, Optional
from vision.image_analyzer import ImageAnalyzer
from vision.sticker_analyzer import StickerAnalyzer
from vision.gif_analyzer import GifAnalyzer
from moderation.guard import FalsePositiveGuard


class MediaPipeline:
    """Master multimodal moderation controller."""

    @classmethod
    def analyze_media(cls, media_path: str, context_text: str = "", fast_only: bool = False) -> Dict[str, Any]:
        """
        Inspects media by extension and aggregates visual and textual intelligence.
        """
        if not media_path or not os.path.exists(media_path):
            return {
                "status": "error",
                "message": f"Media path not found: {media_path}",
                "category": "SAFE",
                "severity": "NONE",
                "confidence": 1.0
            }

        ext = os.path.splitext(media_path)[1].lower()

        # 1. Animated GIF
        if ext == ".gif":
            res = GifAnalyzer.analyze_gif(media_path)
        # 2. Vector SVG Sticker
        elif ext == ".svg":
            res = StickerAnalyzer.analyze_sticker(media_path)
        # 3. Static Photo / Raster Media (JPG, PNG, WEBP)
        elif ext in (".jpg", ".jpeg", ".png", ".webp"):
            # Check if this is a sticker path
            if "sticker" in media_path.lower():
                res = StickerAnalyzer.analyze_sticker(media_path)
            elif fast_only:
                res = ImageAnalyzer.inspect_heuristics(media_path)
                if not res:
                    res = {
                        "status": "ok",
                        "category": "SAFE",
                        "severity": "NONE",
                        "confidence": 0.95,
                        "reason": "Fast heuristic check passed.",
                        "model": "fast_heuristic_guard"
                    }
            else:
                res = ImageAnalyzer.query_qwen_vl(media_path)
        else:
            res = {
                "status": "ok",
                "category": "SAFE",
                "severity": "NONE",
                "confidence": 0.95,
                "reason": "Unknown media format; default safe."
            }

        # If definitive media or security violation was detected (malware scripts, adult/NSFW, graphic violence),
        # do not allow text-only guard to overwrite it.
        if res.get("status") == "violation" or (res.get("category") in ("MALWARE", "SEXUAL_CONTENT", "GRAPHIC_VIOLENCE", "ILLEGAL_ACTIVITY") and res.get("severity") in ("HIGH", "CRITICAL")):
            res["is_verified"] = True
            return res

        # Validate ambiguous text / OCR with FalsePositiveGuard to prevent spurious text detections
        evidence_text = f"{context_text} {' '.join(res.get('evidence', []))} {res.get('embedded_text', '')} {res.get('reason', '')}".strip()
        if evidence_text and res.get("category") not in ("SAFE", None, ""):
            is_valid, cat, sev = FalsePositiveGuard.verify_verdict(
                text=evidence_text,
                proposed_category=res.get("category", "SAFE"),
                proposed_severity=res.get("severity", "NONE")
            )
            res["category"] = cat
            res["severity"] = sev
            res["is_verified"] = is_valid
        else:
            res["is_verified"] = (res.get("category", "SAFE") == "SAFE")

        return res

