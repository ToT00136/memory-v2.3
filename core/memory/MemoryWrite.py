"""Write algorithm over an explicit storage/authority port, not a Store instance."""
from dataclasses import dataclass
import hashlib
import json
import re
import struct
import sqlite3
from core.memory.ConflictResolver import ConflictResolver
from core.memory.EpisodeMemory import EpisodeMemory
from core.memory.TemporalMemory import TemporalMemory
from core.memory.MemoryOrganization import invalidate_derived
from core.memory.EmotionMemory import validate_emotion_tag
from core.memory.CognitiveSupport import normalize_perspective
from core.memory.SourceTracing import normalize_source_id
from core.memory.primitives import (
    SCOPE_RE, contains_sensitive, fact_key,
    json_text, literal_polarity_mismatch, norm as normalize_text,
)
from core.memory.ports import WritePort


@dataclass(frozen=True)
class WriteInput:
    account: str
    chat: str
    perspective: str
    request_id: str
    items: list
    source_records: dict
    skipped_sensitive: int
    expected: int
    texts: list[str]


@dataclass(frozen=True)
class PreparedBatch:
    rows: list
    vector_indices: list[int]
    revoked_count: int
    rejected: list


def validate_request(port: WritePort, body) -> WriteInput:
    account, chat = port.scope(body)
    perspective = port.perspective(body)
    request_id = body.get("requestId")
    if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
        raise ValueError("requestId must contain 1..128 characters")
    items = body.get("items")
    max_items = port.limits.items
    if not isinstance(items, list) or len(items) > max_items:
        raise ValueError(f"items must be a list of at most {max_items} items")
    source_records, skipped_sensitive = port.validate_sources(body)
    expected = body.get("expectedGeneration")
    if type(expected) is not int or expected < 0:
        raise ValueError("expectedGeneration must be a non-negative integer")
    # Validate input before reading a receipt; preserve the existing request contract.
    texts=[]
    for it in items:
        if not isinstance(it,dict) or not isinstance(it.get("content"),str):
            raise ValueError("each item must contain text content")
        if "perspective" in it and normalize_perspective(it["perspective"]) != perspective:
            raise ValueError("item perspective must match request perspective")
        content=it["content"].strip()
        if not port.limits.content_min <= len(content) <= port.limits.content_max: raise ValueError(f"content must contain {port.limits.content_min}..{port.limits.content_max} characters")
        if contains_sensitive(content): raise ValueError("content contains a sensitive personal identifier or credential")
        texts.append(content)
    return WriteInput(account,chat,perspective,request_id,items,source_records,skipped_sensitive,expected,texts)


def read_revocations(port: WritePort, request):
    account, chat, perspective = request.account, request.chat, request.perspective
    revoked = {(r["subject_id"], r["source_id"]) for r in port.connection.execute(
        "SELECT subject_id,source_id FROM source_record_tombstones WHERE account IN (?,?) AND chat=?",
        (account,port.physical_owner(account,chat),chat))}
    revoked.update((r[0],r[1]) for r in port.connection.execute("SELECT subject_id,source_id FROM perspective_source_tombstones WHERE account=? AND chat=? AND perspective=?", (account,chat,perspective)))
    return revoked


