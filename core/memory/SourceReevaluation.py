"""Rebuild a surviving memory using only its remaining source links.

No extraction, embedding or model calls run here. Legacy aggregate scores cannot
be attributed to an individual source, so missing per-source scores become zero.
"""
from __future__ import annotations

import re

from core.memory.ConflictResolver import ConflictResolver
from core.memory.TemporalMemory import TemporalMemory


def _event_status(quote):
    if re.search(r"not\s+(?:yet\s+)?(?:completed|finished|submitted|returned|cancelled|canceled)|(?:尚未|还没|还没有|没有|未)(?:完成|提交|归还|取消)|不再取消", quote, re.I):
        return None
    if re.search(r"\b(?:will|plan(?:s|ned)? to)\b|准备|计划|将要", quote, re.I):
        return "planned"
    if re.search(r"\bcancel(?:led|ed)\b|取消|不再", quote, re.I):
        return "cancelled"
    if re.search(r"\b(?:completed|finished|submitted|returned)\b|已(?:经)?(?:完成|提交|归还)|(?:完成了|提交了|归还了)", quote, re.I):
        return "completed"
    return None


def _exclusive_wording(content, retired, remaining):
    """Do not carry literal details supported exclusively by removed originals.

    Interpretation remains caller supplied. This conservative local guard also
    rejects a multi-source interpretation that copied a revoked literal detail
    onto links whose originals never contained it.
    """
    def terms(text):
        value = str(text).casefold()
        result = set(re.findall(r"[a-z0-9_]+", value))
        for run in re.findall(r"[\u3400-\u9fff]+", value):
            result.update(run[i:i+2] for i in range(len(run)-1))
        return result
    old = set().union(*(terms(text) for text in retired))
    current = set().union(*(terms(text) for text in remaining))
    return bool((terms(content) & old) - current)


