"""Bounded recall pipeline over a ReadPort; no Store dependency or namespace borrowing."""
from dataclasses import dataclass, field
from datetime import datetime

from core.memory.ports import ReadPort
from core.memory.primitives import PROFILE_SLOTS, human_when, memory_type, scope_subjects
from core.memory.TextIndex import (lexical_candidate_ids, scoped_lexical_ranks, identifier_lexical_match,
                                  SHORT_FRAGMENT_RANK, SHORT_FRAGMENT_WEIGHT)
from core.memory.DenseRecall import rank_scoped_vectors
from core.memory.RankFusion import reciprocal_rank_fusion
from core.memory.MemoryDecay import relevance_decay
from core.memory.RecallDiagnostics import record as observe_recall, dense_absent


@dataclass(frozen=True)
class RecallQuery:
    account: str
    chat: str
    perspective: str
    text: str
    limit: int
    subjects: list | None
    types: list | None
    expected: int | None
    historical: bool
    archived: bool
    candidate_only: bool
    period: dict | None


@dataclass
class CandidateBatch:
    rows: list
    references: dict
    lexical_order: list
    vector_order: list
    cosines: dict
    truncated: bool = False
    encoded_query: bool = False
    partial_matches: dict = field(default_factory=dict)


def parse_query(port: ReadPort, body: dict) -> RecallQuery:
    account, chat = port.scope(body)
    view = port.perspective(body)
    text = body.get('query')
    if not isinstance(text, str) or not text.strip():
        raise ValueError('query is required')
    for field in ('includeArchived', 'includeSuperseded', 'candidateOnly'):
        if type(body.get(field, False)) is not bool:
            raise ValueError(field + ' must be boolean')
    limit = int(body.get('limit', 8))
    if not 1 <= limit <= port.max_limit:
        raise ValueError('invalid limit')
    types = body.get('types')
    if types is not None:
        if not isinstance(types, list) or any(t not in ('profile','event','record') for t in types):
            raise ValueError('types must contain profile/event/record values')
        types = list(dict.fromkeys(types))
    expected = body.get('expectedGeneration')
    if 'expectedGeneration' in body and (type(expected) is not int or expected < 0):
        raise ValueError('expectedGeneration must be a non-negative integer')
    period = body.get('timeRange')
    if period is not None:
        if not isinstance(period, dict) or set(period) != {'start','end'}:
            raise ValueError('invalid timeRange')
        try:
            start = datetime.strptime(period['start'], '%Y-%m-%d').date()
            end = datetime.strptime(period['end'], '%Y-%m-%d').date()
        except (TypeError, ValueError):
            raise ValueError('invalid timeRange') from None
        if start > end:
            raise ValueError('invalid timeRange')
    return RecallQuery(account, chat, view, text, limit, scope_subjects(body), types, expected,
                       body.get('includeSuperseded',False), body.get('includeArchived',False),
                       body.get('candidateOnly',False), period)


def eligibility(query: RecallQuery):
    inactive = ("(active=1 OR EXISTS (SELECT 1 FROM memory_supersessions ms JOIN memories newer "
                "ON newer.id=ms.newer_id WHERE ms.older_id=memories.id AND newer.account=memories.account "
                "AND newer.chat=memories.chat AND newer.subject_id=memories.subject_id))"
                if query.historical else 'active=1')
    clauses = ('account=? AND chat=? AND perspective=? AND ' + inactive + ' AND confidence>=0.2 '
               'AND EXISTS(SELECT 1 FROM sources s WHERE s.memory_id=memories.id '
               'AND s.account=memories.account AND s.chat=memories.chat AND s.subject_id=memories.subject_id)')
    args = [query.account, query.chat, query.perspective]
    if query.period is not None:
        clauses += (' AND EXISTS(SELECT 1 FROM memory_time tm WHERE tm.memory_id=memories.id '
                    'AND tm.event_start<=? AND tm.event_end>=?)')
        args.extend([query.period['end'], query.period['start']])
    if not query.archived:
        clauses += ' AND NOT EXISTS(SELECT 1 FROM memory_archives a WHERE a.memory_id=memories.id)'
    if query.subjects is not None:
        clauses += ' AND subject_id IN (' + ','.join('?' for _ in query.subjects) + ')'
        args.extend(query.subjects)
    if query.types is not None:
        primary = ("CASE WHEN kind IN ('event','commitment') THEN 'event' "
                   "WHEN kind IN ('preference','relation') OR lower(trim(slot)) IN (" +
                   ','.join("'"+slot+"'" for slot in sorted(PROFILE_SLOTS)) +
                   ") THEN 'profile' ELSE 'record' END")
        clauses += ' AND (' + primary + ' IN (' + ','.join('?' for _ in query.types) + ')'
        args.extend(query.types)
        if 'record' in query.types:
            clauses += (' OR EXISTS(SELECT 1 FROM sources s JOIN source_records sr ON sr.account=s.account '
                        'AND sr.chat=s.chat AND sr.subject_id=s.subject_id AND sr.source_id=s.source_id '
                        'WHERE s.memory_id=memories.id AND s.account=memories.account AND s.chat=memories.chat '
                        'AND s.subject_id=memories.subject_id)')
        clauses += ')'
    return inactive, clauses, args


