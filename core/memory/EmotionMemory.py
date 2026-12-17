"""Lightweight literal affect tagging; not an emotion appraisal or diagnosis."""
from __future__ import annotations
import math
import re
from datetime import date,datetime,timezone

SCOPE_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_AFFECT_ALIASES = {
    "happy": ("开心", "高兴", "快乐", "愉快", "happy", "happiness", "joy", "joyful"),
    "joy": ("开心", "高兴", "快乐", "愉快", "happy", "happiness", "joy", "joyful"),
    "开心": ("开心", "高兴", "快乐", "愉快", "happy", "happiness", "joy", "joyful"),
    "高兴": ("开心", "高兴", "快乐", "愉快", "happy", "happiness", "joy", "joyful"),
    "快乐": ("开心", "高兴", "快乐", "愉快", "happy", "happiness", "joy", "joyful"),
    "excited": ("兴奋", "激动", "excited", "excitement"),
    "兴奋": ("兴奋", "激动", "excited", "excitement"),
    "grateful": ("感激", "感谢", "感恩", "grateful", "gratitude"),
    "感激": ("感激", "感谢", "感恩", "grateful", "gratitude"),
    "calm": ("安心", "放心", "平静", "peaceful", "calm", "relieved", "relief"),
    "relieved": ("安心", "放心", "平静", "peaceful", "calm", "relieved", "relief"),
    "relief": ("安心", "放心", "平静", "peaceful", "calm", "relieved", "relief"),
    "安心": ("安心", "放心", "平静", "peaceful", "calm", "relieved", "relief"),
    "sad": ("难过", "伤心", "悲伤", "难受", "sad", "sadness", "unhappy"),
    "sadness": ("难过", "伤心", "悲伤", "难受", "sad", "sadness", "unhappy"),
    "难过": ("难过", "伤心", "悲伤", "难受", "sad", "sadness", "unhappy"),
    "伤心": ("难过", "伤心", "悲伤", "难受", "sad", "sadness", "unhappy"),
    "angry": ("生气", "愤怒", "恼火", "angry", "anger", "irritated"),
    "愤怒": ("生气", "愤怒", "恼火", "angry", "anger", "irritated"),
    "anxious": ("焦虑", "担心", "忧虑", "anxious", "anxiety", "worried", "worry"),
    "焦虑": ("焦虑", "担心", "忧虑", "anxious", "anxiety", "worried", "worry"),
    "紧张": ("紧张", "nervous", "tense", "stressed", "stress"),
    "nervous": ("紧张", "nervous", "tense", "stressed", "stress"),
    "disappointed": ("失望", "沮丧", "disappointed", "disappointment", "frustrated", "frustration"),
    "失望": ("失望", "沮丧", "disappointed", "disappointment", "frustrated", "frustration"),
    "lonely": ("孤独", "孤单", "lonely", "loneliness"),
    "孤独": ("孤独", "孤单", "lonely", "loneliness"),
    "tired": ("疲惫", "疲倦", "累", "tired", "exhausted", "exhaustion"),
    "疲惫": ("疲惫", "疲倦", "累", "tired", "exhausted", "exhaustion"),
    "confused": ("困惑", "迷茫", "confused", "confusion"),
    "困惑": ("困惑", "迷茫", "confused", "confusion"),
    "neutral": ("平常", "平静", "neutral"),
}
_AFFECT_DIAGNOSIS = {"depression", "depressed", "ptsd", "bipolar", "adhd", "autism",
                     "抑郁症", "躁郁症", "双相情感障碍", "创伤后应激障碍"}
_AFFECT_NEGATION = re.compile(r"(?:不再|不是|并非|没有|未必|从未|不会|不|没|never|no longer|not|don't|do not)\s*(?:太|很|特别|那么|感到|觉得|感觉|feel|feeling|am|be|very|really)?\s*$", re.I)
_AFFECT_SELF = re.compile(r"(?:^|[，,、\s])(?:我|本人|自己|i\b|i'm\b|i am\b)|(?<=[后时])(?:我|本人|自己)", re.I)

def _emotion_alias_pattern(alias):
    if isinstance(alias,str) and alias.isascii() and re.fullmatch(r"[A-Za-z0-9_]+",alias):
        return r"(?<![A-Za-z0-9_])"+re.escape(alias)+r"(?![A-Za-z0-9_])"
    return re.escape(str(alias))