def prepare_items(port: WritePort, body, request, source_records, revoked) -> PreparedBatch:
    account, chat, perspective = request.account, request.chat, request.perspective
    items = request.items
    revoked_item_count = 0
    rejected = []
    prepared = []
    prepared_vector_indices = []
    for original_index, it in enumerate(items):
        if not isinstance(it, dict): raise ValueError("each item must be an object")
        sid, subject = it.get("subjectId"), it.get("subject")
        if not isinstance(sid, str) or not SCOPE_RE.fullmatch(sid): raise ValueError("subjectId must be 64 hexadecimal characters")
        if not isinstance(subject, str) or not subject.strip() or len(subject.strip()) > 80: raise ValueError("subject must contain 1..80 characters")
        kind, content = it.get("kind"), it.get("content")
        if "perspective" in it and normalize_perspective(it["perspective"]) != perspective:
            raise ValueError("item perspective must match request perspective")
        if kind not in port.limits.kinds: raise ValueError("invalid memory kind")
        if not isinstance(content, str) or not port.limits.content_min <= len(content.strip()) <= port.limits.content_max: raise ValueError(f"content must contain {port.limits.content_min}..{port.limits.content_max} characters")
        if contains_sensitive(content): raise ValueError("content contains a sensitive personal identifier or credential")
        importance, confidence = float(it.get("importance", .5)), float(it.get("confidence", .7))
        if not 0 <= importance <= 1 or not 0 <= confidence <= 1: raise ValueError("importance/confidence must be in [0,1]")
        if (it.get("origin") in ("reflection", "local_reflection", "model_reflection") or
                it.get("reflectionId") is not None or it.get("uncertainty") == "model_inference_unverified"):
            raise ValueError("reflections cannot become canonical facts")
        sources = it.get("sourceIds", [])
        if not isinstance(sources, list) or not 1 <= len(sources) <= 8 or any(not isinstance(x, str) or not 1 <= len(x) <= 256 for x in sources): raise ValueError("sourceIds must contain 1..8 non-empty strings")
        if any(source.startswith("reflection:") for source in sources):
            raise ValueError("reflections cannot support canonical facts")
        sources = list(dict.fromkeys(normalize_source_id(source, allow_legacy=True) for source in sources))
        if any((sid.lower(), source.lower()) in revoked for source in sources):
            # Forget revocation follows the source ID across retries/new request IDs.
            revoked_item_count += 1
            continue
        if it.get("supersedes"):
            from core.memory.SourceAssessment import correction_is_conditional
            # A conditional candidate cannot borrow authority from
            # an unrelated unconditional excerpt or legacy source.
            conditional_correction = any(
                isinstance(wording, str) and correction_is_conditional(content, wording, it.get("claimText"))
                for wording in (content, it.get("claimText")))
            for source in sources:
                key = (sid.lower(), source.lower())
                persisted = port.connection.execute(
                    "SELECT text,original_text FROM source_records WHERE account=? AND chat=? AND subject_id=? AND source_id=?",
                    (account, chat, *key)).fetchone()
                record = persisted if persisted is not None else source_records.get(key)
                if record is not None and correction_is_conditional(
                        content, record["original_text"] or record["text"], it.get("claimText")):
                    conditional_correction = True
                    break
            if conditional_correction:
                rejected.append({"index": original_index, "reason": "conditional source cannot supersede memory"})
                continue
        # Persisted provenance wins, matching immutable source insertion below.
        # Missing/legacy roles remain permissive; only explicit assistant-only
        # support is insufficient for a user profile fact or preference.
        cited_records = port.cited_records(account, chat, sid.lower(), sources, source_records)
        if kind in ("fact", "preference"):
            roles = [record.get("role") for record in cited_records]
            if len(cited_records) < len(sources): roles.append(None)
            if all(role == "assistant" for role in roles):
                rejected.append({"index": original_index, "reason": "assistant-only source support for fact/preference"})
                continue
        from core.memory.SourceAssessment import assess_source
        if len(cited_records) == len(sources) and all(
                (kind in ("fact", "preference") and assess_source(content, record["text"], it.get("claimText"))["classification"] == "source_polarity_mismatch")
                or literal_polarity_mismatch(content, record["text"], subject.strip())
                for record in cited_records):
            rejected.append({"index": original_index, "reason": "source polarity mismatch"})
            continue
        slot = it.get("slot")
        if slot is not None and (not isinstance(slot, str) or not slot.strip()): raise ValueError("slot must be a non-empty string")
        observed = int(it.get("observedAt", port.clock()))
        emotion = validate_emotion_tag(it,sid.lower(),sources,source_records)
        norm = fact_key(content)
        if any(port.connection.execute(
                "SELECT 1 FROM perspective_memory_tombstones WHERE account=? AND chat=? AND perspective=? AND subject_id=? AND kind=? AND norm_digest=? AND source_id=?",
                (account, chat, perspective, sid.lower(), kind, hashlib.sha256(norm.encode()).hexdigest(), source)).fetchone() for source in sources):
            revoked_item_count += 1
            continue
        value_norm = normalize_text(content.split(":", 1)[-1] if ":" in content else content)
        prepared.append((it,sid.lower(),subject.strip(),kind,content.strip(),norm,slot,value_norm,importance,confidence,sources,observed,emotion))
        prepared_vector_indices.append(original_index)
    return PreparedBatch(prepared,prepared_vector_indices,revoked_item_count,rejected)


