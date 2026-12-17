"""Explicit source revocation. Caller authentication belongs to the existing host.

This module stores only canonical IDs in the existing revocation table. It does
not infer deletion from buffer eviction, create ACLs, or retain message text.
"""
from __future__ import annotations

import json
import sqlite3

from core.contracts.wire import canonical_hex

def _id(value):
    return canonical_hex(value, fold=True)


def source_status(store, body):
    account, chat = store._scope(body)
    values = body.get("sourceIds")
    subject = _id(body.get("subjectId")) if values else None
    if not isinstance(values, list) or not 0 <= len(values) <= 20:
        raise ValueError("sourceIds must contain 0..20 canonical IDs")
    sources = list(dict.fromkeys(_id(value) for value in values))
    with store._lock:
        generation = store._generation(account, chat)
        revoked = [source for source in sources if source_is_revoked(store,account,chat,subject,source)]
        store._db.commit()
    return {"ok": True, "generation": generation, "revokedSourceIds": revoked}


def _table(db, name):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def _invalidate(store, account, chat, mids):
    """Erase disposable indexes atomically; refuse an incomplete erasure."""
    from core.memory.MemoryOrganization import invalidate_derived
    db = store._db
    db.execute("SAVEPOINT source_revoke_indexes")
    try:
        result = invalidate_derived(db, account, chat, mids)
        db.execute("RELEASE source_revoke_indexes")
        return result.get("degraded", False)
    except (sqlite3.DatabaseError, ValueError, TypeError, KeyError):
        db.execute("ROLLBACK TO source_revoke_indexes")
        db.execute("RELEASE source_revoke_indexes")
    # A later review/cluster failure rolled back cognitive invalidation too.
    # Retry it independently before deleting donors cascades away their links.
    from core.memory.CognitiveSupport import invalidate as invalidate_cognitive
    db.execute("SAVEPOINT source_revoke_cognitive_fallback")
    try:
        invalidate_cognitive(db, account, chat, mids)
        db.execute("RELEASE source_revoke_cognitive_fallback")
    except sqlite3.DatabaseError:
        db.execute("ROLLBACK TO source_revoke_cognitive_fallback")
        db.execute("RELEASE source_revoke_cognitive_fallback")
        raise
    # Incompatible optional indexes are discarded for this scope if their scope
    # columns are still usable. No schema repair, DDL, or cross-scope purge here.
    for name in ("memory_reviews", "memory_clusters"):
        db.execute("SAVEPOINT source_revoke_index_fallback")
        try:
            if _table(db, name):
                db.execute("DELETE FROM " + name + " WHERE account=? AND chat=?", (account, chat))
            db.execute("RELEASE source_revoke_index_fallback")
        except sqlite3.DatabaseError:
            db.execute("ROLLBACK TO source_revoke_index_fallback")
            db.execute("RELEASE source_revoke_index_fallback")
            raise
    return True


