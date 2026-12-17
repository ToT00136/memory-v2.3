"""A v2 scope reuses MemoryStore transactions and algorithms in an owned database.

The gate protects authorization/mutation and publication; JSON preparation runs
outside it and versions are revalidated before release. No independent cache or
plugin may release content without going through the owning service.
"""
from __future__ import annotations
import json
import copy
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from core.memory.primitives import contains_sensitive as _contains_sensitive
from core.contracts import LIMITS
from core.memory.SourceRevocation import _revoke_scoped, source_is_revoked
from memory_core.contract import V2Contract
from memory_core.policy import normalize_policy, FEATURES
from memory_service.security import APIError, canonical, content_text, digest, fields, integer, strings, text


# Fact projections never copy persisted vector blobs into rule/response paths.
MEMORY_COLUMNS = 'id,account,chat,subject_id,subject,kind,content,norm_content,slot,value_norm,importance,confidence,observed_at,created_at,updated_at,active,supersedes,generation,perspective'


class ScopeRuntime:
    def __init__(self, directory, scope, policy, *, store_factory=None):
        self.scope = scope
        self.account, self.chat = digest(['scope', scope]), 'core:' + digest(scope)
        self.context = {'accountScope': self.account, 'chatKey': self.chat}
        self.gate = threading.RLock()
        self.indexer = None
        self.policy = normalize_policy(policy)
        from core.memory.StoreFactory import MemoryStoreFactory, embedding_signature
        self.store_factory = store_factory or MemoryStoreFactory(directory)
        self.store, self.embedding_status = self.store_factory.create(Path(directory) / 'memory.sqlite3', self.policy,
            contract=V2Contract(), scope_resolver=self.resolve)
        self._embedding_signature = embedding_signature(self.store_factory.resource_dir, self.policy)
        self.db = self.store._db
        try:
            if self.db.in_transaction:
                raise APIError(503, 'safety_fence_unavailable', {'reason': 'initialization_requires_idle_connection'})
            initialized = self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name GLOB 'v2_*' LIMIT 1").fetchone() is not None
            if initialized:
                # An existing v2 database must not silently recreate lost fences.
                self.versions()
            elif (self.db.execute('SELECT 1 FROM scopes LIMIT 1').fetchone() is not None
                  or self.db.execute('SELECT 1 FROM memories LIMIT 1').fetchone() is not None):
                # Opening a legacy file is not a migration: its owner/chat IDs
                # and version state cannot be inferred from the v2 scope name.
                raise APIError(503, 'safety_fence_unavailable', {'reason': 'legacy_migration_required'})
            self.db.executescript('''
            BEGIN IMMEDIATE;
            CREATE TABLE IF NOT EXISTS v2_state(id INTEGER PRIMARY KEY CHECK(id=1), epoch INTEGER NOT NULL,
              policy_revision INTEGER NOT NULL, policy TEXT NOT NULL, grants_digest TEXT);
            CREATE TABLE IF NOT EXISTS v2_policy_history(revision INTEGER PRIMARY KEY, before_policy TEXT,
              after_policy TEXT NOT NULL, generation INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS v2_ids(kind TEXT, internal TEXT, external TEXT,
              PRIMARY KEY(kind,internal), UNIQUE(kind,external));
            CREATE TABLE IF NOT EXISTS v2_sources(subject TEXT, source TEXT, payload_hash TEXT NOT NULL,
              metadata TEXT NOT NULL, PRIMARY KEY(subject,source));
            CREATE TABLE IF NOT EXISTS v2_receipts(principal TEXT, operation TEXT, key TEXT, payload_hash TEXT,
              result TEXT NOT NULL, created INTEGER NOT NULL, PRIMARY KEY(principal,operation,key));
            CREATE INDEX IF NOT EXISTS v2_receipts_age ON v2_receipts(created);
            CREATE TABLE IF NOT EXISTS v2_receipt_core(principal TEXT,operation TEXT,key TEXT,request TEXT,PRIMARY KEY(principal,operation,key));
            CREATE TABLE IF NOT EXISTS v2_memory_evidence(id TEXT PRIMARY KEY,memory TEXT,subject TEXT,source TEXT,perspective TEXT);
            CREATE INDEX IF NOT EXISTS v2_evidence_memory ON v2_memory_evidence(memory);
            CREATE TABLE IF NOT EXISTS v2_receipt_subjects(principal TEXT, operation TEXT, key TEXT,
              subject TEXT, PRIMARY KEY(principal,operation,key,subject));
            CREATE TABLE IF NOT EXISTS v2_outbox(id INTEGER PRIMARY KEY AUTOINCREMENT, epoch INTEGER NOT NULL,
              kind TEXT NOT NULL, payload TEXT NOT NULL, processed INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS v2_candidates(id TEXT PRIMARY KEY, feature TEXT, subject TEXT,
              perspective TEXT, content TEXT, reason TEXT, dependencies TEXT, status TEXT, rule_version TEXT,
              policy_revision INTEGER, generation INTEGER);
            CREATE TABLE IF NOT EXISTS v2_signals(memory TEXT, source TEXT, PRIMARY KEY(memory,source));
            CREATE TABLE IF NOT EXISTS v2_candidate_times(candidate TEXT PRIMARY KEY, created INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS v2_candidate_age ON v2_candidate_times(created,candidate);
            CREATE INDEX IF NOT EXISTS v2_candidate_status ON v2_candidates(feature,status,id);
            CREATE TABLE IF NOT EXISTS v2_rule_runs(id TEXT PRIMARY KEY, rule_version TEXT, generation INTEGER,
              candidates INTEGER, status TEXT);
            ''')
            generation = self.store._generation(self.account, self.chat)
            if not initialized:
                self.db.execute('INSERT INTO v2_state VALUES(1,0,1,?,NULL)', (canonical(self.policy),))
                self.db.execute('INSERT INTO v2_policy_history VALUES(1,NULL,?,?)', (canonical(self.policy), generation))
            self.db.commit()
            self.set_policy(self.policy)
            from memory_core.maintenance import ScopeMaintenance
            self.maintenance = ScopeMaintenance(self)
        except BaseException:
            self.store.close()
            raise

    def resolve(self, account, chat):
        if (account, chat) != (self.account, self.chat):
            raise ValueError('unregistered storage scope')
        return account, chat

    def versions(self):
        return self.read_versions(self.db, self.account, self.chat)

    @staticmethod
    def read_versions(db, account, chat):
        """Read one durable authority, not a second generation or default epoch.

        Generation lives only in scopes; epoch and policy revision are separate
        counters. The single SELECT cannot mix two different SQLite snapshots.
        """
        details = {'reason': 'version_state_missing_or_invalid'}
        try:
            row = db.execute('SELECT s.generation,v.epoch,v.policy_revision FROM scopes s '
                'CROSS JOIN v2_state v WHERE s.account=? AND s.chat=? AND v.id=1', (account, chat)).fetchone()
        except sqlite3.DatabaseError as error:
            raise APIError(503, 'safety_fence_unavailable', details) from error
        if row is None or any(type(value) is not int or value < 0 for value in row) or row[2] < 1:
            raise APIError(503, 'safety_fence_unavailable', details)
        return dict(zip(('memoryGeneration', 'revocationEpoch', 'policyRevision'), row))

    def set_policy(self, value):
        if value == getattr(self, '_policy_input', None):
            return
        policy = normalize_policy(value)
        with self.gate, self.store._lock:
            old = self.db.execute('SELECT policy,policy_revision FROM v2_state WHERE id=1').fetchone()
            if old and old[0] != canonical(policy):
                with self.db:
                    self.db.execute('UPDATE scopes SET generation=generation+1 WHERE account=? AND chat=?',
                                    (self.account, self.chat))
                    self.db.execute('UPDATE v2_state SET policy=?,policy_revision=policy_revision+1 WHERE id=1',
                                    (canonical(policy),))
                    self.db.execute('INSERT INTO v2_policy_history VALUES(?,?,?,?)',
                        (old[1]+1, old[0], canonical(policy), self.versions()['memoryGeneration']))
                    for name in FEATURES:
                        if not policy['enabled'] or not policy[name]['enabled']:
                            self.db.execute("UPDATE v2_candidates SET status='invalidated' WHERE feature=?", (name,))
                    self.store._vector_cache.clear()
            self.policy = policy
            self.refresh_embedding()
            self._policy_input = copy.deepcopy(value)

    def refresh_embedding(self):
        from core.memory.StoreFactory import embedding_signature
        signature = embedding_signature(self.store_factory.resource_dir, self.policy)
        if signature != self._embedding_signature or self.store.half_life_days != self.policy.get('halfLifeDays', 14):
            _, self.embedding_status = self.store_factory.configure(self.store, self.policy)
            self._embedding_signature = signature

    def bind_grants(self, value, *, hashed=None):
        """Conservative invalidation on any credential/grant configuration change."""
        hashed = hashed or digest(value)
        if hashed == getattr(self, '_grants_digest', None):
            return
        old = self.db.execute('SELECT grants_digest FROM v2_state').fetchone()[0]
        if old != hashed:
            with self.db:
                self.db.execute('UPDATE v2_state SET grants_digest=? WHERE id=1', (hashed,))
                if old is not None:
                    self.db.execute('UPDATE v2_state SET epoch=epoch+1 WHERE id=1')
                    self.db.execute('UPDATE scopes SET generation=generation+1 WHERE account=? AND chat=?',
                                    (self.account, self.chat))

        self._grants_digest = hashed

    def expire_candidates(self, limit=32):
        """Commit time-based candidate expiry before checking request generations."""
        now = self.store.now()
        expired = []
        for feature in FEATURES:
            cutoff = now - self.policy[feature].get('maxAgeDays', 30) * 86400000
            rows = self.db.execute("SELECT c.id FROM v2_candidate_times t JOIN v2_candidates c ON c.id=t.candidate "
                "WHERE t.created<=? AND c.feature=? AND c.status IN ('pending','approved') ORDER BY t.created LIMIT ?",
                (cutoff, feature, limit-len(expired))).fetchall()
            expired.extend(r[0] for r in rows)
        if len(expired) < limit:
            expired.extend(r[0] for r in self.db.execute("SELECT c.id FROM v2_candidates c LEFT JOIN v2_candidate_times t "
                "ON t.candidate=c.id WHERE t.candidate IS NULL AND c.status IN ('pending','approved') LIMIT ?", (limit-len(expired),)))
        if expired:
            with self.db:
                self.db.executemany("UPDATE v2_candidates SET status='expired' WHERE id=?", [(cid,) for cid in expired])
                self.db.execute('UPDATE scopes SET generation=generation+1 WHERE account=? AND chat=?',
                                (self.account, self.chat))
                self.store._vector_cache.clear()
        return len(expired)

    def inertia_weight(self, memory_id):
        """Bounded, decaying support from independent, currently active user sources."""
        if not self.policy['enabled'] or not self.policy['inertia']['enabled']:
            return 1.0
        lifetime = self.policy['inertia'].get('maxAgeDays', 180) * 86400000
        now, strength = self.store.now(), 0.0
        rows = self.db.execute('SELECT sr.subject_id,sr.source_id,sr.observed_at FROM v2_signals i '
            'JOIN sources s ON s.memory_id=i.memory AND s.source_id=i.source '
            'JOIN source_records sr ON sr.account=? AND sr.chat=? AND sr.subject_id=s.subject_id '
            'AND sr.source_id=s.source_id WHERE i.memory=? AND sr.role=?',
            (self.account, self.chat, memory_id, 'user')).fetchall()
        for row in rows:
            age = max(0, now - row['observed_at'])
            if age < lifetime and self.source_active(row['subject_id'], row['source_id']):
                strength += 2 ** (-2 * age / lifetime)
        return 1.0 + min(strength, 4.0) * .05

    def internal(self, kind, external):
        external = text(external)
        row = self.db.execute('SELECT internal FROM v2_ids WHERE kind=? AND external=?', (kind, external)).fetchone()
        if row:
            return row[0]
        identifier = digest([kind, external])
        occupied = self.db.execute('SELECT external FROM v2_ids WHERE kind=? AND internal=?', (kind, identifier)).fetchone()
        if occupied and occupied[0] != external:
            raise APIError(409, 'identity_alias_conflict')
        return identifier

    def register_id(self, kind, external):
        internal = self.internal(kind, external)
        self.db.execute('INSERT OR IGNORE INTO v2_ids VALUES(?,?,?)', (kind, internal, external))
        return internal

    def external(self, kind, internal):
        row = self.db.execute('SELECT external FROM v2_ids WHERE kind=? AND internal=?', (kind, internal)).fetchone()
        if row is None:
            raise APIError(503, 'safety_fence_unavailable')
        return row[0]

    def source_active(self, subject, source):
        return (not source_is_revoked(self.store, self.account, self.chat, subject, source)
                and self.db.execute('SELECT 1 FROM v2_sources WHERE subject=? AND source=?', (subject, source)).fetchone() is not None)

    def check_generation(self, value):
        integer(value)
        current = self.versions()['memoryGeneration']
        if current != value:
            raise APIError(409, 'generation_conflict', {'expectedGeneration': value, 'currentGeneration': current})

    @property
    def receipt_retention_seconds(self):
        return integer((self.policy.get('retention') or {}).get('receiptSeconds', LIMITS['idempotencyRetentionSeconds']), 1, 2592000)

    def prune_retention(self, limit=256):
        """Bounded deletion; never prune pending outbox work or revocation fences."""
        integer(limit, 1, 256)
        cutoff = self.store.now() - self.receipt_retention_seconds * 1000
        expired = self.db.execute('SELECT principal,operation,key FROM v2_receipts WHERE created<=? ORDER BY created LIMIT ?',
                                  (cutoff, limit)).fetchall()
        with self.db:
            for principal, operation, key in expired:
                self._delete_receipt(principal, operation, key)
            processed = self.db.execute('DELETE FROM v2_outbox WHERE id IN (SELECT id FROM v2_outbox WHERE processed=1 ORDER BY id LIMIT ?)',
                                        (limit,)).rowcount
        return {'receipts': len(expired), 'processedOutbox': processed}

    def _delete_receipt(self, principal, operation, key):
        """Called inside the caller's transaction, also for an expired target key."""
        if operation == 'remember':
            row = self.db.execute('SELECT request FROM v2_receipt_core WHERE principal=? AND operation=? AND key=?',
                                  (principal, operation, key)).fetchone()
            ids = [digest([principal, key])] + ([row[0]] if row else [])
            for request in ids:
                for table in ('requests', 'perspective_requests'):
                    self.db.execute('DELETE FROM ' + table + ' WHERE account=? AND chat=? AND request_id=?',
                                    (self.account, self.chat, request))
        for table in ('v2_receipt_subjects', 'v2_receipt_core', 'v2_receipts'):
            self.db.execute('DELETE FROM ' + table + ' WHERE principal=? AND operation=? AND key=?',
                            (principal, operation, key))

    def receipt(self, principal, operation, body):
        key = text(body.get('idempotencyKey'), 160)
        integer(body.get('expectedGeneration'))
        row = self.db.execute('SELECT payload_hash,result,created FROM v2_receipts WHERE principal=? AND operation=? AND key=?',
                              (principal, operation, key)).fetchone()
        if row and row[2] <= self.store.now() - self.receipt_retention_seconds * 1000:
            # A large old backlog cannot prevent reuse of this expired key just
            # because it was outside this request's general cleanup budget.
            with self.db:
                self._delete_receipt(principal, operation, key)
            row = None
        if row:
            authorized = set(getattr(self, 'authorized_subjects', []))
            previous_subjects = {r[0] for r in self.db.execute(
                'SELECT subject FROM v2_receipt_subjects WHERE principal=? AND operation=? AND key=?',
                (principal, operation, key))}
            if previous_subjects - authorized:
                raise APIError(403, 'forbidden')
            if row[0] != digest(body):
                raise APIError(409, 'idempotency_key_reused')
            # Mutation receipts only contain identifiers and status, never source text.
            return {**json.loads(row[1]), 'idempotentReplay': True}
        self.check_generation(body['expectedGeneration'])
        return None

    def save_receipt(self, principal, operation, body, result, *, subjects=None, core_request_id=None):
        # A receipt is governed by the subjects it actually touched, not every
        # subject that happened to be in the caller's grant at commit time.
        if subjects is None:
            records = body.get('items', []) if operation == 'remember' else body.get('sourceRefs', [])
            subjects = {record['subjectId'] for record in records}
        self.db.execute('INSERT INTO v2_receipts VALUES(?,?,?,?,?,?)',
                        (principal, operation, body['idempotencyKey'], digest(body), canonical(result), self.store.now()))
        if core_request_id:
            self.db.execute('INSERT OR REPLACE INTO v2_receipt_core VALUES(?,?,?,?)', (principal,operation,body['idempotencyKey'],core_request_id))
        self.db.executemany('INSERT INTO v2_receipt_subjects VALUES(?,?,?,?)',
            [(principal, operation, body['idempotencyKey'], subject) for subject in subjects])

    def prepare_remember(self, body, subjects, grant):
        items = body.get('items')
        if not isinstance(items, list) or not 1 <= len(items) <= LIMITS['rememberItems']:
            raise APIError(400, 'invalid_request')
        records = body.get('sourceRecords', [])
        if not isinstance(records, list) or len(records) > LIMITS['sourceRecords']:
            raise APIError(400, 'invalid_request')
        prepared, registry = [], {}
        for record in records:
            fields(record, ('subjectId', 'sourceId', 'kind', 'observedAt', 'content', 'supersedes'),
                   ('subjectId', 'sourceId', 'kind', 'observedAt', 'content'))
            if record['subjectId'] not in subjects:
                raise APIError(403, 'forbidden')
            sid, source = self.internal('subject', record['subjectId']), self.internal('source', record['sourceId'])
            if source_is_revoked(self.store, self.account, self.chat, sid, source):
                raise APIError(409, 'source_revoked')
            content = content_text(record['content'], LIMITS['sourceRecordChars'])
            if len(content.encode()) > LIMITS['sourceRecordBytes'] or _contains_sensitive(content):
                raise APIError(400, 'invalid_request')
            text(record['kind'], 128)
            if 'supersedes' in record:
                previous = record['supersedes']
                fields(previous, ('subjectId', 'sourceId'), ('subjectId', 'sourceId'))
                if previous['subjectId'] != record['subjectId']:
                    raise APIError(400, 'invalid_request')
                if not self.source_active(sid, self.internal('source', previous['sourceId'])):
                    raise APIError(404, 'resource_unavailable')
            try:
                at = datetime.fromisoformat(record['observedAt'].replace('Z', '+00:00'))
                if at.tzinfo is None:
                    raise ValueError()
                observed = int(at.timestamp() * 1000)
                if not 0 < observed <= self.store.now() + 60000:
                    raise ValueError()
            except (ValueError, AttributeError, TypeError, OverflowError):
                raise APIError(400, 'invalid_request') from None
            hashed = digest(record)
            existing = self.db.execute('SELECT payload_hash FROM v2_sources WHERE subject=? AND source=?', (sid, source)).fetchone()
            if existing and existing[0] != hashed or (sid, source) in registry and registry[sid, source][0] != hashed:
                raise APIError(409, 'source_conflict')
            role = grant.get('sourceRole', 'unknown')
            if role not in ('user', 'assistant', 'third-party', 'system', 'unknown'):
                raise APIError(503, 'store_unavailable')
            registry[sid, source] = (hashed, record, role)
            prepared.append({'subjectId': sid, 'sourceId': source, 'text': content, 'observedAt': observed, 'role': role})
        out, client_ids = [], set()
        used = set()
        for item in items:
            fields(item, ('clientItemId', 'subjectId', 'kind', 'content', 'sourceRefs', 'slot', 'supersedes'),
                   ('subjectId', 'kind', 'content', 'sourceRefs'))
            if item['subjectId'] not in subjects:
                raise APIError(403, 'forbidden')
            if item['kind'] not in V2Contract().kinds:
                raise APIError(400, 'invalid_request')
            content = content_text(item['content'], self.store.content_max)
            if _contains_sensitive(content):
                raise APIError(400, 'invalid_request')
            refs = item['sourceRefs']
            if not isinstance(refs, list) or not self.store.contract.source_ref_min <= len(refs) <= self.store.contract.source_ref_max:
                raise APIError(400, 'invalid_request')
            sid = self.internal('subject', item['subjectId'])
            sources = []
            for ref in refs:
                fields(ref, ('subjectId', 'sourceId'), ('subjectId', 'sourceId'))
                if ref['subjectId'] != item['subjectId']:
                    raise APIError(400, 'invalid_request')
                source = self.internal('source', ref['sourceId'])
                if source_is_revoked(self.store, self.account, self.chat, sid, source):
                    raise APIError(409, 'source_revoked')
                if (sid, source) not in registry and not self.source_active(sid, source):
                    raise APIError(404, 'resource_unavailable')
                sources.append(source)
                used.add((sid, source))
            if 'clientItemId' in item:
                cid = text(item['clientItemId'])
                if cid in client_ids:
                    raise APIError(400, 'invalid_request')
                client_ids.add(cid)
            row = {'subjectId': sid, 'subject': 'registered subject', 'kind': item['kind'],
                   'content': content, 'sourceIds': sources}
            if 'slot' in item:
                row['slot'] = text(item['slot'], 120)
            if 'supersedes' in item:
                target = self.db.execute('SELECT subject_id,perspective FROM memories WHERE id=?', (text(item['supersedes']),)).fetchone()
                if target is None or target[0] != sid or target[1] != body.get('perspective', 'self'):
                    raise APIError(404, 'resource_unavailable')
                row['supersedes'] = item['supersedes']
            out.append(row)
        if set(registry) - used:
            raise APIError(400, 'invalid_request')
        return out, prepared, registry

    def remember(self, principal, body, subjects, grant):
        for item in body.get('items', []):
            if not isinstance(item, dict) or item.get('subjectId') not in subjects:
                raise APIError(403, 'forbidden')
        replay = self.receipt(principal, 'remember', body)
        if replay:
            return replay
        items, records, registry = self.prepare_remember(body, subjects, grant)
        result = {}
        core_request_id = digest([principal, body['idempotencyKey'], body['expectedGeneration']])
        def committed(response):
            if len(response['memoryIds']) != len(items) or response.get('rejected') or response.get('sourceRecordsSkippedSensitive'):
                raise APIError(409, 'source_revoked')
            generation = body['expectedGeneration'] + 1
            self.db.execute('UPDATE scopes SET generation=? WHERE account=? AND chat=?',
                            (generation, self.account, self.chat))
            response['generation'] = generation
            for mid in response['memoryIds']:
                self.db.execute('UPDATE memories SET generation=? WHERE id=?', (generation, mid))
            for item in body['items']:
                self.register_id('subject', item['subjectId'])
                for ref in item['sourceRefs']:
                    self.register_id('source', ref['sourceId'])
            for (sid, source), (hashed, record, role) in registry.items():
                metadata = {k: v for k, v in record.items() if k != 'content'}
                metadata.update(producer=principal, role=role, payloadHash=hashed)
                self.db.execute('INSERT OR IGNORE INTO v2_sources VALUES(?,?,?,?)',
                                (sid, source, hashed, canonical(metadata)))
            result.update(memoryIds=response['memoryIds'], committedGeneration=response['generation'],
                          accepted=[{'clientItemId': item.get('clientItemId'), 'memoryId': mid, 'epistemicStatus': 'asserted'}
                                    for item, mid in zip(body['items'], response['memoryIds'])],
                          derivedWork={'scheduled': any(self.policy[n]['enabled'] for n in FEATURES)}, idempotentReplay=False)
            self.save_receipt(principal, 'remember', body, result, core_request_id=core_request_id)
        response = self.store.remember({**self.context, 'perspective': body.get('perspective', 'self'),
            'expectedGeneration': body['expectedGeneration'], 'requestId': core_request_id,
            'items': items, 'sourceRecords': records}, commit_hook=committed)
        if response.get('stale'):
            self.check_generation(body['expectedGeneration'])
        # Finite synchronous local work: no queue survives a policy shutdown.
        try:
            self.run_local_rules(response['memoryIds'], body.get('perspective', 'self'))
        except Exception:
            self.db.rollback()
            result['derivedWork'] = {'scheduled': False, 'status': 'failed'}
            with self.db:
                self.db.execute('UPDATE v2_receipts SET result=? WHERE principal=? AND operation=? AND key=?',
                    (canonical(result), principal, 'remember', body['idempotencyKey']))
        return result

    def provenance(self, mid, subject):
        rows = self.db.execute('SELECT source_id FROM sources WHERE memory_id=? AND subject_id=?', (mid, subject)).fetchall()
        return [{'subjectId': self.external('subject', subject), 'sourceId': self.external('source', row[0])}
                for row in rows if self.source_active(subject, row[0])]

    def item(self, row):
        provenance = self.provenance(row['id'], row['subject_id'])
        if not provenance:
            return None
        metadata = self.store._memory_metadata(row, self.account, self.chat)
        return {'memoryId': row['id'], 'subjectId': self.external('subject', row['subject_id']),
                'kind': row['kind'], 'content': row['content'], 'slot': row['slot'],
                'epistemicStatus': 'asserted', 'claimState': 'supported' if metadata.get('claimState') == 'current' else metadata.get('claimState', 'unverified'), 'provenance': provenance,
                'evidenceIds': [self.evidence_id(row['id'], p) for p in provenance]}

    @staticmethod
    def evidence_id(mid, ref):
        return 'ev_' + digest([mid, ref])

    def visible(self, subjects, perspective):
        internal = [self.internal('subject', s) for s in subjects]
        marks = ','.join('?' for _ in internal)
        return self.db.execute('SELECT ' + MEMORY_COLUMNS + ' FROM memories m WHERE account=? AND chat=? AND perspective=? AND active=1 '
            'AND subject_id IN (' + marks + ') AND NOT EXISTS(SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id)',
            (self.account, self.chat, perspective, *internal)).fetchall()

    def recall_views(self, body, subjects, perspectives):
        if len(perspectives) == 1:
            result = self.recall({**body, 'perspective':perspectives[0]}, subjects)
            return {**result, 'perspectives':perspectives}
        limit = integer(body.get('limit', 6), 1, 24)
        groups = [(view, self.recall({**body, 'perspective':view, 'limit':24}, subjects)) for view in perspectives]
        from memory_core.view_merge import stratified_merge
        selected, allocation = stratified_merge([(view,result['items']) for view,result in groups], limit)
        count = sum(len(result['items']) for _,result in groups)
        return {'items':selected, 'inferences':[item for _, result in groups for item in result['inferences']],
                'abstain':not selected, 'perspectives':perspectives, 'coverage':'partial',
                'truncated':count>limit or any(result['truncated'] for _,result in groups),
                'retrieval':{'mode':'cross-view', 'ranking':'local RRF ranks; stratified selection, no cross-view score comparison',
                             'allocation':allocation,
                             'views':{view:result['retrieval'] for view,result in groups}}}

    def recall(self, body, subjects):
        query = content_text(body.get('query'), self.store.contract.query_max)
        limit = integer(body.get('limit', 6), 1, 24)
        internal = [self.internal('subject', s) for s in subjects]
        perspective = body.get('perspective', 'self')
        batch_size = integer((self.policy.get('embedding') or {}).get('reindexBatchSize', 64), 1, 256)
        indexing = {'status': 'disabled' if not self.store.embedder else 'ready', 'updated': 0, 'remaining': None}
        expected = self.versions()['memoryGeneration']
        response = self.store.recall({**self.context, 'perspective': perspective,
            'subjectIds': internal, 'query': query, 'limit': 24,
            'expectedGeneration': expected})
        if response.get('stale') or response.get('generation') != expected:
            # A stale internal read is not evidence of an empty memory scope.
            # Do not queue indexing, infer, decorate, or release a no-match DTO.
            raise APIError(503, 'store_generation_mismatch', {
                'expectedGeneration': expected, 'storeGeneration': response.get('generation')})
        if self.store.embedder:
            pending = self.db.execute('SELECT COUNT(*) FROM memories WHERE account=? AND chat=? AND perspective=? '
                'AND active=1 AND NOT EXISTS(SELECT 1 FROM memory_archives a WHERE a.memory_id=memories.id) '
                'AND EXISTS(SELECT 1 FROM sources s WHERE s.memory_id=memories.id) AND subject_id IN (' + ','.join('?' for _ in internal) + ') '
                'AND (model IS NULL OR model<>? OR dimension IS NULL OR dimension<>? OR (vector_blob IS NULL AND vector IS NULL))',
                (self.account,self.chat,perspective,*internal,str(self.store.embedder.name),int(self.store.embedder.dimension))).fetchone()[0]
            indexing.update(status='queued' if pending else 'ready', remaining=pending)
            if pending:
                if self.indexer is None:
                    from memory_core.indexing import EmbeddingIndexer
                    self.indexer = EmbeddingIndexer(self)
                accepted = self.indexer.submit({**self.context,'subjectIds':internal,'perspective':perspective},batch_size)
                if not accepted: indexing['status']='queue_full'
        selected = self._recall_items(response['items'], subjects, perspective)
        selected.sort(key=lambda item: item.pop('_rank'), reverse=True)
        items = selected[:limit]
        return self.register_released_evidence({'items': items, 'inferences': self.inferences(body, subjects), 'abstain': not items,
                'coverage': 'partial', 'truncated': len(selected) > limit or response.get('budgetExhausted', False),
                'retrieval': {'mode': 'hybrid' if self.store.embedder else 'lexical',
                    'pipeline': {'engine':'memory-core','legacyPipeline':False,'planning':'not_applied',
                                 'coverageExpansion':'not_applied','coverage':'partial'},
                    'embedding': dict(self.embedding_status), 'semanticThreshold': self.store.semantic_threshold,
                    'indexing': indexing, 'degraded': response.get('degraded', True)}}, perspective)

    def _recall_items(self, hits, subjects, perspective):
        """Reuse Core's live provenance; batch public-ID/claim/inertia decoration."""
        if not hits:
            return []
        from core.memory.SourceTracing import normalize_source_id
        allowed = {self.internal('subject', value) for value in subjects}
        by_id = {hit['id']: hit for hit in hits if hit['subjectId'] in allowed}
        if not by_id:
            return []
        mids = list(by_id)
        marks = ','.join('?' for _ in mids)
        args = (self.account, self.chat, perspective, *mids)
        rows = self.db.execute('SELECT m.id,m.subject_id,m.kind,m.content,m.slot,public.external AS public_subject,'
            'c.claim_state FROM memories m JOIN v2_ids public ON public.kind=\'subject\' AND public.internal=m.subject_id '
            'LEFT JOIN memory_claims c ON c.memory_id=m.id WHERE m.account=? AND m.chat=? AND m.perspective=? '
            'AND m.active=1 AND m.id IN (' + marks + ')', args).fetchall()
        refs = {mid: [] for mid in mids}
        source_rows = self.db.execute('SELECT s.memory_id,s.subject_id,s.source_id,p.external AS public_source '
            'FROM sources s JOIN v2_sources v ON v.subject=s.subject_id AND v.source=s.source_id '
            'JOIN v2_ids p ON p.kind=\'source\' AND p.internal=s.source_id '
            'WHERE s.account=? AND s.chat=? AND s.memory_id IN (' + marks + ')', (self.account, self.chat, *mids)).fetchall()
        admissible = {(mid, ref['subjectId'], ref['sourceId']) for mid, hit in by_id.items() for ref in hit['sourceReferences']}
        public_subjects = {r['subject_id']: r['public_subject'] for r in rows}
        for row in source_rows:
            key = (row['memory_id'], row['subject_id'], normalize_source_id(row['source_id'], allow_legacy=True))
            if key in admissible and row['subject_id'] in public_subjects:
                refs[row['memory_id']].append({'subjectId': public_subjects[row['subject_id']], 'sourceId': row['public_source']})
        strength = {}
        if self.policy['enabled'] and self.policy['inertia']['enabled']:
            lifetime = self.policy['inertia'].get('maxAgeDays', 180) * 86400000
            signals = self.db.execute('SELECT DISTINCT i.memory,s.subject_id,s.source_id,sr.observed_at '
                'FROM v2_signals i JOIN sources s ON s.memory_id=i.memory AND s.source_id=i.source '
                'JOIN source_records sr ON sr.account=s.account AND sr.chat=s.chat AND sr.subject_id=s.subject_id '
                'AND sr.source_id=s.source_id WHERE s.account=? AND s.chat=? AND sr.role=\'user\' '
                'AND i.memory IN (' + marks + ')', (self.account, self.chat, *mids)).fetchall()
            for row in signals:
                age = max(0, self.store.now() - row['observed_at'])
                if age < lifetime and (row['memory'], row['subject_id'], row['source_id']) in admissible:
                    strength[row['memory']] = strength.get(row['memory'], 0) + 2 ** (-2 * age / lifetime)
        result = []
        for row in rows:
            mid = row['id']
            if not refs[mid]:
                continue
            hit = by_id[mid]
            result.append({'memoryId': mid, 'subjectId': row['public_subject'], 'kind': row['kind'],
                'content': row['content'], 'slot': row['slot'], 'epistemicStatus': 'asserted',
                'claimState': 'supported' if row['claim_state'] in (None, 'current') else row['claim_state'],
                'provenance': refs[mid], 'evidenceIds': [self.evidence_id(mid, ref) for ref in refs[mid]],
                 'perspective': perspective,
                'score':hit.get('score', 0) * (1 + min(strength.get(mid, 0), 4) * .05),
                'scoreDisplay':min(1.,hit.get('scoreDisplay',0) * (1 + min(strength.get(mid, 0), 4) * .05)),
                'scoreBreakdown':{**hit.get('scoreBreakdown',{}), 'v2InertiaMultiplier':1 + min(strength.get(mid,0),4)*.05},
                'retrievalSignals': {'lexicalHit': hit.get('lexicalHit', False), 'semanticScore': hit.get('semanticScore'),
                                     'partialHit':hit.get('partialHit',False), 'partialCoverage':hit.get('partialCoverage'),
                                     'partialKind':hit.get('partialKind'), 'componentCoverage':hit.get('componentCoverage')},
                '_rank': hit.get('score', 0) * (1 + min(strength.get(mid, 0), 4) * .05)})
        return result

    def working_set(self, body, subjects):
        text(body.get('needKey'), 128)
        selectors = body.get('selectors')
        if not isinstance(selectors, list) or not 1 <= len(selectors) <= 12:
            raise APIError(400, 'invalid_selector')
        limit, remaining = integer(body.get('limit', 12), 1, 24), integer(body.get('maxChars', 6000), 0, 16000)
        rows = self.visible(subjects, body.get('perspective', 'self'))
        selected, missing = {}, []
        for selector in selectors:
            fields(selector, ('subjectId', 'kind', 'slot'), ('subjectId', 'kind'))
            if selector['subjectId'] not in subjects:
                raise APIError(403, 'forbidden')
            if selector['kind'] not in V2Contract().kinds:
                raise APIError(400, 'invalid_selector')
            if 'slot' in selector:
                text(selector['slot'], 120)
            matches = [r for r in rows if r['subject_id'] == self.internal('subject', selector['subjectId'])
                       and r['kind'] == selector['kind'] and ('slot' not in selector or r['slot'] == selector['slot'])]
            found = [self.item(r) for r in matches]
            found = [r for r in found if r]
            if not found:
                missing.append(selector)
            for item in found:
                selected[item['memoryId']] = item
        items, truncated = [], False
        for item in selected.values():
            if len(items) >= limit or len(item['content']) > remaining:
                truncated = True
                continue
            remaining -= len(item['content'])
            items.append(item)
        inferences = []
        for candidate in self.inferences(body, subjects):
            if not set(candidate['provenance']['dependencies']).intersection(selected):
                continue
            if len(items) + len(inferences) >= limit or len(candidate['content']) > remaining:
                truncated = True
                continue
            remaining -= len(candidate['content'])
            inferences.append(candidate)
        return self.register_released_evidence({'items': items, 'inferences': inferences, 'missingSelectors': missing,
                'coverage': 'partial' if missing or truncated else 'complete', 'truncated': truncated,
                'evidenceRefs': sorted({ref for item in items + inferences for ref in item['evidenceIds']})}, body.get('perspective', 'self'))

    def register_released_evidence(self, data, perspective):
        """Register bounded locators for already-released IDs, never scan a subject."""
        ids, mids = set(), set()
        def visit(value):
            if isinstance(value, dict):
                if isinstance(value.get('memoryId'), str): mids.add(value['memoryId'])
                if isinstance(value.get('evidenceId'), str) and value['evidenceId'].startswith('ev_'): ids.add(value['evidenceId'])
                for key in ('memoryIds', 'dependencies'):
                    if isinstance(value.get(key), list): mids.update(x for x in value[key] if isinstance(x, str))
                for key in ('evidenceIds', 'evidenceRefs'):
                    if isinstance(value.get(key), list): ids.update(x for x in value[key] if isinstance(x, str) and x.startswith('ev_'))
                for child in value.values(): visit(child)
            elif isinstance(value, list):
                for child in value: visit(child)
        visit(data)
        if not ids or not mids:
            return data
        mids = sorted(mids)
        with self.db:
            for start in range(0, len(mids), 256):
                batch = mids[start:start+256]
                rows = self.db.execute('SELECT s.memory_id,s.subject_id,s.source_id,sub.external AS public_subject,'
                    'src.external AS public_source FROM sources s JOIN memories m ON m.id=s.memory_id '
                    'JOIN v2_ids sub ON sub.kind=\'subject\' AND sub.internal=s.subject_id '
                    'JOIN v2_ids src ON src.kind=\'source\' AND src.internal=s.source_id '
                    'WHERE s.account=? AND s.chat=? AND m.perspective=? AND s.memory_id IN (' + ','.join('?' for _ in batch) + ')',
                    (self.account, self.chat, perspective, *batch)).fetchall()
                for row in rows:
                    ref = {'subjectId': row['public_subject'], 'sourceId': row['public_source']}
                    eid = self.evidence_id(row['memory_id'], ref)
                    if eid in ids:
                        self.db.execute('INSERT OR IGNORE INTO v2_memory_evidence VALUES(?,?,?,?,?)',
                            (eid, row['memory_id'], row['subject_id'], row['source_id'], perspective))
        return data

    def evidence(self, body, subjects):
        if ('memoryIds' in body) == ('evidenceIds' in body):
            raise APIError(400, 'invalid_selector')
        ids = strings(body.get('memoryIds', body.get('evidenceIds')), maximum=12)
        limit = integer(body.get('limit', 4), 0, 8)
        remaining = integer(body.get('maxChars', 1200), 0, 4000)
        items, truncated = [], False
        perspective = body.get('perspective', 'self')
        if 'memoryIds' in body:
            mids = ids
        else:
            mids = [r[0] for r in self.db.execute('SELECT DISTINCT memory FROM v2_memory_evidence WHERE perspective=? AND id IN ('
                + ','.join('?' for _ in ids) + ')', (perspective, *ids))]
        if not mids:
            return {'items': [], 'truncated': False}
        internal = [self.internal('subject', s) for s in subjects]
        rows = self.db.execute('SELECT ' + MEMORY_COLUMNS + ' FROM memories m WHERE account=? AND chat=? AND perspective=? '
            'AND active=1 AND id IN (' + ','.join('?' for _ in mids) + ') AND subject_id IN (' + ','.join('?' for _ in internal) + ') '
            'AND NOT EXISTS(SELECT 1 FROM memory_archives a WHERE a.memory_id=m.id)',
            (self.account, self.chat, perspective, *mids, *internal)).fetchall()
        for row in rows:
            refs = self.provenance(row['id'], row['subject_id'])
            count = 0
            for ref in refs:
                eid = self.evidence_id(row['id'], ref)
                if not (row['id'] in ids if 'memoryIds' in body else eid in ids):
                    continue
                if count >= limit and limit != 0:
                    truncated = True
                    continue
                count += 1
                source = self.internal('source', ref['sourceId'])
                raw = self.db.execute('SELECT text FROM source_records WHERE subject_id=? AND source_id=?', (row['subject_id'], source)).fetchone()
                metadata = json.loads(self.db.execute('SELECT metadata FROM v2_sources WHERE subject=? AND source=?', (row['subject_id'], source)).fetchone()[0])
                excerpt = raw[0][:remaining] if raw and limit else ''
                remaining -= len(excerpt)
                original = raw[0][:remaining] if raw and body.get('includeOriginal') and limit else ''
                remaining -= len(original)
                cut = bool(raw and (len(excerpt) < len(raw[0]) or body.get('includeOriginal') and len(original) < len(raw[0])))
                items.append({'evidenceId': eid, 'sourceRef': ref, 'memoryIds': [row['id']],
                    'kind': metadata['kind'], 'observedAt': metadata['observedAt'], 'producer': metadata['producer'],
                    'derivedFrom': [], 'excerpt': excerpt, **({'original': original} if body.get('includeOriginal') else {}),
                    'availability': 'available' if raw else 'unavailable', 'truncated': cut})
                truncated |= cut
        return self.register_released_evidence({'items': items, 'truncated': truncated}, perspective)

    def forget(self, principal, body, subjects):
        selector = body.get('selector')
        fields(selector, ('memoryIds', 'subjectIds'))
        if len(selector) != 1:
            raise APIError(400, 'invalid_selector')
        key = next(iter(selector))
        ids = strings(selector[key], maximum=100 if key == 'memoryIds' else 32)
        targets = []
        if key == 'subjectIds':
            if set(ids) - set(subjects):
                raise APIError(403, 'forbidden')
            targets = [{'subjectId': self.internal('subject', sid)} for sid in ids]
            touched_subjects = set(ids)
        else:
            # Archived/superseded versions still identify a forgettable lineage.
            # Authorize those rows without exposing them through normal recall.
            internal = [self.internal('subject', sid) for sid in subjects]
            rows = self.db.execute('SELECT id,subject_id FROM memories WHERE account=? AND chat=? AND perspective=? '
                'AND subject_id IN (' + ','.join('?' for _ in internal) + ')',
                (self.account, self.chat, body.get('perspective', 'self'), *internal)).fetchall()
            allowed = {r['id'] for r in rows}
            touched_subjects = {self.external('subject', r['subject_id']) for r in rows if r['id'] in ids}
            # Retrying already deleted IDs is allowed only through a stored receipt.
            targets = [{'memoryId': mid} for mid in ids]
            if set(ids) - allowed:
                replay = self.receipt(principal, 'forget', body)
                if replay:
                    return replay
                raise APIError(404, 'resource_unavailable')
        replay = self.receipt(principal, 'forget', body)
        if replay:
            return replay
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            forgotten = set()
            for target in targets:
                result = self.store.forget({**self.context, **target, 'perspective': body.get('perspective', 'self')}, transaction=False)
                forgotten.update(result['memoryIds'])
            # One batch is one public generation, even if legacy routines touched multiple selectors.
            self.db.execute('UPDATE scopes SET generation=? WHERE account=? AND chat=?',
                            (body['expectedGeneration']+1, self.account, self.chat))
            affected_derived = self.invalidate_candidates(forgotten)
            epoch = self.bump_epoch('forget', {'memoryIds': sorted(forgotten)})
            data = {'forgottenCount': len(forgotten), 'affectedDerivedCount': affected_derived,
                    'cleanupStatus': 'pending', 'committedGeneration': self.versions()['memoryGeneration']}
            self.save_receipt(principal, 'forget', body, data, subjects=touched_subjects)
        return data

    def revoke(self, principal, body, subjects):
        refs = body.get('sourceRefs')
        if not isinstance(refs, list) or not 1 <= len(refs) <= 96:
            raise APIError(400, 'invalid_request')
        targets = set()
        for ref in refs:
            fields(ref, ('subjectId', 'sourceId'), ('subjectId', 'sourceId'))
            if ref['subjectId'] not in subjects:
                raise APIError(403, 'forbidden')
            targets.add((self.internal('subject', ref['subjectId']), self.internal('source', ref['sourceId'])))
        replay = self.receipt(principal, 'revoke-source', body)
        if replay:
            return replay
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            for sid, source in targets:
                result = _revoke_scoped(self.store, self.account, self.chat, sid, source,
                                       self.versions()['memoryGeneration'], transaction=False)
                self.invalidate_candidates(result.get('memoryIds', []) + result.get('reevaluatedMemoryIds', []))
            self.db.execute('UPDATE scopes SET generation=? WHERE account=? AND chat=?',
                            (body['expectedGeneration']+1, self.account, self.chat))
            self.bump_epoch('revoke-source', {'sourceRefs': refs})
            data = {'revokedCount': len(targets), 'committedGeneration': self.versions()['memoryGeneration'],
                    'safetyCommitted': True, 'cleanupStatus': 'pending'}
            self.save_receipt(principal, 'revoke-source', body, data)
        return data

    def bump_epoch(self, kind, payload):
        self.db.execute('UPDATE v2_state SET epoch=epoch+1 WHERE id=1')
        epoch = self.versions()['revocationEpoch']
        self.db.execute('INSERT INTO v2_outbox(epoch,kind,payload) VALUES(?,?,?)', (epoch, kind, canonical(payload)))
        return epoch

    def source_status(self, body, subjects):
        sid = body.get('subjectId')
        if sid not in subjects:
            raise APIError(403, 'forbidden')
        internal = self.internal('subject', sid)
        ids = strings(body.get('sourceIds'), maximum=96)
        return {'items': [{'sourceId': source, 'subjectId': sid, 'status':
            'revoked' if source_is_revoked(self.store, self.account, self.chat, internal, self.internal('source', source))
            else 'active' if self.source_active(internal, self.internal('source', source)) else 'unavailable'} for source in ids]}

    def invalidate_candidates(self, ids):
        ids = set(ids)
        affected = 0
        for row in self.db.execute("SELECT id,dependencies FROM v2_candidates WHERE status IN ('pending','approved')").fetchall():
            if ids.intersection(json.loads(row[1])):
                self.db.execute("UPDATE v2_candidates SET status='invalidated',content='' WHERE id=?", (row[0],))
                affected += 1
        for mid in ids:
            self.db.execute('DELETE FROM v2_signals WHERE memory=?', (mid,))
            self.db.execute('DELETE FROM v2_memory_evidence WHERE memory=?', (mid,))
        return affected

    def run_local_rules(self, ids, perspective):
        from memory_core.reflection import LocalRuleBackend
        if not self.policy['enabled']:
            return
        backend = LocalRuleBackend()
        version = backend.rule_version
        generation = self.versions()['memoryGeneration']
        revision = self.versions()['policyRevision']
        run = digest([version, generation, sorted(ids), revision])
        if self.db.execute('SELECT 1 FROM v2_rule_runs WHERE id=?', (run,)).fetchone():
            return
        made = 0
        rule_status = 'complete'
        inputs, checks = {}, []
        with self.db:
            self._candidate_schema()
            for mid in ids[:12]:
                row = self.db.execute('SELECT ' + MEMORY_COLUMNS + ' FROM memories WHERE id=? AND active=1', (mid,)).fetchone()
                if row is None or not self.item(row):
                    continue
                refs = self.provenance(mid, row['subject_id'])
                if self.policy['inertia']['enabled']:
                    for ref in refs:
                        source = self.internal('source', ref['sourceId'])
                        metadata = json.loads(self.db.execute('SELECT metadata FROM v2_sources WHERE subject=? AND source=?',
                                                             (row['subject_id'], source)).fetchone()[0])
                        if metadata.get('role') == 'user':
                            self.db.execute('INSERT OR IGNORE INTO v2_signals VALUES(?,?)', (mid, source))
                if self.policy['gestalt']['enabled'] and row['kind'] in ('event', 'commitment') and not row['slot']:
                    checks.append({'feature': 'gestalt', 'reason': 'missing_task_context',
                        'content': '此事项缺少明确任务槽位；需要补充上下文，不能假定已有约定。',
                        'dependencies': [mid], 'subjectId': self.external('subject', row['subject_id']),
                        'perspective': perspective, 'sourceRefs': refs, 'confidence': .5})
                if self.policy['reflection']['enabled']:
                    inputs[mid] = self._rule_memory(row)
                    peers = self.db.execute('SELECT ' + MEMORY_COLUMNS + ' FROM memories WHERE account=? AND chat=? AND subject_id=? '
                        'AND perspective=? AND slot=? AND id<>? AND active=1 ORDER BY id LIMIT 8',
                        (self.account, self.chat, row['subject_id'], perspective, row['slot'], mid)).fetchall() if row['slot'] else []
                    for peer in peers:
                        if self.item(peer):
                            inputs[peer['id']] = self._rule_memory(peer)
            if self.policy['reflection']['enabled']:
                input_limit = self.policy['reflection'].get('maxInputs', 96)
                outcome = backend.evaluate(list(inputs.values())[:input_limit], now_ms=self.store.now(),
                    max_candidates=self.policy['reflection'].get('maxCandidates', 24))
                if outcome['truncated'] or len(inputs) > input_limit:
                    rule_status = 'partial'
                checks.extend(outcome['candidates'])
            counts = {}
            for candidate in checks:
                feature, reason, deps = candidate['feature'], candidate['reason'], candidate['dependencies']
                if counts.get(feature, 0) >= self.policy[feature].get('maxCandidates', 24):
                    rule_status = 'partial'
                    continue
                counts[feature] = counts.get(feature, 0) + 1
                # A later policy revision cannot admit an old in-flight result.
                if self.versions()['policyRevision'] != revision or not self.policy['enabled'] or not self.policy[feature]['enabled']:
                    continue
                provenance = {'sourceRefs': candidate['sourceRefs'], 'dependencies': deps,
                              'confidence': candidate.get('confidence', .5), 'ruleVersion': version}
                cid = 'candidate_' + digest([feature, reason, deps, provenance, version, revision])
                changed = self.db.execute("INSERT OR IGNORE INTO v2_candidates VALUES(?,?,?,?,?,?,?,'pending',?,?,?)",
                    (cid, feature, self.internal('subject', candidate['subjectId']), perspective,
                     candidate['content'], reason, canonical(deps), version, revision, generation)).rowcount
                if changed:
                    self.db.execute('INSERT INTO v2_candidate_provenance VALUES(?,?,NULL,NULL)', (cid, canonical(provenance)))
                    self.db.execute('INSERT INTO v2_candidate_times VALUES(?,?)', (cid, self.store.now()))
                made += max(0, changed)
            self.db.execute('INSERT INTO v2_rule_runs VALUES(?,?,?,?,?)', (run, version, generation, made, rule_status))

    def _candidate_schema(self):
        # Additive table; old candidate rows remain readable after dependency checks.
        self.db.execute('CREATE TABLE IF NOT EXISTS v2_candidate_provenance('
            'candidate TEXT PRIMARY KEY, provenance TEXT NOT NULL, reviewer TEXT, reviewed_generation INTEGER)')

    def _rule_memory(self, row):
        item = self.item(row)
        refs = []
        for ref in item['provenance']:
            metadata = json.loads(self.db.execute('SELECT metadata FROM v2_sources WHERE subject=? AND source=?',
                (row['subject_id'], self.internal('source', ref['sourceId']))).fetchone()[0])
            refs.append({**ref, 'role': metadata.get('role', 'unknown'), 'status': 'active'})
        return {**item, 'perspective': row['perspective'], 'supersedes': row['supersedes'], 'sourceRefs': refs}

    def _candidate_current(self, row):
        created = self.db.execute('SELECT created FROM v2_candidate_times WHERE candidate=?', (row['id'],)).fetchone()
        if created is None or self.store.now() - created[0] >= self.policy[row['feature']].get('maxAgeDays', 30) * 86400000:
            return None  # Logical expiry is immediate, even if physical cleanup is delayed.
        if not self.policy['enabled'] or not self.policy[row['feature']]['enabled']:
            return None
        if row['policy_revision'] != self.versions()['policyRevision']:
            return None
        deps, evidence = json.loads(row['dependencies']), []
        for mid in deps:
            donor = self.db.execute('SELECT ' + MEMORY_COLUMNS + ' FROM memories WHERE id=? AND active=1', (mid,)).fetchone()
            item = self.item(donor) if donor else None
            if item is None or donor['subject_id'] != row['subject'] or donor['perspective'] != row['perspective']:
                return None
            evidence.extend(item['evidenceIds'])
        provenance = self.db.execute('SELECT provenance FROM v2_candidate_provenance WHERE candidate=?', (row['id'],)).fetchone()
        if provenance is None:
            # Pre-upgrade candidates did not pin source revisions; rerun rules.
            return None
        provenance = json.loads(provenance[0])
        if any(e['repoId'] not in getattr(self, 'authorized_ast_repos', set())
               for e in provenance.get('structureEvidence', [])):
            return None
        for ref in provenance['sourceRefs']:
            if provenance.get('structureEvidence') and ref['subjectId'] not in getattr(self, 'authorized_subjects', []):
                return None
            if not self.source_active(self.internal('subject', ref['subjectId']), self.internal('source', ref['sourceId'])):
                return None
        evidence.extend(e['evidenceId'] for e in provenance.get('structureEvidence', []))
        return sorted(set(evidence)), provenance

    def inferences(self, body, subjects):
        if not body.get('includeInferences', False) or not self.policy['enabled']:
            return []
        self._candidate_schema()
        result = []
        allowed = {self.internal('subject', s) for s in subjects}
        for row in self.db.execute("SELECT * FROM v2_candidates WHERE status IN ('pending','approved') AND perspective=? ORDER BY id LIMIT 96", (body.get('perspective', 'self'),)):
            if row['subject'] not in allowed or not self.policy[row['feature']]['enabled']:
                continue
            current = self._candidate_current(row)
            if current:
                evidence, provenance = current
                result.append({'candidateId': row['id'], 'perspective':row['perspective'], 'subjectId': self.external('subject', row['subject']),
                    'content': row['content'], 'epistemicStatus': 'inferred', 'derivationType': row['feature'],
                    'status': row['status'], 'reason': row['reason'], 'evidenceIds': evidence,
                    'provenance': provenance, 'confidence': provenance.get('confidence', .5),
                    'ruleVersion': row['rule_version'], 'invalidated': False})
        return result[:24]

    def review_candidate(self, principal, body, subjects):
        """Transport must require memory:review; approval never creates a fact."""
        cid, decision = text(body.get('candidateId')), body.get('decision')
        if decision not in ('approved', 'rejected'):
            raise APIError(400, 'invalid_request')
        with self.gate, self.store._lock:
            self.check_generation(body.get('expectedGeneration'))
            self._candidate_schema()
            row = self.db.execute('SELECT * FROM v2_candidates WHERE id=?', (cid,)).fetchone()
            allowed = {self.internal('subject', sid) for sid in subjects}
            if row is None or row['subject'] not in allowed or row['perspective'] != body.get('perspective', 'self'):
                raise APIError(404, 'resource_unavailable')
            if row['status'] != 'pending' or self._candidate_current(row) is None:
                raise APIError(409, 'candidate_invalidated')
            with self.db:
                self.db.execute('UPDATE scopes SET generation=generation+1 WHERE account=? AND chat=?', (self.account, self.chat))
                generation = self.versions()['memoryGeneration']
                self.db.execute('UPDATE v2_candidates SET status=?,generation=? WHERE id=?', (decision, generation, cid))
                self.db.execute('UPDATE v2_candidate_provenance SET reviewer=?,reviewed_generation=? WHERE candidate=?',
                                (principal, generation, cid))
            return {'candidateId': cid, 'status': decision, 'epistemicStatus': 'inferred', 'committedGeneration': generation}

    def close(self):
        self.maintenance.close()
        if self.indexer is not None:
            self.indexer.close()
        self.store.close()
