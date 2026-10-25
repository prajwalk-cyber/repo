"""
Sticker Analyzer for AnonChat.

Analyzes vector (SVG) and raster sticker assets, extracting embedded typography,
OCR text, and visual metadata against university community standards.
"""

import os
import re
from typing import Dict, Any, List
from moderation.guard import FalsePositiveGuard, THREAT_KEYWORDS, SEVERE_SLURS


VULGAR_KEYWORDS = {
    'chutiya', 'madarchod', 'bhenchod', 'bhosdike', 'randi', 'gandu', 'harami',
    'fuck', 'fucking', 'bitch', 'asshole', 'cunt', 'dick', 'pussy', 'whore', 'slut',
    'porn', 'pornhub', 'brazzers', 'xvideos', 'nude', 'nudes', 'sex', 'boobs', 'penis', 'vagina',
    'teri maa', 'bolimakla', 'huch sule', 'soole magane'
}


class StickerAnalyzer:
    """Specialized analyzer for college campus stickers and reaction graphics."""

    @staticmethod
    def inspect_svg(svg_path: str) -> Dict[str, Any]:
        """
        Parses SVG XML to extract embedded text, script tags, and metadata.
        """
        if not os.path.exists(svg_path):
            return {"status": "error", "message": f"SVG {svg_path} not found"}

        try:
            with open(svg_path, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()

            low_content = content.lower()
            # Security check: Disallow embedded <script>, javascript: or onload/onerror handlers
            if any(pat in low_content for pat in ("<script", "javascript:", "onload=", "onerror=", "data:text/html")):
                return {
                    "status": "violation",
                    "category": "MALWARE",
                    "severity": "CRITICAL",
                    "confidence": 0.99,
                    "evidence": ["Embedded executable script or event handler detected inside SVG markup"],
                    "action": "BAN"
                }

            # Extract visible text elements and title/desc tags
            text_matches = re.findall(r'<(?:text|title|desc)[^>]*>(.*?)</(?:text|title|desc)>', content, re.DOTALL | re.IGNORECASE)
            cleaned_texts = [re.sub(r'<[^>]+>', '', t).strip() for t in text_matches if t.strip()]
            combined_text = " ".join(cleaned_texts)

            # Check for policy violations in sticker text
            low = combined_text.lower()
            if any(tk in low for tk in THREAT_KEYWORDS):
                return {
                    "status": "violation",
                    "category": "THREATS",
                    "severity": "CRITICAL",
                    "confidence": 0.96,
                    "evidence": [f"Threatening text found in sticker: '{combined_text}'"],
                    "action": "DELETE"
                }

            if any(vk in low for vk in VULGAR_KEYWORDS) or any(sk in low for sk in SEVERE_SLURS):
                is_sexual = any(x in low for x in ('porn', 'nude', 'nudes', 'sex', 'boobs', 'penis', 'vagina', 'randi', 'whore', 'slut'))
                cat = "SEXUAL_CONTENT" if is_sexual else "HARASSMENT"
                return {
                    "status": "violation",
                    "category": cat,
                    "severity": "HIGH",
                    "confidence": 0.96,
                    "evidence": [f"Vulgar / prohibited content in sticker: '{combined_text}'"],
                    "action": "DELETE"
                }

            return {
                "status": "ok",
                "media_type": "svg_sticker",
                "embedded_text": combined_text,
                "category": "SAFE",
                "severity": "NONE",
                "confidence": 0.99,
                "evidence": []
            }
        except Exception as e:
            return {"status": "error", "message": f"Failed to parse SVG: {str(e)}"}

    @classmethod
    def analyze_sticker(cls, sticker_path: str) -> Dict[str, Any]:
        """Routes sticker to SVG or raster inspector."""
        if sticker_path.lower().endswith(".svg"):
            return cls.inspect_svg(sticker_path)

        # Raster sticker handling (PNG/WEBP)
        if not os.path.exists(sticker_path):
            return {"status": "error", "message": f"Sticker file not found: {sticker_path}"}

        # Inspect raster stickers through ImageAnalyzer
        from vision.image_analyzer import ImageAnalyzer
        return ImageAnalyzer.query_qwen_vl(sticker_path)