FACT_COLUMNS = ('rowid,id,account,chat,perspective,subject_id,subject,kind,content,slot,importance,confidence,'
                'observed_at,created_at,updated_at,active,supersedes,model,dimension, '
                'EXISTS(SELECT 1 FROM memory_archives a WHERE a.memory_id=memories.id) AS archived')


def live_candidates(port: ReadPort, query, ids, clauses, args):
    if not ids:
        return [], {}
    sql = ('SELECT ' + FACT_COLUMNS + ' FROM memories WHERE ' + clauses +
           ' AND id IN (' + ','.join('?' for _ in ids) + ') ORDER BY subject_id,rowid')
    rows = port.connection.execute(sql, (*args, *ids)).fetchall()
    references = port.sources(query.account, query.chat, rows, query.perspective)
    usable = [dict(row, has_evidence=any(ref['record'] is not None for ref in references[row['id']]))
              for row in rows if references[row['id']]]
    if query.types is not None:
        usable = [row for row in usable if set([memory_type(row['kind'],row['slot'])] +
                  (['record'] if row['has_evidence'] else [])).intersection(query.types)]
    return usable, references


def retrieve_candidates(port: ReadPort, query: RecallQuery) -> CandidateBatch:
    inactive, clauses, args = eligibility(query)
    if not port.connection.execute('SELECT 1 FROM memories WHERE ' + clauses + ' LIMIT 1', args).fetchone():
        return CandidateBatch([], {}, [], [], {})
    lexical_ids, truncated = lexical_candidate_ids(port.connection, query.text, clauses, args,
                                                  port.has_fts, cjk_fallback=port.embedder is None)
    vector_ids, cosines = [], {}
    if port.embedder:
        name, dimension, vectors = port.query_vector(query.text)
        ranked, cosines = rank_scoped_vectors(
            port.connection, port.vector_cache, port.embedder, vectors[0], (name,dimension),
            query.account, query.chat, inactive, query.subjects, None, query.candidate_only, 200,
            port.semantic_threshold, perspective=query.perspective, where=clauses, where_args=args)
        vector_ids = [row['id'] for row in ranked]
        truncated |= len(ranked) == 200
    else:
        dense_absent()
    ids = list(dict.fromkeys([*lexical_ids, *vector_ids]))
    if not ids:
        return CandidateBatch([], {}, [], [], {}, truncated, bool(port.embedder))
    rows, references = live_candidates(port, query, ids, clauses, args)
    lexical = scoped_lexical_ranks(port.connection, query.text, query.account, query.chat,
        query.historical, query.archived, query.subjects, rows, port.has_fts,
        query.period, port.embedder is None, perspective=query.perspective)
    lexical_order = sorted((row for row in rows if row['rowid'] in lexical), key=lambda row:lexical[row['rowid']])
    by_id = {row['id']:row for row in rows}
    partial = {row['id']:identifier_lexical_match(query.text,row['content']) for row in rows
               if lexical.get(row['rowid'],0) >= SHORT_FRAGMENT_RANK}
    return CandidateBatch(rows, references, lexical_order, [by_id[mid] for mid in vector_ids if mid in by_id],
                          cosines, truncated, bool(port.embedder), partial)


def rank_candidates(port: ReadPort, batch: CandidateBatch):
    scores = reciprocal_rank_fusion((batch.lexical_order, batch.vector_order))
    lexical = {row['id']:rank for rank,row in enumerate(batch.lexical_order,1)}
    dense = {row['id']:rank for rank,row in enumerate(batch.vector_order,1)}
    candidates = [row for row in batch.rows if row['id'] in scores]
    inertia = port.inertia.load([row['id'] for row in candidates]) if port.inertia is not None else {}
    now = port.clock()
    ranked = []
    for row in candidates:
        partial = row['id'] in batch.partial_matches
        rrf = scores[row['id']]
        if partial:
            # RRF re-enumerates rank positions, so a large rank sentinel alone
            # does NOT downweight an otherwise lone partial candidate.
            rrf -= (1-SHORT_FRAGMENT_WEIGHT)/(60+lexical[row['id']])
        age = max(0,now-row['observed_at'])/86400000
        stable = memory_type(row['kind'], row['slot']) == 'profile' or row['kind'] == 'commitment'
        decay = (relevance_decay(age,port.half_life_days,stable) if port.inertia is None else
                 port.inertia.decay(row['id'],age,port.half_life_days,stable=stable,loaded=inertia))
        confidence, importance = .5+.5*row['confidence'], .5+.5*row['importance']
        score = rrf * confidence * decay * importance
        parts = {'method':'rrf-60-v1','lexicalRank':lexical.get(row['id']),'denseRank':dense.get(row['id']),
                 'rrf':rrf,'confidenceFactor':confidence,'decayFactor':decay,
                 'importanceFactor':importance,'normalizationCeiling':(2 if batch.encoded_query else 1)/61,
                 'interpretation':'bounded ranking display; not relevance probability or cross-query calibration'}
        if partial:
            match = batch.partial_matches[row['id']]
            parts.update(method='rrf-60-'+match.kind+'-v1', lexicalMatch=match.kind,
                         partialCoverage=match.token_coverage, componentCoverage=match.component_coverage,
                         lexicalWeight=SHORT_FRAGMENT_WEIGHT, unweightedRrf=scores[row['id']])
        ranked.append((row,score,age,parts,now))
    ranked.sort(key=lambda entry:entry[1], reverse=True)
    return ranked


