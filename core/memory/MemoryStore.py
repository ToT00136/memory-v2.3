"""Scoped, durable fact memory store. Standard-library only; embeddings are optional."""
from __future__ import annotations

import json
import copy
import hashlib
import secrets
import math
import os
import re
import sqlite3
import struct
import threading
import time
import unicodedata
import uuid
from pathlib import Path
from datetime import datetime, timezone
from core.memory.MemoryOrganization import initialize_schema, invalidate_derived
from core.memory.MemoryDedup import fact_key as _fact_key
from core.memory.VectorIndex import cosine_normalized
from core.memory.TemporalMemory import TemporalMemory
from core.memory.EpisodeMemory import EpisodeMemory
from core.memory.ConflictResolver import ConflictResolver
from core.memory.EmotionMemory import initialize_emotion_schema, validate_emotion_tag
from core.memory.RecallDiagnostics import record as observe_recall
from core.memory.CognitiveSupport import normalize_perspective, recall_sources, recall_sources_batch
from core.memory.SourceTracing import normalize_source_id
from core.memory.IdentityConstitution import read_guard
from core.memory.StoreFileLock import StoreFileLock
from core.memory.MemoryRecall import recall_from_store
from core.memory.MemoryWrite import remember_in_store
from core.memory.ports import ReadPort, WritePort, WriteLimits
from core.memory.StorageScope import PARTITION as CHAT_RE  # compatibility import name, not a channel grammar

# Logical store schema generation advertised by health(); kept in sync with PRAGMA user_version.
SCHEMA_VERSION = 8

# Compatibility names for old import facades; engines import primitives directly.
from core.memory.primitives import (
    SCOPE_RE, KINDS, PROFILE_SLOTS, LEGACY_CONTENT_MIN, LEGACY_CONTENT_MAX,
    norm as _norm, json_text as _json, contains_sensitive as _contains_sensitive,
    human_when as _human_when, memory_type as _memory_type,
    literal_polarity_mismatch as _literal_polarity_mismatch,
    scope_subjects as _scope_subjects,
)


