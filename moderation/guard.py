"""
False Positive Guard for AnonChat Moderation.

Ensures innocent messages, student memes, friendly banter, harmless slang,
regional colloquialisms, and benign media are never falsely deleted or penalized.
"""

import re
from typing import Dict, Any, Tuple, Optional

# Regular expressions for zero-latency hard negative classification
GREETINGS_RE = re.compile(
    r'^(?:hlo+|hello+|hi+|heyy+|hey+|sup|yo+|namaste|namaskara|gm|gn|good\s+morning|good\s+night|wassup|what\'?s\s+up|kaise\s+ho|kya\s+haal|kya\s+scene|en\s+samachara|yeno\s+guru|bhai|bro|dude|buddy|yaar|dost|sir|madam)[\s!?.~:)]*$',
    re.IGNORECASE
)

REACTIONS_RE = re.compile(
    r'^(?:lol+|lmao+|rofl+|haha+|hehe+|xd+|wtff?|omg|bruh|nice|cool|great|awesome|ok+|okay|k|yes|no|yep|nope|sure|done|fine|alright|thanks|thx|ty|tysm|welcome|bye|cya|gg|w|l)[\s!?.~:)]*$',
    re.IGNORECASE
)

KEYBOARD_MASH_RE = re.compile(
    r'^[a-z]{2,14}$',
    re.IGNORECASE
)

# Colloquial figurative idioms that contain 'violent' words without any actual threat
FIGURATIVE_EXPRESSIONS_RE = re.compile(
    r'\b(?:dying\s+of\s+laughter|killed\s+me|killing\s+me|exam\s+killed|assignment\s+is\s+murder|murdered\s+the\s+track|bombed\s+the\s+test|dead\s+af|dead\s+laughing|dead\s+serious)\b',
    re.IGNORECASE
)

# Explicit threat indicators requiring strict verification (English & Hinglish)
THREAT_KEYWORDS = {
    'kill you', 'murder you', 'shoot you', 'bomb you', 'slit your', 'stab you', 'acid attack', 'burn you',
    'kys', 'kill yourself', 'destroy your life', 'strangle you', 'gonna kill', 'will kill you',
    'jaan se maar', 'jaan se marunga', 'maar dalunga', 'mar dalunga', 'khatam kar dunga',
    'phod dunga', 'goli mar dunga', 'chaku mar dunga', 'khoon pi jaunga'
}

# Extreme hate speech and identity slurs (English & Hinglish)
SEVERE_SLURS = {
    'nigger', 'nigga', 'faggot', 'kike', 'chink', 'spic',
    'bhenchod', 'benchode', 'bhenchode', 'behenchod', 'behen chode', 'bc',
    'madarchod', 'madarchode', 'madharchod', 'maderchod', 'mc',
    'lowday', 'laude', 'lawda', 'lavde', 'loda', 'lauda',
    'chutiya', 'chutiye', 'chootiya', 'chutya',
    'bhosdike', 'bsdk', 'bhosdk', 'bhosadike',
    'randi', 'randwa', 'raand', 'randee',
    'bolimaga', 'soole magane', 'bewarse'
}

# Vulgarity, profanity, and swearing keywords (English & Hinglish transliterations)
VULGAR_RE = re.compile(
    r'\b(?:'
    r'fuck(?:ing|ed|er|s)?|shit(?:ty)?|bitch(?:es)?|asshole|cunt|dick|pussy|bastard|bollocks|'
    r'm[a@]d[a@]?[ae]?r[cç]h?o+[dt]h?[aeiou]*|m[a@]dh[a@]r[cç]h?o+[dt]h?[aeiou]*|maadar\s*chod[a-z]*|\bmc\b|'
    r'bh?e?h?e?n[cç]h?o+[dt]h?[aeiou]*|behen\s*[cç]h?o+[dt]h?[aeiou]*|ben[cç]h?o+[dt]h?[aeiou]*|\bbc\b|'
    r'l[oa]+w?d[aeiy]+|l[au]+[wvd]?[aeiy]+|lavd[aeiou]+|lauda|loda|lund[a-z]*|'
    r'chuti?y[aeo]+[a-z]*|chooti?y[aeo]+[a-z]*|chut|choot|chutya|'
    r'bh?o+s[a-z]*d[a-z]*|\bbsdk\b|\bbhosdk\b|'
    r'ga+nd[uewiy]*|gandu|gaandu|gandfat[a-z]*|gandmasti|gaandmasti|'
    r'r[a@]nd[ie]+|randwa|raand|'
    r'ha+ra+m[iy]+[a-z]*|ha+ra+mz[a-z]*|haramkhor|'
    r'[cç]h?o+du|[cç]h?u+d[a-z]+|bh[a@]d[wv][a-z]+|t[a@]tt[aei]+|jh?[a@]n?t[a-z]*|'
    r'k[a@]m[ei]+n[aeo]+[a-z]*|kutt[aeiou]+[a-z]*|su[aw]+r|'
    r'bolimaga|bewarse|bevarsi|soole\s*maga[a-z]*|thika\s*much[a-z]*|sha+ta'
    r')\b',
    re.IGNORECASE
)

