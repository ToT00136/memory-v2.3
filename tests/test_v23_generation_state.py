"""Version fences use synthetic SQLite only, never platform/state or real services."""
from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from core.memory.MemoryStore import MemoryStore
from memory_core.runtime import ScopeRuntime
from memory_service.security import APIError
from tests.v23_helpers import request
import tests.test_v23_api as api
import tests.test_v23_migration as migration


class RuntimeVersionStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name) / 'scope'
        self.rt = ScopeRuntime(self.directory, api.SCOPE, {'embedding': {'enabled': False}})
        self.addCleanup(self.rt.close)

    def test_bootstrap_versions_survive_close_and_independent_connection(self):
        versions = self.rt.versions()
        self.assertEqual(versions, {'memoryGeneration': 0, 'revocationEpoch': 0, 'policyRevision': 1})
        self.assertIs(self.rt.db, self.rt.store._db)
        self.assertEqual(self.rt.store.stats(self.rt.context)['generation'], versions['memoryGeneration'])
        self.rt.close()
        with closing(sqlite3.connect(self.directory / 'memory.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT epoch,policy_revision FROM v2_state WHERE id=1').fetchone(), (0, 1))
            self.assertEqual(db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?',
                (self.rt.account, self.rt.chat)).fetchone(), (0,))

    def test_missing_state_row_is_not_a_default_version(self):
        with self.rt.db:
            self.rt.db.execute('DELETE FROM v2_state')
        with self.assertRaises(APIError) as error:
            self.rt.versions()
        self.assertEqual(error.exception.status, 503)
        self.assertEqual(error.exception.code, 'safety_fence_unavailable')

    def test_missing_state_table_is_an_explicit_runtime_error(self):
        self.rt.db.execute('DROP TABLE v2_state')
        with self.assertRaises(APIError) as error:
            self.rt.versions()
        self.assertEqual(error.exception.status, 503)

    def test_invalid_version_values_are_not_released(self):
        for table, column, value in [('scopes', 'generation', -1), ('scopes', 'generation', 'broken'),
                                     ('v2_state', 'epoch', -1), ('v2_state', 'policy_revision', 0)]:
            with self.subTest(table=table, column=column):
                self.rt.db.execute('SAVEPOINT synthetic_corruption')
                try:
                    self.rt.db.execute(f'UPDATE {table} SET {column}=?', (value,))
                    with self.assertRaises(APIError):
                        self.rt.versions()
                finally:
                    self.rt.db.execute('ROLLBACK TO synthetic_corruption')
                    self.rt.db.execute('RELEASE synthetic_corruption')

    def test_reopen_does_not_reset_missing_state_row(self):
        with self.rt.db:
            self.rt.db.execute('DELETE FROM v2_state')
        self.rt.close()
        with self.assertRaises(APIError):
            replacement = ScopeRuntime(self.directory, api.SCOPE, {})
            self.addCleanup(replacement.close)
        with closing(sqlite3.connect(self.directory / 'memory.sqlite3')) as db:
            self.assertIsNone(db.execute('SELECT 1 FROM v2_state').fetchone())

    def test_partial_handbuilt_metadata_is_not_auto_initialized(self):
        self.rt.db.execute('DROP TABLE v2_state')
        self.rt.close()
        with self.assertRaises(APIError):
            replacement = ScopeRuntime(self.directory, api.SCOPE, {})
            self.addCleanup(replacement.close)
        with closing(sqlite3.connect(self.directory / 'memory.sqlite3')) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='v2_state'").fetchone())

    def test_only_handbuilt_ids_and_sources_cannot_bootstrap_new_fences(self):
        directory = Path(self.tmp.name) / 'handbuilt'
        directory.mkdir()
        with closing(sqlite3.connect(directory / 'memory.sqlite3')) as db, db:
            db.execute('CREATE TABLE v2_ids(kind TEXT,internal TEXT,external TEXT)')
            db.execute('CREATE TABLE v2_sources(subject TEXT,source TEXT,payload_hash TEXT,metadata TEXT)')
        with self.assertRaises(APIError) as error:
            replacement = ScopeRuntime(directory, api.SCOPE, {})
            self.addCleanup(replacement.close)
        self.assertEqual(error.exception.code, 'safety_fence_unavailable')

    def test_failed_bootstrap_rolls_back_v2_ddl_and_can_retry(self):
        directory = Path(self.tmp.name) / 'failed-bootstrap'
        with patch.object(MemoryStore, '_generation', side_effect=RuntimeError('synthetic init failure')):
            with self.assertRaisesRegex(RuntimeError, 'synthetic init failure'):
                ScopeRuntime(directory, api.SCOPE, {})
        with closing(sqlite3.connect(directory / 'memory.sqlite3')) as db:
            self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'v2_*'").fetchall(), [])
        replacement = ScopeRuntime(directory, api.SCOPE, {})
        self.addCleanup(replacement.close)
        self.assertEqual(replacement.versions()['memoryGeneration'], 0)

    def test_nonempty_legacy_file_requires_explicit_migration(self):
        directory = Path(self.tmp.name) / 'raw-legacy'
        store = MemoryStore(str(directory / 'memory.sqlite3'))
        try:
            store.stats({'accountScope': migration.ACCOUNT, 'chatKey': migration.CHAT})
        finally:
            store.close()
        with self.assertRaises(APIError) as error:
            replacement = ScopeRuntime(directory, api.SCOPE, {})
            self.addCleanup(replacement.close)
        self.assertEqual(error.exception.details, {'reason': 'legacy_migration_required'})
        with closing(sqlite3.connect(directory / 'memory.sqlite3')) as db:
            self.assertEqual(db.execute("SELECT 1 FROM sqlite_master WHERE name GLOB 'v2_*'").fetchall(), [])