class MemoryStore:
    # Existing read-only facades deliberately bypass __init__.
    contract = None
    scope_resolver = None
    kinds = KINDS
    content_min = LEGACY_CONTENT_MIN
    content_max = LEGACY_CONTENT_MAX
    source_record_max = 1200
    source_record_budget = 8000

    def __init__(self, db_path, embedder=None, half_life_days=14, now=None, semantic_threshold=0.55, trusted_identity=None, trusted_execution=None, inertia=None, gestalt=None, reflection=None, reflection_backend=None, *, contract=None, scope_resolver=None):
        self.contract = contract
        self.scope_resolver = scope_resolver
        self.kinds = KINDS if contract is None else contract.kinds
        self.content_min = LEGACY_CONTENT_MIN if contract is None else contract.content_min
        self.content_max = 240 if contract is None else contract.content_max
        self.source_record_max = 1200 if contract is None else contract.source_record_max
        self.source_record_budget = 8000 if contract is None else contract.source_record_budget
        self.trusted_execution = trusted_execution
        self.trusted_identity = trusted_identity
        # Trusted host configuration only; request bodies cannot select a vendor
        # or widen disclosure. No backend is imported or called at construction.
        self.reflection_config = copy.deepcopy(reflection)
        self.reflection_backend = reflection_backend
        self.db_path = str(db_path)
        self.embedder = embedder
        self.half_life_days = float(half_life_days)
        self.now = now or (lambda: int(time.time() * 1000))
        self.semantic_threshold = float(semantic_threshold)
        if self.half_life_days <= 0:
            raise ValueError("half_life_days must be positive")
        if not 0 <= self.semantic_threshold <= 1:
            raise ValueError("semantic_threshold must be in [0,1]")
        if self.db_path != ":memory:":Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._vector_cache = {}
        self._db = sqlite3.connect(self.db_path, timeout=15, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        # PRAGMA journal_mode can fail immediately despite busy_timeout, and
        # check-then-ALTER migrations must not race another initializing process.
        try:
            with StoreFileLock(None if self.db_path == ':memory:' else Path(self.db_path).resolve().parent, directory=True):
                self._db.execute("PRAGMA journal_mode=WAL")
                self._db.execute("PRAGMA synchronous=NORMAL")
                self._db.execute("PRAGMA foreign_keys=ON")
                self._init_schema()
                from core.memory.ReflectionMemory import initialize_schema as initialize_reflections
                initialize_reflections(self._db)
            self.inertia=None;self.gestalt=None
            for name,config in (('inertia',inertia),('gestalt',gestalt)):
                if config is not None and (not isinstance(config,dict) or type(config.get('enabled',False)) is not bool):raise ValueError('invalid cognitive settings')
                if isinstance(config,dict) and config.get('enabled') is True:
                    if name=='inertia':
                        from core.memory.MemoryInertia import MemoryInertia
                        self.inertia=MemoryInertia(self,config)
                    else:
                        from core.memory.MemoryGestalt import MemoryGestalt
                        self.gestalt=MemoryGestalt(self,config)
        except BaseException:
            # Extension validation/schema setup can fail after SQLite opens too.
            self._db.close()
            raise


    def _init_schema(self):
        self._db.executescript("""
        CREATE TABLE IF NOT EXISTS scopes(account TEXT NOT NULL, chat TEXT NOT NULL,
          generation INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(account,chat));
        CREATE TABLE IF NOT EXISTS memories(id TEXT PRIMARY KEY, account TEXT NOT NULL, chat TEXT NOT NULL,
          subject_id TEXT NOT NULL, subject TEXT NOT NULL, kind TEXT NOT NULL, content TEXT NOT NULL,
          norm_content TEXT NOT NULL, slot TEXT, value_norm TEXT NOT NULL, importance REAL NOT NULL,
          confidence REAL NOT NULL, observed_at INTEGER NOT NULL, created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1, supersedes TEXT,
          generation INTEGER NOT NULL, model TEXT, dimension INTEGER, vector TEXT, vector_blob BLOB);
        CREATE INDEX IF NOT EXISTS memories_scope ON memories(account,chat,active,subject_id);
        CREATE INDEX IF NOT EXISTS memories_slot ON memories(account,chat,subject_id,kind,slot,active);
        CREATE UNIQUE INDEX IF NOT EXISTS memories_active_fact ON memories(account,chat,subject_id,kind,norm_content) WHERE active=1;
        CREATE TABLE IF NOT EXISTS memory_supersessions(newer_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
          older_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE, PRIMARY KEY(newer_id,older_id),
          CHECK(newer_id<>older_id));
        CREATE INDEX IF NOT EXISTS memory_supersessions_older ON memory_supersessions(older_id,newer_id);
        CREATE TABLE IF NOT EXISTS sources(account TEXT NOT NULL, chat TEXT NOT NULL, source_id TEXT NOT NULL,
          subject_id TEXT NOT NULL, kind TEXT NOT NULL, norm_content TEXT NOT NULL, memory_id TEXT NOT NULL,
          PRIMARY KEY(account,chat,source_id,subject_id,kind,norm_content),
          FOREIGN KEY(memory_id) REFERENCES memories(id));
        -- Exact, bounded user excerpts are kept once per source, not copied to facts.
        -- A V3 migration has source IDs but no source text; never fabricate/backfill evidence.
        CREATE TABLE IF NOT EXISTS source_records(account TEXT NOT NULL, chat TEXT NOT NULL,
          subject_id TEXT NOT NULL, source_id TEXT NOT NULL, text TEXT NOT NULL,
          observed_at INTEGER NOT NULL, created_at INTEGER NOT NULL, truncated INTEGER NOT NULL DEFAULT 0,
          source_length INTEGER, source_start INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY(account,chat,subject_id,source_id));
        CREATE INDEX IF NOT EXISTS source_records_scope ON source_records(account,chat,subject_id,source_id);
        -- Source links belong to memories; only explicit raw-message revocation
        -- may erase or tombstone the shared immutable source record.
        -- Retain only IDs after revocation, so replayed batches cannot resurrect forgotten excerpts.
        CREATE TABLE IF NOT EXISTS source_record_tombstones(account TEXT NOT NULL,chat TEXT NOT NULL,
          subject_id TEXT NOT NULL,source_id TEXT NOT NULL,revoked_at INTEGER NOT NULL,generation INTEGER NOT NULL,
          PRIMARY KEY(account,chat,subject_id,source_id));
        CREATE TABLE IF NOT EXISTS requests(account TEXT NOT NULL, chat TEXT NOT NULL, request_id TEXT NOT NULL,
          response TEXT NOT NULL, PRIMARY KEY(account,chat,request_id));
        CREATE TABLE IF NOT EXISTS tombstones(account TEXT NOT NULL, chat TEXT NOT NULL, subject_id TEXT,
          memory_id TEXT, forgotten_at INTEGER NOT NULL, generation INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS audit_events(id INTEGER PRIMARY KEY, account TEXT NOT NULL, chat TEXT NOT NULL,
          memory_id TEXT, event TEXT NOT NULL, at INTEGER NOT NULL, details TEXT);
        """)
        self._init_perspective_schema()
        self._db.execute('CREATE INDEX IF NOT EXISTS sources_memory_scope ON sources(memory_id,account,chat,subject_id,source_id)')
        self._db.execute('CREATE INDEX IF NOT EXISTS source_tombstone_lookup ON source_record_tombstones(account,chat,subject_id,lower(source_id))')
        self._db.execute('CREATE INDEX IF NOT EXISTS perspective_tombstone_lookup ON perspective_source_tombstones(account,chat,perspective,subject_id,lower(source_id))')
        initialize_emotion_schema(self._db)
        if "vector_blob" not in {r[1] for r in self._db.execute("PRAGMA table_info(memories)")}:
            self._db.execute("ALTER TABLE memories ADD COLUMN vector_blob BLOB")
        try:
            self._db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(content, tokenize='trigram')")
            # Older stores can contain facts predating FTS, or have individual
            # index rows missing. Keep the canonical SQLite rowid mapping and
            # include historical facts for includeSuperseded recall as well.
            if self._db.execute("SELECT 1 FROM memories m WHERE NOT EXISTS (SELECT 1 FROM memory_fts f WHERE f.rowid=m.rowid) LIMIT 1").fetchone():
                self._db.execute("INSERT INTO memory_fts(rowid,content) SELECT m.rowid,m.content FROM memories m WHERE NOT EXISTS (SELECT 1 FROM memory_fts f WHERE f.rowid=m.rowid)")
            self._has_fts = True
        except sqlite3.OperationalError:
            self._has_fts = False
        cols={r[1] for r in self._db.execute("PRAGMA table_info(source_records)")}
        if "time_unknown" not in cols: self._db.execute("ALTER TABLE source_records ADD COLUMN time_unknown INTEGER NOT NULL DEFAULT 0")
        if "role" not in cols: self._db.execute("ALTER TABLE source_records ADD COLUMN role TEXT NOT NULL DEFAULT 'unknown'")
        if "original_text" not in cols: self._db.execute("ALTER TABLE source_records ADD COLUMN original_text TEXT")
        if "source_length" not in cols: self._db.execute("ALTER TABLE source_records ADD COLUMN source_length INTEGER")
        if "source_start" not in cols: self._db.execute("ALTER TABLE source_records ADD COLUMN source_start INTEGER NOT NULL DEFAULT 0")
        if "anchor_date" not in cols: self._db.execute("ALTER TABLE source_records ADD COLUMN anchor_date TEXT")
        self._db.executescript("""
        CREATE TABLE IF NOT EXISTS memory_time(memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,time_text TEXT NOT NULL,precision TEXT NOT NULL,event_start TEXT,event_end TEXT,event_status TEXT,observed_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS memory_claims(memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,predicate TEXT NOT NULL,value TEXT NOT NULL,time_context TEXT,claim_state TEXT NOT NULL DEFAULT 'current',conflict_ids TEXT NOT NULL DEFAULT '[]');
        CREATE TABLE IF NOT EXISTS episodes(id TEXT PRIMARY KEY,account TEXT NOT NULL,chat TEXT NOT NULL,subject_id TEXT NOT NULL,topic_key TEXT NOT NULL,created_at INTEGER NOT NULL,updated_at INTEGER NOT NULL,generation INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS episode_facts(episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,position INTEGER NOT NULL,PRIMARY KEY(episode_id,memory_id));
        """)
        initialize_schema(self._db)
        if "claim_text" not in {r[1] for r in self._db.execute("PRAGMA table_info(memory_claims)")}:self._db.execute("ALTER TABLE memory_claims ADD COLUMN claim_text TEXT")
        # Preserve the historical single-edge column while migrating it into the
        # complete correction relation used for lineage/history/forget operations.
        missing_edges = ("SELECT m.id,m.supersedes FROM memories m WHERE m.supersedes IS NOT NULL AND m.id<>m.supersedes "
                         "AND NOT EXISTS(SELECT 1 FROM memory_supersessions s WHERE s.newer_id=m.id AND s.older_id=m.supersedes)")
        if self._db.execute(missing_edges + " LIMIT 1").fetchone():
            self._db.execute("INSERT OR IGNORE INTO memory_supersessions(newer_id,older_id) " + missing_edges)
        # Older writes kept hash casing in links but lowercased excerpts. Repair
        # that representation without deleting links. Ambiguous historical
        # aliases need explicit repair.
        canonical_source = "length(source_id)=64 AND source_id NOT GLOB '*[^0-9a-fA-F]*'"
        if self._db.execute("SELECT 1 FROM sources WHERE " + canonical_source +
                            " AND source_id<>lower(source_id) LIMIT 1").fetchone():
            collision = self._db.execute(
                "SELECT 1 FROM sources WHERE " + canonical_source +
                " GROUP BY account,chat,subject_id,kind,norm_content,memory_id,lower(source_id) HAVING count(*)>1 LIMIT 1").fetchone()
            if collision:
                self._db.rollback()
                self._db.close()
                raise ValueError("ambiguous sourceId case aliases in sources; explicit repair required")
            self._db.execute("UPDATE sources SET source_id=lower(source_id) WHERE " + canonical_source +
                             " AND source_id<>lower(source_id)")
        # Historical event-date repairs are an explicit maintenance operation.
        # Opening a store must not rewrite dates or derived claim context.
        # Record user_version only after every migration above succeeded, and
        # only ever upgrade it. A newer on-disk schema is never downgraded:
        # the store opens, leaves user_version untouched and health() reports
        # the mismatch so an operator can upgrade the code instead.
        current_uv = int(self._db.execute("PRAGMA user_version").fetchone()[0] or 0)
        self._schema_version_at_open = current_uv
        if current_uv < SCHEMA_VERSION:
            self._db.execute(f"PRAGMA user_version={int(SCHEMA_VERSION)}")
        self._db.commit()

    def _begin_schema_migration(self, timeout=15):
        """Wait for a writer before reading migration state, within one deadline."""
        self._begin_immediate_with_retry(timeout=timeout, operation='memory schema migration')

    def _begin_immediate_with_retry(self, timeout=60, *, operation='memory write'):
        """Retry writer admission only; never replay a transaction or encoding."""
        db = self._db
        if db.in_transaction:
            raise sqlite3.OperationalError(operation + ' requires an idle store transaction')
        previous_timeout = db.execute('PRAGMA busy_timeout').fetchone()[0]
        deadline = time.monotonic() + timeout
        try:
            while True:
                remaining = max(0, deadline - time.monotonic())
                # Short SQLite waits allow retrying BUSY/LOCKED without exceeding
                # the overall deadline (or inheriting a read snapshot to upgrade).
                db.execute('PRAGMA busy_timeout=' + str(min(100, int(remaining * 1000))))
                try:
                    db.execute('BEGIN IMMEDIATE')
                    return
                except sqlite3.OperationalError as error:
                    code = getattr(error, 'sqlite_errorcode', 0) & 0xff
                    if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                        raise
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise sqlite3.OperationalError(operation + ' busy: timed out waiting for SQLite writer') from error
                    time.sleep(min(.02, remaining))
        finally:
            db.execute('PRAGMA busy_timeout=' + str(previous_timeout))

    def _init_perspective_schema(self):
        """Migrate once atomically; ordinary opens never rebuild current objects."""
        db = self._db
        indexes = {
            'memories_active_fact': 'CREATE UNIQUE INDEX memories_active_fact ON memories(account,chat,perspective,subject_id,kind,norm_content) WHERE active=1',
            'memories_perspective_scope': 'CREATE INDEX memories_perspective_scope ON memories(account,chat,perspective,active,subject_id)',
        }
        tables = {
            'perspective_requests': (
                'CREATE TABLE perspective_requests(account TEXT NOT NULL,chat TEXT NOT NULL,perspective TEXT NOT NULL'
                ',request_id TEXT NOT NULL,response TEXT NOT NULL,PRIMARY KEY(account,chat,perspective,request_id))'
            ),
            'perspective_source_tombstones': (
                'CREATE TABLE perspective_source_tombstones(account TEXT NOT NULL,chat TEXT NOT NULL,perspective TEXT'
                ' NOT NULL,subject_id TEXT NOT NULL,source_id TEXT NOT NULL,PRIMARY KEY(account,chat,perspective,subj'
                'ect_id,source_id))'
            ),
            'perspective_memory_tombstones': (
                'CREATE TABLE perspective_memory_tombstones(account TEXT NOT NULL,chat TEXT NOT NULL,perspective TEXT'
                ' NOT NULL,subject_id TEXT NOT NULL,kind TEXT NOT NULL,norm_digest TEXT NOT NULL,source_id TEXT NOT N'
                'ULL,PRIMARY KEY(account,chat,perspective,subject_id,kind,norm_digest,source_id))'
            ),
            'memory_source_support': (
                'CREATE TABLE memory_source_support(memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE'
                ',source_id TEXT NOT NULL,importance REAL NOT NULL,confidence REAL NOT NULL,observed_at INTEGER NOT N'
                'ULL,claim_text TEXT NOT NULL,time_zone TEXT,subject TEXT,slot TEXT,content TEXT,PRIMARY KEY(memory_i'
                'd,source_id))'
            ),
        }

        def normalized(sql):
            return re.sub(r'\s+', '', (sql or '').casefold().replace('if not exists', ''))

        def matches(name, sql):
            row = db.execute('SELECT sql FROM sqlite_master WHERE name=?', (name,)).fetchone()
            return row is not None and normalized(row[0]) == normalized(sql)

        def exists(kind, name):
            return db.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?', (kind, name)).fetchone() is not None

        def source_pk():
            return [r[1] for r in sorted(db.execute('PRAGMA table_info(sources)'), key=lambda r:r[5]) if r[5]]

        def support_columns():
            return {row[1] for row in db.execute('PRAGMA table_info(memory_source_support)')}

        def current():
            return ('perspective' in {r[1] for r in db.execute('PRAGMA table_info(memories)')}
                    and 'memory_id' in source_pk()
                    and all(matches(name, sql) for name, sql in indexes.items())
                    and not exists('trigger', 'revoke_source_record_after_source_delete')
                    and all(exists('table', name) for name in tables)
                    and {'subject', 'slot', 'content'} <= support_columns())

        if current():
            return
        self._begin_schema_migration()
        try:
            # Another initializer may have finished while BEGIN IMMEDIATE waited.
            if current():
                db.commit()
                return
            if 'perspective' not in {r[1] for r in db.execute('PRAGMA table_info(memories)')}:
                db.execute("ALTER TABLE memories ADD COLUMN perspective TEXT NOT NULL DEFAULT 'self'")
            for name, sql in indexes.items():
                if not matches(name, sql):
                    if exists('index', name):
                        db.execute('DROP INDEX ' + name)
                    db.execute(sql)
            # Unlinking a memory must never revoke an immutable source shared by
            # another interpretation. Only explicit raw-message revocation may.
            if exists('trigger', 'revoke_source_record_after_source_delete'):
                db.execute('DROP TRIGGER revoke_source_record_after_source_delete')
            # Immutable originals may support separate memories in several views.
            if 'memory_id' not in source_pk():
                db.execute('ALTER TABLE sources RENAME TO sources_legacy_perspectives')
                db.execute((
                    'CREATE TABLE sources(account TEXT NOT NULL,chat TEXT NOT NULL,source_id TEXT NOT NULL,subject_id TEX'
                    'T NOT NULL,kind TEXT NOT NULL,norm_content TEXT NOT NULL,memory_id TEXT NOT NULL REFERENCES memories'
                    '(id),PRIMARY KEY(account,chat,source_id,subject_id,kind,norm_content,memory_id))'
                ))
                db.execute('INSERT INTO sources SELECT * FROM sources_legacy_perspectives')
                db.execute('DROP TABLE sources_legacy_perspectives')
            for name, sql in tables.items():
                if not exists('table', name):
                    db.execute(sql)
            support_cols = support_columns()
            for column in ('subject', 'slot', 'content'):
                if column not in support_cols:
                    # Aggregate canonical metadata cannot be attributed to
                    # surviving individual sources on an older database.
                    db.execute('ALTER TABLE memory_source_support ADD COLUMN ' + column + ' TEXT')
            db.commit()
        except BaseException:
            db.rollback()
            raise

    @staticmethod
    def _perspective(body):
        return normalize_perspective(body.get('perspective', 'self'))

    def _request_receipt(self, account, chat, request_id, perspective):
        if perspective == 'self':
            return self._db.execute('SELECT response FROM requests WHERE account=? AND chat=? AND request_id=?', (account,chat,request_id)).fetchone()
        return self._db.execute('SELECT response FROM perspective_requests WHERE account=? AND chat=? AND perspective=? AND request_id=?', (account,chat,perspective,request_id)).fetchone()

    def repair_unknown_event_dates(self, *, apply=False):
        """Report historical fallback-date repairs; mutate only with apply=True."""
        from core.memory.EventDateRepair import repair_unknown_event_dates
        with self._lock:
            return repair_unknown_event_dates(self._db, apply=apply)

    def dry_run_event_date_repairs(self):
        """List proposed historical date changes without applying them."""
        return self.repair_unknown_event_dates()

    def _repair_unknown_event_dates(self, *, dry_run=True):
        """Compatibility entry point; historical callers now default to dry-run."""
        if type(dry_run) is not bool:
            raise ValueError("dry_run must be a boolean")
        return self.repair_unknown_event_dates(apply=not dry_run)

    def _cited_records(self, account, chat, sid, sources, incoming):
        """Read immutable stored provenance before considering new excerpts."""
        records = []
        for source in sources:
            key = (sid.lower(), normalize_source_id(source, allow_legacy=True))
            persisted = self._db.execute(
                "SELECT * FROM source_records WHERE account=? AND chat=? AND subject_id=? AND source_id=?",
                (account, chat, *key)).fetchone()
            record = dict(persisted) if persisted is not None else incoming.get(key)
            if record is not None:
                records.append(record)
        return records

    def _scope(self, body):
        self._perspective(body)
        account, chat = body.get("accountScope"), body.get("chatKey")
        if self.scope_resolver is not None:
            return self.scope_resolver(account, chat)
        from core.memory.StorageScope import storage_scope
        account, chat = storage_scope(account, chat)
        from core.memory.IdentityConstitution import resolve_account
        # remember calls this before its write transaction. Identity metadata
        # must still serialize with other users of this shared connection.
        with self._lock:
            return resolve_account(self, account.lower(), chat), chat

    def _generation(self, account, chat):
        self._db.execute("INSERT OR IGNORE INTO scopes(account,chat) VALUES(?,?)", (account, chat))
        from core.memory.IdentityConstitution import physical_account
        physical=physical_account(self,account,chat)
        if physical!=account:
            floor=self._db.execute("SELECT generation FROM scopes WHERE account=? AND chat=?",(physical,chat)).fetchone()
            if floor:self._db.execute("UPDATE scopes SET generation=MAX(generation,?) WHERE account=? AND chat=?",(floor[0],account,chat))
        return self._db.execute("SELECT generation FROM scopes WHERE account=? AND chat=?", (account, chat)).fetchone()[0]

    def _assert_no_supersession_cycle(self, newer_id, older_id):
        """Reject an edge that would make the scoped correction graph cyclic."""
        if newer_id == older_id:
            raise ValueError("supersession cannot reference the same memory")
        cycle = self._db.execute(
            "WITH RECURSIVE reach(id) AS ("
            " SELECT older_id FROM memory_supersessions WHERE newer_id=?"
            " UNION SELECT ms.older_id FROM memory_supersessions ms JOIN reach r ON ms.newer_id=r.id"
            ") SELECT 1 FROM reach WHERE id=? LIMIT 1", (older_id,newer_id)).fetchone()
        if cycle:
            raise ValueError("supersession would create a correction cycle")

    def context_state(self, body):
        """Fast scope/generation fence for skipped retrieval; does not embed the query."""
        account, chat = self._scope(body)
        perspective = self._perspective(body)
        subjects = _scope_subjects(body)
        with self._lock:
            generation = self._generation(account, chat)
            self._db.commit()
        return {"ok": True, "generation": generation, "items": [], "subjectIds": subjects or []}

    @read_guard
    def revalidate(self, body):
        """Cheap exact-ID validity fence after reranking; never invokes the embedder."""
        account, chat = self._scope(body)
        perspective = self._perspective(body)
        subjects = _scope_subjects(body)
        memory_ids = body.get("memoryIds", [])
        expected = body.get("expectedGeneration")
        include_archived = body.get("includeArchived", False)
        include_superseded = body.get("includeSuperseded", False)
        if not isinstance(memory_ids, list) or len(memory_ids) > 12 or any(not isinstance(x, str) or not 1 <= len(x) <= 128 for x in memory_ids):
            raise ValueError("memoryIds must contain at most 12 IDs")
        if type(expected) is not int or expected < 0:
            raise ValueError("expectedGeneration is required")
        if type(include_archived) is not bool or type(include_superseded) is not bool:
            raise ValueError("history flags must be booleans")
        with self._lock:
            generation = self._generation(account, chat)
            if generation != expected:
                self._db.commit()
                observe_recall('validation','stale',inputCount=len(memory_ids),outputCount=0,validationRejected=True,reason='generation_mismatch')
                return {"ok": True, "stale": True, "generation": generation, "items": []}
            if not memory_ids:
                self._db.commit()
                observe_recall('validation','completed',inputCount=0,outputCount=0,droppedCount=0,validationRejected=False)
                return {"ok": True, "stale": False, "generation": generation, "items": []}
            sql = (
                'SELECT m.id,m.account,m.chat,m.perspective,m.subject_id,m.subject,m.kind,m.content,m.slot,m.importan'
                'ce,m.confidence,m.observed_at,m.created_at,m.updated_at,m.active,m.supersedes FROM memories m WHERE '
                'm.account=? AND m.chat=? AND m.perspective=? AND m.id IN ('
            ) + ",".join("?" for _ in memory_ids) + ")"
            args = [account, chat, perspective, *memory_ids]
            # Revoked last-source links leave historical rows, not usable facts.
            sql += " AND EXISTS (SELECT 1 FROM sources s WHERE s.memory_id=m.id AND s.account=m.account AND s.chat=m.chat AND s.subject_id=m.subject_id)"
            if subjects is not None:
                if not subjects:
                    self._db.commit()
                    observe_recall('validation','completed',inputCount=len(memory_ids),outputCount=0,droppedCount=len(memory_ids),validationRejected=bool(memory_ids),reason='empty_subject_filter')
                    return {"ok": True, "stale": False, "generation": generation, "items": []}
                sql += " AND m.subject_id IN (" + ",".join("?" for _ in subjects) + ")"
                args.extend(s.lower() for s in subjects)
            if not include_superseded:
                sql += " AND m.active=1"
            if not include_archived:
                sql += " AND NOT EXISTS (SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id)"
            rows = self._db.execute(sql, args).fetchall()
            rows = [row for row in rows if recall_sources(self,account,chat,row['id'],row['subject_id'],perspective)]
            self._db.commit()
            by_id = {r["id"]: r for r in rows}
            items = []
            for mid in memory_ids:
                row = by_id.get(mid)
                if row is not None:
                    items.append(self._memory_metadata(row, account, chat))
        observe_recall('validation','completed',inputCount=len(memory_ids),outputCount=len(items),droppedCount=len(memory_ids)-len(items),validationRejected=len(items)<len(memory_ids))
        return {"ok": True, "stale": False, "generation": generation, "items": items}

    @read_guard
    def working_set(self, body):
        """Fetch a bounded active same-subject slot set for write-time arbitration."""
        if body.get("coverageMode") is not None:
            if body["coverageMode"] != "resident_profile_v1":
                raise ValueError("unsupported coverage mode")
            return self._resident_profile_view(body)
        account, chat = self._scope(body)
        perspective = self._perspective(body)
        subjects = _scope_subjects(body, required=True, limit=32)
        selectors = body.get("selectors")
        expected, limit = body.get("expectedGeneration"), body.get("limit", 24)
        if not isinstance(selectors, list) or not 1 <= len(selectors) <= 12:
            raise ValueError("selectors must contain 1..12 entries")
        if type(expected) is not int or expected < 0:
            raise ValueError("expectedGeneration is required")
        if type(limit) is not int or not 1 <= limit <= 24:
            raise ValueError("limit must be 1..24")
        allowed, prepared = set(subjects), []
        for selector in selectors:
            if not isinstance(selector, dict):
                raise ValueError("selector must be an object")
            sid, kind, slot = selector.get("subjectId"), selector.get("kind"), selector.get("slot")
            if not isinstance(sid, str) or not SCOPE_RE.fullmatch(sid) or sid.lower() not in allowed:
                raise ValueError("selector subjectId must belong to subjectIds")
            if kind not in self.kinds:
                raise ValueError("invalid selector kind")
            if slot is not None and (not isinstance(slot, str) or not slot.strip() or len(slot) > 120):
                raise ValueError("selector slot must be null or bounded non-empty text")
            prepared.append((sid.lower(), kind, slot.strip() if isinstance(slot, str) else None))
        with self._lock:
            generation = self._generation(account, chat)
            if generation != expected:
                self._db.commit()
                return {"ok": True, "stale": True, "generation": generation, "items": []}
            rows_by_id = {}
            for sid, preferred_kind, slot in prepared:
                sql = ("SELECT m.id,m.account,m.chat,m.perspective,m.subject_id,m.subject,m.kind,m.content,m.slot,m.importance,"
                       "m.confidence,m.observed_at,m.created_at,m.updated_at,m.active,m.supersedes "
                       "FROM memories m WHERE m.account=? AND m.chat=? AND m.perspective=? AND m.subject_id=? AND m.active=1 "
                       "AND NOT EXISTS (SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id)")
                args = [account, chat, perspective, sid]
                if slot is not None:
                    sql += " AND m.slot=?"
                    args.append(slot)
                sql += " ORDER BY CASE WHEN m.kind=? THEN 0 ELSE 1 END,m.updated_at DESC,m.id LIMIT ?"
                args += [preferred_kind, limit]
                for row in self._db.execute(sql, args):
                    if recall_sources(self,account,chat,row['id'],row['subject_id'],perspective):
                        rows_by_id[row["id"]] = row
            self._db.commit()
            rows = sorted(rows_by_id.values(), key=lambda r:(r["updated_at"],r["id"]), reverse=True)[:limit]
            items = []
            for row in rows:
                info = self._memory_metadata(row, account, chat)
                items.append({**info,"score":0.0,"when":_human_when(row["observed_at"],self.now()),
                              "ageDays":max(0,self.now()-row["observed_at"])/86400000})
        return {"ok":True,"stale":False,"generation":generation,"items":items}

    def _resident_profile_view(self, body):
        """Fresh read proof, never a cached token or a new write generation."""
        if self._perspective(body) != "self":
            raise ValueError("resident profile coverage supports only self perspective")
        from core.memory.ResidentSourceProof import CONTRACT, PROFILE_SLOTS, audit_profile_scope
        account, chat = self._scope(body)
        perspective = self._perspective(body)
        subjects = _scope_subjects(body, required=True, limit=1)
        expected, need = body.get("expectedGeneration"), body.get("needKey")
        groups = PROFILE_SLOTS
        if type(expected) is not int or expected < 0 or not isinstance(need, str) or need not in groups:
            raise ValueError("invalid resident coverage request")
        sid = subjects[0]
        binding = hashlib.sha256(json.dumps(["resident_profile_v1", account, chat, subjects, need], ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        with self._lock:
            epoch = getattr(self, "_resident_epoch", None)
            if epoch is None:
                epoch = self._resident_epoch = secrets.token_hex(32)
            coverage = {"version": 1, "basis": "authoritative_slot_snapshot", "needKey": need,
                        "scopeBinding": binding, "storeEpoch": epoch, "revision": None,
                        "complete": False, "cardinality": None, "truncated": False, "reason": "unavailable",
                        "sourceContract": CONTRACT, "snapshotOnly": True,
                        "proofScope": "bounded_literal_active_records"}
            result = {"ok": True, "stale": None, "generation": None, "items": [],
                      "budgetExhausted": False, "coverage": coverage}
            if self._db.in_transaction:
                coverage["reason"] = "transaction_busy"
                result["ok"] = False
                return result
            begun = False
            try:
                external_before = self._db.execute("PRAGMA data_version").fetchone()[0]
                local_before = self._db.total_changes
                self._db.execute("BEGIN")
                begun = True
                # Recheck identity in the same SQLite snapshot as the proof.
                # _generation synchronizes a floor by writing; this read path must not.
                from core.memory.IdentityConstitution import guard as identity_guard, physical_account
                identity_guard(self, account, chat, "read", body)
                from core.memory.ResidentIdentity import capture,bindings,confirm
                identity_snapshot=capture(self,body,account)
                physical = identity_snapshot['physical']
                generation_rows = self._db.execute("SELECT generation FROM scopes WHERE chat=? AND account IN (?,?)", (chat, account, physical)).fetchall()
                generation = max((row[0] for row in generation_rows), default=0)
                result.update(generation=generation, stale=False)
                if generation != expected:
                    result["stale"] = True
                    coverage["reason"] = "generation_mismatch"
                else:
                    active = "m.perspective='self' AND m.account=? AND m.chat=? AND m.subject_id=? AND m.active=1 AND NOT EXISTS(SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id)"
                    scope = (account, chat, sid)
                    slots = groups[need]
                    rows = self._db.execute("SELECT m.* FROM memories m WHERE " + active + " AND lower(trim(m.slot)) IN (" + ",".join("?" for _ in slots) + ") ORDER BY m.id LIMIT 2", (*scope, *slots)).fetchall()
                    # Audit every active record/source, including nonselected rows.
                    audit = audit_profile_scope(self._db, account, chat, sid, revocation_accounts=(account, physical))
                    proof=bindings(self,identity_snapshot,subjects,audit).get(need)
                    if proof:
                        coverage.update(physicalScopeBinding=proof['physicalScopeBinding'],identityBinding=proof['identityBinding'],admission=proof)
                    if not audit["ok"]:
                        coverage.update(reason=audit["reason"], truncated=audit["budget"])
                        result["budgetExhausted"] = audit["budget"]
                    elif len(rows) > 1:
                        coverage.update(truncated=True, reason="capacity_exceeded")
                        result["budgetExhausted"] = True
                    elif not rows:
                        coverage.update(complete=True, cardinality=0, reason="empty")
                    else:
                        row = rows[0]
                        coverage["cardinality"] = 1
                        info = self._memory_metadata(row, account, chat)
                        # Some clear canonical profiles have no decomposed claim row.
                        # Use the existing fact-state contract plus actual source evidence.
                        valid = (row["kind"] in {"fact", "preference", "relation"} and info["status"] == "current" and info["claimState"] == "current" and not info["conflictIds"] and info["hasEvidence"] and not info["archived"] and not info.get("emotion") and 4 <= len(info["content"]) <= 240)
                        record_proof = audit["records"][row["id"]]
                        sources = record_proof["sources"]
                        valid = valid and audit["claims"][need] == {record_proof["claim"]}
                        if valid:
                            material = {"scope": binding, "epoch": epoch, "generation": generation, "fact": info,
                                        "sources": [dict(source) for source in sources], "sourceContract": CONTRACT,
                                        "classifiedScope": sorted((key, value["claim"]) for key, value in audit["records"].items())}
                            coverage.update(complete=True, reason="fresh_unique", revision=hashlib.sha256(_json(material).encode()).hexdigest())
                            result["items"] = [info]
                        elif coverage["reason"] == "unavailable":
                            coverage["reason"] = "unsafe_record"
                if capture(self,body,account)!=identity_snapshot:raise __import__('core.memory.IdentityConstitution',fromlist=['IdentityDenied']).IdentityDenied('identity_changed_during_read')
                self._db.commit()
                begun = False
                confirm(self,body,identity_snapshot)
                external_after = self._db.execute("PRAGMA data_version").fetchone()[0]
                if external_after != external_before or self._db.total_changes != local_before:
                    result.update(stale=True, items=[])
                    coverage.update(complete=False, revision=None, reason="concurrent_change")
                return result
            except (sqlite3.DatabaseError, ValueError, TypeError, KeyError) as error:
                if begun:
                    self._db.rollback()
                from core.memory.IdentityConstitution import IdentityDenied
                if isinstance(error, IdentityDenied):
                    raise
                result.update(ok=False, items=[])
                coverage.update(complete=False, revision=None, reason="unavailable")
                return result

    @read_guard
    def evidence(self, body):
        """Return bounded exact source excerpts linked to selected facts in this scope."""
        account, chat = self._scope(body)
        perspective = self._perspective(body)
        subjects = _scope_subjects(body, required=True, limit=32)
        memory_ids = body.get("memoryIds")
        expected = body.get("expectedGeneration")
        include_superseded = body.get("includeSuperseded", False)
        include_archived = body.get("includeArchived", False)
        include_original = body.get("includeOriginal", False)
        if type(include_original) is not bool: raise ValueError("includeOriginal must be boolean")
        limit, max_chars = body.get("limit", 2), body.get("maxChars", 800)
        if not isinstance(memory_ids, list) or not 1 <= len(memory_ids) <= 12 or any(not isinstance(x,str) or not 1 <= len(x) <= 128 for x in memory_ids):
            raise ValueError("memoryIds must contain 1..12 IDs")
        if type(expected) is not int or expected < 0:
            raise ValueError("expectedGeneration is required")
        if type(include_superseded) is not bool or type(include_archived) is not bool:
            raise ValueError("history flags must be booleans")
        if type(limit) is not int or not 0 <= limit <= 8:
            raise ValueError("limit must be 0..8")
        if type(max_chars) is not int or not 0 <= max_chars <= 4000:
            raise ValueError("maxChars must be 0..4000")
        with self._lock:
            generation = self._generation(account, chat)
            if generation != expected:
                self._db.commit()
                return {"ok": True, "stale": True, "generation": generation, "items": []}
            if limit == 0 or max_chars == 0:
                self._db.commit()
                return {"ok": True, "stale": False, "generation": generation, "items": []}
            marks_subjects = ",".join("?" for _ in subjects)
            marks_ids = ",".join("?" for _ in memory_ids)
            status = ("(m.active=1 OR EXISTS (SELECT 1 FROM memory_supersessions ms JOIN memories newer ON newer.id=ms.newer_id WHERE ms.older_id=m.id AND newer.account=m.account AND newer.chat=m.chat AND newer.subject_id=m.subject_id))" if include_superseded else "m.active=1")
            archive = "" if include_archived else " AND NOT EXISTS (SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id)"
            sql = ("SELECT sr.time_unknown,sr.role,sr.original_text,sr.subject_id,sr.source_id,sr.text,sr.observed_at,sr.truncated,sr.source_length,sr.source_start,GROUP_CONCAT(DISTINCT m.id) AS memory_ids "
                   "FROM source_records sr JOIN sources s ON s.account=sr.account AND s.chat=sr.chat "
                   "AND s.subject_id=sr.subject_id AND s.source_id=sr.source_id "
                   "JOIN memories m ON m.id=s.memory_id AND m.account=s.account AND m.chat=s.chat "
                   "WHERE m.perspective=? AND sr.account=? AND sr.chat=? AND sr.subject_id IN (" + marks_subjects + ") "
                   "AND m.id IN (" + marks_ids + ") AND " + status + archive + " "
                   "GROUP BY sr.account,sr.chat,sr.subject_id,sr.source_id,sr.text,sr.observed_at,sr.truncated,sr.source_length,sr.source_start "
                   "ORDER BY sr.observed_at DESC,sr.created_at ASC,sr.source_id LIMIT ?")
            rows = self._db.execute(sql, (perspective,account,chat,*subjects,*memory_ids,limit)).fetchall()
            self._db.commit()
        items, used = [], 0
        for row in rows:
            remaining = max_chars-used
            if remaining <= 0:
                break
            text = row["text"][:remaining]
            if not text:
                continue
            items.append({"sourceId":row["source_id"],"subjectId":row["subject_id"],"text":text,
                          **({"timeUnknown":True} if row["time_unknown"] else {}),
                          "role":row["role"],"hasOriginal":row["original_text"] is not None,
                          **({"originalText":row["original_text"]} if include_original else {}),
                          "observedAt":row["observed_at"],
                          "truncated":bool(row["truncated"]) or len(text)<len(row["text"]),
                          "sourceLength":row["source_length"],"sourceStart":row["source_start"],
                          "memoryIds":sorted(set((row["memory_ids"] or "").split(",")))})
            used += len(text)
        return {"ok":True,"stale":False,"generation":generation,"items":items}

    @read_guard
    def emotion_history(self, body):
        """Return scoped emotion history only for explicitly selected memory IDs."""
        account,chat=self._scope(body)
        perspective=self._perspective(body)
        subjects=_scope_subjects(body,required=True,limit=32)
        memory_ids=body.get("memoryIds")
        expected=body.get("expectedGeneration")
        limit=body.get("limit",4)
        include_evidence=body.get("includeEvidence",False)
        if not isinstance(memory_ids,list) or not 1<=len(memory_ids)<=8 or any(not isinstance(x,str) or not 1<=len(x)<=128 for x in memory_ids):
            raise ValueError("memoryIds must contain 1..8 IDs")
        if type(expected) is not int or expected<0: raise ValueError("expectedGeneration is required")
        if type(limit) is not int or not 1<=limit<=8: raise ValueError("emotion history limit must be 1..8")
        if type(include_evidence) is not bool: raise ValueError("includeEvidence must be boolean")
        with self._lock:
            generation=self._generation(account,chat)
            if generation!=expected:
                self._db.commit()
                return {"ok":True,"stale":True,"generation":generation,"items":[]}
            sql=("SELECT m.id AS memory_id,m.subject_id,e.source_id,e.label,e.valence,e.arousal,e.dominance,"
                 "e.intensity,e.confidence,e.evidence_text,e.observed_at,e.is_current FROM memory_emotion_events e "
                 "JOIN memories m ON m.id=e.memory_id WHERE m.perspective=? AND m.account=? AND m.chat=? AND m.subject_id IN ("+
                 ",".join("?" for _ in subjects)+") AND m.id IN ("+",".join("?" for _ in memory_ids)+") "
                 "ORDER BY m.id,e.observed_at DESC,e.source_id DESC")
            rows=self._db.execute(sql,(perspective,account,chat,*subjects,*memory_ids)).fetchall()
            self._db.commit()
        grouped={};counts={}
        for row in rows:
            mid=row["memory_id"]
            if counts.get(mid,0)>=limit: continue
            event={"label":row["label"],"valence":row["valence"],"arousal":row["arousal"],
                   "dominance":row["dominance"],"intensity":row["intensity"],
                   "confidence":row["confidence"],"observedAt":row["observed_at"],"current":bool(row["is_current"])}
            if include_evidence:
                event.update(sourceId=row["source_id"],evidenceText=row["evidence_text"])
            grouped.setdefault((mid,row["subject_id"]),[]).append(event)
            counts[mid]=counts.get(mid,0)+1
        items=[{"memoryId":mid,"subjectId":sid,"emotions":events}
               for (mid,sid),events in grouped.items()]
        return {"ok":True,"stale":False,"generation":generation,"items":items}

    def _source_references(self, row, account, chat, *, refs=None):
        """Stable scoped references, never infer source time/role from a merged fact."""
        perspective=row['perspective'] if 'perspective' in row.keys() else 'self'
        if refs is None:
            refs=recall_sources(self,account,chat,row['id'],row['subject_id'],perspective)
        return [{"sourceId":ref['source_id'],"subjectId":row["subject_id"],
                 "role":(ref['record'] or {}).get('role') or "unknown",
                 "observedAt":(ref['record'] or {}).get('observed_at'),
                 **({"timeUnknown":True} if (ref['record'] or {}).get('time_unknown') else {}),
                 "hasOriginal":(ref['record'] or {}).get('original_text') is not None} for ref in refs]

    def _memory_metadata(self, row, account, chat):
        perspective=row['perspective'] if 'perspective' in row.keys() else 'self'
        refs=recall_sources(self,account,chat,row['id'],row['subject_id'],perspective)
        has_evidence=any(ref['record'] is not None for ref in refs)
        primary = _memory_type(row["kind"],row["slot"])
        views = [primary] + (["record"] if has_evidence and primary!="record" else [])
        child = None
        if not bool(row["active"]):
            child = self._db.execute(
                "SELECT m.id FROM memories m LEFT JOIN memory_supersessions ms ON ms.newer_id=m.id "
                "WHERE m.account=? AND m.chat=? AND m.subject_id=? AND (ms.older_id=? OR m.supersedes=?) "
                "ORDER BY m.active DESC,m.updated_at DESC,m.id LIMIT 1",
                (account,chat,row["subject_id"],row["id"],row["id"])).fetchone()
        archived = self._db.execute("SELECT 1 FROM memory_archives WHERE memory_id=? LIMIT 1",(row["id"],)).fetchone() is not None
        claim=self._db.execute("SELECT claim_state,conflict_ids FROM memory_claims WHERE memory_id=?",(row["id"],)).fetchone()
        temporal=self._db.execute("SELECT time_text,precision,event_start,event_end,event_status,observed_at FROM memory_time WHERE memory_id=?",(row["id"],)).fetchone()
        extra={"claimState":claim["claim_state"],"conflictIds":json.loads(claim["conflict_ids"])} if claim and bool(row["active"]) else {"claimState":"current","conflictIds":[]}
        if temporal: extra["temporal"]={
            'text': temporal['time_text'],
            'precision': temporal['precision'],
            'eventStart': temporal['event_start'],
            'eventEnd': temporal['event_end'],
            'status': temporal['event_status'],
            'observedAt': temporal['observed_at'],
        }
        topic=self._db.execute((
            'SELECT e.topic_key FROM episodes e JOIN episode_facts ef ON ef.episode_id=e.id WHERE ef.memory_id=? '
            'AND e.account=? AND e.chat=? AND e.subject_id=? ORDER BY e.updated_at DESC LIMIT 1'
        ),(row["id"],account,chat,row["subject_id"])).fetchone()
        if topic: extra["topicKey"]=topic[0]
        emotion=self._db.execute("SELECT label,valence,arousal,dominance,intensity,confidence,observed_at,is_current FROM memory_emotions WHERE memory_id=?",(row["id"],)).fetchone()
        if emotion:
            extra["emotion"]={
                'label': emotion['label'],
                'valence': emotion['valence'],
                'arousal': emotion['arousal'],
                'dominance': emotion['dominance'],
                'intensity': emotion['intensity'],
                'confidence': emotion['confidence'],
                'observedAt': emotion['observed_at'],
                'current': bool(emotion['is_current']),
            }
        if self.inertia is not None:
            extra['inertiaAdmission']=self.inertia.reinforcement_admission(account,chat,row['id'],
                subject_id=row['subject_id'],perspective=row['perspective'] if 'perspective' in row.keys() else 'self')
        return {"id":row["id"],"perspective":row["perspective"] if "perspective" in row.keys() else "self","subjectId":row["subject_id"],"subject":row["subject"],
                "kind":row["kind"],"slot":row["slot"],"content":row["content"],
                "importance":row["importance"],"confidence":row["confidence"],
                "observedAt":row["observed_at"],"createdAt":row["created_at"],
                "updatedAt":row["updated_at"],"archived":archived,
                "status":"current" if bool(row["active"]) else "superseded",
                "supersededBy":child["id"] if child else None,"supersedes":row["supersedes"],
                "memoryType":primary,"memoryTypes":views,"hasEvidence":has_evidence,"sourceReferences":self._source_references(row,account,chat),**extra}

    def _insert_memory_emotion(self, memory_id, emotion):
        """Keep immutable event tags plus a source-time-ordered latest snapshot."""
        if not emotion:
            return
        self._db.execute(
            (
                'INSERT OR IGNORE INTO memory_emotion_events(memory_id,source_id,label,valence,arousal,dominance,inte'
                'nsity,confidence,evidence_text,observed_at,is_current) VALUES(?,?,?,?,?,?,?,?,?,?,?)'
            ),
            (memory_id,emotion["source_id"],emotion["label"],emotion["valence"],emotion["arousal"],emotion["dominance"],emotion["intensity"],emotion["confidence"],emotion["evidence_text"],emotion["observed_at"],int(emotion.get("current",True))))
        inserted=self._db.execute("SELECT changes()").fetchone()[0] == 1
        if not inserted:
            return
        # Bound emotional event history independently of durable fact lifetime.
        self._db.execute(
            "DELETE FROM memory_emotion_events WHERE memory_id=? AND source_id NOT IN "
            "(SELECT source_id FROM memory_emotion_events WHERE memory_id=? ORDER BY observed_at DESC,source_id DESC LIMIT 16)",
            (memory_id,memory_id))
        self._db.execute(
            "INSERT INTO memory_emotions(memory_id,label,valence,arousal,dominance,intensity,confidence,evidence_text,source_id,observed_at,is_current) VALUES(?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(memory_id) DO UPDATE SET label=excluded.label,valence=excluded.valence,arousal=excluded.arousal,"
            "dominance=excluded.dominance,intensity=excluded.intensity,confidence=excluded.confidence,"
            "evidence_text=excluded.evidence_text,source_id=excluded.source_id,observed_at=excluded.observed_at,is_current=excluded.is_current "
            "WHERE excluded.observed_at>=memory_emotions.observed_at",
            (memory_id,emotion["label"],emotion["valence"],emotion["arousal"],emotion["dominance"],emotion["intensity"],emotion["confidence"],emotion["evidence_text"],emotion["source_id"],emotion["observed_at"],int(emotion.get("current",True))))

    def _record_source_support(self, memory_id, sources, importance, confidence, observed, item, body, slot=None):
        """Retain each source's contribution so removing one can lower authority.

        Older rows deliberately remain without a fabricated per-source score.
        The first accepted interpretation of a particular source is immutable.
        """
        quote = item.get("claimText")
        quote = quote if isinstance(quote, str) and len(quote) <= 240 else item["content"].strip()
        self._db.executemany(
            (
                'INSERT OR IGNORE INTO memory_source_support(memory_id,source_id,importance,confidence,observed_at,cl'
                'aim_text,time_zone,subject,slot,content) SELECT ?,?,?,?,?,?,?,?,?,? WHERE EXISTS(SELECT 1 FROM sourc'
                'es WHERE memory_id=? AND source_id=?)'
            ),
            [(memory_id, source, importance, confidence, observed, quote, body.get("timeZone"), item["subject"].strip(), slot, item["content"].strip(), memory_id, source) for source in sources])

    def _encode(self, texts, *, embedder=None, query=False):
        encoder = self.embedder if embedder is None else embedder
        if not encoder:
            return None, None, None
        if query and callable(getattr(encoder, 'encode_queries', None)):
            vectors = encoder.encode_queries(texts, instruction=getattr(self, 'query_instruction', ''))
        else:
            vectors = encoder.encode(texts)
        if len(vectors) != len(texts):
            raise ValueError("embedder returned wrong vector count")
        dim = int(encoder.dimension)
        name = str(encoder.name)
        result = []
        for v in vectors:
            vals = [float(x) for x in v]
            if len(vals) != dim or not all(math.isfinite(x) for x in vals):
                raise ValueError("invalid embedding vector")
            norm = math.sqrt(sum(x*x for x in vals))
            result.append([x / norm for x in vals] if norm else vals)
        return name, dim, result

    @staticmethod
    def _cosine(a, b):
        return cosine_normalized(a, b)

    def reindex_embeddings(self, body, *, limit=64):
        """Bounded local derived-index repair, never a fact or source rewrite.

        No scope gate or database lock is held during encoding. Recheck
        content/visibility and the selected encoder after encoding
        and do not refresh a vector for a changed/deleted donor. No generation
        is advanced: only the disposable representation of identical text changes.
        """
        if not self.embedder:
            return {'status': 'disabled', 'updated': 0, 'remaining': None}
        if type(limit) is not int or not 1 <= limit <= 256:
            raise ValueError('invalid embedding reindex budget')
        account, chat = self._scope(body)
        perspective = self._perspective(body)
        subjects = _scope_subjects(body)
        encoder = self.embedder
        model, dimension = str(encoder.name), int(encoder.dimension)
        clauses = ('account=? AND chat=? AND perspective=? AND active=1 '
            'AND NOT EXISTS(SELECT 1 FROM memory_archives a WHERE a.memory_id=memories.id) '
            'AND EXISTS(SELECT 1 FROM sources s WHERE s.memory_id=memories.id AND s.account=memories.account '
            'AND s.chat=memories.chat AND s.subject_id=memories.subject_id) '
            'AND (model IS NULL OR model<>? OR dimension IS NULL OR dimension<>? '
            'OR (vector_blob IS NULL AND vector IS NULL))')
        args = [account, chat, perspective, model, dimension]
        if subjects is not None:
            clauses += ' AND subject_id IN (' + ','.join('?' for _ in subjects) + ')'
            args.extend(subjects)
        with self._lock:
            rows = self._db.execute('SELECT id,content FROM memories WHERE ' + clauses + ' ORDER BY id LIMIT ?',
                                    (*args, limit)).fetchall()
        updated = 0
        if rows:
            encoded_model, encoded_dimension, vectors = self._encode([r['content'] for r in rows], embedder=encoder)
            with self._lock, self._db:
                if encoder is not self.embedder:
                    return {'status': 'cancelled', 'updated': 0, 'remaining': None}
                for row, vector in zip(rows, vectors):
                    updated += self._db.execute('UPDATE memories SET model=?,dimension=?,vector=NULL,vector_blob=? '
                        'WHERE id=? AND content=? AND ' + clauses,
                        (encoded_model, encoded_dimension, struct.pack('<' + 'f' * encoded_dimension, *vector),
                         row['id'], row['content'], *args)).rowcount
                if updated:
                    self._vector_cache.clear()
        with self._lock:
            remaining = self._db.execute('SELECT COUNT(*) FROM memories WHERE ' + clauses, args).fetchone()[0]
        return {'status': 'partial' if remaining else 'ready', 'updated': updated, 'remaining': remaining}

    def _refresh_claim_states(self, account, chat, subject_id, perspective="self"):
        rows=self._db.execute((
            'SELECT m.id,m.subject_id,m.slot,m.content,c.predicate,c.value,c.time_context,c.claim_text FROM memor'
            'ies m JOIN memory_claims c ON c.memory_id=m.id WHERE m.account=? AND m.chat=? AND m.subject_id=? AND'
            ' m.perspective=? AND m.active=1'
        ),(account,chat,subject_id,perspective)).fetchall()
        peers={r["id"]:set() for r in rows}
        for i,a in enumerate(rows):
            for b in rows[i+1:]:
                if ConflictResolver.conflicting(dict(a),dict(b)):
                    peers[a["id"]].add(b["id"]); peers[b["id"]].add(a["id"])
        for mid,ids in peers.items():
            self._db.execute("UPDATE memory_claims SET claim_state=?,conflict_ids=? WHERE memory_id=?",("disputed" if ids else "current",_json(sorted(ids)),mid))

    def _remember_preflight(self, body, account, chat, request_id, expected):
        """Read an existing receipt or validate a new write before external encoding.

        This transaction is rolled back even on success: scope-floor maintenance
        and any other database work must not persist merely for a preflight.
        The final write transaction independently repeats every admission check.
        """
        with self._lock:
            if self._db.in_transaction:
                # Never consume or roll back a caller's uncommitted receipt/work.
                raise sqlite3.OperationalError("remember requires an idle store transaction")
            try:
                self._begin_immediate_with_retry()
                if self._scope(body) != (account, chat):
                    raise ValueError("memory scope changed before encoding")
                generation = self._generation(account, chat)
                from core.memory.IdentityConstitution import guard
                guard(self, account, chat, "read", body)
                old = self._request_receipt(account, chat, request_id, self._perspective(body))
                if old:
                    previous = json.loads(old[0])
                    result = previous if previous.get("generation") == generation else {"ok":False,"stale":True,"generation":generation,"stored":0}
                elif expected != generation:
                    result = {"ok":False,"stale":True,"generation":generation,"stored":0}
                else:
                    guard(self, account, chat, "remember", body)
                    if getattr(self, "write_journal", None):
                        self.write_journal.validate_commit_in_transaction(body)
                    result = None
                self._db.rollback()
                return result
            except BaseException as error:
                try:
                    self._db.rollback()
                except Exception as cleanup_error:
                    if hasattr(error, "add_note"):
                        error.add_note("preflight rollback failed; transaction state is unconfirmed: " + type(cleanup_error).__name__)
                raise

    def _validated_source_records(self, body):
        """Validate immutable excerpts before encoding or starting a write transaction."""
        raw_records = body.get("sourceRecords", [])
        max_records = 20 if self.contract is None else self.contract.source_records
        if not isinstance(raw_records, list) or len(raw_records) > max_records:
            raise ValueError(f"sourceRecords must be a list of at most {max_records} items")
        source_records, source_chars, skipped_sensitive = {}, 0, 0
        for record in raw_records:
            if not isinstance(record, dict):
                raise ValueError("sourceRecord must be an object")
            sid, source_id, text = record.get("subjectId"), record.get("sourceId"), record.get("text")
            from core.memory.SourceTracing import validate_trace
            trace = validate_trace(record)
            observed, truncated = record.get("observedAt"), record.get("truncated", False)
            original_length=record.get("originalLength")
            source_start=record.get("sourceStart",0)
            anchor_date=record.get("anchorDate")
            if not isinstance(text,str) or not text.strip() or len(text)>self.source_record_max:
                raise ValueError(f"sourceRecord text must contain 1..{self.source_record_max} characters")
            if anchor_date is not None:
                try: parsed_anchor=datetime.strptime(anchor_date,"%Y-%m-%d").date()
                except (TypeError,ValueError): raise ValueError("sourceRecord anchorDate must be YYYY-MM-DD")
                if parsed_anchor.isoformat()!=anchor_date: raise ValueError("sourceRecord anchorDate must be YYYY-MM-DD")
                obs_day=datetime.fromtimestamp(observed/1000,timezone.utc).date() if type(observed) is int and observed>0 else None
                if obs_day is not None and abs((parsed_anchor-obs_day).days)>1: raise ValueError("sourceRecord anchorDate must be within one UTC calendar day of observedAt")
            if type(source_start) is not int or source_start<0: raise ValueError("sourceStart must be a non-negative integer")
            if original_length is not None and (type(original_length) is not int or original_length<source_start+len(text)): raise ValueError("originalLength must bound sourceStart plus text length")
            if not isinstance(sid, str) or not SCOPE_RE.fullmatch(sid):
                raise ValueError("sourceRecord subjectId must be 64 hexadecimal characters")
            if not isinstance(source_id, str) or not SCOPE_RE.fullmatch(source_id):
                raise ValueError("sourceRecord sourceId must be 64 hexadecimal characters")
            source_id = normalize_source_id(source_id)
            if type(observed) is not int or observed <= 0 or observed > self.now() + 60_000:
                raise ValueError("sourceRecord observedAt must be a plausible observation time")
            if type(truncated) is not bool:
                raise ValueError("sourceRecord truncated must be boolean")
            # Preserve verbatim source data, including controls; rendering owns escaping.
            cleaned = text
            if not cleaned:
                continue
            if _contains_sensitive(cleaned) or _contains_sensitive(trace.get("originalText") or ""):
                skipped_sensitive += 1
                continue
            if (record.get("kind") == "reflection" or record.get("origin") in
                    ("reflection", "local_reflection", "model_reflection") or
                    record.get("reflectionId") is not None or record.get("uncertainty") == "model_inference_unverified"):
                raise ValueError("reflections cannot be canonical source records")
            source_chars += len(cleaned)
            if source_chars > self.source_record_budget:
                raise ValueError(f"sourceRecords exceed the {self.source_record_budget} character budget")
            if trace["timeUnknown"]:
                anchor_date = None
            elif anchor_date is None and body.get("timeZone"):
                source_day = TemporalMemory.source_date(observed, body["timeZone"])
                if source_day is not None:
                    anchor_date = source_day.isoformat()
            # First occurrence in this request wins; persisted source text is immutable.
            source_records.setdefault((sid.lower(), source_id.lower()),
                                      {"subject_id":sid.lower(),"source_id":source_id.lower(),
                                       "time_unknown":trace["timeUnknown"],"role":trace["role"],"original_text":trace.get("originalText"),"text":cleaned,"observed_at":observed,"truncated":truncated,"source_length":original_length,"source_start":source_start,"anchor_date":anchor_date})
        return source_records, skipped_sensitive

    def _write_port(self):
        from core.memory.IdentityConstitution import guard, physical_account
        from core.memory.GrowthMemory import sync_in_transaction
        return WritePort(
            connection=self._db, mutex=self._lock,
            limits=WriteLimits(frozenset(self.kinds), self.content_min, self.content_max,
                               12 if self.contract is None else self.contract.remember_items),
            scope=self._scope, perspective=self._perspective,
            validate_sources=self._validated_source_records, preflight=self._remember_preflight,
            encode_passages=self._encode, begin_write=self._begin_immediate_with_retry,
            generation=self._generation, request_receipt=self._request_receipt,
            authorize=lambda a,c,op,b: guard(self,a,c,op,b),
            physical_owner=lambda a,c: physical_account(self,a,c),
            cited_records=self._cited_records, ensure_acyclic=self._assert_no_supersession_cycle,
            record_support=self._record_source_support, insert_emotion=self._insert_memory_emotion,
            refresh_claims=self._refresh_claim_states,
            sync_growth=lambda a,c,ids: sync_in_transaction(self,a,c,ids),
            clock=lambda:self.now(), new_id=lambda:uuid.uuid4().hex,
            vector_cache=self._vector_cache, has_fts=self._has_fts,
            journal=getattr(self,'write_journal',None),
        )

    def remember(self, body, *, commit_hook=None):
        """Write from an idle connection; callers must finish their own transaction first."""
        return remember_in_store(self._write_port(), body, commit_hook=commit_hook)

    def _read_query_vector(self, query):
        return self._encode([query], query=True)

    def _read_sources(self, account, chat, rows, view):
        return recall_sources_batch(self, account, chat, rows, view)

    def _read_clock(self):
        return self.now()

    def _authorize_read(self, account, chat, operation, body):
        from core.memory.IdentityConstitution import guard
        guard(self, account, chat, operation, body)

    def _read_port(self):
        with self._lock:
            key = (id(self.embedder), id(self.contract), id(self._db), id(self._lock),
                   id(self._vector_cache), id(self.inertia), self._has_fts,
                   self.semantic_threshold, self.half_life_days)
            cached = getattr(self, '_read_port_cache', None)
            if cached is not None and self._read_port_cache_key == key:
                return cached
            port = ReadPort(
                connection=self._db, mutex=self._lock, scope=self._scope, perspective=self._perspective,
                generation=self._generation, query_vector=self._read_query_vector,
                sources=self._read_sources, source_references=self._source_references,
                clock=self._read_clock, vector_cache=self._vector_cache,
                has_fts=self._has_fts, embedder=self.embedder, semantic_threshold=self.semantic_threshold,
                half_life_days=self.half_life_days, max_limit=12 if self.contract is None else 24,
                inertia=self.inertia, authorize=self._authorize_read,
            )
            self._read_port_cache, self._read_port_cache_key = port, key
            # Keep the compared contract alive even if a new object reuses an id.
            self._read_port_contract = self.contract
            return port

    @read_guard
    def recall(self, body):
        return recall_from_store(self._read_port(), body)

    @read_guard
    def episodes(self, body):
        perspective=self._perspective(body)
        account,chat=self._scope(body); ids=body.get("memoryIds",[]); expected=body.get("expectedGeneration")
        subjects=_scope_subjects(body); limit=body.get("limit",3); facts_limit=body.get("factsPerEpisode",8)
        if not isinstance(ids,list) or not 1<=len(ids)<=24 or any(not isinstance(x,str) for x in ids): raise ValueError("memoryIds must contain 1..24 IDs")
        if type(expected) is not int or not 0<=limit<=3 or not 1<=facts_limit<=8: raise ValueError("invalid generation or episode bounds")
        with self._lock:
            gen=self._generation(account,chat)
            if gen!=expected: self._db.commit(); return {"ok":True,"stale":True,"generation":gen,"items":[]}
            q=(
                'SELECT DISTINCT e.* FROM episodes e JOIN episode_facts ef ON ef.episode_id=e.id JOIN memories m ON m'
                '.id=ef.memory_id WHERE e.account=? AND e.chat=? AND m.perspective=? AND m.id IN ('
            )+",".join("?" for _ in ids)+") AND m.active=1"
            args=[account,chat,perspective,*ids]
            if subjects is not None: q+=" AND e.subject_id IN ("+",".join("?" for _ in subjects)+")"; args.extend(subjects)
            eps=self._db.execute(q+" ORDER BY e.updated_at DESC LIMIT ?",(*args,limit)).fetchall(); out=[]
            for ep in eps:
                live="(m.active=1 OR EXISTS(SELECT 1 FROM memory_supersessions ms JOIN memories n ON n.id=ms.newer_id WHERE ms.older_id=m.id AND n.account=m.account AND n.chat=m.chat AND n.subject_id=m.subject_id))" if body.get("includeSuperseded") is True else "m.active=1"
                archive="" if body.get("includeArchived") is True else " AND NOT EXISTS(SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id)"
                facts=self._db.execute((
                    'SELECT ef.memory_id FROM episode_facts ef JOIN memories m ON m.id=ef.memory_id WHERE ef.episode_id=?'
                    ' AND m.account=? AND m.chat=? AND m.subject_id=? AND m.perspective=? AND '
                )+live+archive+" ORDER BY ef.position DESC LIMIT ?",(ep["id"],account,chat,ep["subject_id"],perspective,facts_limit)).fetchall()
                out.append({"id":ep["id"],"subjectId":ep["subject_id"],"topicKey":ep["topic_key"],"factIds":[x[0] for x in facts],"generation":ep["generation"]})
            self._db.commit(); return {"ok":True,"stale":False,"generation":gen,"items":out}

    @read_guard
    def related_claims(self, body):
        perspective=self._perspective(body)
        account,chat=self._scope(body); ids=body.get("memoryIds",[]); expected=body.get("expectedGeneration"); subjects=_scope_subjects(body)
        if not isinstance(ids,list) or not 1<=len(ids)<=12 or type(expected) is not int: raise ValueError("memoryIds and expectedGeneration are required")
        with self._lock:
            gen=self._generation(account,chat)
            if gen!=expected: self._db.commit(); return {"ok":True,"stale":True,"generation":gen,"items":[]}
            q=(
                'SELECT DISTINCT p.* FROM memory_claims c JOIN memories m ON m.id=c.memory_id JOIN memories p ON p.ac'
                'count=m.account AND p.chat=m.chat AND p.subject_id=m.subject_id AND p.perspective=m.perspective AND '
                'p.slot IS m.slot AND p.active=1 JOIN memory_claims pc ON pc.memory_id=p.id WHERE m.id IN ('
            )+",".join("?" for _ in ids)+") AND p.id NOT IN ("+",".join("?" for _ in ids)+") AND m.account=? AND m.chat=? AND m.perspective=? AND c.claim_state='disputed' AND EXISTS(SELECT 1 FROM json_each(c.conflict_ids) WHERE value=p.id)"
            args=[*ids,*ids,account,chat,perspective]
            if subjects is not None: q+=" AND p.subject_id IN ("+",".join("?" for _ in subjects)+")"; args.extend(subjects)
            rows=self._db.execute(q+" LIMIT 24",args).fetchall(); out=[self._memory_metadata(r,account,chat) for r in rows]
            self._db.commit(); return {"ok":True,"stale":False,"generation":gen,"items":out}

    def revoke_source(self, body):
        from core.memory.SourceRevocation import revoke_source
        return revoke_source(self, body)

    @read_guard
    def record_inertia(self,body):
        if self.inertia is None:return {'ok':True,'enabled':False,'recorded':0,'rejected':[]}
        account,chat=self._scope(body)
        perspective=self._perspective(body)
        items=body.get('items')
        if not isinstance(items,list) or len(items)>24:raise ValueError('items must contain 0..24 signals')
        recorded=duplicates=0;rejected=[]
        for item in items:
            if not isinstance(item,dict):raise ValueError('signal must be an object')
            try:
                # This public observation route does not turn a similarity guess
                # into a user restatement. Only recall/negative echo signals flow.
                if item.get('signal') not in ('recall','self_output'):raise ValueError('explicit restatement admission not installed')
                item_view=normalize_perspective(item.get('perspective',perspective))
                if item_view != perspective:
                    rejected.append({'memoryId':item.get('memoryId'),'reason':'perspective_mismatch'})
                    continue
                result=self.inertia.record(account,chat,item.get('subjectId'),item.get('memoryId'),item['signal'],body.get('contextKey'),event_id=body.get('eventId'),perspective=item_view,expected_generation=body.get('expectedGeneration'))
                recorded+=int(result['recorded']);duplicates+=int(result.get('duplicate',False))
                if not result['recorded'] and not result.get('duplicate',False):
                    rejected.append({'memoryId':item.get('memoryId'),'reason':result['reason'],'state':result['state']})
            except ValueError as error:rejected.append({'memoryId':item.get('memoryId'),'reason':str(error)})
        return {'ok':True,'enabled':True,'recorded':recorded,'duplicates':duplicates,'rejected':rejected}

    @read_guard
    def inertia_admit(self, body):
        """Fresh answer admission; recall counts never supply source authority."""
        account, chat = self._scope(body)
        subjects = _scope_subjects(body, required=True)
        ids, expected = body.get('memoryIds'), body.get('expectedGeneration')
        if not isinstance(ids, list) or len(ids) > 24 or any(not isinstance(mid, str) or not 1 <= len(mid) <= 128 for mid in ids):
            raise ValueError('memoryIds must contain 0..24 bounded IDs')
        if type(expected) is not int or expected < 0: raise ValueError('expectedGeneration required')
        query, observations, references = body.get('query', ''), body.get('observations', []), body.get('references', [])
        if not isinstance(query, str) or len(query) > 4000: raise ValueError('bounded query required')
        if not isinstance(observations, list) or len(observations) > 20 or any(not isinstance(o, dict) or o.get('subjectId') not in subjects or o.get('role') != 'user' or not isinstance(o.get('text'), str) or len(o['text']) > 1000 for o in observations):
            raise ValueError('bounded user observations required')
        if not isinstance(references, list) or len(references) > 24 or any(not isinstance(r, dict) or r.get('memoryId') not in ids or not isinstance(r.get('memoryBasis'), str) or not SCOPE_RE.fullmatch(r['memoryBasis']) for r in references):
            raise ValueError('invalid admission references')
        with self._lock:
            scope = self._db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?', (account, chat)).fetchone()
            generation = scope[0] if scope else 0
            result = {'ok': True, 'enabled': self.inertia is not None, 'generation': generation, 'stale': generation != expected, 'items': [], 'allowedMemoryIds': []}
            if result['stale'] or self.inertia is None: return result
            bases = {r['memoryId']: r['memoryBasis'] for r in references}
            for mid in dict.fromkeys(ids):
                row = self._db.execute('SELECT subject_id FROM memories WHERE id=? AND account=? AND chat=?', (mid, account, chat)).fetchone()
                if row is None or row[0] not in subjects: continue
                decision = self.inertia.public_admission(account, chat, mid, row[0], expected_generation=expected,
                    query=query, observations=observations, memory_basis=bases.get(mid))
                result['items'].append(decision)
                if decision['allowed']: result['allowedMemoryIds'].append(mid)
            return result


    @read_guard
    def gestalt_complete(self,body):
        if self.gestalt is None:return {'ok':True,'enabled':False,'gestalt':None}
        account,chat=self._scope(body)
        perspective=self._perspective(body)
        expected=body.get('expectedGeneration')
        if type(expected) is not int:raise ValueError('expectedGeneration required')
        return {'ok':True,'enabled':True,'gestalt':self.gestalt.complete(account,chat,body.get('memoryId'),body.get('perspective','self'),expected)}


    @read_guard
    def gestalt_list(self,body):
        if self.gestalt is None:return {'ok':True,'enabled':False,'items':[]}
        account,chat=self._scope(body)
        perspective=self._perspective(body)
        return {'ok':True,'enabled':True,'items':self.gestalt.list(account,chat,body.get('subjectId'),body.get('limit',10),body.get('perspective','self'))}

    @read_guard
    def gestalt_revalidate(self, body):
        account, chat = self._scope(body)
        subjects = _scope_subjects(body, required=True)
        result = (self.gestalt.revalidate(account, chat, body.get('references'), body.get('expectedGeneration'), subjects)
                  if self.gestalt is not None else {'ok': True, 'enabled': False, 'items': []})
        # The base facts also need renewal when gestalt is enabled on its own.
        # Reuse canonical validation; a rejected hypothesis cannot preserve a
        # deleted seed through a cached factual-context string.
        if body.get('memoryIds'):
            facts = self.revalidate(body)
            result.update(factItems=facts['items'], generation=facts['generation'], stale=facts.get('stale', False) or result.get('stale', False))
        return result


    def source_status(self, body):
        from core.memory.SourceRevocation import source_status
        return source_status(self, body)

    def forget(self, body, *, transaction=True):
        perspective=self._perspective(body)
        account,chat=self._scope(body); mid=body.get("memoryId"); sid=body.get("subjectId")
        if bool(mid)==bool(sid): raise ValueError("provide exactly one of memoryId or subjectId")
        if mid is not None and not isinstance(mid,str): raise ValueError("memoryId must be a string")
        if sid is not None and (not isinstance(sid,str) or not SCOPE_RE.fullmatch(sid)): raise ValueError("subjectId must be 64 hexadecimal characters")
        with self._lock:
            try:
                if transaction: self._db.execute("BEGIN IMMEDIATE")
                generation=self._generation(account,chat)+1
                self._db.execute("UPDATE scopes SET generation=? WHERE account=? AND chat=?",(generation,account,chat))
                if sid:
                    # Canonical deletion fence, independent of every optional
                    # derived table. Keep per-fact tombstone counts unchanged.
                    self._db.execute('INSERT INTO audit_events(account,chat,memory_id,event,at,details) VALUES(?,?,?,?,?,?)',(account,chat,None,'subject_forgotten',self.now(),_json({'subjectId':sid.lower(),'generation':generation,'perspective':perspective})))
                if mid:
                    seed=self._db.execute("SELECT id,subject_id FROM memories WHERE id=? AND account=? AND chat=? AND perspective=?",(mid,account,chat,perspective)).fetchone()
                    chain=set([mid]) if seed else set()
                    # Forget the complete correction lineage so an older/newer version cannot
                    # remain as a retrievable fact after forgetting one version of that fact.
                    changed=True
                    while changed and chain:
                        changed=False
                        descendants=self._db.execute((
                            'SELECT DISTINCT m.id FROM memory_supersessions ms JOIN memories m ON m.id=ms.newer_id WHERE m.accoun'
                            't=? AND m.chat=? AND m.subject_id=? AND m.perspective=? AND ms.older_id IN ('
                        )+",".join("?" for _ in chain)+")",(account,chat,seed["subject_id"],perspective,*chain)).fetchall()
                        for x in descendants:
                            if x["id"] not in chain: chain.add(x["id"]); changed=True
                        ancestors=self._db.execute((
                            'SELECT DISTINCT ms.older_id FROM memory_supersessions ms JOIN memories m ON m.id=ms.newer_id WHERE m'
                            '.account=? AND m.chat=? AND m.subject_id=? AND m.perspective=? AND ms.newer_id IN ('
                        )+",".join("?" for _ in chain)+")",(account,chat,seed["subject_id"],perspective,*chain)).fetchall()
                        for x in ancestors:
                            if x["older_id"] not in chain: chain.add(x["older_id"]); changed=True
                    rows=self._db.execute("SELECT id,subject_id,rowid FROM memories WHERE account=? AND chat=? AND perspective=? AND id IN ("+",".join("?" for _ in chain)+")",(account,chat,perspective,*chain)).fetchall() if chain else []
                else:
                    rows=self._db.execute("SELECT id,subject_id,rowid FROM memories WHERE account=? AND chat=? AND subject_id=? AND perspective=?",(account,chat,sid.lower(),perspective)).fetchall()
                ids=[r["id"] for r in rows]
                from core.memory.SourceRevocation import _invalidate
                _invalidate(self,account,chat,ids)
                if ids:
                    marks=",".join("?" for _ in ids)
                    linked=self._db.execute(
                        (
                            'SELECT DISTINCT m.subject_id,m.kind,m.norm_content,s.source_id FROM sources s JOIN memories m ON m.i'
                            'd=s.memory_id WHERE s.account=? AND s.chat=? AND s.memory_id IN ('
                        )+marks+")",
                        (account,chat,*ids)).fetchall()
                    for link in linked:
                        # Fence the deleted interpretation's replay without
                        # revoking its raw source or unrelated sibling memories.
                        self._db.execute("INSERT OR IGNORE INTO perspective_memory_tombstones VALUES(?,?,?,?,?,?,?)",
                            (account,chat,perspective,link["subject_id"],link["kind"],hashlib.sha256(link["norm_content"].split("\x1fdate:",1)[0].encode()).hexdigest(),link["source_id"]))
                for r in rows:
                    self._db.execute("INSERT INTO tombstones(account,chat,subject_id,memory_id,forgotten_at,generation) VALUES(?,?,?,?,?,?)",(account,chat,r["subject_id"],r["id"],self.now(),generation))
                    self._db.execute("INSERT INTO audit_events(account,chat,memory_id,event,at) VALUES(?,?,?,?,?)",(account,chat,r["id"],"forgotten",self.now()))
                    if self._has_fts:
                        self._db.execute("SAVEPOINT forget_fts")
                        try:
                            self._db.execute("DELETE FROM memory_fts WHERE rowid=?", (r["rowid"],))
                            self._db.execute("RELEASE forget_fts")
                        except sqlite3.DatabaseError:
                            self._db.execute("ROLLBACK TO forget_fts");self._db.execute("RELEASE forget_fts");self._has_fts=False
                    self._db.execute("DELETE FROM sources WHERE memory_id=?", (r["id"],))
                    self._db.execute("DELETE FROM memories WHERE id=?", (r["id"],))
                # Raw originals outlive perspective-local memory deletion and
                # remain available for another perspective's interpretation.
                for sid0 in {r["subject_id"] for r in rows}: self._refresh_claim_states(account,chat,sid0,perspective)
                self._db.execute("DELETE FROM episodes WHERE account=? AND chat=? AND NOT EXISTS (SELECT 1 FROM episode_facts ef WHERE ef.episode_id=episodes.id)",(account,chat))
                if self._db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_write_jobs'").fetchone():
                    self._db.execute((
                        "UPDATE memory_write_jobs SET status='cancelled',payload=NULL,worker_id=NULL,lease_token=NULL,lease_u"
                        "ntil=NULL WHERE account=? AND chat=? AND generation<? AND status IN ('pending','processing','retry_w"
                        "ait')"
                    ),(account,chat,generation))
                from core.memory.GrowthMemory import sync_in_transaction
                if perspective == 'self':
                    sync_in_transaction(self,account,chat,list({r['subject_id'] for r in rows}|({sid.lower()} if sid else set())))
                if transaction: self._db.commit()
                self._vector_cache.clear()
                return {"ok":True,"forgotten":len(ids),"memoryIds":ids,"generation":generation}
            except Exception: self._db.rollback(); raise

    def stats(self, body=None):
        with self._lock:
            if body is None:
                return {
                    'ok': True,
                    'active': self._db.execute('SELECT count(*) FROM memories WHERE active=1').fetchone()[0],
                    'total': self._db.execute('SELECT count(*) FROM memories').fetchone()[0],
                    'scopes': self._db.execute('SELECT count(*) FROM scopes').fetchone()[0],
                }
            a,c=self._scope(body); perspective=self._perspective(body); g=self._generation(a,c); self._db.commit()
            return {
                'ok': True,
                'active': self._db.execute('SELECT count(*) FROM memories WHERE account=? AND chat=? AND perspective=? AND active=1', (a, c, perspective)).fetchone()[0],
                'total': self._db.execute('SELECT count(*) FROM memories WHERE account=? AND chat=? AND perspective=?', (a, c, perspective)).fetchone()[0],
                'generation': g,
            }

    def health(self, body=None, diagnostics=None):
        with self._lock:
            integrity=self._db.execute("PRAGMA quick_check").fetchone()[0]
            user_version=int(self._db.execute("PRAGMA user_version").fetchone()[0] or 0)
            if diagnostics is None:
                diagnostics=(isinstance(body,dict) and body.get('diagnostics') is True) or os.environ.get('MEMROY_HEALTH_DIAG')=='1'
            at_open=getattr(self,'_schema_version_at_open',user_version)
            schema_state='current' if user_version==SCHEMA_VERSION and at_open==SCHEMA_VERSION else ('newer' if user_version>SCHEMA_VERSION else ('legacy-upgraded' if at_open<SCHEMA_VERSION and user_version==SCHEMA_VERSION else 'legacy'))
            table_rows={}
            for (name,) in self._db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'memory_fts_%' ORDER BY 1"
            ):
                try:
                    table_rows[name]=int(self._db.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0])
                except sqlite3.Error:
                    table_rows[name]=None
            feature_groups={
                "perspectives":["perspective_requests","perspective_source_tombstones","perspective_memory_tombstones","memory_source_support"],
                "reflection":["memory_reflections","memory_reflection_refs","reflection_backend_usage","reflection_backend_reservations"],
                "emotion":["memory_emotions","memory_emotion_events"],
                "growth":["growth_schema","growth_counters","growth_events","growth_refs","growth_versions","growth_edges"],
                "gestalt":["memory_gestalts","memory_gestalt_sources"],
                "inertia":["memory_inertia"],
            }
            empty_feature_tables=[]
            feature_table_status={}
            for group,names in feature_groups.items():
                present=[n for n in names if n in table_rows]
                empty=[n for n in present if table_rows.get(n)==0]
                missing=[n for n in names if n not in table_rows]
                feature_table_status[group]={"present":present,"empty":empty,"missing":missing}
                empty_feature_tables.extend(empty)
            result={
                "ok":integrity=="ok",
                "sqlite":sqlite3.sqlite_version,
                "integrity":integrity,
                "ftsTrigram":self._has_fts,
                "embedding":bool(self.embedder),
                "degraded":not bool(self.embedder),
                "embedder":getattr(self.embedder,"name",None),
                "halfLifeDays":self.half_life_days,
                "schemaVersion":user_version,
                "schemaVersionExpected":SCHEMA_VERSION,
                "schemaVersionMismatch":user_version!=SCHEMA_VERSION,
                "sourceRecords":table_rows.get("source_records", self._db.execute("SELECT count(*) FROM source_records").fetchone()[0]),
                "schemaVersionAtOpen":at_open,
                "schemaState":schema_state,
                "emptyFeatureTables":empty_feature_tables,
                "featureTableStatus":feature_table_status,
            }
            if diagnostics:
                result["tableRows"]=table_rows
            if body is not None:
                account,chat=self._scope(body)
                result["generation"]=self._generation(account,chat)
                self._db.commit()
            return result

    def decay_all(self):
        """Return decay metadata; scores are computed dynamically from observedAt."""
        return {"ok":True,"halfLifeDays":self.half_life_days,"updated":0,"strategy":"dynamic-exp-half-life"}

    def close(self):
        with self._lock:
            self._read_port_cache = None
            self._read_port_contract = None
            self._db.close()
