"""Lexical query tokenization helpers used by scoped memory recall."""
import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from core.memory.RecallDiagnostics import record

_PUNCT = " ，。！？；：,.!?;:"
SHORT_FRAGMENT_RANK = 1000000
SHORT_FRAGMENT_WEIGHT = .2
SHORT_FRAGMENT_MIN_COVERAGE = .6
_ASCII_TOKEN = re.compile(r'[a-z0-9_+#]+(?:\.[a-z0-9_+#]+)*')
_PERSONAL_RECALL_FRAME = re.compile(
    r"^\s*你(?:还)?记得我(?:的)?"
    r"(?P<subject>[^？?。！!，,；;\n]{2,24}?)"
    r"(?:是什么|是啥|是哪(?:个|种))?(?:吗|嘛|呢)?[?？。！!]*\s*$"
)
_PERSONAL_FIELD_ANCHORS = (
    "兴趣爱好", "爱好", "兴趣", "偏好", "习惯", "口味", "忌口", "过敏",
    "职业", "工作", "住址", "地址", "城市", "名字", "姓名", "昵称",
    "生日", "学校", "专业",
)
_GENERIC_FIELD_WORDS = {"信息", "个人信息", "内容", "记录", "事情", "问题", "原话", "东西"}
_NEGATION = re.compile(r"(?:不|没|没有|并非|不是|从未|不再|未必)")
_UNTRUSTED_MARKS = set("`'\"“”‘’「」『』>")
_CJK_TOPIC_QUESTION = re.compile(
    r"^(?:用户(?:对|的)?|我(?:对|的)?|对于|关于)?"
    r"(?P<topic>[\u3400-\u9fff]{2,40}?)"
    r"(?:有什么(?:要求|限制|规定|偏好)|的(?:要求|限制|规定|偏好)是什么|是什么)"
    r"(?:吗|呢)?$"
)


def query_tokens(query):
    return [part.strip(_PUNCT) for part in re.split(r"\s+", query)
            if part.strip(_PUNCT)]


def clean_query(query):
    return query.strip(_PUNCT)


def _cjk_question_topic(query):
    """Extract a literal topic, never OR together arbitrary CJK bigrams.

    Remove question scaffolding only at its grammatical edges. Words such as
    限制 inside the topic, negations, and compound topics remain intact, so a
    shared generic word or half of a topic cannot qualify an unrelated fact.
    """
    match = _CJK_TOPIC_QUESTION.fullmatch(clean_query(query))
    if not match:
        return []
    topic = match.group('topic')
    if topic in _GENERIC_FIELD_WORDS or topic in {'用户', '要求', '限制', '规定', '偏好'}:
        return []
    return [topic]


# Split grammatical scaffolding, retaining content spans rather than individual
# characters. This is lexical coverage, not synonym or semantic expansion.
_CJK_SCAFFOLD = re.compile(
    r"用户|我|正在|目前|希望|怎样|如何|有什么|什么|哪些|类型|开展|的|是|吗|呢|对于|关于|对|要求|限制"
)


def _cjk_content_segments(query):
    q = clean_query(query)
    if (not re.fullmatch(r"[\u3400-\u9fff]{2,60}", q)
            or not re.search(r"什么|哪些|怎样|如何", q)
            or _NEGATION.search(q) or re.search(r"和|以及|或者", q)):
        return []
    # Existing topic frames keep their strict contiguous matching, including
    # negation, compounds and restriction words inside the topic.
    if _CJK_TOPIC_QUESTION.fullmatch(q):
        return []
    return [part for part in _CJK_SCAFFOLD.split(q) if len(part) >= 2
            and part not in _GENERIC_FIELD_WORDS]


def _cjk_content_coverage(segments, text):
    """Require >=60% of each content span's bigrams, with a literal anchor.

    Per-span coverage prevents a fully matched generic span from compensating
    for a missing topic. A long span sharing just one bigram cannot qualify.
    """
    if not segments:
        return None
    scores = []
    for part in segments:
        bigrams = {part[i:i + 2] for i in range(len(part) - 1)}
        coverage = sum(gram in text for gram in bigrams) / len(bigrams)
        if coverage < .6:
            return None
        scores.append(coverage)
    return sum(scores) / len(scores)