def _revoke_scoped(store, account, chat, subject, source, expected, transaction=True):
    db = store._db
    with store._lock:
        try:
            if transaction:db.execute("BEGIN IMMEDIATE")
            generation = store._generation(account, chat)
            old = db.execute(
                "SELECT 1 FROM source_record_tombstones WHERE account=? AND chat=? AND subject_id=? AND source_id=?",
                (account, chat, subject, source)).fetchone()
            # A legacy fact/subject forget can leave this source tombstoned while
            # a sibling fact still references it. Only our completed explicit
            # event proves the full single-message cascade already happened.
            explicit = False
            if old:
                for row in db.execute("SELECT details FROM audit_events WHERE account=? AND chat=? AND event='source_revoked'", (account, chat)):
                    try:
                        details = json.loads(row[0])
                    except (ValueError, TypeError):
                        continue
                    if isinstance(details, dict) and details.get('sourceId') == source and details.get('subjectId') == subject:
                        explicit = True
                        break
            if old and explicit:
                if transaction:db.commit()
                return {"ok": True, "sourceRevoked": True, "alreadyRevoked": True,
                        "generation": generation, "forgotten": 0, "memoryIds": []}
            if expected != generation:
                if transaction:db.rollback()
                return {"ok": False, "stale": True, "generation": generation,
                        "sourceRevoked": False, "forgotten": 0, "memoryIds": []}
            generation += 1
            db.execute("UPDATE scopes SET generation=? WHERE account=? AND chat=?", (generation, account, chat))
            at = store.now()
            # Fence first, including messages with typed evidence but no copied
            # excerpt or fact. The entire mutation is one SQLite transaction.
            db.execute("INSERT OR IGNORE INTO source_record_tombstones VALUES(?,?,?,?,?,?)",
                       (account, chat, subject, source, at, generation))
            rows = db.execute(
                "SELECT DISTINCT m.*,m.rowid AS fact_rowid FROM memories m JOIN sources s ON s.memory_id=m.id "
                "WHERE m.account=? AND m.chat=? AND m.subject_id=? AND s.account=m.account "
                "AND s.chat=m.chat AND s.subject_id=m.subject_id AND lower(s.source_id)=?",
                (account, chat, subject, source)).fetchall()
            mids = [row["id"] for row in rows]
            degraded = _invalidate(store, account, chat, mids)
            # A raw revocation unlinks one source in every view. Independent
            # support survives and is reassessed without the revoked scores,
            # quotes, dates, affect tags or derived interpretations.
            db.execute("DELETE FROM sources WHERE account=? AND chat=? AND subject_id=? AND lower(source_id)=?",
                       (account, chat, subject, source))
            retired = db.execute("SELECT COALESCE(original_text,text) FROM source_records WHERE account=? AND chat=? AND subject_id=? AND lower(source_id)=?",
                                 (account, chat, subject, source)).fetchall()
            from core.memory.SourceReevaluation import reevaluate
            deleted, reevaluated = [], []
            for row in rows:
                mid = row["id"]
                if reevaluate(store, row, generation, [r[0] for r in retired]):
                    reevaluated.append(mid)
                    continue
                deleted.append(mid)
                db.execute("INSERT INTO tombstones VALUES(?,?,?,?,?,?)", (account, chat, subject, mid, at, generation))
                db.execute("DELETE FROM sources WHERE memory_id=?", (mid,))
                db.execute("UPDATE memories SET supersedes=NULL WHERE supersedes=? AND account=? AND chat=?", (mid, account, chat))
                db.execute("DELETE FROM memories WHERE id=?", (mid,))
            if _table(db, "memory_fts"):
                db.execute("SAVEPOINT source_revoke_fts")
                try:
                    # Also scrub orphan index rows left by an older/disabled
                    # index during perspective-local forget, before revocation.
                    db.execute("DELETE FROM memory_fts WHERE rowid NOT IN (SELECT rowid FROM memories)")
                    db.execute("RELEASE source_revoke_fts")
                except sqlite3.DatabaseError:
                    db.execute("ROLLBACK TO source_revoke_fts")
                    db.execute("RELEASE source_revoke_fts")
                    # A disabled index still retains text. Discard a broken
                    # optional index transactionally rather than leaving it.
                    db.execute("DROP TABLE memory_fts")
                    degraded = True
                    store._has_fts = False
            db.execute("DELETE FROM source_records WHERE account=? AND chat=? AND subject_id=? AND lower(source_id)=?",
                       (account, chat, subject, source))
            db.execute("DELETE FROM episodes WHERE account=? AND chat=? AND NOT EXISTS (SELECT 1 FROM episode_facts ef WHERE ef.episode_id=episodes.id)", (account, chat))
            for view in db.execute("SELECT DISTINCT perspective FROM memories WHERE account=? AND chat=? AND subject_id=?", (account,chat,subject)).fetchall():
                store._refresh_claim_states(account,chat,subject,view[0])
            db.execute("DELETE FROM requests WHERE account=? AND chat=?", (account, chat))
            if _table(db,"perspective_requests"):
                db.execute("DELETE FROM perspective_requests WHERE account=? AND chat=?", (account,chat))
            if _table(db, "memory_write_jobs"):
                db.execute("UPDATE memory_write_jobs SET status='cancelled',payload=NULL,worker_id=NULL,lease_token=NULL,lease_until=NULL WHERE account=? AND chat=? AND generation<? AND status IN ('pending','processing','retry_wait')",
                           (account, chat, generation))
            from core.memory.GrowthMemory import has_schema, sync_in_transaction
            if has_schema(db):
                db.execute("UPDATE growth_events SET revoked=1 WHERE account=? AND chat=? AND subject_id=? AND event_id IN (SELECT event_id FROM growth_refs WHERE lower(source_id)=?)",
                           (account, chat, subject, source))
            result = sync_in_transaction(store, account, chat, [subject])
            db.execute("INSERT INTO audit_events(account,chat,memory_id,event,at,details) VALUES(?,?,?,?,?,?)",
                       (account, chat, None, "source_revoked", at,
                        json.dumps({"subjectId": subject, "sourceId": source, "generation": generation, "forgotten": len(deleted)}, separators=(",", ":"))))
            if transaction:db.commit()
            store._vector_cache.clear()
            return {"ok": True, "sourceRevoked": True, "alreadyRevoked": False,
                    "generation": generation, "forgotten": len(deleted), "memoryIds": deleted,
                    "reevaluatedMemoryIds": reevaluated,
                    "derivedDegraded": degraded or result.get("degraded", False)}
        except Exception:
            if transaction:db.rollback()
            raise

