"""A finite declarative grammar for optional resident profile reads.

This is a source/slot/value correspondence proof for a closed input language,
not entailment or general semantic classification. Unparsed active records and
source clauses prevent a hot result; ordinary recall remains the fallback.
No synonyms are guessed, no source is copied to persistent derived storage.
"""
import re
import unicodedata

CONTRACT = 'literal_profile_v3'
PROFILE_SLOTS = {
    'study_language': ('study_language', 'study-language', 'learning_language', 'learning-language'),
    'diet_preference': ('diet_preference', 'diet-preference', 'diet'),
    'hobby': ('hobby', 'hobbies', 'interests'),
    'reply_style': ('reply_style', 'reply-style', 'communication_style', 'communication-style'),
}
MAX_RECORDS = 64
MAX_RECORD_SOURCES = 12
MAX_SCOPE_SOURCES = 128
MAX_SCOPE_SOURCE_CHARS = 64000
# A deliberately closed entity-type registry, not a growing language detector.
# Unknown names need an explicit "语言/编程语言" source construction below, or
# use ordinary recall. Aliases remain different values (Go != Golang).
LANGUAGE_NAMES = frozenset({'rust', 'go', 'golang', 'python', 'java', 'javascript',
    'typescript', 'c', 'c++', 'c#', '英语', '中文', '汉语', '法语', '德语'})
QUALIFIERS = {
    '现在': 'time', '目前': 'time', '如今': 'time',
    '以前': 'time', '曾经': 'time', '过去': 'time', '当时': 'time',
    '去年': 'time', '前年': 'time', '以后': 'time', '将来': 'time', '今后': 'time',
    '暂时': 'duration', '长期': 'duration',
    '一直': 'frequency', '始终': 'frequency', '平时': 'frequency',
    '通常': 'frequency', '一般': 'frequency', '正在': 'aspect',
}
NONCURRENT = frozenset({'以前', '曾经', '过去', '当时', '去年', '前年', '以后', '将来', '今后'})
# Each row is a semantic equivalence class, not a thesaurus. Explicit type
# declarations stay distinct; 在学 is not erased into generic 学/学习.
# Only 学/学习, copular 是/为, and explicit 爱好/兴趣爱好 share a class.
PREDICATE_RULES = []
for marker, suffix in [('编程语言', 'programming'), ('语言', 'language'), ('', 'known')]:
    PREDICATE_RULES.extend([
        ('study_language', 'study_ongoing_' + suffix, True,
         r'在学' + marker + r'\s*(?P<value>.+)', not marker),
        ('study_language', 'study_' + suffix, True,
         r'(?:学习|学)' + marker + r'\s*(?P<value>.+)', not marker),
    ])
PREDICATE_RULES.extend([
    ('diet_preference', 'taste_lean', True, r'(?:的)?(?:饮食)?口味偏\s*(?P<value>.+)', False),
    ('diet_preference', 'taste_is', True, r'(?:的)?(?:饮食)?口味(?:是|为)\s*(?P<value>.+)', False),
    ('diet_preference', 'diet_like', True, r'喜欢\s*(?P<value>.+)饮食', False),
    ('diet_preference', 'diet_prefer', True, r'偏好\s*(?P<value>.+)饮食', False),
    ('diet_preference', 'eat_avoid', False, r'不吃\s*(?P<value>.+)', False),
    ('reply_style', 'reply_like', True, r'喜欢\s*(?P<value>.+)回复', False),
    ('reply_style', 'reply_prefer', True, r'偏好\s*(?P<value>.+)回复', False),
    ('reply_style', 'reply_wish', True, r'希望\s*(?P<value>.+)回复', False),
    ('hobby', 'hobby', True, r'(?:的)?(?:兴趣爱好|爱好)(?:是|为)\s*(?P<value>.+)', False),
    ('hobby', 'interest', True, r'(?:的)?兴趣(?:是|为)\s*(?P<value>.+)', False),
])
PREDICATE_RULES = tuple(PREDICATE_RULES)
REQUEST_PREDICATES = frozenset({'reply_wish'})


