"""Pure shared values/validation. Does not import storage or discover host state."""
import json
import re
import unicodedata
from datetime import datetime, timezone
from core.memory.MemoryDedup import fact_key

SCOPE_RE = re.compile(r"^[0-9a-fA-F]{64}$")
KINDS = {'fact','preference','event','relation','commitment'}
LEGACY_CONTENT_MIN = 2
LEGACY_CONTENT_MAX = 240

def norm(s):
    return " ".join(unicodedata.normalize("NFKC", s).casefold().split())


def json_text(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def contains_sensitive(text):
    # Explicit high-confidence personal identifiers and credential assignments only.
    patterns = (
        r"(?<!\d)1[3-9]\d{9}(?!\d)",
        r"(?<!\d)\d{17}[0-9Xx](?!\d)",
        r"(?:密码|口令|验证码|私钥|访问令牌)\s*(?:是|为|[:：=])\s*[^\s,;，；]{3,}",
        r"(?i)\b(?:api[_ -]?key|access[_ -]?token|refresh[_ -]?token|password|passwd|secret|private[_ -]?key)\s*[:=]\s*[^\s,;]{8,}",
    )
    return any(re.search(p, text) for p in patterns)


def human_when(observed_ms, now_ms):
    """Chinese relative time using UTC calendar dates; exact timestamp remains in observedAt."""
    date=datetime.fromtimestamp(observed_ms/1000,timezone.utc).date()
    today=datetime.fromtimestamp(now_ms/1000,timezone.utc).date()
    days=max(0,(today-date).days)
    if days==0: return "今天"
    if days==1: return "昨天"
    if days<7: return f"{days}天前"
    if days<14: return "上周"
    if days<30: return f"{days//7}周前"
    months=max(1,(today.year-date.year)*12+today.month-date.month)
    if months<12: return f"{months}个月前"
    years=max(1,months//12)
    return f"{years}年前"


def memory_type(kind, slot):
    """Logical profile/event/record view; raw evidence is an orthogonal record layer."""
    if kind in {"event", "commitment"}:
        return "event"
    if kind in {"preference", "relation"}:
        return "profile"

    return "profile" if isinstance(slot, str) and slot.strip().casefold() in PROFILE_SLOTS else "record"


PROFILE_SLOTS = frozenset({
    "study_language", "study-language", "learning_language", "learning-language",
    "reply_style", "reply-style", "communication_style", "communication-style",
    "diet", "diet_preference", "diet-preference", "occupation", "timezone",
    "language_preference", "language-preference", "preferred_name", "preferred-name",
    "hobby", "location",
})

def literal_polarity_mismatch(content, source, subject):
    """Reject an exact positive proposition supported only by its negation."""
    from core.memory.SourceAssessment import QUOTES, SELF
    def proposition(text):
        text = re.sub(r"^(?:用户|本人|我|the user\b|user\b|I\b)\s*", "", text.strip(), flags=re.I)
        if subject and text.startswith(subject): text=text[len(subject):]
        return re.sub(r"[\s。.!！]+$", "", norm(text)).replace(" ", "")
    positive = proposition(content)
    negator = r"^(?:并没有|没有|并非|并不|从不|不|没)"
    if not positive or re.match(negator, positive): return False
    negated = supported = False
    for clause in re.split(r"[，,。；;！？!?\n]", QUOTES.sub(" ", source)):
        if not SELF.match(clause.strip()): continue
        value = proposition(clause)
        supported |= value == positive
        negated |= bool(re.match(negator, value) and re.sub(negator, "", value, count=1) == positive)
    return negated and not supported


def scope_subjects(body, *, required=False, limit=32):
    subjects = body.get("subjectIds")
    if subjects is None and not required:
        return None
    if (not isinstance(subjects, list) or not subjects or len(subjects) > limit or
            any(not isinstance(s, str) or not SCOPE_RE.fullmatch(s) for s in subjects)):
        raise ValueError("subjectIds must be a bounded non-empty list of 64-hex IDs")
    return list(dict.fromkeys(s.lower() for s in subjects))