def event_status(quote, has_time_cue):
    if not has_time_cue:
        return None
    negated = re.search(
        r"(?:not\s+(?:yet\s+)?(?:completed|finished|submitted|returned|cancelled|canceled)|"
        r"(?:尚未|还没|还没有|没有|未)(?:完成|提交|归还|取消)|不再取消)", quote, re.I)
    if negated:
        return None
    rules = (
        ('planned', r"(?:\b(?:will|plan(?:s|ned)? to)\b|准备|计划|将要)"),
        ('cancelled', r"(?:\b(?:cancel(?:led)?|canceled)\b|取消|不再)"),
        ('completed', r"\b(?:completed|finished|submitted|returned)\b|已(?:经)?(?:完成|提交|归还)|(?:完成了|提交了|归还了)"),
    )
    return next((status for status, pattern in rules if re.search(pattern, quote, re.I)), None)


@dataclass(slots=True)
class PendingFact:
    item: dict
    subject_id: str
    subject: str
    kind: str
    content: str
    norm: str
    slot: str | None
    value_norm: str
    importance: float
    confidence: float
    sources: list[str]
    observed: int
    emotion: dict | None
    input_index: int
    event_prior: str | None = None


def resolve_event_identity(port: WritePort, body, request, source_records, fact):
    account, chat, perspective = request.account, request.chat, request.perspective
    it, sid, kind = fact.item, fact.subject_id, fact.kind
    sources, norm, value_norm = fact.sources, fact.norm, fact.value_norm
    content = fact.content
    event_prior = None
    if kind in ("event","commitment"):
        cited_records=port.cited_records(account,chat,sid,sources,source_records)
        # Repeated literal evidence identifies the same event
        # even when additional evidence resolves its old date.
        candidates = port.connection.execute(
            "SELECT DISTINCT m.* FROM memories m JOIN sources s ON s.memory_id=m.id "
            "WHERE m.account=? AND m.chat=? AND m.subject_id=? AND m.kind=? AND m.perspective=? AND m.active=1 "
            "AND s.source_id IN ("+",".join("?" for _ in sources)+")",
            (account,chat,sid.lower(),kind,perspective,*sources)).fetchall()
        candidates = [candidate for candidate in candidates if fact_key(candidate["content"]) == norm]
        if len(candidates)>1: raise ValueError("event sources identify multiple stored events")
        if candidates:
            event_prior=candidates[0]["id"]
            previous_sources=[r[0] for r in port.connection.execute("SELECT DISTINCT source_id FROM sources WHERE memory_id=?",(event_prior,))]
            cited_records=port.cited_records(account,chat,sid.lower(),list(dict.fromkeys(sources+previous_sources)),source_records)
        time_quote=it.get("claimText") if isinstance(it.get("claimText"),str) and len(it["claimText"])<=240 else content
        period=TemporalMemory.derive(time_quote,cited_records,body.get("timeZone"))
        if period and period.get("eventStart"):
            identity="\x1fdate:"+period["eventStart"]+":"+period["eventEnd"];norm+=identity;value_norm+=identity
    fact.event_prior, fact.norm, fact.value_norm = event_prior, norm, value_norm