class RecallGenerationStateTests(unittest.TestCase):
    setUp = api.V2ApiTests.setUp
    call = api.V2ApiTests.call
    payload = api.V2ApiTests.payload
    save = api.V2ApiTests.save

    def runtime(self):
        return next(iter(self.app.v2.runtimes.values()))

    def test_internal_stale_is_503_not_successful_empty_abstention(self):
        saved = self.save()
        rt = self.runtime()
        with patch.object(rt.store, 'recall', return_value={'ok': True, 'stale': True, 'generation': 0,
                                                          'items': [], 'degraded': True}), \
             patch.object(rt, 'inferences') as infer, patch.object(rt, 'register_released_evidence') as release:
            status, response = self.call('recall', {'query': '合成项目'})
        infer.assert_not_called()
        release.assert_not_called()
        self.assertEqual(status, 503, response)
        self.assertFalse(response['ok'])
        self.assertEqual(response['error']['code'], 'store_generation_mismatch')
        self.assertTrue(response['error']['retryable'])
        self.assertEqual(response['error']['details'], {'expectedGeneration': saved['memoryGeneration'],
                                                       'storeGeneration': 0})
        self.assertNotIn('data', response)

    def test_real_core_stale_path_does_not_turn_into_http_abstention(self):
        self.save()
        rt = self.runtime()
        port = replace(rt.store._read_port(), generation=lambda account, chat: 0)
        with patch.object(rt.store, '_read_port', return_value=port):
            status, response = self.call('recall', {'query': '合成项目'})
        self.assertEqual(status, 503, response)
        self.assertEqual(response['error']['details']['storeGeneration'], 0)
        self.assertNotIn('data', response)

    def test_one_stale_view_rejects_the_whole_cross_view_read(self):
        self.save()
        rt = self.runtime()
        original = rt.store.recall
        def recall(body):
            if body['perspective'] == 'user':
                return {'ok': True, 'stale': True, 'generation': 0, 'items': []}
            return original(body)
        with patch.object(rt.store, 'recall', side_effect=recall):
            status, response = self.call('recall', {'query': '合成项目', 'perspectives': ['self', 'user']})
        self.assertEqual(status, 503, response)
        self.assertNotIn('data', response)

    def test_nonstale_result_with_wrong_generation_is_also_rejected(self):
        self.save()
        with patch.object(self.runtime().store, 'recall', return_value={
                'ok': True, 'generation': 0, 'items': [], 'degraded': True}):
            status, response = self.call('recall', {'query': '合成项目'})
        self.assertEqual(status, 503, response)
        self.assertEqual(response['error']['code'], 'store_generation_mismatch')

    def test_client_generation_conflict_stays_409_before_store_call(self):
        self.save()
        with patch.object(self.runtime().store, 'recall', side_effect=AssertionError('must not query')):
            status, response = self.call('recall', {'query': '合成项目', 'expectedGeneration': 0})
        self.assertEqual(status, 409, response)
        self.assertEqual(response['error']['code'], 'generation_conflict')

    def test_deleted_version_table_cannot_produce_http_no_match(self):
        self.save()
        self.runtime().db.execute('DROP TABLE v2_state')
        status, response = self.call('recall', {'query': '合成项目'})
        self.assertEqual(status, 503, response)
        self.assertEqual(response['error']['code'], 'safety_fence_unavailable')
        self.assertNotIn('data', response)


