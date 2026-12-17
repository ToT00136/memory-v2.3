import copy
from datetime import datetime, timezone
import unittest
from unittest.mock import patch

from memory_core.policy import FEATURES, effective_enabled, normalize_policy
from memory_core.reflection import LocalRuleBackend, RULE_VERSION
from memory_service.security import APIError
import tests.test_v23_api as api


class PolicyTests(unittest.TestCase):
    def test_defaults_and_individual_explicit_false(self):
        for disabled in FEATURES:
            source = {disabled: {'enabled': False}}
            before = copy.deepcopy(source)
            policy = normalize_policy(source)
            self.assertEqual(source, before)
            for feature in FEATURES:
                self.assertEqual(effective_enabled(policy, feature), feature != disabled)

    def test_outer_switch_wins_and_invalid_values_reject(self):
        disabled = normalize_policy({'enabled': False})
        self.assertTrue(all(not effective_enabled(disabled, name) for name in FEATURES))
        for value in (None, [], 'false', 0):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_policy({'reflection': value})
        for value in (None, 0, 1, 'false'):
            with self.subTest(enabled=value), self.assertRaises(ValueError):
                normalize_policy({'gestalt': {'enabled': value}})
        for value in (0, 97, True, '3'):
            with self.assertRaises(ValueError):
                normalize_policy({'reflection': {'maxCandidates': value}})

    def test_remote_backend_cannot_replace_local_without_disclosure_adapter(self):
        with self.assertRaises(ValueError):
            normalize_policy({'reflection': {'backend': 'model', 'vendor': 'fake'}})


class LocalRuleTests(unittest.TestCase):
    def setUp(self):
        self.backend = LocalRuleBackend()
        self.now = int(datetime(2026, 6, 1, tzinfo=timezone.utc).timestamp() * 1000)

    def memory(self, mid='m1', **changes):
        return {'memoryId': mid, 'subjectId': 'project:synthetic', 'kind': 'commitment',
                'content': '合成任务', 'perspective': 'self', 'slot': 'task',
                'sourceRefs': [{'subjectId': 'project:synthetic', 'sourceId': 'source-' + mid, 'role': 'user'}],
                'evidenceIds': ['e-' + mid], **changes}

    def evaluate(self, *memories, **kwargs):
        return self.backend.evaluate(list(memories), now_ms=self.now, **kwargs)

    def test_explicit_deadline_and_invalid_validity_produce_review(self):
        result = self.evaluate(self.memory(content='合成任务截止：2026-01-01'),
            self.memory('m2', slot='other', validFrom='2026-03-01T00:00:00Z', validUntil='2026-01-01T00:00:00Z'))
        self.assertEqual({c['reason'] for c in result['candidates']}, {'deadline_review', 'invalid_validity_interval'})
        self.assertTrue(all(c['status'] == 'pending' and c['epistemicStatus'] == 'inferred' for c in result['candidates']))
        self.assertEqual(result['ruleVersion'], RULE_VERSION)

    def test_expired_and_future_evidence_without_inventing_replacement(self):
        result = self.evaluate(self.memory(validUntil='2026-01-01T00:00:00Z'),
            self.memory('m2', slot='future', validFrom='2027-01-01T00:00:00Z'))
        self.assertEqual({c['reason'] for c in result['candidates']}, {'expired_evidence', 'future_evidence'})
        self.assertTrue(all(c['dependencies'] and c['sourceRefs'] for c in result['candidates']))

    def test_revoked_source_is_not_copied_into_provenance(self):
        source = self.memory(sourceRefs=[{'subjectId': 'project:synthetic', 'sourceId': 'revoked', 'status': 'revoked'},
                                        {'subjectId': 'project:synthetic', 'sourceId': 'alive', 'role': 'user'}])
        candidate = self.evaluate(source)['candidates'][0]
        self.assertEqual(candidate['reason'], 'source_unavailable')
        self.assertEqual(candidate['sourceRefs'], [{'subjectId': 'project:synthetic', 'sourceId': 'alive'}])

    def test_conflict_only_within_subject_and_perspective_and_not_correction(self):
        left = self.memory()
        right = self.memory('m2', content='另一合成任务')
        self.assertEqual(self.evaluate(left, right)['candidates'][0]['reason'], 'conflicting_slot')
        for changes in ({'subjectId': 'other'}, {'perspective': 'user'}, {'supersedes': 'm1'}):
            self.assertEqual(self.evaluate(left, {**right, **changes})['candidates'], [])

    def test_working_set_and_ast_inconsistency_have_donor_dependencies(self):
        result = self.evaluate(self.memory(),
            working_set=[{'memoryId': 'm1', 'content': '过期内容', 'evidenceIds': ['e-m1']}],
            ast_references=[{'memoryId': 'm1', 'snapshotId': 'old', 'currentSnapshotId': 'new',
                             'status': 'resolved', 'indexGeneration': 1, 'currentIndexGeneration': 2}])
        self.assertEqual({c['reason'] for c in result['candidates']}, {'working_set_mismatch', 'ast_reference_mismatch'})
        self.assertTrue(all(c['dependencies'] == ['m1'] for c in result['candidates']))

    def test_limits_are_reported_and_candidates_never_generate_more_candidates(self):
        result = self.evaluate(*[self.memory(str(i), content='合成任务' + str(i)) for i in range(8)], max_candidates=2)
        self.assertEqual(len(result['candidates']), 2)
        self.assertTrue(result['truncated'])
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(self.evaluate()['candidates'], [])