def supplemental_query_anchors(query):
    """Return one literal field-name span for a narrowly framed recall question.

    The ordinary query tokens and FTS phrase remain intact. This helper does not
    split arbitrary CJK strings or infer the value of the requested fact.
    """
    if not isinstance(query, str) or any(ch in _UNTRUSTED_MARKS for ch in query):
        return []
    match = _PERSONAL_RECALL_FRAME.fullmatch(query)
    if not match:
        return []
    subject = match.group("subject").strip()
    if not subject or _NEGATION.search(subject):
        return []
    # Require the entire residue to be exactly one recognized personal field.
    # A field word embedded in "my friend's hobby" or "hobby label" must not
    # become a user-self anchor. Compound field names are explicit single entries.
    if subject not in _PERSONAL_FIELD_ANCHORS or subject in _GENERIC_FIELD_WORDS:
        return []
    # The anchor is the exact contiguous substring found in the user's query.
    return [subject]


def _numeric_pattern(needle):
    """A digit edge cannot cut a digit run or a dotted numeric/version run."""
    left = r'(?<![0-9])(?<![0-9]\.)' if needle[:1].isascii() and needle[:1].isdigit() else ''
    right = r'(?![0-9])(?!\.[0-9])' if needle[-1:].isascii() and needle[-1:].isdigit() else ''
    return left + re.escape(needle) + right


def _literal_pattern(needle):
    # CJK may touch Latin identifiers; ASCII letters/digits within an identifier
    # must not turn Go into Django or 5kg into 15kg. Unicode \b would also
    # reject the valid CJK-Latin boundary.
    left = r"(?<![a-z0-9_])" if needle[:1].isascii() and needle[:1].isalnum() else ""
    right = r"(?![a-z0-9_])" if needle[-1:].isascii() and needle[-1:].isalnum() else ""
    return left + _numeric_pattern(needle) + right


def _literal_match(needle, text):
    return bool(needle and re.search(_literal_pattern(needle), text))


@dataclass(frozen=True, slots=True)
class IdentifierMatch:
    kind: str
    token_coverage: float
    component_coverage: float | None = None


def _identifier_query_eligible(needle):
    return bool(needle and re.fullmatch(r'[a-z0-9_+#.\-]+', needle)
                and re.search(r'[a-z0-9]', needle))


def _fragment_coverage(needle, normalized):
    best = None
    pattern = re.compile(_numeric_pattern(needle))
    for match in _ASCII_TOKEN.finditer(normalized):
        token = match.group()
        coverage = len(needle) / len(token)
        if coverage < SHORT_FRAGMENT_MIN_COVERAGE:
            continue
        if pattern.search(token):
            best = max(best or 0., coverage)
    return best


def short_fragment_coverage(query, text):
    """Ordinary half-token fallback retains its <=4 and 60% coverage bounds."""
    needle = ' '.join(unicodedata.normalize('NFKC', query).casefold().split())
    if not _short_fragment_eligible(needle):
        return None
    normalized = unicodedata.normalize('NFKC', text).casefold()
    if _literal_match(needle, normalized):
        return None
    return _fragment_coverage(needle, normalized)


_IDENTIFIER_COMPONENT = re.compile(r'[a-z+#]+|[0-9]+(?:\.[0-9]+)*')


def identifier_lexical_match(query, text):
    """Exact structured component OR bounded ordinary fragment, always weak.

    Underscores and letter/number transitions expose complete components;
    numeric versions stay whole (3.13 != 3.1). Case folding deliberately does
    not split RustPython into language entities. No version/name allowlist.
    """
    needle = ' '.join(unicodedata.normalize('NFKC', query).casefold().split())
    if not _identifier_query_eligible(needle):
        return None
    normalized = unicodedata.normalize('NFKC', text).casefold()
    return _identifier_match(needle, normalized)


