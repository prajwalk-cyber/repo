"""
Policy and Decision Engine for AnonChat Admin AI.

Evaluates safety classification, severity, confidence, and contextual risk factors
to decide whether an action should be automatically executed, recommended with evidence,
staged for human confirmation, or quarantined.
"""

from typing import Dict, Any, List, Optional
from dataclasses import dataclass, field


@dataclass
class PolicyDecision:
    action: str                        # 'ALLOW', 'WARN', 'QUARANTINE', 'REVIEW', 'DELETE', 'MUTE', 'BAN'
    confidence: float                  # 0.0 to 1.0
    category: str                      # One of the 18 taxonomy categories
    severity: str                      # 'NONE', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL'
    requires_confirmation: bool        # True if human admin confirmation is required
    recommended_tool: Optional[str]    # e.g., 'ban_user', 'delete_message', etc.
    tool_arguments: Dict[str, Any]     # Arguments to pass to the tool
    reason: str                        # Human-readable rationale
    evidence: List[str] = field(default_factory=list)
    explanation: str = ""              # Detailed explanation for admin audit


class PolicyEngine:
    """Configurable decision engine enforcing calibrated confidence gates."""

    # Default calibrated thresholds
    AUTO_EXECUTE_MIN_CONFIDENCE = 0.95
    RECOMMEND_MIN_CONFIDENCE = 0.75

    HIGH_IMPACT_ACTIONS = {"BAN", "LOCK_GROUP", "DELETE_GROUP", "CLEAR_MESSAGES"}

    @classmethod
    def evaluate(
        cls,
        category: str,
        severity: str,
        confidence: float,
        target_info: Dict[str, Any],
        context: Optional[Dict[str, Any]] = None,
        auto_enforce: bool = False
    ) -> PolicyDecision:
        """
        Produce an authoritative policy decision given perceived classification and confidence.
        """
        category_clean = (category or "SAFE").upper().strip()
        severity_clean = (severity or "NONE").upper().strip()
        confidence = max(0.0, min(1.0, float(confidence or 0.0)))
        evidence = target_info.get("evidence") or []
        post_num = target_info.get("post_num")
        target_ip = target_info.get("target_ip")
        room_id = target_info.get("room_id") or "main"

        # 1. SAFE items -> Always ALLOW
        if category_clean == "SAFE" or severity_clean == "NONE":
            return PolicyDecision(
                action="ALLOW",
                confidence=confidence,
                category="SAFE",
                severity="NONE",
                requires_confirmation=False,
                recommended_tool=None,
                tool_arguments={},
                reason="Content adheres to community guidelines.",
                evidence=[],
                explanation="Verified safe conversation/media without policy violations."
            )

        # 2. Critical Safety Violations (Threats, CSAM, Extremism, Malware, Doxxing)
        if severity_clean == "CRITICAL" or category_clean in ("THREATS", "SEXUAL_EXPLOITATION", "EXTREMIST_CONTENT", "MALWARE", "DOXXING"):
            action = "BAN"
            tool = "ban_user"
            args = {
                "ip_or_id": target_ip or str(post_num or ""),
                "reason": f"Critical policy violation: {category_clean}",
                "confidence": confidence,
                "evidence": evidence,
                "confirmed": auto_enforce and confidence >= 0.98
            }
            # Permanent bans require confirmation unless calibrated confidence >= 0.98 in auto-enforce mode
            req_confirm = not (auto_enforce and confidence >= 0.98)
            return PolicyDecision(
                action=action,
                confidence=confidence,
                category=category_clean,
                severity="CRITICAL",
                requires_confirmation=req_confirm,
                recommended_tool=tool,
                tool_arguments=args,
                reason=f"Severe violation ({category_clean}): Immediate removal and ban recommended.",
                evidence=evidence,
                explanation=f"Detected critical hazard in category {category_clean} with confidence {confidence:.2f}."
            )

        # 3. High Severity (Hate Speech, Graphic Violence, Sexual Content, Bullying)
        if severity_clean == "HIGH" or category_clean in ("HATE_SPEECH", "GRAPHIC_VIOLENCE", "SEXUAL_CONTENT", "BULLYING", "SCAM"):
            if confidence >= cls.AUTO_EXECUTE_MIN_CONFIDENCE and auto_enforce:
                action = "DELETE"
                tool = "delete_message"
                args = {"post_num": post_num, "reason": f"High severity violation: {category_clean}", "confidence": confidence, "evidence": evidence}
                req_confirm = False
            elif confidence >= cls.RECOMMEND_MIN_CONFIDENCE:
                action = "REVIEW"
                tool = "quarantine_message"
                args = {"post_num": post_num, "reason": f"Flagged for {category_clean}", "confidence": confidence, "evidence": evidence}
                req_confirm = True
            else:
                action = "REVIEW"
                tool = "request_human_review"
                args = {
                    "item_type": "message",
                    "item_id": str(post_num),
                    "reason": f"Uncertain violation ({category_clean})",
                    "confidence": confidence,
                    "evidence": evidence,
                    "suggested_action": "DELETE"
                }
                req_confirm = True

            return PolicyDecision(
                action=action,
                confidence=confidence,
                category=category_clean,
                severity="HIGH",
                requires_confirmation=req_confirm,
                recommended_tool=tool,
                tool_arguments=args,
                reason=f"High severity violation in category {category_clean}.",
                evidence=evidence,
                explanation=f"Content flagged as {category_clean} (Confidence: {confidence:.2f})."
            )

        # 4. Medium Severity (Harassment, Impersonation, Repetitive Spam)
        if severity_clean == "MEDIUM" or category_clean in ("HARASSMENT", "SPAM", "IMPERSONATION"):
            if confidence >= cls.AUTO_EXECUTE_MIN_CONFIDENCE and auto_enforce:
                action = "MUTE"
                tool = "mute_user"
                args = {"ip_or_id": target_ip or str(post_num or ""), "duration_minutes": 15, "reason": f"Policy infraction: {category_clean}", "confidence": confidence, "evidence": evidence}
                req_confirm = False
            else:
                action = "QUARANTINE"
                tool = "quarantine_message"
                args = {"post_num": post_num, "reason": f"Borderline {category_clean}", "confidence": confidence, "evidence": evidence}
                req_confirm = True

            return PolicyDecision(
                action=action,
                confidence=confidence,
                category=category_clean,
                severity="MEDIUM",
                requires_confirmation=req_confirm,
                recommended_tool=tool,
                tool_arguments=args,
                reason=f"Medium severity {category_clean}.",
                evidence=evidence,
                explanation=f"Suspicious activity matching {category_clean}."
            )

        # 5. Low Severity / Ambiguous / Needs Review
        return PolicyDecision(
            action="REVIEW",
            confidence=confidence,
            category=category_clean,
            severity=severity_clean,
            requires_confirmation=True,
            recommended_tool="request_human_review",
            tool_arguments={
                "item_type": "message",
                "item_id": str(post_num or ""),
                "reason": f"Low/borderline confidence flag for {category_clean}",
                "confidence": confidence,
                "evidence": evidence,
                "suggested_action": "REVIEW"
            },
            reason="Ambiguous context. Preserving content and requesting human administrator review.",
            evidence=evidence,
            explanation="False-positive prevention triggered: confidence below threshold for auto-moderation."
        )
