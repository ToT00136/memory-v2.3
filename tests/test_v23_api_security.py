"""Source and permission regressions through the actual in-memory HTTP handler."""
import copy
import unittest

import tests.test_v23_api as api
from tests.v23_helpers import request


class V2SecurityTests(unittest.TestCase):
    setUp = api.V2ApiTests.setUp
    call = api.V2ApiTests.call
    capabilities = api.V2ApiTests.capabilities
    payload = api.V2ApiTests.payload
    save = api.V2ApiTests.save

    def test_partial_revocation_drops_revoked_inertia_and_candidate_approval(self):
        self.config.value['credentials'][0]['grants'][0]['sourceRole'] = 'user'
        saved = self.save(kind='commitment')
        runtime = next(iter(self.app.v2.runtimes.values()))
        candidates = self.call('recall', {'query': '本地检索', 'includeInferences': True})[1]['data']['inferences']
        approved = runtime.review_candidate('reviewer', {'candidateId': candidates[0]['candidateId'],
            'decision': 'approved', 'expectedGeneration': saved['memoryGeneration']}, ['project:demo'])
        saved = self.save(kind='commitment', source='second-source', key='second', generation=approved['committedGeneration'])
        self.assertEqual(runtime.db.execute('SELECT count(*) FROM v2_signals').fetchone()[0], 2)
        response = self.call('revoke-source', {'idempotencyKey': 'revoke-one', 'expectedGeneration': saved['memoryGeneration'],
            'sourceRefs': [{'subjectId': 'project:demo', 'sourceId': 'source-1'}]})
        self.assertEqual(response[0], 200, response)
        self.assertEqual(runtime.db.execute('SELECT count(*) FROM v2_signals WHERE source=?',
            (runtime.internal('source', 'source-1'),)).fetchone()[0], 0)
        candidate = runtime.db.execute('SELECT status,content FROM v2_candidates WHERE id=?', (candidates[0]['candidateId'],)).fetchone()
        self.assertEqual(tuple(candidate), ('invalidated', ''))
        self.assertTrue(self.call('recall', {'query': '本地检索'})[1]['data']['items'])

    def test_forget_reports_actual_derived_invalidation_count(self):
        saved = self.save(kind='commitment')
        candidates = self.call('recall', {'query': '本地检索', 'includeInferences': True})[1]['data']['inferences']
        forgotten = self.call('forget', {'idempotencyKey': 'forget', 'expectedGeneration': saved['memoryGeneration'],
            'selector': {'memoryIds': saved['data']['memoryIds']}})
        self.assertEqual(forgotten[0], 200, forgotten)
        self.assertEqual(forgotten[1]['data']['affectedDerivedCount'], len(candidates))

    def test_evidence_and_working_set_cannot_expand_subject_grant(self):
        saved = self.save()
        narrow = copy.deepcopy(self.config.value['credentials'][0])
        narrow['token'], narrow['principalId'] = 'synthetic-other-token', 'other-reader'
        narrow['grants'][0]['subjectIds'] = ['project:other']
        self.config.value['credentials'].append(narrow)
        generation = self.capabilities()[1]['memoryGeneration']
        for operation, body in [
            ('evidence', {'subjectIds': ['project:demo'], 'memoryIds': saved['data']['memoryIds'], 'expectedGeneration': generation}),
            ('working-set', {'selectors': [{'subjectId': 'project:demo', 'kind': 'decision'}], 'needKey': 'x', 'expectedGeneration': generation})]:
            status, result = request(self.app, '/v2/' + operation, {'scope': api.SCOPE, **body}, token='synthetic-other-token')
            self.assertEqual(status, 403, result)
            self.assertNotIn('合成项目', str(result))

    def test_original_permission_revocation_takes_effect_before_content_release(self):
        saved = self.save()
        self.config.value['credentials'][0]['grants'][0]['capabilities'].remove('memory:original')
        status, result = self.call('evidence', {'subjectIds': ['project:demo'], 'memoryIds': saved['data']['memoryIds'],
            'expectedGeneration': saved['memoryGeneration'], 'includeOriginal': True})
        self.assertEqual(status, 403, result)
        self.assertNotIn('合成项目', str(result))

    def test_foreign_and_revoked_evidence_ids_do_not_leak_text(self):
        saved = self.save()
        old_evidence = self.call('recall', {'query': '本地检索'})[1]['data']['items'][0]['evidenceIds']
        revoked = self.call('revoke-source', {'sourceRefs': [{'subjectId': 'project:demo', 'sourceId': 'source-1'}],
            'idempotencyKey': 'revoke', 'expectedGeneration': saved['memoryGeneration']})[1]
        response = self.call('evidence', {'subjectIds': ['project:demo'], 'evidenceIds': old_evidence,
            'expectedGeneration': revoked['memoryGeneration'], 'includeOriginal': True})
        self.assertEqual(response[0], 200, response)
        self.assertEqual(response[1]['data']['items'], [])
        self.assertNotIn('合成项目', str(response))

    def test_unauthorized_scope_does_not_create_storage(self):
        foreign = {**api.SCOPE, 'namespace': 'foreign'}
        status, response = request(self.app, '/v2/recall', {'scope': foreign, 'query': 'anything'}, token='synthetic-host-token')
        self.assertEqual(status, 403, response)
        self.assertEqual(self.app.v2.runtimes, {})