def replay_source_link(port: WritePort, body, request, source_records, fact):
    account, chat, perspective = request.account, request.chat, request.perspective
    sid, sources, kind, norm = fact.subject_id, fact.sources, fact.kind, fact.norm
    event_prior = fact.event_prior
    importance, confidence, observed = fact.importance, fact.confidence, fact.observed
    it, slot, emotion = fact.item, fact.slot, fact.emotion
    # A source ID is globally idempotent within this account/chat, even across retries.
    prior_src = next((port.connection.execute((
        'SELECT memory_id FROM sources WHERE account=? AND chat=? AND source_id=? AND subject_id=? AND kind=?'
        ' AND norm_content=? AND memory_id IN (SELECT id FROM memories WHERE perspective=?)'
    ), (account,chat,x,sid,kind,norm,perspective)).fetchone() for x in sources if port.connection.execute((
        'SELECT 1 FROM sources WHERE account=? AND chat=? AND source_id=? AND subject_id=? AND kind=? AND nor'
        'm_content=? AND memory_id IN (SELECT id FROM memories WHERE perspective=?)'
    ), (account,chat,x,sid,kind,norm,perspective)).fetchone()), None)
    if prior_src and not event_prior:
        active=port.connection.execute("SELECT active FROM memories WHERE id=?",(prior_src[0],)).fetchone()
        previous_sources={r[0] for r in port.connection.execute("SELECT source_id FROM sources WHERE memory_id=?",(prior_src[0],))}
        new_evidence=any((sid,source.lower()) in source_records and port.connection.execute(
            "SELECT 1 FROM source_records WHERE account=? AND chat=? AND subject_id=? AND source_id=?",
            (account,chat,sid,source.lower())).fetchone() is None for source in sources)
        if not active or not active[0] or (set(sources)<=previous_sources and not new_evidence):
            port.record_support(prior_src[0], sources, importance, confidence, observed, it, body, slot)
            port.insert_emotion(prior_src[0],emotion)
            return prior_src[0]
    return None


def resolve_correction(port: WritePort, request, fact):
    account, chat, perspective = request.account, request.chat, request.perspective
    it, sid, kind, slot = fact.item, fact.subject_id, fact.kind, fact.slot
    norm, value_norm, event_prior = fact.norm, fact.value_norm, fact.event_prior
    supersedes = it.get("supersedes")
    if supersedes:
        target = port.connection.execute("SELECT * FROM memories WHERE id=? AND account=? AND chat=? AND subject_id=? AND perspective=? AND active=1", (supersedes,account,chat,sid,perspective)).fetchone()
        if not target: raise ValueError("supersedes must identify an active memory in the same scope and subject")
        if slot is not None and target["slot"] is not None and target["slot"] != slot:
            return None, None, 'cross-slot supersedes'
        if slot is None: slot=target["slot"]
    else: target = None
    duplicate = port.connection.execute("SELECT * FROM memories WHERE id=? AND active=1",(event_prior,)).fetchone() if event_prior else port.connection.execute("SELECT * FROM memories WHERE account=? AND chat=? AND subject_id=? AND kind=? AND norm_content=? AND perspective=? AND active=1", (account,chat,sid,kind,norm,perspective)).fetchone()
    if not duplicate and slot:
        duplicate = port.connection.execute("SELECT * FROM memories WHERE account=? AND chat=? AND subject_id=? AND kind=? AND slot=? AND value_norm=? AND perspective=? AND active=1", (account,chat,sid,kind,slot,value_norm,perspective)).fetchone()
    if duplicate and target and duplicate["id"] == target["id"]:
        # Same-value explicit confirmation is still a new revision:
        # deactivate the old row below and create a distinct child ID.
        # It must not become a duplicate/self-edge on the old row.
        duplicate = None
    fact.slot = slot
    return target, duplicate, None