def project_candidate(port: ReadPort, query, batch, entry):
    row, score, age, parts, now = entry
    primary = memory_type(row['kind'], row['slot'])
    child = None
    if not row['active']:
        child = port.connection.execute(
            'SELECT m.id FROM memory_supersessions ms JOIN memories m ON m.id=ms.newer_id '
            'WHERE m.account=? AND m.chat=? AND m.subject_id=? AND ms.older_id=? '
            'ORDER BY m.active DESC,m.updated_at DESC,m.id LIMIT 1',
            (query.account,query.chat,row['subject_id'],row['id'])).fetchone()
    item = {
        'id':row['id'], 'perspective':row['perspective'], 'subjectId':row['subject_id'],
        'subject':row['subject'], 'kind':row['kind'], 'slot':row['slot'], 'archived':bool(row['archived']),
        'content':row['content'], 'importance':row['importance'], 'confidence':row['confidence'],
        'when':human_when(row['observed_at'],now), 'observedAt':row['observed_at'],
        'createdAt':row['created_at'], 'updatedAt':row['updated_at'], 'ageDays':age, 'score':score,
        'scoreDisplay':max(0.,min(1.,score/parts['normalizationCeiling'])), 'scoreBreakdown':parts,
        'memoryType':primary, 'memoryTypes':[primary]+(['record'] if row['has_evidence'] and primary!='record' else []),
        'hasEvidence':bool(row['has_evidence']), 'status':'current' if row['active'] else 'superseded',
        'supersededBy':child['id'] if child else None, 'supersedes':row['supersedes'],
        'lexicalHit':parts['lexicalRank'] is not None and row['id'] not in batch.partial_matches,
        'partialHit':row['id'] in batch.partial_matches,
        'partialCoverage':batch.partial_matches[row['id']].token_coverage if row['id'] in batch.partial_matches else None,
        'partialKind':batch.partial_matches[row['id']].kind if row['id'] in batch.partial_matches else None,
        'componentCoverage':batch.partial_matches[row['id']].component_coverage if row['id'] in batch.partial_matches else None,
        'semanticScore':batch.cosines.get(row['id']),
        'sourceReferences':port.source_references(row,query.account,query.chat,refs=batch.references[row['id']]),
    }
    if port.inertia is not None:
        item['inertiaAdmission'] = port.inertia.reinforcement_admission(
            query.account,query.chat,row['id'],subject_id=row['subject_id'],perspective=query.perspective)
    return item


def recall_from_store(port: ReadPort, body):
    """Authorize even direct engine calls, then execute the bounded read pipeline.

    The adapter must supply a live, fail-closed authority (never a cached grant).
    Store's decorated entry additionally binds the identity snapshot/ABA proof.
    """
    query = parse_query(port, body)
    with port.mutex:
        port.authorize(query.account, query.chat, 'read', body)
        generation = port.generation(query.account, query.chat)
        port.connection.commit()
        if query.expected is not None and query.expected != generation:
            batch, ranked, items = CandidateBatch([],{},[],[],{}), [], []
        else:
            batch = retrieve_candidates(port, query)
            ranked = rank_candidates(port, batch)
            items = [project_candidate(port,query,batch,entry) for entry in ranked[:query.limit]]
        current = generation
        # A callback/encoder can run between admission and release. No content,
        # nor a stale-generation envelope, is released using an expired grant.
        port.authorize(query.account, query.chat, 'read', body)
        if query.expected is not None:
            current = port.generation(query.account, query.chat)
            port.connection.commit()
            if current != query.expected:
                observe_recall('store','stale',outputCount=0,validationRejected=True,reason='generation_mismatch')
                return {'ok':True,'stale':True,'items':[],'generation':current,'degraded':not bool(port.embedder),
                        'budgetExhausted':False,'budgetStage':'store_return_limit'}
        observe_recall('store','completed',inputCount=len(ranked),outputCount=len(items),budgetExhausted=len(ranked)>query.limit)
        return {'ok':True,'items':items,'generation':current,'degraded':not bool(port.embedder),
                'budgetExhausted':len(ranked)>query.limit or batch.truncated,'budgetStage':'store_return_limit'}