def _identifier_match(needle, normalized):
    """Normalized inputs; query eligibility is checked once by SQL callers."""
    if _literal_match(needle, normalized):
        return None
    component_match = None
    for token in _ASCII_TOKEN.findall(normalized):
        components = _IDENTIFIER_COMPONENT.findall(token)
        if len(needle) >= 2 and needle in components and needle != token:
            ratio = len(needle) / len(token)
            if component_match is None or ratio > component_match.token_coverage:
                component_match = IdentifierMatch('identifier-component', ratio, 1.)
    if component_match is not None:
        return component_match
    if _short_fragment_eligible(needle):
        coverage = _fragment_coverage(needle, normalized)
        if coverage is not None:
            return IdentifierMatch('short-fragment', coverage)
    return None


def _short_fragment_eligible(normalized_query):
    return _identifier_query_eligible(normalized_query) and len(normalized_query) <= 4


def scoped_lexical_ranks(db, query, account, chat, include_superseded,
                        include_archived, subjects, rows, fts_enabled, event_range=None, cjk_fallback=False, *, perspective="self"):
    """Return lexical rowid ranks, with scope filters applied before FTS limit."""
    qn = " ".join(unicodedata.normalize("NFKC", query).casefold().split())
    lexical = {}
    status='not_attempted';reason='query_too_short' if len(qn)<3 else 'fts_absent';hits=[]
    if len(qn) >= 3 and fts_enabled:
        try:
            phrase = '"' + query.replace('"', '""') + '"'
            mstatus = ("(m.active=1 OR EXISTS (SELECT 1 FROM memory_supersessions ms JOIN memories newer ON newer.id=ms.newer_id WHERE ms.older_id=m.id AND newer.account=m.account AND newer.chat=m.chat AND newer.subject_id=m.subject_id))" if include_superseded else "m.active=1")
            sql = "SELECT f.rowid,m.content,bm25(memory_fts) AS rank FROM memory_fts f JOIN memories m ON m.rowid=f.rowid WHERE memory_fts MATCH ? AND m.account=? AND m.chat=? AND " + mstatus
            if isinstance(db, sqlite3.Connection) and "perspective" in {r[1] for r in db.execute("PRAGMA table_info(memories)").fetchall()}:
                sql += " AND m.perspective=?"
                args = [phrase, account, chat, perspective]
            elif perspective != "self":
                return {}
            else:
                args = [phrase, account, chat]
            if event_range:
                sql += " AND EXISTS(SELECT 1 FROM memory_time tm WHERE tm.memory_id=m.id AND tm.event_start<=? AND tm.event_end>=?)"
                args.extend([event_range['end'],event_range['start']])
            if not include_archived:
                sql += " AND NOT EXISTS (SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id)"
            if subjects is not None:
                sql += " AND m.subject_id IN (" + ",".join("?" for _ in subjects) + ")"
                args.extend([s.lower() for s in subjects])
            hits = db.execute(sql + " ORDER BY rank LIMIT 200", args).fetchall()
            status='completed';reason='fts_and_token_scan'
            for rank, hit in enumerate(hits):
                # Metadata-only hits retain their FTS rank: absent content is
                # not evidence of a boundary mismatch. Support sqlite3.Row too.
                content = hit["content"] if "content" in hit.keys() else None
                if content is not None and re.fullmatch(r'[a-z0-9_+#.\-]+', qn) and not _literal_match(qn, unicodedata.normalize("NFKC", content).casefold()):
                    continue
                lexical[hit["rowid"]] = rank + 1
        except sqlite3.OperationalError:
            status='failed';reason='fts_error_token_fallback'
    tokens = query_tokens(qn)
    tokens.extend(anchor for anchor in supplemental_query_anchors(query) if anchor not in tokens)
    tokens.extend(anchor for anchor in _cjk_question_topic(qn) if anchor not in tokens)
    segments = _cjk_content_segments(qn) if cjk_fallback else []
    cleanq = clean_query(qn)
    allow_partial = _identifier_query_eligible(qn)
    for row in rows:
        rn = " ".join(unicodedata.normalize("NFKC", row["content"]).casefold().split())
        if cleanq and (_literal_match(cleanq, rn) or any(_literal_match(tok, rn) for tok in tokens)):
            lexical.setdefault(row["rowid"], 999)
        coverage = _cjk_content_coverage(segments, rn)
        if coverage is not None:
            lexical.setdefault(row["rowid"], 999 + (1 - coverage))
        partial = _identifier_match(qn, rn) if allow_partial else None
        if partial is not None:
            lexical.setdefault(row['rowid'], SHORT_FRAGMENT_RANK + 1 - partial.token_coverage)
    record('lexical',status,reason=reason,inputCount=len(rows),outputCount=len(lexical),
           degraded=(status=='failed' or len(qn)>=3 and not fts_enabled),
           budgetExhausted=None if len(hits)==200 else False)
    return lexical


