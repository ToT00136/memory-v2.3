"""2770 synthetic records / 33 scopes, never an actual user export."""
from contextlib import closing, redirect_stdout
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from core.memory.MemoryStore import MemoryStore
from memory_core.import_legacy import import_all, rollback_all, main, CONFIG, JOURNAL
from memory_core.migration import scope_destination
from memory_service.configuration import RegisteredConfiguration
from services.MemoryService import MemoryApplication
from tests.v23_helpers import request

A, S = 'a' * 64, 'b' * 64


class LegacyBatchImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source, self.state = self.root / 'offline-copy.sqlite3', self.root / 'service' / 'state'

    def seed(self, count=3, scopes=2):
        store = MemoryStore(str(self.source))
        try:
            db = store._db
            with db:
                db.executemany('INSERT INTO scopes(account,chat,generation) VALUES(?,?,0)',
                    [(A, 'cli:synthetic-' + str(i)) for i in range(scopes)])
                rows, sources = [], []
                for i in range(count):
                    chat = 'cli:synthetic-' + str(i % scopes)
                    mid, content = 'synthetic-memory-' + str(i), f'合成导入事实 scoped-topic-{i % scopes} 记录{i}'
                    rows.append((mid, A, chat, S, '合成主体', 'fact', content, content, content,
                                 1., 1., 1800000000000, 1800000000000, 1800000000000, 1, 0, 'third-person'))
                    sources.append((A, chat, f'{i+1:064x}', S, 'fact', content, mid))
                db.executemany('INSERT INTO memories(id,account,chat,subject_id,subject,kind,content,norm_content,'
                    'value_norm,importance,confidence,observed_at,created_at,updated_at,active,generation,perspective) '
                    'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', rows)
                db.executemany('INSERT INTO sources(account,chat,source_id,subject_id,kind,norm_content,memory_id) '
                               'VALUES(?,?,?,?,?,?,?)', sources)
        finally:
            store.close()

    def test_dry_run_is_metadata_only_and_does_not_create_destination(self):
        self.seed()
        before = self.source.read_bytes()
        with patch('memory_core.import_legacy._selection', side_effect=AssertionError('no body reads in dry-run')):
            report = import_all(self.source, self.state)
        self.assertEqual(report['status'], 'dry-run')
        self.assertEqual(report['memoryCount'], 3)
        self.assertEqual(report['scopeCount'], 2)
        self.assertFalse(self.state.exists())
        self.assertEqual(self.source.read_bytes(), before)
        from scripts.export_clean_bundle import DENIED
        self.assertTrue(DENIED.search('memory-import.local.json'))
        self.assertTrue(DENIED.search('memory-import.json'))

    def test_one_cli_imports_2770_in_33_scopes_and_generated_config_serves_every_scope(self):
        self.seed(2770, 33)
        before = self.source.read_bytes()
        output = io.StringIO()
        with redirect_stdout(output):
            main(['--source-copy', str(self.source), '--state-dir', str(self.state),
                  '--expected-memories', '2770', '--apply'])
        report = json.loads(output.getvalue())
        self.assertEqual((report['status'], report['memoryCount'], report['scopeCount']), ('applied', 2770, 33))
        config = json.loads((self.state / CONFIG).read_text(encoding='utf-8'))
        self.assertEqual(config['credentials'][0]['tokenEnv'], 'MEMORY_IMPORT_TOKEN')
        self.assertNotIn('token', config['credentials'][0])
        self.assertNotIn('合成导入事实', output.getvalue() + json.dumps(config, ensure_ascii=False))
        journal = json.loads((self.state / JOURNAL).read_text(encoding='utf-8'))
        self.assertEqual(len(journal['sourceBindings']), 33)
        self.assertEqual(journal['sourceBindings'][0]['account'], A)
        self.assertEqual(journal['sourceBindings'][0]['subjectMap'], {S: 'legacy-subject:' + S})
        self.assertNotIn('cli:synthetic-', output.getvalue())
        config['credentials'][0].pop('tokenEnv')
        config['credentials'][0]['token'] = 'synthetic-batch-reader-token'
        app = MemoryApplication(self.root, state_dir=self.state, resource_dir=self.root,
                                configuration=RegisteredConfiguration(config))
        try:
            count = 0
            for scope in report['scopes']:
                self.assertEqual(scope['perspectives'], {'third-person': scope['memoryCount']})
                status, response = request(app, '/v2/recall', {'scope': scope['scope'], 'query': '合成导入事实'},
                                           token='synthetic-batch-reader-token')
                self.assertEqual(status, 200, response)
                self.assertGreater(len(response['data']['items']), 0)
                self.assertEqual({item['perspective'] for item in response['data']['items']}, {'third-person'})
                destination = scope_destination(self.state, scope['scope'])
                with closing(sqlite3.connect(destination / 'memory.sqlite3')) as db:
                    count += db.execute('SELECT COUNT(*) FROM memories').fetchone()[0]
            self.assertEqual(count, 2770)
        finally:
            app.close()
        self.assertEqual(rollback_all(self.state)['status'], 'dry-run')
        retired = rollback_all(self.state, apply=True)
        self.assertFalse(self.state.exists())
        self.assertTrue(Path(retired['retired']).is_dir())
        self.assertEqual(self.source.read_bytes(), before)

    def test_count_guard_and_state_source_reject_without_partial_output(self):
        self.seed()
        with self.assertRaisesRegex(ValueError, 'expected 2770 memories, found 3'):
            import_all(self.source, self.state, expected_memories=2770, apply=True)
        self.assertFalse(self.state.exists())
        with patch('memory_core.import_legacy.sqlite3.connect', side_effect=AssertionError('must not open state')):
            with self.assertRaises(ValueError):
                import_all(self.root / 'state' / 'real.sqlite3', self.state, apply=True)

    def test_failed_later_scope_does_not_publish_any_service_directory(self):
        self.seed()
        from memory_core import import_legacy
        original = import_legacy._migrate_selected
        calls = []
        def fail_second(*args, **kwargs):
            calls.append(True)
            if len(calls) == 2:
                raise ValueError('synthetic second scope failure')
            return original(*args, **kwargs)
        with patch.object(import_legacy, '_migrate_selected', fail_second):
            with self.assertRaisesRegex(ValueError, 'synthetic second scope failure'):
                import_all(self.source, self.state, apply=True)
        self.assertFalse(self.state.exists())
        self.assertTrue(list(self.state.parent.glob('state.pending-*')))

    def test_changed_scope_refuses_whole_batch_rollback_before_any_move(self):
        self.seed()
        report = import_all(self.source, self.state, apply=True)
        extra = self.state / 'v2' / ('f' * 64)
        extra.mkdir()
        with self.assertRaisesRegex(ValueError, 'scope inventory changed'):
            rollback_all(self.state, apply=True)
        self.assertTrue(self.state.exists())
        extra.rmdir()  # This test's newly created empty directory only.
        changed = scope_destination(self.state, report['scopes'][-1]['scope'])
        with closing(sqlite3.connect(changed / 'memory.sqlite3')) as db, db:
            db.execute('UPDATE scopes SET generation=generation+1')
        with self.assertRaisesRegex(ValueError, 'destination changed'):
            rollback_all(self.state, apply=True)
        self.assertTrue(all(scope_destination(self.state, row['scope']).is_dir() for row in report['scopes']))
        self.assertTrue((self.state / JOURNAL).is_file())

    def test_existing_destination_and_unknown_schema_are_not_silently_accepted(self):
        self.seed()
        self.state.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, 'destination must not exist'):
            import_all(self.source, self.state, apply=True)
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute('CREATE TABLE unknown_extension(payload TEXT)')
        with self.assertRaisesRegex(ValueError, 'unsupported legacy table'):
            import_all(self.source, self.root / 'another', apply=True)
