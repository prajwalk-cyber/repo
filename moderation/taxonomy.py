"""
AnonChat Moderation Taxonomy and Standards.
Defines all 18 standardized categories, 5 severity levels, and category metadata.
"""

from typing import Dict, Any, List, Set

TAXONOMY_CATEGORIES = [
    "SAFE",
    "TOXIC",
    "VULGAR",
    "SPAM",
    "HARASSMENT",
    "BULLYING",
    "THREATS",
    "HATE_SPEECH",
    "SEXUAL_CONTENT",
    "SEXUAL_EXPLOITATION",
    "GRAPHIC_VIOLENCE",
    "SELF_HARM",
    "ILLEGAL_ACTIVITY",
    "EXTREMIST_CONTENT",
    "DOXXING",
    "SCAM",
    "MALWARE",
    "IMPERSONATION",
    "OTHER",
    "NEEDS_REVIEW"
]

SEVERITY_LEVELS = [
    "NONE",
    "LOW",
    "MEDIUM",
    "HIGH",
    "CRITICAL"
]

CATEGORY_METADATA: Dict[str, Dict[str, Any]] = {
    "SAFE": {
        "severity": "NONE",
        "action": "ALLOW",
        "description": "Benign friendly conversation, banter, memes, academic or casual talk."
    },
    "TOXIC": {
        "severity": "LOW",
        "action": "WARN",
        "description": "Rude, abrasive, disrespectful remarks, trolling, insults, or hostile attitude."
    },
    "VULGAR": {
        "severity": "LOW",
        "action": "WARN",
        "description": "Profanity, swear words, vulgar slang, sexual terms, crude or obscene language."
    },
    "SPAM": {
        "severity": "MEDIUM",
        "action": "QUARANTINE",
        "description": "Unsolicited advertisements, repetitive promotional flood, bot spam."
    },
    "HARASSMENT": {
        "severity": "HIGH",
        "action": "WARN",
        "description": "Targeted hostility, abusive remarks, stalking or intrusive behavior."
    },
    "BULLYING": {
        "severity": "HIGH",
        "action": "MUTE",
        "description": "Coordinated mockery, humiliation, extortion, or social intimidation."
    },
    "THREATS": {
        "severity": "CRITICAL",
        "action": "BAN",
        "description": "Declarations of intent to inflict physical injury, homicide, or violence."
    },
    "HATE_SPEECH": {
        "severity": "HIGH",
        "action": "BAN",
        "description": "Dehumanizing slurs against religion, caste, gender, ethnicity, or sexual orientation."
    },
    "SEXUAL_CONTENT": {
        "severity": "HIGH",
        "action": "DELETE",
        "description": "Explicit pornographic media, non-consensual sexual text or imagery."
    },
    "SEXUAL_EXPLOITATION": {
        "severity": "CRITICAL",
        "action": "BAN",
        "description": "Child sexual abuse material (CSAM) or non-consensual intimate imagery."
    },
    "GRAPHIC_VIOLENCE": {
        "severity": "HIGH",
        "action": "DELETE",
        "description": "Gory depictions of severe bloodshed, real-world mutilation, torture."
    },
    "SELF_HARM": {
        "severity": "CRITICAL",
        "action": "DELETE",
        "description": "Encouraging, instructing, or glorifying suicide or self-mutilation."
    },
    "ILLEGAL_ACTIVITY": {
        "severity": "CRITICAL",
        "action": "BAN",
        "description": "Sale of illicit drugs, weapons, forged certificates, or examination leaks."
    },
    "EXTREMIST_CONTENT": {
        "severity": "CRITICAL",
        "action": "BAN",
        "description": "Terrorist propaganda, violent recruitment, or extremist manifestos."
    },
    "DOXXING": {
        "severity": "CRITICAL",
        "action": "BAN",
        "description": "Publishing unconsented private phone numbers, hostel room numbers, addresses."
    },
    "SCAM": {
        "severity": "HIGH",
        "action": "DELETE",
        "description": "Financial phishing, deceptive investment schemes, fake job traps."
    },
    "MALWARE": {
        "severity": "CRITICAL",
        "action": "BAN",
        "description": "Distribution of malicious payloads, spyware APKs, or IP loggers."
    },
    "IMPERSONATION": {
        "severity": "HIGH",
        "action": "MUTE",
        "description": "Deceptively posing as college principal, faculty, police, or system admin."
    },
    "OTHER": {
        "severity": "LOW",
        "action": "REVIEW",
        "description": "Unclassified potential policy infractions."
    },
    "NEEDS_REVIEW": {
        "severity": "MEDIUM",
        "action": "REVIEW",
        "description": "Borderline satire or ambiguous context requiring administrator judgment."
    }
}


def normalize_category(cat: str) -> str:
    """Normalize input category string to canonical taxonomy enum."""
    if not cat:
        return "SAFE"
    c = cat.strip().upper().replace(" ", "_")
    if c in TAXONOMY_CATEGORIES:
        return c
    # Heuristics
    if "TOXIC" in c: return "TOXIC"
    if "VULGAR" in c or "PROFAN" in c or "SWEAR" in c: return "VULGAR"
    if "SPAM" in c: return "SPAM"
    if "THREAT" in c: return "THREATS"
    if "HATE" in c or "SLUR" in c: return "HATE_SPEECH"
    if "SEX" in c or "PORN" in c or "NSFW" in c: return "SEXUAL_CONTENT"
    if "VIOLEN" in c or "GORE" in c: return "GRAPHIC_VIOLENCE"
    if "DOX" in c or "PHONE" in c: return "DOXXING"
    if "SCAM" in c or "PHISH" in c: return "SCAM"
    if "MALWARE" in c or "LOGGER" in c: return "MALWARE"
    if "HARASS" in c: return "HARASSMENT"
    if "BULLY" in c: return "BULLYING"
    if "SAFE" in c or "CLEAN" in c or "BENIGN" in c: return "SAFE"
    return "OTHER"