class RuntimeCognitionTests(unittest.TestCase):
    setUp = api.V2ApiTests.setUp
    call = api.V2ApiTests.call
    capabilities = api.V2ApiTests.capabilities
    payload = api.V2ApiTests.payload
    save = api.V2ApiTests.save

    def runtime(self):
        return next(iter(self.app.v2.runtimes.values()))

    def candidates(self):
        return self.call('recall', {'query': '合成', 'includeInferences': True})[1]['data']['inferences']

    def test_local_backend_runs_offline_and_working_set_keeps_candidates_separate(self):
        with patch('urllib.request.urlopen', side_effect=AssertionError('network forbidden')):
            saved = self.save(content='合成任务截止：2026-01-01', kind='commitment')
            candidates = self.candidates()
            self.assertIn('deadline_review', {c['reason'] for c in candidates})
            result = self.call('working-set', {'expectedGeneration': saved['memoryGeneration'], 'needKey': 'task',
                'selectors': [{'subjectId': 'project:demo', 'kind': 'commitment'}], 'includeInferences': True})[1]['data']
        self.assertTrue(result['items'])
        self.assertTrue(all(c['epistemicStatus'] == 'asserted' for c in result['items']))
        self.assertTrue(all(c['epistemicStatus'] == 'inferred' for c in result['inferences']))
        self.assertTrue(all(c['provenance']['sourceRefs'] for c in candidates))

    def test_approval_never_creates_fact_and_revocation_invalidates_output(self):
        saved = self.save(kind='commitment')
        runtime = self.runtime()
        candidate = self.candidates()[0]
        approved = runtime.review_candidate('synthetic-reviewer', {'candidateId': candidate['candidateId'],
            'decision': 'approved', 'expectedGeneration': saved['memoryGeneration']}, ['project:demo'])
        self.assertEqual(approved['epistemicStatus'], 'inferred')
        self.assertEqual(runtime.db.execute('SELECT count(*) FROM memories').fetchone()[0], 1)
        self.assertIn('approved', {c['status'] for c in self.candidates()})
        response = self.call('revoke-source', {'sourceRefs': [{'subjectId': 'project:demo', 'sourceId': 'source-1'}],
            'idempotencyKey': 'synthetic-revoke', 'expectedGeneration': approved['committedGeneration']})
        self.assertEqual(response[0], 200)
        self.assertEqual(self.candidates(), [])

    def test_independent_switches_stop_generation_and_inertia_signals(self):
        self.config.value['credentials'][0]['grants'][0]['sourceRole'] = 'user'
        self.config.value['scopes'][0]['memory'] = {'inertia': {'enabled': False}, 'gestalt': {'enabled': False}}
        saved = self.save(content='合成任务截止：2026-01-01', kind='commitment')
        runtime = self.runtime()
        self.assertEqual(runtime.db.execute('SELECT count(*) FROM v2_signals').fetchone()[0], 0)
        self.assertEqual({c['derivationType'] for c in self.candidates()}, {'reflection'})
        self.config.value['scopes'][0]['memory']['reflection'] = {'enabled': False}
        caps = self.capabilities()[1]
        self.assertGreater(caps['memoryGeneration'], saved['memoryGeneration'])
        self.assertEqual(self.candidates(), [])

    def test_policy_shutdown_blocks_approval_of_old_candidate(self):
        self.save(kind='commitment')
        candidate = self.candidates()[0]
        self.config.value['scopes'][0]['memory'] = {candidate['derivationType']: {'enabled': False}}
        generation = self.capabilities()[1]['memoryGeneration']
        with self.assertRaises(APIError) as caught:
            self.runtime().review_candidate('synthetic-reviewer', {'candidateId': candidate['candidateId'],
                'decision': 'approved', 'expectedGeneration': generation}, ['project:demo'])
        self.assertEqual(caught.exception.status, 409)

    def test_repeat_rule_run_is_deduplicated(self):
        saved = self.save(kind='commitment')
        runtime = self.runtime()
        before = runtime.db.execute('SELECT count(*) FROM v2_candidates').fetchone()[0]
        runtime.run_local_rules(saved['data']['memoryIds'], 'self')
        self.assertEqual(runtime.db.execute('SELECT count(*) FROM v2_candidates').fetchone()[0], before)
        self.assertEqual(runtime.db.execute('SELECT count(*) FROM v2_rule_runs').fetchone()[0], 1)

    def test_candidate_expiry_advances_generation_and_blocks_old_working_set(self):
        self.config.value['memory']['gestalt'] = {'maxAgeDays': 1}
        self.config.value['memory']['reflection'] = {'maxAgeDays': 1}
        saved = self.save(kind='commitment')
        runtime = self.runtime()
        self.assertTrue(self.candidates())
        future = runtime.store.now() + 86400001
        with patch.object(runtime.store, 'now', return_value=future):
            self.assertEqual(self.candidates(), [], 'logical expiry must not wait for cleanup')
            self.assertTrue(runtime.maintenance.run_once())
            status, result = self.call('working-set', {'expectedGeneration': saved['memoryGeneration'],
                'needKey': 'expired', 'selectors': [{'subjectId': 'project:demo', 'kind': 'commitment'}]})
            self.assertEqual(status, 409, result)
            self.assertEqual(self.candidates(), [])
            generation = self.capabilities()[1]['memoryGeneration']
            self.assertEqual(generation, saved['memoryGeneration'] + 1)
            self.assertEqual(self.capabilities()[1]['memoryGeneration'], generation)
        self.assertTrue(all(row[0] == 'expired' for row in runtime.db.execute('SELECT status FROM v2_candidates')))

    def test_inertia_decays_without_duplicate_source_refresh(self):
        self.config.value['credentials'][0]['grants'][0]['sourceRole'] = 'user'
        self.capabilities()
        runtime = self.runtime()
        now = runtime.store.now()
        body = self.payload()
        body['sourceRecords'][0]['observedAt'] = datetime.fromtimestamp(now / 1000, timezone.utc).isoformat()
        status, saved = self.call('remember', body)
        self.assertEqual(status, 200, saved)
        mid = saved['data']['memoryIds'][0]
        with patch.object(runtime.store, 'now', return_value=now):
            original = runtime.inertia_weight(mid)
            self.assertAlmostEqual(original, 1.05)
            replay = self.call('remember', body)[1]
            self.assertTrue(replay['data']['idempotentReplay'])
            self.assertAlmostEqual(runtime.inertia_weight(mid), original)
        with patch.object(runtime.store, 'now', return_value=now + 90 * 86400000):
            self.assertAlmostEqual(runtime.inertia_weight(mid), 1.025)
        with patch.object(runtime.store, 'now', return_value=now + 180 * 86400000):
            self.assertEqual(runtime.inertia_weight(mid), 1.0)
        runtime.set_policy({'inertia': {'enabled': False}})
        self.assertEqual(runtime.inertia_weight(mid), 1.0)

    def test_global_explicit_false_is_inherited_by_scope(self):
        self.config.value['memory'] = {'enabled': True, 'gestalt': {'enabled': False}, 'inertia': {'enabled': False}}
        self.config.value['scopes'][0]['memory'] = {'reflection': {'enabled': True}}
        self.save(content='合成任务截止：2026-01-01', kind='commitment')
        features = self.capabilities()[1]['data']['features']
        self.assertFalse(features['gestalt']['enabled'])
        self.assertFalse(features['inertia']['enabled'])
        self.assertEqual({candidate['derivationType'] for candidate in self.candidates()}, {'reflection'})

    def test_partial_source_revoke_does_not_reuse_old_candidate_provenance(self):
        saved = self.save(kind='commitment')
        runtime = self.runtime()
        old_ids = {candidate['candidateId'] for candidate in self.candidates()}
        saved = self.save(kind='commitment', source='independent-source', key='independent-write',
                          generation=saved['memoryGeneration'])
        current = self.candidates()
        candidate = next(candidate for candidate in current if candidate['candidateId'] in old_ids)
        approved = runtime.review_candidate('synthetic-reviewer', {'candidateId': candidate['candidateId'],
            'decision': 'approved', 'expectedGeneration': saved['memoryGeneration']}, ['project:demo'])
        response = self.call('revoke-source', {'sourceRefs': [{'subjectId': 'project:demo', 'sourceId': 'source-1'}],
            'idempotencyKey': 'partial-revoke', 'expectedGeneration': approved['committedGeneration']})
        self.assertEqual(response[0], 200, response)
        recall = self.call('recall', {'query': '本地检索', 'includeInferences': True})[1]['data']
        self.assertTrue(recall['items'])
        self.assertFalse(old_ids.intersection(c['candidateId'] for c in recall['inferences']))
        self.assertEqual(recall['items'][0]['provenance'], [{'subjectId': 'project:demo', 'sourceId': 'independent-source'}])