def _qualified_body(text, source):
    actor = r'(?:我|本人)' if source else r'(?:用户|该用户|我|本人)'
    match = re.match(actor + r'\s*', text)
    if not match:
        return None
    rest, qualifiers = text[match.end():], {}
    for _ in range(4):
        token = next((token for token in QUALIFIERS if rest.startswith(token)), None)
        if token is None:
            break
        dimension = QUALIFIERS[token]
        # Repeated/conflicting dimensions are not normalized into certainty.
        if dimension in qualifiers:
            return None
        qualifiers[dimension] = token
        rest = rest[len(token):].lstrip()
    # Unknown wording stays in the body and must match the whole predicate.
    # No unspecified time/frequency/duration is inferred or erased.
    return rest, tuple(sorted(qualifiers.items()))


def _value(raw):
    value = unicodedata.normalize('NFKC', raw).strip().casefold()
    # A whole literal atom, never a token-overlap or substring match. Complex
    # noun phrases, lists, qualification, negation, modality and questions are
    # outside the grammar, even when a summarizer supplies a confident value.
    if not re.fullmatch(r'[a-z0-9][a-z0-9_+#.\-]{0,39}|[\u3400-\u9fff]{1,24}', value):
        return None
    if re.search(r'和|或|及|但|而|也|仅|只|并|不|没|未|能|会|过|吗|呢|吧|是否|可能|以前', value):
        return None
    return value


def _statement(text, source):
    parsed = _qualified_body(text, source)
    if parsed is None:
        return None
    text, qualifiers = parsed
    # The final captured value must consume the complete statement. There is
    # no generic "remove negation/hedges then compare" transformation.
    # One explicit hobby construction in the existing corpus. Its trailing
    # clause identifies the same literal as a hobby, not another experience.
    hobby = re.fullmatch(r'喜欢\s*(?P<value>.+)[，,]这是我的兴趣爱好', text) if source else None
    if hobby:
        value = _value(hobby['value'])
        return ('hobby', 'hobby', True, value, qualifiers) if value else None
    for need, predicate, positive, pattern, known_type_required in PREDICATE_RULES:
        match = re.fullmatch(pattern, text)
        if match:
            value = _value(match['value'])
            if source and known_type_required and value not in LANGUAGE_NAMES:
                return None
            return (need, predicate, positive, value, qualifiers) if value else None
    return None


def parse_assertions(text, *, source):
    """Return all assertions or None; every clause must be fully recognized."""
    if not isinstance(text, str) or not text.strip() or len(text) > 4000:
        return None
    normalized = unicodedata.normalize('NFKC', text).strip()
    # A dot may be part of an atomic tool/language identifier. Chinese/full
    # stops and semicolons delimit statements; a final ASCII period is allowed.
    if normalized.endswith('.'):
        normalized = normalized[:-1]
    clauses = [part.strip() for part in re.split(r'[。；;！!\n]+', normalized) if part.strip()]
    if not 1 <= len(clauses) <= 8:
        return None
    out = []
    for clause in clauses:
        claim = _statement(clause, source)
        if claim is None:
            return None
        out.append(claim)
    return frozenset(out)


