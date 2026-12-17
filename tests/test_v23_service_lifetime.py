"""Bounded retention/indexing and release/config races on generated scopes only."""
import copy
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import tests.test_v23_api as api
from memory_service.configuration import RegisteredConfiguration
from memory_service.response import prepare_envelope


class ServiceLifetimeTests(unittest.TestCase):
    setUp = api.V2ApiTests.setUp
    call = api.V2ApiTests.call
    save = api.V2ApiTests.save
    payload = api.V2ApiTests.payload
    capabilities = api.V2ApiTests.capabilities

    def runtime(self): return next(iter(self.app.v2.runtimes.values()))

    def test_expired_receipts_subjects_and_underlying_core_receipts_are_deleted(self):
        saved = self.save()
        runtime = self.runtime(); now = runtime.store.now()
        self.assertTrue(self.call('remember', self.payload())[1]['data']['idempotentReplay'])
        with patch.object(runtime.store, 'now', return_value=now + 86400001):
            self.assertTrue(runtime.maintenance.run_once())
            self.capabilities()
            for table in ('v2_receipts', 'v2_receipt_subjects', 'v2_receipt_core', 'requests'):
                self.assertEqual(runtime.db.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0], 0, table)
            self.assertEqual(self.call('remember', self.payload())[0], 409)
            second = self.save(content='合成新操作允许复用已到期键', source='new-source', generation=saved['memoryGeneration'])
            self.assertNotEqual(second['data']['memoryIds'], saved['data']['memoryIds'])

    def test_processed_outbox_is_removed_but_pending_cleanup_is_not_discarded(self):
        self.save(); runtime = self.runtime()
        with runtime.db:
            for processed in (0, 1):
                runtime.db.execute('INSERT INTO v2_outbox(epoch,kind,payload,processed) VALUES(0,?,?,?)',
                                   ('revoke-source', '{"sourceRefs":[]}', processed))
        runtime.prune_retention()
        self.assertEqual([r[0] for r in runtime.db.execute('SELECT processed FROM v2_outbox')], [0])

    def test_retention_cleanup_has_a_per_request_budget(self):
        self.save(); runtime = self.runtime()
        with runtime.db:
            for i in range(20):
                runtime.db.execute('INSERT INTO v2_receipts VALUES(?,?,?,?,?,?)', ('host', 'forget', str(i), 'hash', '{}', 0))
        result = runtime.prune_retention(limit=7)
        self.assertEqual(result['receipts'], 7)
        self.assertEqual(runtime.db.execute('SELECT COUNT(*) FROM v2_receipts WHERE created=0').fetchone()[0], 13)

    def test_expired_key_can_be_reused_even_behind_a_large_cleanup_backlog(self):
        saved = self.save(); runtime = self.runtime(); now = runtime.store.now()
        with runtime.db:
            for i in range(600):
                runtime.db.execute('INSERT INTO v2_receipts VALUES(?,?,?,?,?,?)',
                                   ('other', 'forget', str(i), 'hash', '{}', 0))
        with patch.object(runtime.store, 'now', return_value=now + 86400001):
            result = self.save(content='合成到期键在积压后仍可复用', source='later-source', generation=saved['memoryGeneration'])
        self.assertNotEqual(result['data']['memoryIds'], saved['data']['memoryIds'])

    def test_evidence_ids_and_memory_ids_use_indexed_targets_not_visible_scan(self):
        saved = self.save(); runtime = self.runtime(); generation = saved['memoryGeneration']
        body = {'subjectIds': ['project:demo'], 'expectedGeneration': generation, 'memoryIds': saved['data']['memoryIds']}
        with patch.object(runtime, 'visible', side_effect=AssertionError('full subject scan forbidden')):
            status, first = self.call('evidence', body)
            self.assertEqual(status, 200, first)
            eid = first['data']['items'][0]['evidenceId']
            second = self.call('evidence', {'subjectIds': ['project:demo'], 'expectedGeneration': generation,
                                            'evidenceIds': [eid]})
        self.assertEqual(second[0], 200, second)
        self.assertEqual(second[1]['data']['items'][0]['evidenceId'], eid)
        self.assertEqual(runtime.db.execute('SELECT COUNT(*) FROM v2_memory_evidence').fetchone()[0], 1)

    def test_query_and_item_limits_follow_the_selected_contract(self):
        self.save(); runtime = self.runtime()
        self.assertEqual(runtime.store.contract.query_max, 4000)
        self.assertEqual(runtime.store.contract.source_ref_max, 8)
        with patch.object(runtime.store, 'contract', replace(runtime.store.contract, query_max=3)):
            self.assertEqual(self.call('recall', {'query': '合成超过限制'})[0], 400)

    def test_core_error_messages_describe_the_effective_v2_limits(self):
        self.capabilities(); runtime = self.runtime()
        body = {**runtime.context, 'requestId': 'synthetic-invalid', 'expectedGeneration': 0,
                'items': [{'content': 'x' * 4001}]}
        with self.assertRaisesRegex(ValueError, r'content must contain 1\.\.4000 characters'):
            runtime.store.remember(body)
        body['items'] = []; body['sourceRecords'] = [{}] * 97
        with self.assertRaisesRegex(ValueError, 'at most 96 items'):
            runtime.store.remember(body)

    def test_json_preparation_is_outside_both_locks_and_emit_does_not_hold_db_lock(self):
        self.save(); runtime = self.runtime(); observations = []
        def prepare(value):
            observations.append((runtime.gate._is_owned(), runtime.store._lock._is_owned()))
            return prepare_envelope(value)
        def emit(status, value):
            self.assertEqual(status, 200)
            self.assertTrue(runtime.gate._is_owned())
            self.assertFalse(runtime.store._lock._is_owned())
            self.assertTrue(value.encoded)
        with patch('memory_service.v2.prepare_envelope', side_effect=prepare):
            self.app.v2.handle('POST', '/v2/recall', {'Authorization': 'Bearer synthetic-host-token'},
                               {'scope': api.SCOPE, 'query': '合成'}, emit)
        self.assertEqual(observations, [(False, False)])

    def test_revoke_during_json_preparation_discards_old_private_response(self):
        saved = self.save(); entered, release = threading.Event(), threading.Event(); output = []
        def prepare(value):
            if value.get('data', {}).get('items'):
                entered.set(); self.assertTrue(release.wait(5))
            return prepare_envelope(value)
        reader = threading.Thread(target=lambda: self.app.v2.handle('POST', '/v2/recall',
            {'Authorization': 'Bearer synthetic-host-token'}, {'scope': api.SCOPE, 'query': '合成'},
            lambda status, value: output.append((status, value))))
        with patch('memory_service.v2.prepare_envelope', side_effect=prepare):
            reader.start(); self.assertTrue(entered.wait(3))
            try:
                revoked = self.call('revoke-source', {'expectedGeneration': saved['memoryGeneration'],
                    'idempotencyKey': 'during-serialize', 'sourceRefs': [{'subjectId': 'project:demo', 'sourceId': 'source-1'}]})
                self.assertEqual(revoked[0], 200, revoked)
            finally:
                release.set(); reader.join(5)
        self.assertFalse(reader.is_alive())
        self.assertEqual(output[0][0], 409)
        self.assertNotIn('合成项目采用本地检索', json.dumps(output[0][1], ensure_ascii=False))

    def test_backfill_encoding_does_not_hold_scope_or_database_locks(self):
        saved = self.save(); runtime = self.runtime(); entered, release = threading.Event(), threading.Event()
        class Encoder:
            name, dimension, np = 'slow-synthetic', 2, None
            def encode(self, texts):
                if texts and texts[0] == '合成项目采用本地检索':
                    entered.set()
                    if not release.wait(5): raise TimeoutError('test release missing')
                return [[1., 0.] for _ in texts]
        encoder = Encoder()
        runtime.store_factory.embedding_loader = lambda *args: (encoder, {'backend': 'fake-local', 'available': True})
        self.config.value['memory']['embedding'] = {'backend': 'onnx'}
        response = self.call('recall', {'query': '合成查询'})
        self.assertEqual(response[0], 200)
        self.assertTrue(entered.wait(3))
        try:
            # This commits while the old donor is still being encoded.
            revoked = self.call('revoke-source', {'expectedGeneration': saved['memoryGeneration'] + 1,
                'idempotencyKey': 'while-indexing', 'sourceRefs': [{'subjectId': 'project:demo', 'sourceId': 'source-1'}]})
            self.assertEqual(revoked[0], 200, revoked)
        finally:
            release.set()
        self.assertTrue(runtime.indexer.wait_idle(5))
        self.assertEqual(runtime.db.execute('SELECT COUNT(*) FROM memories').fetchone()[0], 0)


class ConfigurationCacheTests(unittest.TestCase):
    def test_same_revision_parses_once_changed_or_malformed_revision_is_not_stale(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / 'synthetic.json'
            value = api.configuration(); file.write_text(json.dumps(value), encoding='utf-8')
            config = RegisteredConfiguration(config_file=file)
            with patch.object(Path, 'read_text', side_effect=AssertionError('same revision must not read again')):
                first, second = config.read(), config.read()
            self.assertEqual(first.credentials_digest, second.credentials_digest)
            first['credentials'].clear()
            self.assertTrue(config.read()['credentials'], 'caller mutation cannot alter cached authority')
            value['credentials'][0]['token'] = 'rotated-synthetic'
            file.write_text(json.dumps(value), encoding='utf-8')
            self.assertEqual(config.read()['credentials'][0]['token'], 'rotated-synthetic')
            file.write_text('{malformed', encoding='utf-8')
            with self.assertRaises(ValueError): config.read()