def source_is_revoked(store, account, chat, subject, source):
    from core.memory.IdentityConstitution import physical_account
    physical=physical_account(store,account,chat)
    return bool(store._db.execute("SELECT 1 FROM source_record_tombstones WHERE account IN (?,?) AND chat=? AND subject_id=? AND lower(source_id)=?",(account,physical,chat,subject,source.lower())).fetchone())

def revoke_source(store, body):
    account,chat=store._scope(body)
    subject,source=_id(body.get("subjectId")),_id(body.get("sourceId"))
    expected=body.get("expectedGeneration")
    if type(expected) is not int or expected<0:raise ValueError("expectedGeneration required")
    from core.memory.IdentityConstitution import physical_account, installed
    db=store._db
    with store._lock:
        db.execute("BEGIN IMMEDIATE")
        try:
            current=store._generation(account,chat)
            physical=physical_account(store,account,chat)
            targets=[physical]
            if installed(db):
                targets += [r[0] for r in db.execute("SELECT namespace FROM identity_instances WHERE account=? AND chat=?",(physical,chat))]
            targets=list(dict.fromkeys([*targets,account]))
            # A repeated completed request can safely return current state even
            # with the original generation; generic/legacy tombstones cannot.
            complete=all(db.execute("SELECT 1 FROM audit_events WHERE account=? AND chat=? AND event='source_revoked' AND json_valid(details) AND json_extract(details,'$.subjectId')=? AND json_extract(details,'$.sourceId')=?",(target,chat,subject,source)).fetchone() for target in targets)
            if expected!=current and not complete:
                db.rollback();return {"ok":False,"stale":True,"generation":current,"sourceRevoked":False,"forgotten":0,"memoryIds":[]}
            results=[_revoke_scoped(store,target,chat,subject,source,store._generation(target,chat),False) for target in targets]
            result={"ok":True,"sourceRevoked":True,"alreadyRevoked":all(x["alreadyRevoked"] for x in results),
                    "generation":store._generation(account,chat),"forgotten":sum(x["forgotten"] for x in results),
                    "memoryIds":[mid for x in results for mid in x["memoryIds"]],
                    "reevaluatedMemoryIds":[mid for x in results for mid in x.get("reevaluatedMemoryIds",[])],
                    "derivedDegraded":any(x.get("derivedDegraded",False) for x in results)}
            db.commit();return result
        except Exception:db.rollback();raise