def persist_canonical(port: WritePort, request, fact, generation, encoded, target, duplicate):
    account, chat, perspective = request.account, request.chat, request.perspective
    it, sid, subject, kind = fact.item, fact.subject_id, fact.subject, fact.kind
    content, norm, slot, value_norm = fact.content, fact.norm, fact.slot, fact.value_norm
    importance, confidence, sources = fact.importance, fact.confidence, fact.sources
    observed, emotion = fact.observed, fact.emotion
    supersedes = it.get('supersedes')
    model, dimension, vectors = encoded
    stored = 0
    if duplicate and target:
        port.ensure_acyclic(duplicate["id"],target["id"])
        # A correction can point at an already-active canonical value
        # (for example, the user later confirms one side of a conflict).
        # Reuse that canonical row, but attach the supersession edge and
        # deactivate the contradicted row atomically rather than leaving
        # both claims active or creating a duplicate fact.
        mid = duplicate["id"]
        invalidate_derived(port.connection,account,chat,[target["id"],mid])
        port.connection.execute("UPDATE memories SET active=0,updated_at=? WHERE id=?", (port.clock(),target["id"]))
        port.connection.execute("INSERT INTO audit_events(account,chat,memory_id,event,at,details) VALUES(?,?,?,?,?,?)", (account,chat,target["id"],"superseded",port.clock(),json_text({"by": mid})))
        port.connection.execute("UPDATE memories SET supersedes=?,importance=MAX(importance,?),confidence=MAX(confidence,?),observed_at=MAX(observed_at,?),updated_at=? WHERE id=?", (target["id"],importance,confidence,observed,port.clock(),mid))
        port.connection.execute("INSERT OR IGNORE INTO memory_supersessions(newer_id,older_id) VALUES(?,?)",(mid,target["id"]))
        port.connection.execute("DELETE FROM memory_archives WHERE memory_id=?",(mid,))
        port.connection.execute("INSERT OR IGNORE INTO audit_events(account,chat,memory_id,event,at,details) VALUES(?,?,?,?,?,?)", (account,chat,mid,"confirmed",port.clock(),None))
    elif duplicate and not target:
        mid = duplicate["id"]
        port.connection.execute("DELETE FROM memory_archives WHERE memory_id=?",(mid,))
        invalidate_derived(port.connection,account,chat,[mid])
        port.connection.execute("UPDATE memories SET importance=MAX(importance,?), confidence=MAX(confidence,?), observed_at=MAX(observed_at,?), updated_at=? WHERE id=?", (importance,confidence,observed,port.clock(),mid))
        port.connection.execute("INSERT OR IGNORE INTO audit_events(account,chat,memory_id,event,at,details) VALUES(?,?,?,?,?,?)", (account,chat,mid,"confirmed",port.clock(),None))
    else:
        if target:
            invalidate_derived(port.connection,account,chat,[target["id"]])
            port.connection.execute("UPDATE memories SET active=0,updated_at=? WHERE id=?", (port.clock(),target["id"]))
            port.connection.execute("INSERT INTO audit_events(account,chat,memory_id,event,at,details) VALUES(?,?,?,?,?,?)", (account,chat,target["id"],"superseded",port.clock(),json_text({"by": "pending"})))
        mid = perspective + ":" + port.new_id()
        vec = vectors[fact.input_index] if vectors else None
        vector_blob=struct.pack("<"+"f"*len(vec),*vec) if vec else None
        port.connection.execute((
            'INSERT INTO memories(id,account,chat,subject_id,subject,kind,content,norm_content,slot,value_norm,im'
            'portance,confidence,observed_at,created_at,updated_at,active,supersedes,generation,model,dimension,v'
            'ector,vector_blob,perspective) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)'
        ),
          (mid,account,chat,sid,subject,kind,content,norm,slot,value_norm,importance,confidence,observed,port.clock(),port.clock(),1,supersedes,generation,model,dimension,None,vector_blob,perspective))
        if target:
            port.connection.execute("INSERT INTO memory_supersessions(newer_id,older_id) VALUES(?,?)",(mid,target["id"]))
        if port.has_fts:
            port.connection.execute("INSERT INTO memory_fts(rowid,content) VALUES((SELECT rowid FROM memories WHERE id=?),?)", (mid,content))
        port.connection.execute("INSERT INTO audit_events(account,chat,memory_id,event,at,details) VALUES(?,?,?,?,?,?)", (account,chat,mid,"remembered",port.clock(),json_text({"sourceCount":len(sources)})))
        stored += 1
    return mid, stored


