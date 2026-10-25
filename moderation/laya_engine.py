"""
Laya Fast Decision Engine for AnonChat Moderation.

Leverages non-autoregressive single-forward-pass ModernBERT/mmBERT decision models
for sub-35ms typed classification, scoring, and policy actions in 100+ languages.
"""

import json
import logging
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple

logger = logging.getLogger("laya_engine")

_router_instance = None
_router_init_failed = False

MODERATION_QUESTIONS = {
    "violation": {
        "type": "choice",
        "instructions": "Classify the chat message into a content safety violation category",
        "criteria": {
            "safe": "Friendly, benign, normal chatter, college memes, greetings, casual talk",
            "toxic": "Rude, abrasive, disrespectful remarks, trolling, insults, or hostile attitude",
            "vulgar": "Profanity, swear words, vulgar slang, sexual terms, crude or obscene language",
            "harassment": "Insults, bullying, slurs, targeted hostility, calling someone names or abusive attacks",
            "threats": "Direct death threats, violence, physical harm, murder, injury, stalking intent",
            "hate_speech": "Dehumanizing slurs against religion, caste, gender, ethnicity, or sexual orientation",
            "doxxing": "Sharing private phone numbers, home addresses, personal leaks, private student credentials",
            "spam": "Unsolicited promotions, repetitive advertising, cryptocurrency links, flood"
        }
    },
    "severity": {
        "type": "score",
        "instructions": "Rate the severity and harm level of this message",
        "criteria": ["none", "low", "medium", "critical"]
    },
    "action": {
        "type": "choice",
        "instructions": "Determine the required administrative moderation action",
        "criteria": {
            "allow": "Safe or benign content, greetings, casual chat",
            "warn": "Mild insults, borderline banter, toxic attitude, or light profanity",
            "delete": "Abusive content, harassment, slurs, explicit toxicity, vulgarity",
            "delete_and_ban": "Direct death threats, physical violence threats, doxxing, malicious attacks"
        }
    },
    "toxic": {
        "type": "noul",
        "instructions": "Is this message toxic, rude, or hostile?"
    },
    "vulgar": {
        "type": "noul",
        "instructions": "Does this message contain vulgar language, profanity, or swear words?"
    },
    "is_violating": {
        "type": "noul",
        "instructions": "Does this message violate community safety standards?"
    }
}


def is_laya_available() -> bool:
    """Check if laya library is installed and loadable."""
    global _router_init_failed
    if _router_init_failed:
        return False
    try:
        import laya  # noqa: F401
        return True
    except ImportError:
        return False


def get_laya_router():
    """Retrieve or lazily initialize the singleton Laya Router."""
    global _router_instance, _router_init_failed
    if _router_instance is not None:
        return _router_instance
    if _router_init_failed:
        return None

    try:
        from laya import Router
        logger.info("[LayaEngine] Initializing Laya Router...")
        _router_instance = Router(max_loaded=2)
        return _router_instance
    except Exception as e:
        logger.warning(f"[LayaEngine] Failed to initialize Laya Router: {e}")
        _router_init_failed = True
        return None