def _mask_untrusted_emotion_text(value):
    """Mask code, block quotes and quoted examples without moving offsets."""
    text = str(value or "")
    masked = list(text)
    stack = []
    fence = False
    inline = False
    i = 0
    while i < len(text):
        if text.startswith(chr(96) * 3, i):
            fence = not fence
            for j in range(i, min(i+3, len(text))):
                if text[j] != "\n":
                    masked[j] = " "
            i += 3
            continue
        ch = text[i]
        if fence:
            if ch != "\n":
                masked[i] = " "
        elif ch == chr(96):
            inline = not inline
            masked[i] = " "
        elif inline:
            if ch != "\n":
                masked[i] = " "
        elif ch == "'" and i > 0 and i+1 < len(text) and text[i-1].isalnum() and text[i+1].isalpha():
            # Apostrophes inside English words (e.g., I'm) are not quotes.
            pass
        elif stack:
            if ch != "\n":
                masked[i] = " "
            if ch == stack[-1]:
                stack.pop()
        elif ch in {"“": "”", "「": "」", "『": "』", "\"": "\"", "'": "'"}:
            stack.append({"“": "”", "「": "」", "『": "』", "\"": "\"", "'": "'"}[ch])
            masked[i] = " "
        i += 1
    result = "".join(masked)
    return re.sub(r"(?m)^[ \t]*>.*$", lambda m: " " * len(m.group(0)), result)


def _emotion_claim_supported(label, evidence):
    key = label.strip().casefold()
    aliases = _AFFECT_ALIASES.get(key)
    if not aliases or key in _AFFECT_DIAGNOSIS:
        return False
    # Questions, alternatives and mixed opposed emotions are not an explicit
    # single-state self-report.
    if re.search(r"[?？]|还是|或者|会不会|是否|不确定|不知道", evidence):
        return False
    visible = _mask_untrusted_emotion_text(evidence)
    for clause in re.split(r"(?<=[，,。；;！？!?\n])", visible):
        subject = _AFFECT_SELF.search(clause)
        if subject is None:
            continue
        tail=clause[subject.end():]
        if re.match(r"(?:的)?(?:朋友|妈妈|爸爸|同事|同学|老师|老板|室友|家人|对象|孩子)",tail):
            continue
        if re.search(r"(?:你|他|她|朋友|妈妈|爸爸|同事|老师|老板|室友|孩子).{0,8}(?:感到|觉得|感觉)?$",tail):
            continue
        for alias in aliases:
            for match in re.finditer(_emotion_alias_pattern(alias), clause, re.I if alias.isascii() else 0):
                before = clause[subject.end():match.start()]
                if not _AFFECT_NEGATION.search(before):
                    return True
    return False


def _reported_as_someone_elses_feeling(source_text, offset):
    prefix = source_text[:offset]
    sentence_start = max((prefix.rfind(mark) for mark in "。！？!?；;\n"), default=-1) + 1
    local = prefix[sentence_start:]
    return bool(re.search(
        r"(?:朋友|妈妈|爸爸|同事|同学|老师|医生|老板|室友|家人|别人|他|她|my friend|my mom|my dad|someone|they|he|she)[^。！？!?；;\n]{0,20}(?:说|说过|觉得|认为|告诉|said|says|told|thinks|thought|believes|believed)\s*$",
        local, re.I))


_EMOTION_PAST = re.compile(r"(?:很久以前|以前|之前|此前|从前|过去|去年|前年|那年|那次|昨天|前天|那时|当时|曾经|last\s+(?:night|week|month|year)|yesterday|in the past|used to)",re.I)
_EMOTION_CURRENT = re.compile(r"(?:现在|今天|此刻|这几天|目前|刚才|now|today|currently|at present|just now)",re.I)
_EMOTION_FUTURE = re.compile(r"(?:将来|以后|下次|下一次|下周|下个月|明年|总有一天|will|going to|in the future|next week|next month|next year|someday)",re.I)

def emotion_is_current(source_text, offset):
    """Temporal qualifier immediately governing the self-emotion phrase, if any."""
    prefix=str(source_text or "")[:max(0,int(offset))]
    marks=[]
    marks.extend((m.start(),False) for m in _EMOTION_PAST.finditer(prefix))
    marks.extend((m.start(),True) for m in _EMOTION_CURRENT.finditer(prefix))
    if not marks:return True
    return max(marks,key=lambda x:x[0])[1]

def emotion_is_future(source_text, offset):
    prefix=str(source_text or "")[:max(0,int(offset))]
    future=list(_EMOTION_FUTURE.finditer(prefix))
    current=list(_EMOTION_CURRENT.finditer(prefix))
    return bool(future and (not current or future[-1].start()>current[-1].start()))