def refresh_event_identity(port: WritePort, request, fact, mid, duplicate):
    account, chat, perspective = request.account, request.chat, request.perspective
    event_prior, norm, value_norm, sid, kind = fact.event_prior, fact.norm, fact.value_norm, fact.subject_id, fact.kind
    if event_prior and duplicate and duplicate["norm_content"] != norm:
        collision=port.connection.execute(
            "SELECT id FROM memories WHERE account=? AND chat=? AND subject_id=? AND kind=? AND norm_content=? AND perspective=? AND active=1 AND id<>?",
            (account,chat,sid,kind,norm,perspective,mid)).fetchone()
        if collision: raise ValueError("event date evidence identifies another stored event; explicit correction required")
        port.connection.execute("UPDATE memories SET norm_content=?,value_norm=? WHERE id=?",(norm,value_norm,mid))
        port.connection.execute("UPDATE sources SET norm_content=? WHERE memory_id=?",(norm,mid))


def persist_links(port: WritePort, body, request, fact, mid):
    account, chat, perspective = request.account, request.chat, request.perspective
    sid, sources, kind, norm = fact.subject_id, fact.sources, fact.kind, fact.norm
    event_prior = fact.event_prior
    importance, confidence, observed = fact.importance, fact.confidence, fact.observed
    it, slot, emotion = fact.item, fact.slot, fact.emotion
    for source in sources:
        port.connection.execute("INSERT OR IGNORE INTO sources(account,chat,source_id,subject_id,kind,norm_content,memory_id) VALUES(?,?,?,?,?,?,?)", (account,chat,source,sid,kind,norm,mid))
    port.record_support(mid, sources, importance, confidence, observed, it, body, slot)
    port.insert_emotion(mid,emotion)