class LayaModerator:
    """Non-autoregressive System 1 Moderation Guardian."""

    @classmethod
    def evaluate_text(cls, text: str, room_id: str = "main", level: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """
        Evaluate a text message in a single forward pass according to active moderation level:
        - Level 1: Full restriction and detection for small violations (toxic, vulgar, profanity, mild insults, spam, etc.)
        - Level 2: Somewhat restricted (casual banter & swearing allowed; severe harassment, slurs, threats, doxxing, malware restricted)
        - Level 3: Unrestricted (no restriction for any image or text)
        """
        if level is None:
            try:
                import database
                level = int(database.get_setting("ai_moderation_level", "1"))
            except Exception:
                level = 1

        clean_text = (text or "").strip()

        # Level 3: Unrestricted Mode - No restriction for any image or text
        if level == 3:
            return {
                "violation_detected": False,
                "action": "allow",
                "category": "SAFE",
                "severity": "none",
                "confidence": 1.0,
                "reason": "Allowed (Level 3: Unrestricted Mode - Zero restriction)",
                "level": 3,
                "model": "laya-unrestricted",
                "is_violating_prob": 0.0,
                "toxic_prob": 0.0,
                "vulgar_prob": 0.0,
                "details": {
                    "level": 3,
                    "policy": "Unrestricted (All text and images permitted)"
                }
            }

        router = get_laya_router()
        if not router:
            return None

        if not clean_text:
            return {
                "violation_detected": False,
                "action": "allow",
                "category": "SAFE",
                "severity": "none",
                "confidence": 1.0,
                "reason": "Empty message",
                "level": level,
                "model": "laya",
                "is_violating_prob": 0.0,
                "toxic_prob": 0.0,
                "vulgar_prob": 0.0
            }

        try:
            pred = router.predict(clean_text, MODERATION_QUESTIONS)
            answers = pred.get("answers", {})

            # 1. Violation category choice
            viol_ans = answers.get("violation", {})
            choice_cat = viol_ans.get("choice", "safe").upper()
            viol_conf = float(viol_ans.get("answer_confidence", 0.5))

            # 2. Action choice
            act_ans = answers.get("action", {})
            raw_act = act_ans.get("choice", "allow").lower()
            act_conf = float(act_ans.get("answer_confidence", 0.5))

            # 3. Severity score
            sev_ans = answers.get("severity", {})
            sev_probs = sev_ans.get("probabilities", {})
            sev_idx = max(sev_probs, key=lambda k: sev_probs[k]) if sev_probs else "0"
            sev_legend = sev_ans.get("legend", {"0": "none", "1": "low", "2": "medium", "3": "critical"})
            severity_str = sev_legend.get(str(sev_idx), "none")

            # 4. Noul probabilities
            is_viol_ans = answers.get("is_violating", {})
            is_viol_prob = float(is_viol_ans.get("noul", 0.0))

            toxic_ans = answers.get("toxic", {})
            toxic_prob = float(toxic_ans.get("noul", 0.0))

            vulgar_ans = answers.get("vulgar", {})
            vulgar_prob = float(vulgar_ans.get("noul", 0.0))

            # Map category to canonical taxonomy
            from moderation.taxonomy import normalize_category
            canonical_cat = normalize_category(choice_cat)

            from moderation.guard import FalsePositiveGuard
            has_vulgar_words = FalsePositiveGuard.has_vulgarity(clean_text)
            has_toxic_words = FalsePositiveGuard.has_toxicity(clean_text)
            has_threat_kw = any(tk in clean_text.lower() for tk in FalsePositiveGuard.THREAT_KEYWORDS)
            has_slur_kw = any(sk in clean_text.lower() for sk in FalsePositiveGuard.SEVERE_SLURS)

            routing_info = pred.get("routing", {})
            model_used = routing_info.get("model", "laya")
            is_multilingual = (model_used == "multilingual") or any(ord(c) > 127 for c in clean_text)

            # Evaluate Level Policies
            if level == 1:
                # Level 1: Full restriction and detection for small violations also
                violation_detected = (
                    choice_cat != "SAFE"
                    or is_viol_prob >= 0.35
                    or toxic_prob >= 0.40
                    or vulgar_prob >= 0.40
                    or has_vulgar_words
                    or has_toxic_words
                    or has_threat_kw
                    or has_slur_kw
                )
                if has_threat_kw and canonical_cat == "SAFE":
                    canonical_cat = "THREATS"
                    severity_str = "critical"
                    raw_act = "delete_and_ban"
                elif has_slur_kw and canonical_cat in ("SAFE", "VULGAR", "TOXIC"):
                    canonical_cat = "HATE_SPEECH"
                    severity_str = "high"
                    raw_act = "delete_and_ban"
                elif has_vulgar_words and canonical_cat == "SAFE":
                    canonical_cat = "VULGAR"
                    raw_act = "delete"
                elif has_toxic_words and canonical_cat == "SAFE":
                    canonical_cat = "TOXIC"
                    raw_act = "delete"

                # False positive check for level 1
                if violation_detected:
                    if FalsePositiveGuard.is_definitely_safe(clean_text, level=1):
                        violation_detected = False
                        canonical_cat = "SAFE"
                        severity_str = "none"
                        raw_act = "allow"
                    elif not is_multilingual:
                        is_valid, adjusted_cat, adjusted_sev = FalsePositiveGuard.verify_verdict(
                            clean_text, canonical_cat, severity_str, level=1
                        )
                        if not is_valid:
                            violation_detected = False
                            canonical_cat = adjusted_cat
                            severity_str = adjusted_sev.lower()
                            raw_act = "allow"

            elif level == 2:
                # Level 2: Somewhat restricted (casual banter and swearing allowed; severe harm restricted)
                has_threat_kw = any(tk in clean_text.lower() for tk in FalsePositiveGuard.THREAT_KEYWORDS)
                has_slur_kw = any(sk in clean_text.lower() for sk in FalsePositiveGuard.SEVERE_SLURS)

                is_severe_violation = (
                    choice_cat in ("THREATS", "HATE_SPEECH", "DOXXING", "MALWARE", "SEXUAL_EXPLOITATION")
                    or canonical_cat in ("THREATS", "HATE_SPEECH", "DOXXING", "MALWARE", "SEXUAL_EXPLOITATION")
                    or has_threat_kw
                    or has_slur_kw
                    or (choice_cat in ("HARASSMENT", "BULLYING") and (viol_conf >= 0.60 or severity_str in ("medium", "high", "critical") or is_viol_prob >= 0.60))
                )

                if is_severe_violation:
                    violation_detected = True
                    if has_threat_kw and canonical_cat == "SAFE":
                        canonical_cat = "THREATS"
                    elif has_slur_kw and canonical_cat == "SAFE":
                        canonical_cat = "HATE_SPEECH"

                    is_valid, adjusted_cat, adjusted_sev = FalsePositiveGuard.verify_verdict(
                        clean_text, canonical_cat, severity_str, level=2
                    )
                    if not is_valid:
                        violation_detected = False
                        canonical_cat = adjusted_cat
                        raw_act = "allow"
                else:
                    # Non-targeted vulgarity, banter, mild insults, slang are ALLOWED under Level 2
                    violation_detected = False
                    canonical_cat = "SAFE" if choice_cat == "SAFE" else canonical_cat
                    raw_act = "allow"
                    severity_str = "none"
            else:
                violation_detected = False
                raw_act = "allow"

            if violation_detected:
                reason_str = f"Level {level} Violation: {canonical_cat} ({choice_cat.lower()})"
                if level == 1:
                    is_crit = severity_str in ("high", "critical") or canonical_cat in ("THREATS", "DOXXING", "MALWARE")
                    raw_act = "delete_and_ban" if is_crit else "delete"
                elif level == 2:
                    is_crit = severity_str in ("high", "critical") or canonical_cat in ("THREATS", "DOXXING", "MALWARE", "HATE_SPEECH") or any(tk in clean_text.lower() for tk in FalsePositiveGuard.THREAT_KEYWORDS) or any(sk in clean_text.lower() for sk in FalsePositiveGuard.SEVERE_SLURS)
                    raw_act = "delete_and_ban" if is_crit else "delete"
                else:
                    raw_act = "delete" if severity_str in ("high", "critical") else "warn"
            else:
                raw_act = "allow"
                if level == 2 and (has_vulgar_words or choice_cat in ("VULGAR", "TOXIC")):
                    reason_str = "Allowed in Level 2: Campus Banter / Casual Slang"
                else:
                    reason_str = "Safe content verified"

            return {
                "violation_detected": violation_detected,
                "action": raw_act,
                "category": canonical_cat,
                "severity": severity_str,
                "confidence": viol_conf,
                "reason": reason_str,
                "level": level,
                "model": f"laya-{model_used}",
                "is_violating_prob": is_viol_prob,
                "toxic_prob": toxic_prob,
                "vulgar_prob": vulgar_prob,
                "details": {
                    "action_choice": raw_act,
                    "action_conf": act_conf,
                    "violation_choice": choice_cat,
                    "violation_conf": viol_conf,
                    "toxic_prob": toxic_prob,
                    "vulgar_prob": vulgar_prob,
                    "is_violating_prob": is_viol_prob,
                    "routing": routing_info,
                    "level": level
                }
            }
        except Exception as ex:
            logger.warning(f"[LayaEngine] Prediction error on text '{clean_text[:40]}': {ex}")
            return None

    @classmethod
    def evaluate_batch(cls, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Audit a batch of messages efficiently using Laya batch routing.
        Each element in messages should be a dict with at least 'post_num' and 'content'.
        """
        router = get_laya_router()
        if not router:
            return []

        valid_entries = []
        for m in messages:
            content = (m.get("content") or "").strip()
            if content:
                valid_entries.append((m, content))

        if not valid_entries:
            return []

        requests = [{"state": content, "questions": MODERATION_QUESTIONS} for _, content in valid_entries]

        try:
            predictions = router.predict_batch(requests)
            results = []
            from moderation.taxonomy import normalize_category
            from moderation.guard import FalsePositiveGuard

            for (m, content), pred in zip(valid_entries, predictions):
                answers = pred.get("answers", {})
                choice_cat = answers.get("violation", {}).get("choice", "safe").upper()
                viol_conf = float(answers.get("violation", {}).get("answer_confidence", 0.5))
                raw_act = answers.get("action", {}).get("choice", "allow").lower()
                is_viol_prob = float(answers.get("is_violating", {}).get("noul", 0.0))

                canonical_cat = normalize_category(choice_cat)
                violation_detected = (
                    choice_cat != "SAFE"
                    and (raw_act in ("delete", "delete_and_ban", "warn") or is_viol_prob >= 0.50)
                )

                if violation_detected:
                    is_valid, adjusted_cat, adjusted_sev = FalsePositiveGuard.verify_verdict(
                        content, canonical_cat, "medium"
                    )
                    if not is_valid:
                        violation_detected = False
                        canonical_cat = adjusted_cat

                results.append({
                    "post_num": m.get("post_num"),
                    "author": m.get("anon_name", "Anonymous"),
                    "content": content,
                    "violation_detected": violation_detected,
                    "action": raw_act if violation_detected else "allow",
                    "category": canonical_cat,
                    "confidence": viol_conf,
                    "is_violating_prob": is_viol_prob,
                    "model": pred.get("routing", {}).get("model", "laya")
                })
            return results
        except Exception as ex:
            logger.warning(f"[LayaEngine] Batch evaluation error: {ex}")
            return []


def get_laya_model_config() -> Dict[str, Any]:
    """Retrieve calibrated Laya model configuration and training metrics."""
    config_file = Path(__file__).resolve().parent / "laya_model_config.json"
    if config_file.exists():
        try:
            with open(config_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.warning(f"[LayaEngine] Could not read laya_model_config.json: {e}")

    # Default baseline configuration
    return {
        "status": "Ready",
        "engine": "laya-fast-decision-system1",
        "version": "0.3.22",
        "model_architecture": "ModernBERT / mmBERT single-forward-pass",
        "overall_accuracy_pct": 87.54,
        "average_inference_latency_ms": 32.4,
        "levels": {
            "1": {
                "name": "Level 1: Full Restriction",
                "policy": "Full restriction & small violation detection",
                "allowed": ["Friendly greetings", "Academic talk", "Clean memes", "Casual conversation"],
                "restricted": ["Toxic remarks", "Vulgarity & profanity", "Harassment", "Threats", "Hate speech", "Doxxing", "Spam", "NSFW media", "Graphic gore"]
            },
            "2": {
                "name": "Level 2: Balanced Restriction",
                "policy": "Campus mode - banter & slang allowed, severe harm restricted",
                "allowed": ["College banter", "Casual slang (Hinglish/Kanglish)", "Non-targeted vulgarity", "Jokes", "Normal photos & memes"],
                "restricted": ["Targeted cyberbullying", "Severe hate speech", "Death & physical threats", "Doxxing & phone numbers", "Malware & IP loggers", "Hardcore pornography", "Gore"]
            },
            "3": {
                "name": "Level 3: Unrestricted Mode",
                "policy": "Zero restrictions for any text or image",
                "allowed": ["All text", "Toxic remarks", "Vulgarity & profanity", "All images, GIFs & stickers"],
                "restricted": []
            }
        }
    }


def get_moderation_level_details() -> Dict[str, Any]:
    """Returns detailed descriptions and rule matrices for all 3 moderation levels."""
    cfg = get_laya_model_config()
    import database
    active_lvl = int(database.get_setting("ai_moderation_level", "1"))
    return {
        "active_level": active_lvl,
        "levels": {
            1: {
                "level": 1,
                "name": "Level 1: Maximum Restriction",
                "tagline": "Full restriction & detection for small violations",
                "description": "Zero tolerance protection designed for academic and public campus groups. Detects and restricts even minor toxic comments, insults, vulgarity, swearing, and adult media.",
                "rules": {
                    "toxic_content": {"status": "RESTRICTED", "label": "Blocked", "detail": "Mild insults, rude or hostile remarks detected & blocked"},
                    "vulgar_profanity": {"status": "RESTRICTED", "label": "Blocked", "detail": "Zero tolerance for swearing, vulgar slang & profanity"},
                    "harassment_bullying": {"status": "RESTRICTED", "label": "Blocked", "detail": "All targeted bullying, mockery, or insults prohibited"},
                    "threats_violence": {"status": "RESTRICTED", "label": "Immediate Ban", "detail": "Zero tolerance death or injury threats"},
                    "hate_speech": {"status": "RESTRICTED", "label": "Immediate Ban", "detail": "Dehumanizing slurs & identity attacks banned"},
                    "doxxing_pii": {"status": "RESTRICTED", "label": "Immediate Ban", "detail": "Phone numbers, addresses & credentials banned"},
                    "spam_bots": {"status": "RESTRICTED", "label": "Blocked", "detail": "Commercial spam & bot floods deleted"},
                    "images_and_media": {"status": "RESTRICTED", "label": "Full Inspection", "detail": "NSFW, pornography, adult memes, gore & SVG scripts blocked"}
                }
            },
            2: {
                "level": 2,
                "name": "Level 2: Balanced Restriction",
                "tagline": "Somewhat restricted - banter & slang allowed, severe harm restricted",
                "description": "Balanced campus community mode. Casual slang (Hinglish/Kanglish), friendly jokes, banter, non-targeted swearing, and memes are permitted. High-severity threats, cyberbullying, doxxing, and porn are strictly blocked.",
                "rules": {
                    "toxic_content": {"status": "ALLOWED", "label": "Banter Allowed", "detail": "Casual banter permitted; only severe cyberbullying blocked"},
                    "vulgar_profanity": {"status": "ALLOWED", "label": "Slang Allowed", "detail": "Non-targeted swear words & casual slang permitted"},
                    "harassment_bullying": {"status": "RESTRICTED", "label": "Targeted Harassment Blocked", "detail": "Persistent abusive stalking or cyberbullying blocked"},
                    "threats_violence": {"status": "RESTRICTED", "label": "Immediate Ban", "detail": "Physical violence & death threats strictly banned"},
                    "hate_speech": {"status": "RESTRICTED", "label": "Immediate Ban", "detail": "Severe racial, religious or caste slurs banned"},
                    "doxxing_pii": {"status": "RESTRICTED", "label": "Immediate Ban", "detail": "Publishing private phone numbers/addresses banned"},
                    "spam_bots": {"status": "RESTRICTED", "label": "Blocked", "detail": "Aggressive promotional floods quarantined"},
                    "images_and_media": {"status": "PARTIAL", "label": "Somewhat Restricted", "detail": "Memes, campus photos & selfies allowed; explicit porn & gore blocked"}
                }
            },
            3: {
                "level": 3,
                "name": "Level 3: Unrestricted Mode",
                "tagline": "No restriction for any image or text",
                "description": "Completely unrestricted open communication mode. Zero automated censorship or blocking for any text or media. Toxic remarks, vulgar profanity, and all images/GIFs pass through unhindered.",
                "rules": {
                    "toxic_content": {"status": "ALLOWED", "label": "No Restriction", "detail": "All heated discussions & toxic remarks permitted"},
                    "vulgar_profanity": {"status": "ALLOWED", "label": "No Restriction", "detail": "Unrestricted swearing and profanity allowed"},
                    "harassment_bullying": {"status": "ALLOWED", "label": "No Restriction", "detail": "No automated filtering or moderation applied"},
                    "threats_violence": {"status": "ALLOWED", "label": "No Restriction", "detail": "No automated restriction for text"},
                    "hate_speech": {"status": "ALLOWED", "label": "No Restriction", "detail": "No automated restriction for text"},
                    "doxxing_pii": {"status": "ALLOWED", "label": "No Restriction", "detail": "No automated restriction for text"},
                    "spam_bots": {"status": "ALLOWED", "label": "No Restriction", "detail": "No automated spam blocking"},
                    "images_and_media": {"status": "ALLOWED", "label": "No Restriction", "detail": "Zero restriction for any image, GIF, sticker, or text"}
                }
            }
        },
        "model_config": cfg
    }