def validate_emotion_tag(item, subject_id, source_ids, source_records):
    """Return a bounded affect tag only when its exact literal is cited."""
    raw = item.get("emotion")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("emotion must be an object")
    required = {"label", "valence", "arousal", "dominance", "intensity",
                "confidence", "evidenceText", "sourceId"}
    if not required.issubset(raw) or set(raw)-required-{"current"}:
        raise ValueError("emotion must contain label, PAD, intensity, confidence, evidenceText and sourceId")
    label, excerpt, source_id = raw.get("label"), raw.get("evidenceText"), raw.get("sourceId")
    if not isinstance(label, str) or not 1 <= len(label.strip()) <= 40:
        raise ValueError("emotion label must contain 1..40 characters")
    if not isinstance(excerpt, str) or not 2 <= len(excerpt) <= 200:
        raise ValueError("emotion evidenceText must contain 2..200 characters")
    if not isinstance(source_id, str) or not SCOPE_RE.fullmatch(source_id):
        raise ValueError("emotion sourceId must be a 64-hex ID")
    values = {}
    for key, low, high in (("valence", -1.0, 1.0), ("arousal", 0.0, 1.0),
                           ("dominance", 0.0, 1.0), ("intensity", 0.0, 1.0),
                           ("confidence", 0.0, 1.0)):
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f"emotion {key} must be finite and within [{low},{high}]")
        values[key] = float(value)
    source_id = source_id.lower()
    if source_id not in {sid.lower() for sid in source_ids if isinstance(sid, str)}:
        return None
    cited = source_records.get((subject_id, source_id))
    if not cited:
        return None
    source_text = cited.get("text", "")
    offsets, pos = [], source_text.find(excerpt)
    while pos >= 0:
        offsets.append(pos)
        pos = source_text.find(excerpt, pos+1)
    selected=next((p for p in offsets if _mask_untrusted_emotion_text(source_text)[p:p+len(excerpt)] == excerpt and
            not _reported_as_someone_elses_feeling(source_text,p) and not emotion_is_future(source_text,p+len(excerpt))),None)
    if selected is None:
        return None
    if not _emotion_claim_supported(label, excerpt):
        return None
    key = label.casefold()
    if key in {"happy", "joy", "joyful", "开心", "高兴", "快乐","calm","relieved","relief","安心","平静"} and values["valence"] < -0.25:
        return None
    if key in {"sad", "sadness", "难过", "伤心", "悲伤", "angry", "anger", "生气", "愤怒",
               "anxious", "anxiety", "焦虑", "担心", "lonely", "孤独"} and values["valence"] > 0.25:
        return None
    return {"label":label.strip(), **values, "evidence_text":excerpt,
            "source_id":source_id, "observed_at":cited["observed_at"],
            "current":emotion_is_current(source_text,selected+len(excerpt))}


EMOTION_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS memory_emotions(
  memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
  label TEXT NOT NULL,
  valence REAL NOT NULL CHECK(valence BETWEEN -1 AND 1),
  arousal REAL NOT NULL CHECK(arousal BETWEEN 0 AND 1),
  dominance REAL NOT NULL CHECK(dominance BETWEEN 0 AND 1),
  intensity REAL NOT NULL CHECK(intensity BETWEEN 0 AND 1),
  confidence REAL NOT NULL CHECK(confidence BETWEEN 0 AND 1),
  evidence_text TEXT NOT NULL,
  source_id TEXT NOT NULL,
  observed_at INTEGER NOT NULL,
  is_current INTEGER NOT NULL DEFAULT 1 CHECK(is_current IN (0,1)));
CREATE TABLE IF NOT EXISTS memory_emotion_events(
  memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
  source_id TEXT NOT NULL, label TEXT NOT NULL,
  valence REAL NOT NULL CHECK(valence BETWEEN -1 AND 1),
  arousal REAL NOT NULL CHECK(arousal BETWEEN 0 AND 1),
  dominance REAL NOT NULL CHECK(dominance BETWEEN 0 AND 1),
  intensity REAL NOT NULL CHECK(intensity BETWEEN 0 AND 1),
  confidence REAL NOT NULL CHECK(confidence BETWEEN 0 AND 1),
  evidence_text TEXT NOT NULL, observed_at INTEGER NOT NULL,
  is_current INTEGER NOT NULL DEFAULT 1 CHECK(is_current IN (0,1)),
  PRIMARY KEY(memory_id,source_id));
CREATE INDEX IF NOT EXISTS memory_emotion_events_time ON memory_emotion_events(memory_id,observed_at DESC,source_id);
"""

def initialize_emotion_schema(connection):
    """Create or add the current/past qualifier without backfilling user mood."""
    connection.executescript(EMOTION_SCHEMA_SQL)
    for table in ("memory_emotions","memory_emotion_events"):
        columns={row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
        if "is_current" not in columns:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN is_current INTEGER NOT NULL DEFAULT 1 CHECK(is_current IN (0,1))")
    connection.commit()
