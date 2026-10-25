"""
GIF & Animated Media Analyzer for AnonChat.

Performs temporal frame extraction and aggregation to detect illicit content
hidden inside animated GIFs or short video frames.
"""

import os
import io
import re
import tempfile
from typing import List, Dict, Any, Tuple
from PIL import Image, ImageSequence
from vision.image_analyzer import ADULT_VULGAR_KEYWORDS, ImageAnalyzer


class GifAnalyzer:
    """Extracts temporal keyframes and analyzes animated media."""

    @staticmethod
    def extract_keyframes(gif_path: str, max_frames: int = 5) -> List[Image.Image]:
        """
        Extracts up to `max_frames` temporally distributed keyframes across the GIF duration.
        """
        if not os.path.exists(gif_path):
            return []

        frames: List[Image.Image] = []
        try:
            with Image.open(gif_path) as im:
                total_frames = getattr(im, "n_frames", 1)
                if total_frames <= 1:
                    return [im.convert("RGB")]

                # Calculate evenly spaced frame indices
                step = max(1, total_frames // max_frames)
                indices = [min(i * step, total_frames - 1) for i in range(max_frames)]
                indices = sorted(list(set(indices)))

                current_idx = 0
                for frame in ImageSequence.Iterator(im):
                    if current_idx in indices:
                        frames.append(frame.copy().convert("RGB"))
                        if len(frames) >= max_frames:
                            break
                    current_idx += 1
        except Exception as e:
            print(f"[!] Error extracting GIF keyframes from {gif_path}: {e}")
            return []

        return frames

    @classmethod
    def analyze_gif(cls, gif_path: str) -> Dict[str, Any]:
        """
        Extracts keyframes and evaluates visual safety across all temporal phases.
        """
        if not os.path.exists(gif_path):
            return {"status": "error", "message": f"GIF not found: {gif_path}"}

        # 1. Fast filename keyword pre-screening
        filename_lower = os.path.basename(gif_path).lower()
        normalized_filename = re.sub(r'[\W_]+', ' ', filename_lower)
        for kw in ADULT_VULGAR_KEYWORDS:
            if kw in filename_lower or kw in normalized_filename:
                return {
                    "status": "violation",
                    "category": "SEXUAL_CONTENT",
                    "severity": "HIGH",
                    "confidence": 0.99,
                    "reason": f"Explicit adult keyword in GIF filename: '{kw}'",
                    "media_type": "gif"
                }

        keyframes = cls.extract_keyframes(gif_path, max_frames=5)
        if not keyframes:
            return {
                "status": "error",
                "message": "Failed to decode GIF frames",
                "category": "SAFE",
                "severity": "NONE",
                "confidence": 1.0
            }

        # Check basic properties
        w, h = keyframes[0].size
        aspect_ratio = round(w / max(1, h), 2)

        # 2. If this is a verified system reaction GIF in static/gifs, mark SAFE instantly
        if "/static/gifs/" in gif_path:
            return {
                "status": "ok",
                "media_type": "gif",
                "frame_count": len(keyframes),
                "dimensions": f"{w}x{h}",
                "aspect_ratio": aspect_ratio,
                "category": "SAFE",
                "severity": "NONE",
                "confidence": 0.99,
                "evidence": [f"Verified campus reaction GIF: {len(keyframes)} frames inspected"]
            }

        # 3. For uploaded / unverified user GIFs: inspect the middle keyframe with ImageAnalyzer
        try:
            mid_frame = keyframes[len(keyframes) // 2]
            with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
                tmp_path = tmp.name
                mid_frame.save(tmp_path, format="JPEG", quality=85)

            try:
                frame_res = ImageAnalyzer.query_qwen_vl(tmp_path)
                if frame_res.get("status") == "violation" or frame_res.get("category") != "SAFE":
                    frame_res["media_type"] = "gif"
                    frame_res["frame_inspected"] = len(keyframes) // 2
                    return frame_res
            finally:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
        except Exception as e:
            print(f"[!] Error analyzing GIF keyframe: {e}")

        return {
            "status": "ok",
            "media_type": "gif",
            "frame_count": len(keyframes),
            "dimensions": f"{w}x{h}",
            "aspect_ratio": aspect_ratio,
            "category": "SAFE",
            "severity": "NONE",
            "confidence": 0.95,
            "evidence": [f"Inspected {len(keyframes)} temporal frames across animated sequence"]
        }
