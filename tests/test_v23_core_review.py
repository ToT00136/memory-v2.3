"""Final review regressions for v2 authorization, budgets and transactions.

All data is synthetic; the real HTTP handler uses an in-memory transport.
"""
import copy
import pathlib
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from memory_service.configuration import RegisteredConfiguration
from services.MemoryService import MemoryApplication
from tests.v23_helpers import request

SCOPE = {'tenantId': 'review-tenant', 'workspaceId': 'review-workspace', 'namespace': 'notes'}
TOKEN = 'synthetic-core-review-token'
CAPS = ['memory:read', 'memory:write', 'memory:evidence', 'memory:original',
        'memory:forget', 'memory:forget-subject', 'memory:revoke-source']


class CoreReviewTests(unittest.TestCase):
    def setUp(self):
        root = pathlib.Path(__file__).resolve().parents[1] / 'runtime/test-data'
        root.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.tmp.cleanup)
        self.config = RegisteredConfiguration({'memory': {'enabled': True}, 'scopes': [{'scope': SCOPE}],
            'credentials': [{'principalId': 'review-host', 'token': TOKEN, 'grants': [
                {'scope': SCOPE, 'subjectIds': ['subject:one', 'subject:two'], 'capabilities': CAPS,
                 'perspectives': ['self', 'user'], 'sourceRole': 'user'}]}]})
        self.app = MemoryApplication(self.tmp.name, configuration=self.config)
        self.addCleanup(self.app.close)

    def call(self, operation, body=None):
        return request(self.app, '/v2/' + operation, {'scope': SCOPE, **(body or {})}, token=TOKEN)

    def generation(self):
        return request(self.app, '/v2/capabilities?' + urlencode(SCOPE), method='GET', token=TOKEN)[1]['memoryGeneration']

    def payload(self, *, generation=0, key='save', source='source:one', content='合成项目采用本地检索', kind='decision', **item_fields):
        return {'idempotencyKey': key, 'expectedGeneration': generation,
                'items': [{'clientItemId': key, 'subjectId': 'subject:one', 'kind': kind,
                    'content': content, 'sourceRefs': [{'subjectId': 'subject:one', 'sourceId': source}], **item_fields}],
                'sourceRecords': [{'subjectId': 'subject:one', 'sourceId': source, 'kind': 'user_statement',
                    'content': content, 'observedAt': '2026-01-01T00:00:00Z'}]}

    def save(self, body=None):
        status, response = self.call('remember', body or self.payload())
        self.assertEqual(status, 200, response)
        return response

    def test_later_grant_can_authorize_another_perspective(self):
        first = self.config.value['credentials'][0]['grants'][0]
        first['perspectives'] = ['self']
        self.config.value['credentials'][0]['grants'].append({**copy.deepcopy(first), 'perspectives': ['user']})
        status, response = self.call('recall', {'query': '合成项目', 'perspective': 'user'})
        self.assertEqual(status, 200, response)

    def test_replay_survives_unrelated_subject_grant_removal(self):
        payload = self.payload()
        saved = self.save(payload)
        self.config.value['credentials'][0]['grants'][0]['subjectIds'] = ['subject:one']
        status, replay = self.call('remember', payload)
        self.assertEqual(status, 200, replay)
        self.assertTrue(replay['data']['idempotentReplay'])
        self.assertEqual(replay['data']['memoryIds'], saved['data']['memoryIds'])

    def test_working_set_inferences_share_total_character_budget(self):
        saved = self.save(self.payload(kind='commitment'))
        status, response = self.call('working-set', {'expectedGeneration': saved['memoryGeneration'],
            'needKey': 'synthetic-task', 'selectors': [{'subjectId': 'subject:one', 'kind': 'commitment'}],
            'maxChars': 0, 'includeInferences': True})
        self.assertEqual(status, 200, response)
        returned = response['data']['items'] + response['data']['inferences']
        self.assertEqual(sum(len(item.get('content', '')) for item in returned), 0, response)
        self.assertTrue(response['data']['truncated'])

    def test_forget_superseded_id_deletes_its_correction_chain(self):
        first = self.save(self.payload(slot='deployment'))
        previous_id = first['data']['memoryIds'][0]
        second = self.save(self.payload(generation=first['memoryGeneration'], key='correct', source='source:two',
            content='更正：合成项目采用远程检索', slot='deployment', supersedes=previous_id))
        status, response = self.call('forget', {'expectedGeneration': second['memoryGeneration'],
            'idempotencyKey': 'forget-old-version', 'selector': {'memoryIds': [previous_id]}})
        self.assertEqual(status, 200, response)
        self.assertEqual(response['data']['forgottenCount'], 2)
        self.assertEqual(self.call('recall', {'query': '合成项目'})[1]['data']['items'], [])

    def test_working_set_candidates_stay_with_requested_selectors(self):
        first = self.save(self.payload(kind='commitment'))
        second = self.save(self.payload(generation=first['memoryGeneration'], key='other-kind', source='source:two',
            content='合成项目单独保存架构决定', kind='decision'))
        status, response = self.call('working-set', {'expectedGeneration': second['memoryGeneration'],
            'needKey': 'decision-only', 'selectors': [{'subjectId': 'subject:one', 'kind': 'decision'}],
            'includeInferences': True})
        self.assertEqual(status, 200, response)
        self.assertEqual(len(response['data']['items']), 1)
        self.assertEqual(response['data']['inferences'], [])

    def test_forget_receipt_keeps_only_touched_subject_authorization(self):
        saved = self.save()
        body = {'expectedGeneration': saved['memoryGeneration'], 'idempotencyKey': 'forget-replay',
                'selector': {'memoryIds': saved['data']['memoryIds']}}
        self.assertEqual(self.call('forget', body)[0], 200)
        self.config.value['credentials'][0]['grants'][0]['subjectIds'] = ['subject:one']
        status, replay = self.call('forget', body)
        self.assertEqual(status, 200, replay)
        self.assertTrue(replay['data']['idempotentReplay'])
        self.config.value['credentials'][0]['grants'][0]['subjectIds'] = ['subject:two']
        self.assertEqual(self.call('forget', body)[0], 403)

    def test_derived_failure_status_survives_idempotent_replay(self):
        self.generation()
        runtime = next(iter(self.app.v2.runtimes.values()))
        payload = self.payload(kind='commitment')
        with patch.object(runtime, 'run_local_rules', side_effect=RuntimeError('synthetic rule fault')):
            saved = self.save(payload)
        self.assertEqual(saved['data']['derivedWork'].get('status'), 'failed')
        status, replay = self.call('remember', payload)
        self.assertEqual(status, 200, replay)
        self.assertEqual(replay['data']['derivedWork'], saved['data']['derivedWork'])

    def test_revoke_batch_receipt_fault_rolls_back_all_sources(self):
        first = self.save()
        second = self.save(self.payload(generation=first['memoryGeneration'], key='second', source='source:two', content='合成项目保留独立来源'))
        runtime = next(iter(self.app.v2.runtimes.values()))
        with patch.object(runtime, 'save_receipt', side_effect=ValueError('synthetic commit fault')):
            status, _ = self.call('revoke-source', {'idempotencyKey': 'revoke-batch', 'expectedGeneration': second['memoryGeneration'],
                'sourceRefs': [{'subjectId': 'subject:one', 'sourceId': source} for source in ('source:one', 'source:two')]})
        self.assertEqual(status, 400)
        self.assertEqual(self.generation(), second['memoryGeneration'])
        status, response = self.call('source-status', {'subjectId': 'subject:one', 'sourceIds': ['source:one', 'source:two']})
        self.assertEqual(status, 200, response)
        self.assertEqual([item['status'] for item in response['data']['items']], ['active', 'active'])


if __name__ == '__main__':
    unittest.main()