def audit_profile_scope(db, account, chat, subject, *, revocation_accounts):
    """Read within the caller's existing SQLite transaction/snapshot.

    To exclude a mislabelled record we must classify it from its whole source,
    rather than trusting its supplied slot. All active nonarchived records in
    this subject are considered, including events whose meaning we cannot
    prove irrelevant. Such records cause fallback, not fabricated certainty.
    """
    result = {'ok': False, 'reason': 'unclassified_profile', 'budget': False,
              'records': {}, 'claims': {need: set() for need in PROFILE_SLOTS}}
    # Supplied only by the snapshot's trusted namespace/physical resolver.
    # Always include the audited namespace; never accept a caller-selected filter.
    if (not isinstance(revocation_accounts, (tuple, list)) or not 1 <= len(revocation_accounts) <= 2
            or account not in revocation_accounts
            or any(not isinstance(x, str) or not re.fullmatch(r'[a-f0-9]{64}', x) for x in revocation_accounts)):
        result['reason'] = 'revocation_scope_unproven'
        return result
    revocation_accounts = tuple(dict.fromkeys(revocation_accounts))
    view_clause = " AND m.perspective='self'" if 'perspective' in {r[1] for r in db.execute('PRAGMA table_info(memories)')} else ''
    rows = db.execute(
        'SELECT m.* FROM memories m WHERE m.account=? AND m.chat=? AND m.subject_id=? ' + view_clause + ' '
        'AND m.active=1 AND NOT EXISTS(SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id) '
        'ORDER BY m.id LIMIT ?', (account, chat, subject, MAX_RECORDS + 1)).fetchall()
    if len(rows) > MAX_RECORDS:
        result.update(reason='classification_budget_exceeded', budget=True)
        return result
    source_count = source_chars = 0
    for row in rows:
        claims = parse_assertions(row['content'], source=False)
        if row['kind'] not in {'fact', 'preference', 'relation'} or not claims or len(claims) != 1:
            return result
        claim = next(iter(claims))
        if dict(claim[4]).get('time') in NONCURRENT:
            result['reason'] = 'noncurrent_profile'
            return result
        if claim[1] in REQUEST_PREDICATES:
            result['reason'] = 'unestablished_profile_intent'
            return result
        slot = (row['slot'] or '').strip().casefold()
        if slot not in PROFILE_SLOTS[claim[0]]:
            result['reason'] = 'slot_source_mismatch'
            return result
        sources = db.execute(
            'SELECT s.source_id,sr.text,sr.observed_at,sr.truncated,sr.source_length,sr.source_start,'
            'CASE WHEN EXISTS(SELECT 1 FROM source_record_tombstones t WHERE t.account IN ('
            + ','.join('?' for _ in revocation_accounts) + ') AND t.chat=s.chat '
            'AND t.subject_id=s.subject_id AND t.source_id=s.source_id) THEN 1 ELSE 0 END AS revoked FROM sources s '
            'LEFT JOIN source_records sr ON sr.account=s.account AND sr.chat=s.chat '
            'AND sr.subject_id=s.subject_id AND sr.source_id=s.source_id '
            'WHERE s.account=? AND s.chat=? AND s.subject_id=? AND s.memory_id=? '
            'ORDER BY s.source_id LIMIT ?', (*revocation_accounts, account, chat, subject, row['id'], MAX_RECORD_SOURCES + 1)).fetchall()
        if len(sources) > MAX_RECORD_SOURCES:
            result.update(reason='source_budget_exceeded', budget=True)
            return result
        if not sources:
            result['reason'] = 'source_contract_unproven'
            return result
        for record in sources:
            text = record['text']
            source_count += 1
            source_chars += len(text) if isinstance(text, str) else 0
            if source_count > MAX_SCOPE_SOURCES or source_chars > MAX_SCOPE_SOURCE_CHARS:
                result.update(reason='classification_budget_exceeded', budget=True)
                return result
            actual = parse_assertions(text, source=True)
            if (record['revoked'] or record['truncated'] or record['source_start'] != 0
                    or not actual or claim not in actual
                    or record['source_length'] is not None and record['source_length'] != len(text)):
                result['reason'] = 'source_contract_unproven'
                return result
            for asserted in actual:
                result['claims'][asserted[0]].add(asserted)
        result['records'][row['id']] = {'claim': claim, 'sources': sources}
    result.update(ok=True, reason='literal_profile_scope')
    return result