def reevaluate(store, row, generation, retired=()):
    """Return whether a memory still has usable support; caller owns transaction."""
    db, mid = store._db, row["id"]
    links = db.execute("SELECT DISTINCT source_id FROM sources WHERE memory_id=?", (mid,)).fetchall()
    if not links:
        return False
    from core.memory.SourceRevocation import source_is_revoked
    for link in links:
        if source_is_revoked(store, row["account"], row["chat"], row["subject_id"], link[0]):
            db.execute("DELETE FROM sources WHERE memory_id=? AND source_id=?", (mid, link[0]))
    links = db.execute("SELECT DISTINCT source_id FROM sources WHERE memory_id=?", (mid,)).fetchall()
    if not links:
        return False
    source_ids = [link[0] for link in links]
    db.execute("DELETE FROM memory_source_support WHERE memory_id=? AND source_id NOT IN (" +
               ",".join("?" for _ in source_ids) + ")", (mid, *source_ids))
    supports = {r["source_id"]: dict(r) for r in db.execute(
        "SELECT * FROM memory_source_support WHERE memory_id=?", (mid,))}
    records = store._cited_records(row["account"], row["chat"], row["subject_id"], source_ids, {})
    # Choose a surviving interpretation rather than sticky display metadata
    # from the first, potentially revoked contribution. Legacy rows cannot
    # attribute their subject/slot, so use a neutral display and no slot.
    snapshots = [supports[s] for s in source_ids if supports.get(s, {}).get("content") is not None]
    snapshot = max(snapshots, key=lambda s: (s["observed_at"], s["source_id"])) if snapshots else {}
    current = dict(row)
    current.update(content=snapshot.get("content", row["content"]),
                   subject=snapshot.get("subject") or "Memory subject", slot=snapshot.get("slot"))
    backed = {record["source_id"] for record in records}
    for source_id in set(supports) - backed:
        # Opaque/legacy links carry no original against which a quote can be
        # checked. Their scores may survive, but copied wording cannot.
        db.execute("UPDATE memory_source_support SET claim_text='' WHERE memory_id=? AND source_id=?",
                   (mid, source_id))
    # Each remaining source must cross the role AND polarity boundary itself;
    # an assistant assertion cannot lend authority to a contradictory user one.
    from core.memory.primitives import literal_polarity_mismatch as _literal_polarity_mismatch
    from core.memory.SourceAssessment import assess_source
    assertion_kinds = (store.contract.assertion_kinds if getattr(store, 'contract', None) is not None
                       else ('fact', 'preference'))
    invalid = {r["source_id"] for r in records if
               _literal_polarity_mismatch(current["content"], r["text"], current["subject"]) or
               (row["kind"] in assertion_kinds and (r["role"] == "assistant" or
                assess_source(current["content"], r["text"])["classification"] == "source_polarity_mismatch"))}
    for source_id in invalid:
        db.execute("DELETE FROM sources WHERE memory_id=? AND source_id=?", (mid, source_id))
        db.execute("DELETE FROM memory_source_support WHERE memory_id=? AND source_id=?", (mid, source_id))
    source_ids = [s for s in source_ids if s not in invalid]
    records = [r for r in records if r["source_id"] not in invalid]
    if not source_ids:
        return False
    snapshots = [supports[s] for s in source_ids if supports.get(s, {}).get("content") is not None]
    snapshot = max(snapshots, key=lambda s: (s["observed_at"], s["source_id"])) if snapshots else {}
    current.update(content=snapshot.get("content", row["content"]),
                   subject=snapshot.get("subject") or "Memory subject", slot=snapshot.get("slot"))
    originals = [r.get("original_text") or r["text"] for r in records]
    if _exclusive_wording(current["content"], retired, originals):
        return False
    if _exclusive_wording(current["subject"], retired, originals):
        current["subject"] = "Memory subject"
    if current["slot"] and _exclusive_wording(current["slot"], retired, originals):
        current["slot"] = None
    for source_id in source_ids:
        for field in ("subject", "slot", "content"):
            value = supports.get(source_id, {}).get(field)
            if value and _exclusive_wording(value, retired, originals):
                db.execute("UPDATE memory_source_support SET " + field + "=NULL WHERE memory_id=? AND source_id=?",
                           (mid, source_id))
    confidence = max((supports.get(s, {}).get("confidence", 0) for s in source_ids), default=0)
    importance = max((supports.get(s, {}).get("importance", 0) for s in source_ids), default=0)
    observed = max((supports.get(s, {}).get("observed_at", 0) for s in source_ids), default=0)
    observed = max(observed, max((r["observed_at"] for r in records), default=0))
    db.execute("UPDATE memories SET subject=?,slot=?,content=?,confidence=?,importance=?,observed_at=?,updated_at=?,generation=? WHERE id=?",
               (current["subject"], current["slot"], current["content"], confidence, importance, observed, store.now(), generation, mid))
    if current["content"] != row["content"]:
        db.execute("UPDATE memories SET model=NULL,dimension=NULL,vector=NULL,vector_blob=NULL WHERE id=?", (mid,))
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='memory_fts'").fetchone():
            db.execute("DELETE FROM memory_fts WHERE rowid=?", (row["fact_rowid"],))
            db.execute("INSERT INTO memory_fts(rowid,content) VALUES(?,?)", (row["fact_rowid"], current["content"]))
    row = current

    # Claims, dates, episode labels and affect snapshots can contain wording or
    # anchors contributed exclusively by the removed source. Rebuild them.
    db.execute("DELETE FROM memory_time WHERE memory_id=?", (mid,))
    db.execute("DELETE FROM memory_claims WHERE memory_id=?", (mid,))
    db.execute("DELETE FROM episode_facts WHERE memory_id=?", (mid,))
    candidates, periods, statuses = [], [], set()
    for record in records:
        support = supports.get(record["source_id"], {})
        quote = support.get("claim_text") or row["content"]
        if quote.casefold() not in record["text"].casefold():
            # An old multi-source write may have copied one source's quote onto
            # every link. Do not retain that unsupported wording on a survivor.
            quote = row["content"] if row["content"].casefold() in record["text"].casefold() else None
            db.execute("UPDATE memory_source_support SET claim_text='' WHERE memory_id=? AND source_id=?",
                       (mid, record["source_id"]))
        if quote is None:
            continue
        candidates.append((record, quote))
        period = TemporalMemory.derive(quote, [record], support.get("time_zone"))
        if period:
            periods.append(period)
        statuses.add(_event_status(quote))
    selected = min(candidates, key=lambda x: (bool(x[0].get("time_unknown")), x[0]["observed_at"], x[0]["source_id"])) if candidates else None
    period = None
    if periods:
        intervals = {(p["eventStart"], p["eventEnd"]) for p in periods if p["eventStart"] and p["eventEnd"]}
        if len(intervals) > 1:
            period = {"text": periods[0]["text"], "precision": "conflict", "eventStart": None, "eventEnd": None}
        else:
            period = next((p for p in periods if p["eventStart"] and p["eventEnd"]), periods[0])
    status = next(iter(statuses)) if len(statuses) == 1 else None
    if selected and (period or status):
        period = period or {"text": "", "precision": "unknown", "eventStart": None, "eventEnd": None}
        db.execute("INSERT INTO memory_time VALUES(?,?,?,?,?,?,?)", (mid, period["text"], period["precision"],
                   period["eventStart"], period["eventEnd"], status, selected[0]["observed_at"]))
    if selected:
        signature = ConflictResolver.signature(selected[1], row["slot"])
        if signature:
            db.execute("INSERT INTO memory_claims(memory_id,predicate,value,time_context,claim_text) VALUES(?,?,?,?,?)",
                       (mid, signature[0] or "text", signature[1], period["eventStart"] if period else None, selected[1]))
    from core.memory.primitives import fact_key as _fact_key, norm as _norm
    norm = _fact_key(row["content"])
    value = _norm(row["content"].split(":", 1)[-1] if ":" in row["content"] else row["content"])
    if row["kind"] in ("event", "commitment") and period and period["eventStart"]:
        identity = "\x1fdate:" + period["eventStart"] + ":" + period["eventEnd"]
        norm += identity
        value += identity
    # Distinct events can converge after their date evidence is removed.
    # Keep independent IDs without retaining an obsolete date in the key.
    collision = db.execute("SELECT 1 FROM memories WHERE account=? AND chat=? AND perspective=? AND subject_id=? "
                           "AND kind=? AND norm_content=? AND active=1 AND id<>?",
                           (row["account"], row["chat"], row["perspective"], row["subject_id"], row["kind"], norm, mid)).fetchone()
    if collision and row["active"]:
        norm += "\x1fmemory:" + mid
    db.execute("UPDATE memories SET norm_content=?,value_norm=? WHERE id=?", (norm, value, mid))
    db.execute("UPDATE sources SET norm_content=? WHERE memory_id=?", (norm, mid))

    db.execute("DELETE FROM memory_emotion_events WHERE memory_id=? AND source_id NOT IN (" +
               ",".join("?" for _ in source_ids) + ")", (mid, *source_ids))
    db.execute("DELETE FROM memory_emotions WHERE memory_id=?", (mid,))
    event = db.execute("SELECT * FROM memory_emotion_events WHERE memory_id=? ORDER BY observed_at DESC,source_id DESC LIMIT 1", (mid,)).fetchone()
    if event:
        columns = ["memory_id", "label", "valence", "arousal", "dominance", "intensity", "confidence",
                   "evidence_text", "source_id", "observed_at", "is_current"]
        db.execute("INSERT INTO memory_emotions(" + ",".join(columns) + ") VALUES(" + ",".join("?" for _ in columns) + ")",
                   tuple(event[col] for col in columns))
    return True