def persist_metadata(port: WritePort, body, request, source_records, fact, mid, duplicate, generation):
    account, chat, perspective = request.account, request.chat, request.perspective
    it, sid, content, slot = fact.item, fact.subject_id, fact.content, fact.slot
    quoted=it.get("claimText") if isinstance(it.get("claimText"),str) and len(it["claimText"])<=240 else content
    all_sources=[r[0] for r in port.connection.execute("SELECT DISTINCT source_id FROM sources WHERE memory_id=?",(mid,))]
    cited_records=port.cited_records(account,chat,sid,all_sources,source_records)
    matching=[record for record in cited_records if quoted.casefold() in record["text"].casefold()]
    cited=min(matching,key=lambda record:(bool(record.get("time_unknown")),record["observed_at"],record["source_id"])) if matching else None
    parsed_time=TemporalMemory.derive(quoted,cited_records,body.get("timeZone"))
    time_cue=bool(cited and quoted.casefold() in cited["text"].casefold())
    status = event_status(quoted, time_cue)
    if parsed_time or status:
        parsed_time=parsed_time or {"text":"","precision":"unknown","eventStart":None,"eventEnd":None}
        port.connection.execute("INSERT OR REPLACE INTO memory_time(memory_id,time_text,precision,event_start,event_end,event_status,observed_at) VALUES(?,?,?,?,?,?,?)",(mid,parsed_time["text"],parsed_time["precision"],parsed_time["eventStart"],parsed_time["eventEnd"],status,cited["observed_at"]))
    signature=ConflictResolver.signature(quoted,slot) if cited else None
    if signature:
        prior_claim=port.connection.execute("SELECT predicate,value,time_context,claim_text FROM memory_claims WHERE memory_id=?",(mid,)).fetchone()
        # A duplicate canonical fact may arrive through a longer
        # correction/acknowledgement sentence. Keep its existing
        # source-supported claim signature; replacing it with wrapper
        # wording can make an unchanged opposite fact appear resolved.
        if prior_claim is None or duplicate is None:
            port.connection.execute("INSERT OR REPLACE INTO memory_claims(memory_id,predicate,value,time_context,claim_text) VALUES(?,?,?,?,?)",(mid,signature[0] or "text",signature[1],parsed_time["eventStart"] if parsed_time else None,quoted))
        elif parsed_time:
            port.connection.execute("UPDATE memory_claims SET time_context=? WHERE memory_id=?",(parsed_time["eventStart"],mid))
        port.refresh_claims(account,chat,sid.lower(),perspective)
    # Episode association uses literal slot labels only; references are fact IDs.
    topic=EpisodeMemory.topic(it,cited["text"] if cited else None)
    if topic:
        existing_ep=port.connection.execute((
            'SELECT e.id FROM episodes e WHERE account=? AND chat=? AND subject_id=? AND topic_key=? AND EXISTS(S'
            'ELECT 1 FROM episode_facts ef JOIN memories m ON m.id=ef.memory_id WHERE ef.episode_id=e.id AND m.pe'
            'rspective=?) ORDER BY updated_at DESC LIMIT 1'
        ),(account,chat,sid,topic,perspective)).fetchone()
        eid=existing_ep[0] if existing_ep else port.new_id()
        if not existing_ep: port.connection.execute("INSERT INTO episodes VALUES(?,?,?,?,?,?,?,?)",(eid,account,chat,sid,topic,port.clock(),port.clock(),generation))
        port.connection.execute("INSERT OR IGNORE INTO episode_facts VALUES(?,?,?)",(eid,mid,port.clock()))
        port.connection.execute("UPDATE episodes SET updated_at=?,generation=? WHERE id=?",(port.clock(),generation,eid))


def persist_items(port: WritePort, body, request, source_records, batch, generation, encoded):
    stored, ids, linked_sources = 0, [], set()
    for row, input_index in zip(batch.rows, batch.vector_indices):
        fact = PendingFact(*row, input_index=input_index)
        resolve_event_identity(port,body,request,source_records,fact)
        mid = replay_source_link(port,body,request,source_records,fact)
        if mid is None:
            target, duplicate, reason = resolve_correction(port,request,fact)
            if reason is not None:
                batch.rejected.append({'index':input_index, 'reason':reason})
                continue
            mid, created = persist_canonical(port,request,fact,generation,encoded,target,duplicate)
            stored += created
            refresh_event_identity(port,request,fact,mid,duplicate)
            persist_links(port,body,request,fact,mid)
            persist_metadata(port,body,request,source_records,fact,mid,duplicate,generation)
        ids.append(mid)
        linked_sources.update((fact.subject_id.lower(), source) for source in fact.sources)
    return stored, ids, linked_sources