def lexical_candidate_ids(db, query, clauses, args, fts_enabled, *, cjk_fallback=False, budget=200):
    """Fetch IDs only, with a SQL LIMIT before loading facts or provenance.

    Trigram FTS cannot handle CJK bigrams. Its exact fallback scans normalized
    TEXT inside SQLite via a compiled matcher, never fetches the full scope or
    any vector blobs. This remains O(N) for short/no-FTS queries, not ANN.
    """
    qn = ' '.join(unicodedata.normalize('NFKC', query).casefold().split())
    needles = list(dict.fromkeys([clean_query(qn), *query_tokens(qn),
        *supplemental_query_anchors(query), *_cjk_question_topic(qn)]))
    patterns = [re.compile(_literal_pattern(needle)) for needle in filter(None, needles)]
    segments = _cjk_content_segments(qn) if cjk_fallback else []
    allow_partial = _identifier_query_eligible(qn)
    def matches(text):
        text = ' '.join(unicodedata.normalize('NFKC', text).casefold().split())
        if any(p.search(text) for p in patterns) or _cjk_content_coverage(segments, text) is not None:
            return 2
        return int(allow_partial and _identifier_match(qn, text) is not None)
    ids = []
    db.create_function('_memory_query_match', 1, matches)
    try:
        if fts_enabled and len(qn) >= 3:
            try:
                ids = [r[0] for r in db.execute('SELECT memories.id FROM memory_fts JOIN memories '
                    'ON memories.rowid=memory_fts.rowid WHERE memory_fts MATCH ? AND ' + clauses +
                    ' AND _memory_query_match(content)=2'
                    ' ORDER BY bm25(memory_fts) LIMIT ?', ('"' + query.replace('"', '""') + '"', *args, budget + 1))]
            except sqlite3.OperationalError:
                pass  # scoped_lexical_ranks records the failure/fallback status.
        fallback = db.execute('SELECT id FROM memories WHERE ' + clauses +
            ' AND _memory_query_match(content)=2 ORDER BY subject_id,rowid LIMIT ?', (*args, budget + 1))
        ids = list(dict.fromkeys([*ids, *[r[0] for r in fallback]]))
        truncated = len(ids) > budget
        ids = ids[:budget]
        # Fill ONLY unused lexical candidate slots. Weak fragments cannot crowd
        # strict matches out before provenance/ranking. All eligibility stays SQL-scoped.
        if allow_partial:
            remaining = budget - len(ids)
            if remaining:
                partial = [r[0] for r in db.execute('SELECT id FROM memories WHERE ' + clauses +
                    ' AND _memory_query_match(content)=1 ORDER BY subject_id,rowid LIMIT ?', (*args, remaining+1))]
                truncated |= len(partial) > remaining
                ids.extend(partial[:remaining])
        return ids, truncated
    finally:
        db.create_function('_memory_query_match', 1, None)