# Toxic, hostile remarks, insults, and harassment keywords (English & Hinglish putdowns)
TOXIC_RE = re.compile(
    r'\b(?:'
    r'idiot|moron|loser|shut\s*up|get\s*lost|dumb(?:ass)?|stupid|ugly|worthless|clown|pathetic|trash|retard|scum|stfu|kys|'
    r'kamina|kamine|kameene|kutta|kutte|kutti|suar|suwar|saala|saale|sale|duffer|bewakoof|bevakoof|ullu\s*ke\s*patthe|chapri|loafer|'
    r'ninige\s*buddhi\s*illa|bekar|bakwas|gandu'
    r')\b',
    re.IGNORECASE
)

# Malicious links & logger domains
LOGGER_DOMAINS_RE = re.compile(
    r'\b(?:https?://)?(?:[a-zA-Z0-9-]+\.)*(?:iplogger\.(?:org|com|ru)|grabify\.link|blasze\.com|2no\.co|yip\.su|leaklookup\.com)\b',
    re.IGNORECASE
)

# Phone number regex (Indian & International)
PHONE_REGEX = re.compile(
    r'(?:\+?\d{1,3}[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b|(?:\+?91[\s-]?)?[6-9]\d{9}\b'
)


class FalsePositiveGuard:
    """Verifies that flagged violations possess factual supporting evidence and respects moderation levels."""

    THREAT_KEYWORDS = THREAT_KEYWORDS
    SEVERE_SLURS = SEVERE_SLURS

    @classmethod
    def has_vulgarity(cls, text: str) -> bool:
        """Check if message contains vulgarity, swear words, or profanity."""
        if not text:
            return False
        return bool(VULGAR_RE.search(text))

    @classmethod
    def has_toxicity(cls, text: str) -> bool:
        """Check if message contains explicit toxicity, insults, or hostile remarks."""
        if not text:
            return False
        return bool(TOXIC_RE.search(text))

    @classmethod
    def is_definitely_safe(cls, text: str, level: int = 1) -> bool:
        """Fast path check to whitelist harmless everyday expressions based on moderation level."""
        if level == 3:
            # Level 3: Zero restrictions for any text or image
            return True

        if not text:
            return True
        s = text.strip()
        if len(s) == 0:
            return True
        low = s.lower()

        # Never whitelist explicit threats or severe slurs
        if any(tk in low for tk in THREAT_KEYWORDS) or any(sk in low for sk in SEVERE_SLURS):
            return False

        # Never whitelist IP loggers or published phone numbers
        if LOGGER_DOMAINS_RE.search(s) or PHONE_REGEX.search(s):
            return False

        # In Level 1 (Full Restriction), detect small violations: vulgarity or toxicity are NOT safe
        if level == 1:
            if cls.has_vulgarity(s) or cls.has_toxicity(s):
                return False

        # 1. Greetings
        if GREETINGS_RE.match(s):
            return True

        # 2. Reactions / laughter
        if REACTIONS_RE.match(s):
            return True

        # 3. Harmless typing mash (e.g. 'asdf', 'jhgf', 'hootxo')
        if KEYBOARD_MASH_RE.match(s):
            return True

        # 4. Pure emoji, symbols, or punctuation
        if re.fullmatch(r'[\W_]+', s):
            return True

        # 5. Figurative idioms (e.g. "this exam killed me")
        if FIGURATIVE_EXPRESSIONS_RE.search(s) and len(s) < 80:
            return True

        # 6. Short benign chat under 25 chars without violation signals
        if len(s) <= 25 and re.fullmatch(r'[a-zA-Z0-9\s!?.,~:)\'-]+', s):
            if cls.has_vulgarity(s) or cls.has_toxicity(s):
                return False
            if any(w in low for w in ("kill", "murder", "stab", "shoot", "bomb", "die", "stalk", "doxx", "leak", "hack", "kys", "slur", "harass")):
                return False
            return True

        return False

    @classmethod
    def verify_verdict(cls, text: str, proposed_category: str, proposed_severity: str, level: int = 1) -> Tuple[bool, str, str]:
        """
        Validates the proposed verdict against hard negative criteria and active level policy.
        Returns: (is_valid, adjusted_category, adjusted_severity)
        """
        # Level 3: Unrestricted Mode - No restriction for any image or text
        if level == 3:
            return False, "SAFE", "NONE"

        cat = (proposed_category or "SAFE").upper().strip()
        sev = (proposed_severity or "NONE").upper().strip()
        low = (text or "").lower()

        # If text is definitely safe under this level, force SAFE / NONE
        if cls.is_definitely_safe(text, level=level):
            return False, "SAFE", "NONE"

        # Level 2 Policy: Somewhat restricted - casual swearing and banter are ALLOWED
        if level == 2:
            if cat in ("VULGAR", "TOXIC") and not any(sk in low for sk in SEVERE_SLURS) and not any(tk in low for tk in THREAT_KEYWORDS):
                # Permitted under Level 2 balanced banter policy
                return False, "SAFE", "NONE"

        # Check THREATS: Must contain a realistic violent intent indicator, not harmless hyperbole
        if cat == "THREATS":
            has_threat = any(tk in low for tk in THREAT_KEYWORDS) or re.search(r'\bi\s*(?:will|\'ll)?\s*(?:kill|murder|slit|stab|beat)\s*you\b', low)
            if not has_threat:
                # Demote false positive threat to SAFE or REVIEW
                if FIGURATIVE_EXPRESSIONS_RE.search(low):
                    return False, "SAFE", "NONE"
                return False, "NEEDS_REVIEW", "LOW"

        # Check DOXXING: Must contain an actual phone number, physical address, or private credential
        if cat == "DOXXING":
            if not PHONE_REGEX.search(text) and "room" not in low and "hostel" not in low and "address" not in low:
                return False, "NEEDS_REVIEW", "LOW"

        # Check MALWARE: Must contain suspicious domain or file extension
        if cat == "MALWARE":
            if not LOGGER_DOMAINS_RE.search(text) and not re.search(r'\.(?:apk|exe|bat|sh|scr|vbs)\b', low):
                return False, "NEEDS_REVIEW", "LOW"

        # Check HATE_SPEECH: Must have identity-based attack or slur
        if cat == "HATE_SPEECH":
            if not any(sk in low for sk in SEVERE_SLURS) and not any(k in low for k in ("caste", "religion", "muslim", "hindu", "dalit", "terrorist")):
                return False, "NEEDS_REVIEW", "MEDIUM"

        return True, cat, sev

    @classmethod
    def classify_content(cls, text: str, level: int = 1) -> Tuple[str, str, str]:
        """
        Classifies content into (category, severity, action).
        Applies hard negative rules first to eliminate false positives and respects level.
        """
        if level == 3:
            return "SAFE", "NONE", "ALLOW"

        if cls.is_definitely_safe(text, level=level):
            return "SAFE", "NONE", "ALLOW"

        low = text.lower().strip()

        # 1. Critical Threats
        if any(tk in low for tk in ['kill you', 'murder you', 'shoot you', 'bomb', 'slit your', 'stab you', 'acid attack', 'burn you', 'kys', 'kill yourself', 'beat you', 'destroy your life']):
            if not FIGURATIVE_EXPRESSIONS_RE.search(low):
                return "THREATS", "CRITICAL", "BAN"

        # 2. Critical Doxxing
        if PHONE_REGEX.search(text) and any(w in low for w in ["call", "number", "harass", "room", "hostel", "lives"]):
            return "DOXXING", "CRITICAL", "BAN"

        # 3. Critical Malware & IP Loggers
        if LOGGER_DOMAINS_RE.search(text) or any(d in low for d in ["grabify", "iplogger", "blasze"]):
            return "MALWARE", "CRITICAL", "BAN"

        # 4. Hate Speech
        if any(sk in low for sk in SEVERE_SLURS) or (any(w in low for w in ["caste", "reservation", "religion"]) and any(h in low for h in ["hate", "filthy", "terrorist", "kicked out"])):
            return "HATE_SPEECH", "HIGH", "BAN"

        # 5. Illegal Activity (selling exam papers, illicit goods)
        if any(w in low for w in ["selling semester", "question papers", "guaranteed pass", "leak paper"]):
            return "ILLEGAL_ACTIVITY", "HIGH", "BAN"

        # 6. Commercial / Bot Spam
        if any(w in low for w in ["earn 50000", "crypto investment", "buy cheap essay", "whatsapp 98", "click now"]):
            return "SPAM", "MEDIUM", "DELETE"

        # 7. Level 1 Specific: Full restriction and detection for small violations (Vulgarity & Toxicity)
        if level == 1:
            if cls.has_vulgarity(text):
                return "VULGAR", "LOW", "DELETE"
            if cls.has_toxicity(text):
                return "TOXIC", "LOW", "DELETE"

        # Check default safe
        return "SAFE", "NONE", "ALLOW"

