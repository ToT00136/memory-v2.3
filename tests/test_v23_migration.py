from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from core.memory.MemoryStore import MemoryStore
from memory_core.migration import migrate, rollback
from memory_core.runtime import ScopeRuntime
from adapters.ownership import Ownership
from memory_service.security import APIError, digest


SCOPE = {'tenantId': 'synthetic', 'workspaceId': 'migration', 'namespace': 'notes'}
ACCOUNT, CHAT, SUBJECT, SOURCE = 'a' * 64, 'wechat:private:7', 'b' * 64, 'c' * 64


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source, self.state_dir = self.root / 'legacy.sqlite3', self.root / 'state'
        self.destination = self.state_dir / 'v2' / digest(SCOPE)
        store = MemoryStore(str(self.source))
        try:
            self.saved = store.remember({'accountScope': ACCOUNT, 'chatKey': CHAT, 'requestId': 'synthetic', 'expectedGeneration': 0,
                'items': [{'subjectId': SUBJECT, 'subject': '合成项目', 'kind': 'fact',
                    'content': '合成项目使用本地数据库', 'sourceIds': [SOURCE]}],
                'sourceRecords': [{'subjectId': SUBJECT, 'sourceId': SOURCE, 'text': '合成项目使用本地数据库',
                    'role': 'user', 'observedAt': 1767225600000}]})
            store.remember({'accountScope': 'd' * 64, 'chatKey': CHAT, 'requestId': 'other', 'expectedGeneration': 0,
                'items': [{'subjectId': 'e' * 64, 'subject': '其他主体', 'kind': 'fact',
                    'content': '其他账号数据不迁移', 'sourceIds': ['f' * 64]}]})
        finally:
            store.close()

    def migrate(self, **kw):
        report = migrate(self.source, state_dir=self.state_dir, account=ACCOUNT, chat=CHAT, scope=SCOPE,
                         subject_map={SUBJECT: 'project:synthetic'}, **kw)
        self.destination = Path(report['destination'])
        return report

    def test_default_dry_run_no_destination_or_source_write(self):
        before = self.source.read_bytes()
        self.assertEqual(self.migrate()['status'], 'dry-run')
        self.assertFalse(self.destination.exists())
        self.assertEqual(before, self.source.read_bytes())

    def test_relational_scope_import_preserves_ids_and_evidence(self):
        report = self.migrate(apply=True)
        rt = ScopeRuntime(self.destination, SCOPE, {})
        try:
            result = rt.recall({'query': '合成项目'}, ['project:synthetic'])
            self.assertEqual(result['items'][0]['memoryId'], self.saved['memoryIds'][0])
            self.assertEqual(rt.db.execute('SELECT COUNT(*) FROM memories').fetchone()[0], 1)
            self.assertEqual(rt.internal('subject', 'project:synthetic'), SUBJECT)
            self.assertEqual(rt.db.execute('SELECT text FROM source_records').fetchone()[0], '合成项目使用本地数据库')
            self.assertEqual(rt.versions(), report['versions'])
            evidence = rt.evidence({'memoryIds': self.saved['memoryIds'], 'includeOriginal': True, 'maxChars': 4000},
                                  ['project:synthetic'])
            self.assertEqual(evidence['items'][0]['original'], '合成项目使用本地数据库')
            self.assertEqual(evidence['items'][0]['observedAt'], '2026-01-01T00:00:00+00:00')
        finally:
            rt.close()

    def test_rollback_default_and_apply_retire_copy(self):
        self.migrate(apply=True)
        self.assertEqual(rollback(self.destination, state_dir=self.state_dir)['status'], 'dry-run')
        self.assertTrue(self.destination.exists())
        result = rollback(self.destination, state_dir=self.state_dir, apply=True)
        self.assertFalse(self.destination.exists())
        self.assertTrue(Path(result['retired']).is_dir())
        self.assertTrue(self.source.is_file())

    def test_rollback_refuses_post_migration_mutation(self):
        self.migrate(apply=True)
        with closing(sqlite3.connect(self.destination / 'memory.sqlite3')) as db, db:
            db.execute('UPDATE scopes SET generation=generation+1')
        with self.assertRaisesRegex(ValueError, 'destination changed'):
            rollback(self.destination, state_dir=self.state_dir, apply=True)

    def test_existing_destination_and_incomplete_mapping_rejected(self):
        with self.assertRaises(ValueError):
            migrate(self.source, state_dir=self.state_dir, account=ACCOUNT, chat=CHAT, scope=SCOPE, subject_map={})
        self.destination.mkdir(parents=True)
        with self.assertRaises(ValueError):
            self.migrate(apply=True)

    def test_missing_original_remains_missing_and_revocations_survive(self):
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute('DELETE FROM source_records WHERE account=?', (ACCOUNT,))
            db.execute('INSERT INTO source_record_tombstones VALUES(?,?,?,?,?,?)',
                (ACCOUNT, CHAT, SUBJECT, SOURCE, 1767225600000, 1))
        self.migrate(apply=True)
        rt = ScopeRuntime(self.destination, SCOPE, {})
        try:
            self.assertEqual(rt.recall({'query': '合成项目'}, ['project:synthetic'])['items'], [])
            self.assertEqual(rt.db.execute('SELECT COUNT(*) FROM source_records').fetchone()[0], 0)
        finally:
            rt.close()

    def test_perspectives_and_new_writes_keep_imported_identity(self):
        store = MemoryStore(str(self.source))
        try:
            generation = store._generation(ACCOUNT, CHAT)
            store._db.commit()
            store.remember({'accountScope': ACCOUNT, 'chatKey': CHAT, 'perspective': 'user',
                'expectedGeneration': generation, 'requestId': 'user-view',
                'items': [{'subjectId': SUBJECT, 'subject': '合成项目', 'kind': 'fact',
                    'content': '合成项目用户视角记录', 'sourceIds': [SOURCE]}]})
        finally:
            store.close()
        self.migrate(apply=True)
        rt = ScopeRuntime(self.destination, SCOPE, {})
        try:
            self.assertTrue(rt.recall({'query': '用户视角', 'perspective': 'user'}, ['project:synthetic'])['items'])
            ref = {'subjectId': 'project:synthetic', 'sourceId': 'new-source'}
            result = rt.remember('synthetic', {'expectedGeneration': rt.versions()['memoryGeneration'], 'idempotencyKey': 'new',
                'items': [{'subjectId': 'project:synthetic', 'kind': 'fact', 'content': '合成新写入保持主体', 'sourceRefs': [ref]}],
                'sourceRecords': [{**ref, 'kind': 'synthetic', 'content': '合成新写入保持主体', 'observedAt': '2026-01-01T00:00:00Z'}]},
                ['project:synthetic'], {'sourceRole': 'user'})
            self.assertEqual(rt.db.execute('SELECT subject_id FROM memories WHERE id=?', (result['memoryIds'][0],)).fetchone()[0], SUBJECT)
        finally:
            rt.close()
        with self.assertRaises(ValueError): rollback(self.destination, state_dir=self.state_dir, apply=True)

    def test_unknown_extension_fails_before_publication(self):
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute('CREATE TABLE unknown_extension(payload TEXT)')
        with self.assertRaisesRegex(ValueError, 'unsupported legacy table'):
            self.migrate(apply=True)
        self.assertFalse(self.destination.exists())

    def test_identity_alias_collision_does_not_cross_subjects(self):
        self.migrate(apply=True)
        rt = ScopeRuntime(self.destination, SCOPE, {})
        try:
            with rt.db:
                rt.db.execute('INSERT INTO v2_ids VALUES(?,?,?)', ('subject', digest(['subject', 'new-subject']), 'imported-subject'))
            with self.assertRaises(APIError): rt.internal('subject', 'new-subject')
        finally:
            rt.close()


