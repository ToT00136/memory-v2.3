"""Read-only, bounded projection of an existing MemoryStore database.

This path never constructs MemoryStore: its constructor creates directories and
migrates schemas, and several ordinary read APIs refresh derived state.  Here a
separate SQLite connection reads one snapshot using SELECT statements. Without
WAL/shared-memory sidecars, immutable mode prevents SQLite from creating them.
With either sidecar present, mode=ro includes committed WAL changes. If that
connection cannot start reading, immutable mode exposes a labelled offline
snapshot of the main database file, which can omit uncheckpointed WAL.
Growth is the latest *stored* derived state, never refreshed by this exporter.
Channel membership is a projection of durable rows; runtime activity, fading,
and response selection only exist in WorkingMemory and are unavailable here.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from core.memory.GrowthMemory import has_schema as has_growth_schema

MAX_FACTS = 256
MAX_SOURCES = 512
MAX_GROWTH = 256
MAX_SCOPES = 64
ALLOWED_PERSPECTIVES = {"self", "user", "third-person", "hypothetical"}


class MemoryGraphUnavailable(Exception):
    """The existing database cannot supply its canonical memory tables."""


def _iso(value):
    if value is None:
        return None
    return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _scope(row):
    return {"accountScope": row["account"], "chatKey": row["chat"], "subjectId": row["subject_id"]}


def _identity(row):
    return row["account"], row["chat"], row["subject_id"]


def _columns(db, table):
    # Table names passed here are fixed module constants, never request input.
    return {r["name"] for r in db.execute("PRAGMA table_info(" + table + ")")}


def _open_snapshot(target, *, immutable=False):
    uri = target.as_uri() + "?mode=ro" + ("&immutable=1" if immutable else "")
    db = sqlite3.connect(uri, uri=True, timeout=2)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        # WAL shared-memory access can fail at the first query, after connect
        # succeeds. Probe here so later schema/data errors never trigger a retry.
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return db, tables
    except Exception:
        db.close()
        raise


def export_memory_graph(db_path, *, perspective="self"):
    """Return JSON-ready rows without creating, upgrading or editing a store.

    db_path must name an existing file, rather than a SQLite URI or :memory:.
    Missing optional tables produce availability flags instead of migrations.
    Missing/incompatible canonical tables raise MemoryGraphUnavailable.
    Without WAL/shared-memory sidecars, immutable mode avoids creating files.
    A failed read-only open/initial query permits an offline immutable snapshot.
    """
    if perspective not in ALLOWED_PERSPECTIVES:
        raise ValueError("invalid perspective")
    target = Path(db_path).resolve()
    if not target.is_file():
        raise MemoryGraphUnavailable("memory_database_unavailable")
    has_sidecars = any(Path(str(target) + suffix).exists() for suffix in ("-wal", "-shm"))
    try:
        offline = False
        try:
            db, tables = _open_snapshot(target, immutable=not has_sidecars)
        except sqlite3.Error:
            if not has_sidecars:
                raise
            # A WAL database may need to create -shm even with mode=ro. Only
            # retry startup failures: immutable ignores WAL and must be labelled.
            db, tables = _open_snapshot(target, immutable=True)
            offline = True
        try:
            data = _export_snapshot(db, tables, perspective=perspective)
            if offline:
                data["snapshot"] = {"offline": True, "reason": "read_only_open_or_query_failed"}
            return data
        finally:
            db.close()
    except (sqlite3.Error, OverflowError, ValueError) as error:
        raise MemoryGraphUnavailable("memory_database_unavailable") from error


def _export_snapshot(db, tables, *, perspective="self"):
    if not {"memories", "sources"}.issubset(tables):
        raise MemoryGraphUnavailable("memory_schema_unavailable")
    warnings = []
    history = perspective == "third-person"
    max_facts, max_sources, max_scopes = (5000, 5000, 256) if history else (MAX_FACTS, MAX_SOURCES, MAX_SCOPES)
    has_perspective = "perspective" in _columns(db, "memories")
    scope_filter = "m.perspective=? AND " if has_perspective else ("" if perspective == "self" else "0 AND ")
    total_facts = db.execute(
        "SELECT count(*) FROM memories m WHERE " + scope_filter +
        "EXISTS (SELECT 1 FROM sources s WHERE s.memory_id=m.id AND s.account=m.account AND s.chat=m.chat AND s.subject_id=m.subject_id)",
        (perspective,) if has_perspective else ()).fetchone()[0]
    rows = db.execute(
        "SELECT m.id,m.account,m.chat,m.subject_id,m.subject,m.kind,m.content,m.slot,"
        "m.importance,m.confidence,m.observed_at,m.created_at,m.updated_at,m.active,m.supersedes," +
        ("m.perspective " if has_perspective else "'self' AS perspective ") +
        "FROM memories m WHERE " + scope_filter + "EXISTS (SELECT 1 FROM sources s WHERE s.memory_id=m.id "
        "AND s.account=m.account AND s.chat=m.chat AND s.subject_id=m.subject_id) "
        "ORDER BY m.active DESC,m.updated_at DESC,m.id LIMIT ?",
        (perspective, max_facts + 1) if has_perspective else (max_facts + 1,)
    ).fetchall()
    if len(rows) > max_facts:
        warnings.append("facts_truncated")
    scopes = set()
    facts = []
    for row in rows[:max_facts]:
        identity = _identity(row)
        if identity not in scopes and len(scopes) >= max_scopes:
            if "scopes_truncated" not in warnings:
                warnings.append("scopes_truncated")
            continue
        scopes.add(identity)
        facts.append({
            **_scope(row), "perspective": row["perspective"], "id": row["id"], "subject": row["subject"],
            "kind": row["kind"], "content": row["content"], "slot": row["slot"],
            "confidence": row["confidence"], "importance": row["importance"],
            "observedAt": _iso(row["observed_at"]), "createdAt": _iso(row["created_at"]),
            "updatedAt": _iso(row["updated_at"]),
            "status": "current" if row["active"] else "superseded",
            "archived": False, "hasEvidence": False, "sourceIds": [],
            "topicKey": None, "eventStart": None, "eventEnd": None,
            "supersedes": row["supersedes"], "supersededBy": None,
        })
    by_id = {row["id"]: row for row in facts}
    sources = []
    if facts:
        marks = ",".join("?" for _ in facts)
        ids = tuple(by_id)
        links = db.execute("SELECT DISTINCT s.* FROM sources s JOIN memories m ON m.id=s.memory_id "
                           "AND m.account=s.account AND m.chat=s.chat AND m.subject_id=s.subject_id "
                           "WHERE s.memory_id IN (" + marks + ") ORDER BY s.source_id", ids).fetchall()
        for row in links:
            fact = by_id[row["memory_id"]]
            if row["source_id"] not in fact["sourceIds"]:
                fact["sourceIds"].append(row["source_id"])
        if "source_records" in tables:
            columns = _columns(db, "source_records")
            optional = ",".join(("sr." + name if name in columns else default) + " AS " + name
                                for name, default in (("role", "'unknown'"), ("time_unknown", "0"),
                                                      ("source_start", "0"), ("source_length", "NULL"),
                                                      ("truncated", "0")))
            evidence = db.execute(
                "SELECT DISTINCT sr.account,sr.chat,sr.subject_id,sr.source_id,sr.text,sr.observed_at," + optional +
                " FROM source_records sr JOIN sources s ON s.account=sr.account AND s.chat=sr.chat "
                "AND s.subject_id=sr.subject_id AND s.source_id=sr.source_id "
                "JOIN memories m ON m.id=s.memory_id AND m.account=s.account AND m.chat=s.chat AND m.subject_id=s.subject_id "
                "WHERE s.memory_id IN (" + marks + ") ORDER BY sr.account,sr.chat,sr.subject_id,sr.source_id LIMIT ?",
                (*ids, max_sources + 1)).fetchall()
            if len(evidence) > max_sources:
                warnings.append("sources_truncated")
            for row in evidence[:max_sources]:
                memory_ids = sorted({link["memory_id"] for link in links
                                     if _identity(link) == _identity(row) and link["source_id"] == row["source_id"]})
                for mid in memory_ids:
                    by_id[mid]["hasEvidence"] = True
                sources.append({**_scope(row), "sourceId": row["source_id"], "text": row["text"],
                                "role": row["role"] or "unknown", "observedAt": _iso(row["observed_at"]),
                                "timeUnknown": bool(row["time_unknown"]), "sourceStart": row["source_start"],
                                "sourceLength": row["source_length"], "truncated": bool(row["truncated"]),
                                "memoryIds": memory_ids})
        for table, query in (
            ("memory_archives", "SELECT memory_id FROM memory_archives WHERE memory_id IN (" + marks + ")"),
            ("memory_time", "SELECT memory_id,event_start,event_end FROM memory_time WHERE memory_id IN (" + marks + ")"),
            ("memory_supersessions", "SELECT older_id,newer_id FROM memory_supersessions WHERE older_id IN (" + marks + ") ORDER BY newer_id"),
        ):
            if table not in tables:
                continue
            for row in db.execute(query, ids):
                if table == "memory_archives":
                    by_id[row["memory_id"]]["archived"] = True
                elif table == "memory_time":
                    by_id[row["memory_id"]].update(eventStart=row["event_start"], eventEnd=row["event_end"])
                else:
                    by_id[row["older_id"]]["supersededBy"] = row["newer_id"]
        if {"episodes", "episode_facts"}.issubset(tables):
            for row in db.execute("SELECT ef.memory_id,e.topic_key FROM episodes e JOIN episode_facts ef ON ef.episode_id=e.id "
                                  "JOIN memories m ON m.id=ef.memory_id AND m.account=e.account AND m.chat=e.chat AND m.subject_id=e.subject_id "
                                  "WHERE ef.memory_id IN (" + marks + ") ORDER BY e.updated_at,e.id", ids):
                by_id[row["memory_id"]]["topicKey"] = row["topic_key"]

    growth_available = has_growth_schema(db)
    growth = []
    if growth_available and perspective == "self":
        heads = db.execute("SELECT v.* FROM growth_versions v WHERE v.version=(SELECT MAX(n.version) "
                           "FROM growth_versions n WHERE n.claim_id=v.claim_id) "
                           "ORDER BY v.updated_at DESC,v.claim_id LIMIT ?", (MAX_GROWTH + 1,)).fetchall()
        if len(heads) > MAX_GROWTH:
            warnings.append("growth_truncated")
        for row in heads[:MAX_GROWTH]:
            identity = _identity(row)
            if identity not in scopes and len(scopes) >= max_scopes:
                if "scopes_truncated" not in warnings:
                    warnings.append("scopes_truncated")
                continue
            scopes.add(identity)
            refs = db.execute("SELECT DISTINCT r.memory_id,r.source_id FROM growth_edges ed "
                              "JOIN growth_events e ON e.event_id=ed.event_id JOIN growth_refs r ON r.event_id=e.event_id "
                              "WHERE ed.claim_id=? AND ed.version=? AND e.account=? AND e.chat=? AND e.subject_id=?",
                              (row["claim_id"], row["version"], *identity)).fetchall()
            growth.append({**_scope(row), "id": row["claim_id"], "version": row["version"],
                           "family": row["family"], "predicate": row["predicate"], "state": row["state"],
                           "score": row["score"], "contextKey": row["context_key"], "logicalId": row["logical_id"],
                           "updatedAt": _iso(row["updated_at"]), "derived": True,
                           "memoryIds": sorted({r["memory_id"] for r in refs if r["memory_id"] in by_id
                                                and (by_id[r["memory_id"]]["accountScope"], by_id[r["memory_id"]]["chatKey"],
                                                     by_id[r["memory_id"]]["subjectId"]) == identity}),
                           "sourceIds": sorted({r["source_id"] for r in refs if r["source_id"]})})

    affect_ids = set()
    if facts and "memory_emotions" in tables:
        affect_ids = {r[0] for r in db.execute("SELECT memory_id FROM memory_emotions WHERE is_current=1 AND memory_id IN (" + marks + ")", ids)}
    channels = []
    for identity in sorted(scopes):
        live = [f for f in facts if (f["accountScope"], f["chatKey"], f["subjectId"]) == identity
                and f["status"] == "current" and not f["archived"]]
        for channel in ("fact", "gist", "affect"):
            members = [f["id"] for f in live if channel == "fact" or
                       channel == "gist" and f["topicKey"] or channel == "affect" and f["id"] in affect_ids]
            channels.append({"accountScope": identity[0], "chatKey": identity[1], "subjectId": identity[2],
                             "channel": channel, "memoryIds": members, "derived": True,
                             "mode": "derived_membership"})
    scope_labels = []
    history_sessions = []
    if history:
        aliases = db.execute("PRAGMA database_list").fetchone()
        memory_file = Path(aliases[2]) if aliases and aliases[2] else None
        history_file = memory_file.parent / "ai-dialogue-history.sqlite3" if memory_file else None
        if history_file and history_file.is_file():
            lookup = sqlite3.connect(history_file.as_uri() + "?mode=ro", uri=True, timeout=2)
            try:
                lookup.execute("PRAGMA query_only=ON")
                if lookup.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone():
                    wanted = {(f["accountScope"], f["chatKey"]) for f in facts}
                    labels = {}
                    memory_counts = {}
                    for fact in facts:
                        key = (fact["accountScope"], fact["chatKey"])
                        memory_counts[key] = memory_counts.get(key, 0) + 1
                    for entry in lookup.execute("SELECT s.account_scope,s.chat_key,s.platform,s.workspace,s.title,COUNT(r.id) "
                                                "FROM sessions s JOIN records r ON r.session_key=s.session_key "
                                                "WHERE s.empty=0 GROUP BY s.session_key"):
                        a,c,platform,workspace,title,record_count = entry
                        label = {"accountScope":a,"chatKey":c,"accountLabel":f"历史导入 · {platform}",
                            "chatLabel":title or workspace or c,"workspace":workspace or "",
                            "nativeMemoryCount":memory_counts.get((a,c),0),"recordCount":record_count}
                        history_sessions.append(label)
                        if (a,c) in wanted:
                            labels[(a,c)] = label
                    seen = set()
                    for f in facts:
                        key = (f["accountScope"], f["chatKey"], f["subjectId"])
                        if key in seen: continue
                        seen.add(key)
                        label = labels.get(key[:2])
                        if label:
                            scope_labels.append({"accountScope":key[0],"chatKey":key[1],"subjectId":key[2],**label,"subjectLabel":f["subject"]})
            except sqlite3.Error:
                warnings.append("history_scope_labels_unavailable")
            finally:
                lookup.close()
    return {"format": "memory-graph-live", "version": 1, "readOnly": True,
            "perspective": perspective, "totalFacts": total_facts, "exportedFacts": len(facts),
            "scopeLabels": scope_labels, "historySessions": history_sessions,
            "snapshotAt": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "facts": facts, "sources": sources, "growth": growth, "channels": channels,
            "availability": {"growth": growth_available, "channels": "derived_membership", "channelActivity": False},
            "warnings": warnings,
            "channelExplanation": "Membership derived from stored facts, episode topics and current emotion tags; runtime activity, fading and selection are unavailable."}