class MigrationGenerationStateTests(unittest.TestCase):
    setUp = migration.MigrationTests.setUp
    migrate = migration.MigrationTests.migrate

    def test_invalid_source_generation_does_not_create_a_destination(self):
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute('UPDATE scopes SET generation=-1 WHERE account=? AND chat=?',
                       (migration.ACCOUNT, migration.CHAT))
        with self.assertRaisesRegex(ValueError, 'invalid legacy generation'):
            self.migrate(apply=True)
        self.assertFalse(self.destination.exists())

    def test_import_generation_zero_and_nonzero_survive_close_reopen_and_grant_changes(self):
        for generation in (0, 7):
            with self.subTest(generation=generation):
                with closing(sqlite3.connect(self.source)) as db, db:
                    db.execute('UPDATE scopes SET generation=? WHERE account=? AND chat=?',
                        (generation, migration.ACCOUNT, migration.CHAT))
                self.state_dir = self.root / ('round-' + str(generation)) / 'state'
                report = self.migrate(apply=True)
                self.assertEqual(report['versions']['memoryGeneration'], generation)
                self.assertEqual(report['versions']['revocationEpoch'], 1)  # Independent counter, NOT generation.
                rt = ScopeRuntime(self.destination, migration.SCOPE, {})
                try:
                    self.assertEqual(rt.store.stats(rt.context)['generation'], generation)
                    self.assertEqual(rt.versions(), report['versions'])
                    self.assertTrue(rt.recall({'query': '合成项目'}, ['project:synthetic'])['items'])
                    rt.bind_grants(['synthetic-initial'])
                    rt.bind_grants(['synthetic-updated'])
                    self.assertEqual(rt.versions()['memoryGeneration'], generation + 1)
                    self.assertEqual(rt.store.stats(rt.context)['generation'], generation + 1)
                    self.assertTrue(rt.recall({'query': '合成项目'}, ['project:synthetic'])['items'])
                finally:
                    rt.close()
                with closing(sqlite3.connect(self.destination / 'memory.sqlite3')) as db:
                    self.assertEqual(db.execute('SELECT generation FROM scopes').fetchone(), (generation + 1,))

    def test_imported_copy_is_used_by_http_before_and_after_app_close(self):
        data_dir = self.root / 'state'
        self.state_dir = data_dir
        report = self.migrate(apply=True)
        config = api.RegisteredConfiguration({'memory': {'enabled': True, 'embedding': {'enabled': False}},
            'scopes': [{'scope': migration.SCOPE}], 'credentials': [{'principalId': 'synthetic-host',
                'token': 'synthetic-import-token', 'grants': [{'scope': migration.SCOPE,
                    'subjectIds': ['project:synthetic'], 'capabilities': api.CAPS, 'perspectives': ['self']}]}]})
        for _ in range(2):
            app = api.MemoryApplication(self.root, state_dir=data_dir, configuration=config)
            try:
                status, response = request(app, '/v2/recall', {'scope': migration.SCOPE,
                    'subjectIds': ['project:synthetic'], 'query': '合成项目'}, token='synthetic-import-token')
                self.assertEqual(status, 200, response)
                self.assertFalse(response['data']['abstain'], response)
                self.assertEqual(response['data']['items'][0]['memoryId'], self.saved['memoryIds'][0])
                rt = next(iter(app.v2.runtimes.values()))
                self.assertEqual(Path(rt.store.db_path).resolve(), (self.destination / 'memory.sqlite3').resolve())
                with closing(sqlite3.connect(self.destination / 'memory.sqlite3')) as db:
                    generation = db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?',
                                            (rt.account, rt.chat)).fetchone()[0]
                self.assertEqual(generation, response['memoryGeneration'])
                self.assertEqual(generation, rt.store.stats(rt.context)['generation'])
            finally:
                app.close()
        with closing(sqlite3.connect(self.source)) as db:
            source_generation = db.execute('SELECT generation FROM scopes WHERE account=? AND chat=?',
                                          (migration.ACCOUNT, migration.CHAT)).fetchone()[0]
        self.assertEqual(source_generation, report['sourceGeneration'])

    def test_changed_committed_versions_refuse_publication(self):
        original_close = ScopeRuntime.close
        tampered = []
        def close_and_tamper(rt):
            original_close(rt)
            if not tampered:
                path = Path(rt.store.db_path)
                self.assertTrue(path.resolve().is_relative_to(self.root.resolve()))
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute('UPDATE scopes SET generation=generation+10')
                tampered.append(True)
        with patch.object(ScopeRuntime, 'close', close_and_tamper):
            with self.assertRaisesRegex(ValueError, 'committed migration versions'):
                self.migrate(apply=True)
        self.assertTrue(tampered)
        self.assertFalse(self.destination.exists())