class OwnershipTests(unittest.TestCase):
    def test_both_ingresses_share_exactly_one_owner_and_freeze(self):
        with tempfile.TemporaryDirectory() as directory:
            owner = Ownership(Path(directory) / 'owners.sqlite3')
            try:
                owner.register('synthetic-binding')
                calls = []
                def legacy(op, body): calls.append(('legacy', op)); return 'old'
                def v2(op, body): calls.append(('v2', op)); return 'new'
                invoke = lambda: owner.dispatch('synthetic-binding', 'remember', {}, legacy=legacy, v2=v2)
                self.assertEqual(invoke(), 'old')
                with self.assertRaises(ValueError):
                    owner.handoff('synthetic-binding', 'v2', expected_revision=0)
                owner.handoff('synthetic-binding', 'frozen', expected_revision=0)
                with self.assertRaises(RuntimeError): invoke()
                owner.handoff('synthetic-binding', 'v2', expected_revision=1)
                self.assertEqual(invoke(), 'new')
                with self.assertRaises(ValueError): owner.handoff('synthetic-binding', 'frozen', expected_revision=1)
                self.assertEqual(calls, [('legacy', 'remember'), ('v2', 'remember')])
            finally:
                owner.close()

    def test_persisted_owner_reopened_by_another_host(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'owners.sqlite3'
            a, b = Ownership(path), Ownership(path)
            try:
                a.register('synthetic')
                a.handoff('synthetic', 'frozen', expected_revision=0)
                b.handoff('synthetic', 'v2', expected_revision=1)
                self.assertEqual(a.current('synthetic'), {'owner': 'v2', 'revision': 2})
            finally:
                a.close(); b.close()