def persist_sources(port: WritePort, request, source_records, linked_sources):
    account, chat, perspective = request.account, request.chat, request.perspective
    evidence_stored = 0
    for (sid, source_id), record in source_records.items():
        if (sid, source_id) not in linked_sources:
            continue
        linked = port.connection.execute(
            "SELECT 1 FROM sources WHERE account=? AND chat=? AND subject_id=? AND source_id=? LIMIT 1",
            (account, chat, sid, source_id)).fetchone()
        if not linked:
            continue
        cursor = port.connection.execute(
            (
                'INSERT INTO source_records(account,chat,subject_id,source_id,text,observed_at,created_at,truncated,s'
                'ource_length,source_start,role,original_text,time_unknown,anchor_date) VALUES(?,?,?,?,?,?,?,?,?,?,?,'
                '?,?,?) ON CONFLICT(account,chat,subject_id,source_id) DO NOTHING'
            ),
            (account, chat, sid, source_id, record["text"], record["observed_at"], port.clock(), int(record["truncated"]), record["source_length"], record["source_start"], record["role"], record["original_text"], int(record["time_unknown"]), record["anchor_date"]))
        evidence_stored += max(0, cursor.rowcount)
    return evidence_stored


def remember_in_store(port: WritePort, body, *, commit_hook=None):
    request = validate_request(port, body)
    account, chat, perspective = request.account, request.chat, request.perspective
    request_id, expected, texts = request.request_id, request.expected, request.texts
    source_records, skipped_sensitive = request.source_records, request.skipped_sensitive
    previous = port.preflight(body, account, chat, request_id, expected)
    if previous is not None:
        return previous
    # No Store lock or SQLite transaction is held over the encoder. A lease
    # can expire while it runs, so the final transaction still revalidates it.
    encoded = port.encode_passages(texts) if texts else (None,None,[])
    with port.mutex:
        if port.connection.in_transaction:
            raise sqlite3.OperationalError("remember requires an idle store transaction")
        try:
            port.begin_write()
            if port.scope(body) != (account, chat) or port.perspective(body) != perspective:
                raise ValueError("memory scope changed during encoding")
            generation = port.generation(account, chat)
            port.authorize(account, chat, "read", body)
            old = port.request_receipt(account, chat, request_id, port.perspective(body))
            if old:
                previous=json.loads(old[0])
                port.connection.commit()
                if previous.get("generation") != generation:
                    return {"ok":False,"stale":True,"generation":generation,"stored":0}
                return previous
            if expected is not None and int(expected) != generation:
                port.connection.rollback()
                return {"ok": False, "stale": True, "generation": generation, "stored": 0}
            port.authorize(account, chat, "remember", body)
            if port.journal is not None:port.journal.validate_commit_in_transaction(body)
            revoked = read_revocations(port, request)
            source_records = {key:value for key,value in source_records.items() if key not in revoked}
            batch = prepare_items(port,body,request,source_records,revoked)
            prepared, revoked_item_count, rejected = batch.rows, batch.revoked_count, batch.rejected
            stored, ids, linked_sources = persist_items(
                port, body, request, source_records, batch, generation, encoded)
            # Persist only excerpts whose source key now links to an accepted
            # fact. Place this after the loop to retain evidence for duplicate
            # facts and prior-source retries (both can `continue` above).
            evidence_stored = persist_sources(port,request,source_records,linked_sources)
            for sid0 in {row[1] for row in prepared}: port.refresh_claims(account,chat,sid0,perspective)
            if perspective == "self":
                port.sync_growth(account,chat,list({row[1] for row in prepared}))
            response = {"ok": True, "stored": stored, "memoryIds": ids, "generation": generation,
                        "sourceRecordsStored": evidence_stored,
                        "sourceRecordsSkippedSensitive": skipped_sensitive,
                        "sourceRecordsSkippedRevoked": revoked_item_count,
                        "rejected": rejected}
            if perspective == "self":
                port.connection.execute("INSERT INTO requests VALUES(?,?,?,?)", (account,chat,request_id,json_text(response)))
            else:
                port.connection.execute("INSERT INTO perspective_requests VALUES(?,?,?,?,?)", (account,chat,perspective,request_id,json_text(response)))
            if port.journal is not None:port.journal.mark_stored_in_transaction(account,chat,request_id,generation)
            if commit_hook is not None:
                commit_hook(response)
            port.connection.commit()
            port.vector_cache.clear()
            return response
        except Exception:
            port.connection.rollback(); raise
