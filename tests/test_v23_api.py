import copy
import pathlib
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
from memory_service.configuration import RegisteredConfiguration
from services.MemoryService import MemoryApplication
from tests.v23_helpers import request

SCOPE = {'tenantId': 'test-tenant', 'workspaceId': 'test-workspace', 'namespace': 'notes'}
CAPS = ['memory:read', 'memory:write', 'memory:evidence', 'memory:original', 'memory:forget',
        'memory:forget-subject', 'memory:revoke-source', 'ast:read', 'ast:index', 'ast:snapshot']


def configuration():
    return {'memory': {'enabled': True}, 'scopes': [{'scope': SCOPE}],
            'credentials': [{'principalId': 'test-host', 'token': 'synthetic-host-token', 'grants': [
                {'scope': SCOPE, 'subjectIds': ['project:demo', 'project:other', 'repo:demo'], 'capabilities': CAPS,
                 'perspectives': ['self', 'user'], 'repoIds': ['demo']}]}]}


class V2ApiTests(unittest.TestCase):
    def setUp(self):
        test_data = pathlib.Path(__file__).resolve().parents[1] / 'runtime/test-data'
        test_data.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=test_data)
        self.config = RegisteredConfiguration(configuration())
        self.app = MemoryApplication(self.tmp.name, configuration=self.config)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.app.close)

    def call(self, operation, body=None, **kwargs):
        return request(self.app, '/v2/' + operation, {'scope': SCOPE, **(body or {})}, token='synthetic-host-token', **kwargs)

    def capabilities(self):
        return request(self.app, '/v2/capabilities?' + urlencode(SCOPE), method='GET', token='synthetic-host-token')

    def payload(self, content='合成项目采用本地检索', key='save', source='source-1', generation=0, **extra):
        return {'idempotencyKey': key, 'expectedGeneration': generation,
                'items': [{'clientItemId': 'one', 'subjectId': 'project:demo', 'kind': 'decision',
                           'content': content, 'sourceRefs': [{'subjectId': 'project:demo', 'sourceId': source}], **extra}],
                'sourceRecords': [{'subjectId': 'project:demo', 'sourceId': source, 'kind': 'user_statement',
                                   'content': content, 'observedAt': '2026-01-01T00:00:00Z'}]}

    def save(self, **kwargs):
        status, data = self.call('remember', self.payload(**kwargs))
        self.assertEqual(status, 200, data)
        return data

    def test_six_operations_generation_and_idempotency(self):
        status, caps = self.capabilities()
        self.assertEqual(status, 200, caps)
        saved = self.save()
        generation, mid = saved['memoryGeneration'], saved['data']['memoryIds'][0]
        self.assertEqual(generation, 1)
        repeated = self.call('remember', self.payload())[1]
        self.assertTrue(repeated['data']['idempotentReplay'])
        self.assertEqual(repeated['data']['memoryIds'], [mid])
        self.assertEqual(self.call('remember', self.payload(content='不同的合成项目约定'))[0], 409)
        status, recalled = self.call('recall', {'query': '本地检索'})
        self.assertEqual(status, 200, recalled)
        self.assertEqual(recalled['data']['items'][0]['subjectId'], 'project:demo')
        self.assertEqual(recalled['data']['items'][0]['kind'], 'decision')
        for selector in ({'memoryIds': [mid]}, {'evidenceIds': recalled['data']['items'][0]['evidenceIds']}):
            status, evidence = self.call('evidence', {'expectedGeneration': generation,
                'subjectIds': ['project:demo'], **selector, 'includeOriginal': True, 'maxChars': 20})
            self.assertEqual(status, 200, evidence)
            self.assertTrue(evidence['data']['items'])
            self.assertLessEqual(sum(len(x['excerpt']) + len(x.get('original', '')) for x in evidence['data']['items']), 20)
        status, working = self.call('working-set', {'expectedGeneration': generation,
            'needKey': 'task', 'selectors': [{'subjectId': 'project:demo', 'kind': 'decision'}]})
        self.assertEqual(status, 200, working)
        self.assertEqual(working['data']['items'][0]['memoryId'], mid)
        forgotten = self.call('forget', {'expectedGeneration': generation, 'idempotencyKey': 'forget',
                                       'selector': {'memoryIds': [mid]}})
        self.assertEqual(forgotten[0], 200, forgotten)
        self.assertEqual(forgotten[1]['revocationEpoch'], 1)
        self.assertEqual(self.call('recall', {'query': '本地检索'})[1]['data']['items'], [])
        status, revoked = self.call('revoke-source', {'expectedGeneration': generation + 1, 'idempotencyKey': 'revoke',
            'sourceRefs': [{'subjectId': 'project:demo', 'sourceId': 'source-1'}]})
        self.assertEqual(status, 200, revoked)
        self.assertTrue(revoked['data']['safetyCommitted'])
        self.assertEqual(self.call('source-status', {'subjectId': 'project:demo', 'sourceIds': ['source-1']})[1]['data']['items'][0]['status'], 'revoked')
        self.assertEqual(self.call('remember', self.payload(generation=generation+2, key='resurrect'))[0], 409)

    def test_auth_scope_unknown_fields_and_subject_are_fail_closed(self):
        self.assertEqual(request(self.app, '/v2/health', method='GET', token='wrong')[0], 401)
        self.assertEqual(self.call('recall', {'query': 'x', 'principal': 'admin'})[0], 400)
        self.assertEqual(self.call('recall', {'query': 'x', 'subjectIds': ['secret']})[0], 403)
        self.assertEqual(self.call('recall', {'query': 'x', 'scope': {**SCOPE, 'namespace': 'secret'}})[0], 403)
        self.assertEqual(self.call('recall', {'query': 'x', 'perspective': 'third-person'})[0], 403)
        status, denied = self.call('recall', {'query': 'x', 'subjectIds': ['secret']})
        self.assertNotIn('memoryGeneration', denied)

    def test_batch_rollback_source_immutability_and_stale_write(self):
        body = self.payload()
        body['items'].append({**body['items'][0], 'clientItemId': 'two', 'content': ''})
        self.assertEqual(self.call('remember', body)[0], 400)
        self.assertEqual(self.capabilities()[1]['memoryGeneration'], 0)
        self.save()
        self.assertEqual(self.call('remember', self.payload(key='stale', source='s2'))[0], 409)
        self.assertEqual(self.call('remember', self.payload(key='mutate', generation=1, content='试图修改同一来源'))[0], 409)
        self.assertEqual(self.capabilities()[1]['memoryGeneration'], 1)

    def test_long_content_and_restart_receipt(self):
        payload = self.payload(content='测试内容' * 800)
        status, saved = self.call('remember', payload)
        self.assertEqual(status, 200, saved)
        self.app.close()
        self.app = MemoryApplication(self.tmp.name, configuration=self.config)
        self.addCleanup(self.app.close)
        status, replay = self.call('remember', payload)
        self.assertEqual(status, 200, replay)
        self.assertTrue(replay['data']['idempotentReplay'])
        self.assertEqual(self.call('recall', {'query': '测试内容'})[1]['data']['items'][0]['content'], payload['items'][0]['content'])

    def test_default_on_real_candidates_and_independent_switches(self):
        self.save(kind='commitment')
        status, data = self.call('recall', {'query': '本地检索', 'includeInferences': True})
        self.assertEqual(status, 200, data)
        self.assertEqual({x['derivationType'] for x in data['data']['inferences']}, {'reflection', 'gestalt'})
        self.assertTrue(all(x['epistemicStatus'] == 'asserted' for x in data['data']['items']))
        self.assertEqual(self.call('recall', {'query': '本地检索'})[1]['data']['inferences'], [])
        before = data['memoryGeneration']
        self.config.value['scopes'][0]['memory'] = {'gestalt': {'enabled': False}, 'reflection': {'enabled': False}, 'inertia': {'enabled': False}}
        caps = self.capabilities()[1]
        self.assertEqual(caps['memoryGeneration'], before + 1)
        self.assertTrue(all(not x['enabled'] for x in caps['data']['features'].values()))
        self.assertEqual(self.call('recall', {'query': '本地检索', 'includeInferences': True})[1]['data']['inferences'], [])
        self.assertEqual(self.call('working-set', {'expectedGeneration': before, 'needKey': 'task', 'selectors': []})[0], 409)

    def test_disabled_safety_and_cross_perspective_revoke(self):
        first = self.save()
        body = self.payload(key='user-view', generation=first['memoryGeneration'])
        body['perspective'] = 'user'
        self.assertEqual(self.call('remember', body)[0], 200)
        self.config.value['scopes'][0]['memory'] = {'enabled': False}
        caps = self.capabilities()[1]
        self.assertEqual(self.call('recall', {'query': '本地检索'})[0], 403)
        self.assertEqual(self.call('source-status', {'subjectId': 'project:demo', 'sourceIds': ['source-1']})[0], 200)
        revoked = self.call('revoke-source', {'expectedGeneration': caps['memoryGeneration'], 'idempotencyKey': 'safe',
            'sourceRefs': [{'subjectId': 'project:demo', 'sourceId': 'source-1'}]})
        self.assertEqual(revoked[0], 200, revoked)
        self.config.value['scopes'][0]['memory'] = {'enabled': True}
        self.assertEqual(self.call('recall', {'query': '本地检索', 'perspective': 'user'})[1]['data']['items'], [])

    def test_inertia_deduplicates_sources_and_ignores_assistant(self):
        self.config.value['credentials'][0]['grants'][0]['sourceRole'] = 'user'
        saved = self.save()
        self.save(generation=saved['memoryGeneration'], key='duplicate')
        runtime = next(iter(self.app.v2.runtimes.values()))
        self.assertEqual(runtime.db.execute('SELECT count(*) FROM v2_signals').fetchone()[0], 1)
        self.config.value['credentials'][0]['grants'][0]['sourceRole'] = 'assistant'
        generation = self.capabilities()[1]['memoryGeneration']
        self.save(generation=generation, key='assistant', source='s2')
        self.assertEqual(runtime.db.execute('SELECT count(*) FROM v2_signals').fetchone()[0], 1)

    def test_commit_fault_rolls_back_source_and_memory_together(self):
        self.capabilities()
        runtime = next(iter(self.app.v2.runtimes.values()))
        with patch.object(runtime, 'save_receipt', side_effect=ValueError('synthetic fault')):
            self.assertEqual(self.call('remember', self.payload())[0], 400)
        self.assertEqual(self.capabilities()[1]['memoryGeneration'], 0)
        self.assertEqual(runtime.db.execute('SELECT count(*) FROM memories').fetchone()[0], 0)
        self.assertEqual(runtime.db.execute('SELECT count(*) FROM v2_sources').fetchone()[0], 0)

    def test_revoke_serializes_with_release(self):
        self.save()
        runtime = next(iter(self.app.v2.runtimes.values()))
        entered, release, revoked = threading.Event(), threading.Event(), threading.Event()
        output = []
        def emit(status, response):
            entered.set()
            release.wait(2)
            output.append(response)
        reader = threading.Thread(target=lambda: self.app.v2.handle('POST', '/v2/recall',
            {'Authorization': 'Bearer synthetic-host-token'}, {'scope': SCOPE, 'query': '本地检索'}, emit))
        def revoke():
            self.call('revoke-source', {'expectedGeneration': 1, 'idempotencyKey': 'concurrent',
                'sourceRefs': [{'subjectId': 'project:demo', 'sourceId': 'source-1'}]})
            revoked.set()
        reader.start()
        self.assertTrue(entered.wait(2))
        writer = threading.Thread(target=revoke)
        writer.start()
        self.assertFalse(revoked.wait(.05))
        release.set()
        reader.join(2)
        writer.join(2)
        self.assertTrue(revoked.is_set())
        self.assertEqual(self.call('recall', {'query': '本地检索'})[1]['data']['items'], [])

    def test_required_ast_does_not_fake_structure(self):
        status, result = self.call('recall', {'query': 'send', 'retrieval': {'code': {
            'repoId': 'demo', 'snapshotId': 'snap', 'indexGeneration': 1, 'structuralPolicy': 'required'}}})
        self.assertEqual(status, 503, result)

    def test_multiline_memory_and_source_are_valid_text(self):
        content = '合成设计约定\n第二行\t保留格式'
        saved = self.save(content=content)
        status, response = self.call('recall', {'query': '第二行'})
        self.assertEqual(status, 200, response)
        self.assertIn('第二行', response['data']['items'][0]['content'])
        status, response = self.call('evidence', {'subjectIds': ['project:demo'],
            'expectedGeneration': saved['memoryGeneration'], 'memoryIds': saved['data']['memoryIds']})
        self.assertEqual(status, 200, response)
        self.assertIn('第二行', response['data']['items'][0]['excerpt'])

    def test_global_explicit_disable_is_inherited_by_scope_overrides(self):
        self.config.value['memory']['reflection'] = {'enabled': False}
        self.config.value['scopes'][0]['memory'] = {'gestalt': {'enabled': False}}
        caps = self.capabilities()[1]
        self.assertFalse(caps['data']['features']['reflection']['enabled'])
        self.assertFalse(caps['data']['features']['gestalt']['enabled'])
        self.assertTrue(caps['data']['features']['inertia']['enabled'])
        self.config.value['memory']['enabled'] = False
        self.assertEqual(self.call('recall', {'query': '合成'})[0], 403)

    def test_candidate_review_requires_separate_capability(self):
        saved = self.save(kind='commitment')
        candidates = self.call('recall', {'query': '项目', 'includeInferences': True})[1]['data']['inferences']
        body = {'candidateId': candidates[0]['candidateId'], 'decision': 'approved',
                'expectedGeneration': saved['memoryGeneration']}
        self.assertEqual(self.call('candidates/review', body)[0], 403)
        self.config.value['credentials'][0]['grants'][0]['capabilities'] = [*CAPS, 'memory:review']
        body['expectedGeneration'] = self.capabilities()[1]['memoryGeneration']
        status, approved = self.call('candidates/review', body)
        self.assertEqual(status, 200, approved)
        self.assertEqual(approved['data']['epistemicStatus'], 'inferred')

    def test_assistant_repetition_cannot_keep_revoked_user_decision_alive(self):
        self.config.value['credentials'][0]['grants'][0]['sourceRole'] = 'user'
        self.save()
        self.config.value['credentials'][0]['grants'][0]['sourceRole'] = 'assistant'
        generation = self.capabilities()[1]['memoryGeneration']
        saved = self.save(source='assistant-repeat', key='repeat', generation=generation)
        status, response = self.call('revoke-source', {'idempotencyKey': 'remove-user',
            'expectedGeneration': saved['memoryGeneration'],
            'sourceRefs': [{'subjectId': 'project:demo', 'sourceId': 'source-1'}]})
        self.assertEqual(status, 200, response)
        self.assertEqual(self.call('recall', {'query': '本地检索'})[1]['data']['items'], [])
