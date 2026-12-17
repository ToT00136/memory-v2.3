"""Structured components are complete tokens, not arbitrary long substrings."""
import unittest

from core.memory.TextIndex import identifier_lexical_match, short_fragment_coverage
import tests.test_short_fragments_and_subject_defaults as fragments
import tests.test_v23_api as api


class IdentifierComponentTests(unittest.TestCase):
    setUp = fragments.ShortFragmentTests.setUp
    recall = fragments.ShortFragmentTests.recall

    def put(self, text, subject=fragments.B, view='self'):
        self.serial += 1
        generation = self.store.stats(fragments.SCOPE)['generation']
        result = self.store.remember({**fragments.SCOPE, 'perspective': view,
            'requestId': str(self.serial), 'expectedGeneration': generation,
            'items': [{'subjectId': subject, 'subject': 'Synthetic', 'kind': 'preference',
                'content': text, 'importance': 1., 'confidence': 1.,
                'sourceIds': [f'{self.serial:064x}']}]})
        self.assertTrue(result.get('memoryIds'), result)
        return result['memoryIds'][0]

    def test_exact_components_have_no_four_character_or_whole_token_ratio_cap(self):
        cases = [('python', 'python3.13', 6/10), ('3.13', 'python3.13', 4/10),
                 ('build', 'build_distribution', 5/18),
                 ('distribution', 'build_distribution', 12/18),
                 ('PYTHON', 'ＰＹＴＨＯＮ３.１３', 6/10)]
        for query, text, ratio in cases:
            with self.subTest(query=query, text=text):
                match = identifier_lexical_match(query, text)
                self.assertEqual(match.kind, 'identifier-component')
                self.assertAlmostEqual(match.token_coverage, ratio)
                self.assertEqual(match.component_coverage, 1.)
        ordinary = identifier_lexical_match('Pyth', 'Python')
        self.assertEqual(ordinary.kind, 'short-fragment')
        self.assertAlmostEqual(ordinary.token_coverage, 4/6)
        self.assertIsNone(ordinary.component_coverage)
        # Keep the original bounded helper's public meaning: no disguised .4 >= .6.
        self.assertIsNone(short_fragment_coverage('3.13', 'python3.13'))
        self.assertIsNone(short_fragment_coverage('python', 'python3.13'))

    def test_arbitrary_long_fragments_and_numeric_truncation_remain_rejected(self):
        cases = [('Go', 'Django'), ('Rust', 'RustPython'), ('5kg', '15kg'),
                 ('2.3', 'v12.3'), ('2.3', 'v2.30'), ('3.1', 'python3.13'),
                 ('3.13', 'python13.13'), ('ython', 'python3.13'),
                 ('distrib', 'build_distribution'), ('distribution', 'redistribution'),
                 ('python', 'cpython3.13'), ('p', 'python3.13')]
        for query, text in cases:
            with self.subTest(query=query, text=text):
                self.assertIsNone(identifier_lexical_match(query, text))
                self.put('合成标识符 ' + text)
                self.assertEqual(self.recall(query)['items'], [])
                self.store.forget({**fragments.SCOPE, 'subjectId': fragments.B})

    def test_full_identifiers_and_explicit_separators_remain_strict(self):
        for query, text in [('python3.13', 'python3.13'), ('build', 'build-distribution'),
                            ('python', 'python 3.13')]:
            with self.subTest(query=query):
                self.assertIsNone(identifier_lexical_match(query, text))
                mid = self.put('合成标识符 ' + text)
                item = self.recall(query)['items'][0]
                self.assertEqual(item['id'], mid)
                self.assertTrue(item['lexicalHit'])
                self.assertFalse(item['partialHit'])
                self.assertIsNone(item['partialKind'])
                self.store.forget({**fragments.SCOPE, 'subjectId': fragments.B})

    def test_all_reported_misses_recall_with_explicit_kind_and_real_discount(self):
        version = self.put('合成解释器 python3.13')
        build = self.put('合成命令 build_distribution')
        for query, mid, full in [('python', version, 'python3.13'),
                                 ('3.13', version, 'python3.13'),
                                 ('build', build, 'build_distribution'),
                                 ('distribution', build, 'build_distribution')]:
            with self.subTest(query=query):
                item = self.recall(query)['items'][0]
                strict = self.recall(full)['items'][0]
                self.assertEqual(item['id'], mid)
                self.assertTrue(item['partialHit'])
                self.assertFalse(item['lexicalHit'])
                self.assertEqual(item['partialKind'], 'identifier-component')
                self.assertEqual(item['componentCoverage'], 1.)
                self.assertAlmostEqual(item['score'], strict['score']*.2)
                self.assertEqual(item['scoreBreakdown']['method'], 'rrf-60-identifier-component-v1')

    def test_component_fallback_is_identical_without_fts_and_on_fts_failure(self):
        self.put('合成解释器 python3.13 与 build_distribution')
        queries = ('python', '3.13', 'build', 'distribution')
        baseline = {query: self.recall(query)['items'] for query in queries}
        self.assertTrue(all(baseline.values()))
        self.store._has_fts = False
        for query in queries:
            self.assertEqual(self.recall(query)['items'], baseline[query])
        self.store._db.execute('DROP TABLE memory_fts')
        self.store._db.commit()
        self.store._has_fts = True
        for query in queries:
            self.assertEqual(self.recall(query)['items'], baseline[query])

    def test_component_candidates_cannot_displace_strict_matches_from_budget(self):
        for i in range(205):
            self.put(f'合成任务 build_distribution 编号{i}')
        exact = self.put('合成严格命令 build')
        result = self.recall('build', limit=1)
        self.assertEqual(result['items'][0]['id'], exact)
        self.assertFalse(result['items'][0]['partialHit'])
        self.assertTrue(result['budgetExhausted'])

    def test_subject_view_scope_and_forget_still_filter_components(self):
        own = self.put('合成解释器 python3.13', fragments.B)
        other = self.put('合成解释器 python3.13', fragments.C)
        history = self.put('合成解释器 python3.13', fragments.B, 'third-person')
        self.assertEqual({x['id'] for x in self.recall('python')['items']}, {own, other})
        self.assertEqual([x['id'] for x in self.recall('python', subjectIds=[fragments.B])['items']], [own])
        self.assertEqual([x['id'] for x in self.recall('python', subjectIds=[fragments.B],
                                                    perspective='third-person')['items']], [history])
        self.assertEqual(self.recall('python', chatKey='cli:another')['items'], [])
        self.assertEqual(self.recall('python', accountScope='d'*64)['items'], [])
        self.store.forget({**fragments.SCOPE, 'memoryId': own})
        self.assertEqual(self.recall('python', subjectIds=[fragments.B])['items'], [])

    def test_archive_activity_and_confidence_filters_also_apply_to_components(self):
        archived = self.put('合成解释器 python3.13 归档项')
        inactive = self.put('合成解释器 python3.13 停用项')
        uncertain = self.put('合成解释器 python3.13 低置信项')
        live = self.put('合成解释器 python3.13 有效项')
        db = self.store._db
        db.execute('INSERT INTO memory_archives VALUES(?,?,?,?,?,?)',
            (archived, fragments.A, fragments.SCOPE['chatKey'], fragments.B, 1800000000000, 'synthetic'))
        db.execute('UPDATE memories SET active=0 WHERE id=?', (inactive,))
        db.execute('UPDATE memories SET confidence=.1 WHERE id=?', (uncertain,))
        db.commit()
        self.assertEqual([x['id'] for x in self.recall('python')['items']], [live])
        self.assertEqual({x['id'] for x in self.recall('python', includeArchived=True)['items']},
                         {live, archived})


class V2ComponentTests(unittest.TestCase):
    setUp = api.V2ApiTests.setUp
    call = api.V2ApiTests.call
    payload = api.V2ApiTests.payload
    save = api.V2ApiTests.save

    def test_v2_marks_complete_components_and_enforces_subject_grants(self):
        self.save(content='合成解释器 python3.13 与 build_distribution')
        for query in ('python', '3.13', 'build', 'distribution'):
            with self.subTest(query=query):
                status, response = self.call('recall', {'query': query})
                self.assertEqual(status, 200, response)
                item = response['data']['items'][0]
                signals = item['retrievalSignals']
                self.assertTrue(signals['partialHit'])
                self.assertFalse(signals['lexicalHit'])
                self.assertEqual(signals['partialKind'], 'identifier-component')
                self.assertEqual(signals['componentCoverage'], 1.)
        self.config.value['credentials'][0]['grants'][0]['subjectIds'] = ['project:other']
        self.assertEqual(self.call('recall', {'query': 'python'})[1]['data']['items'], [])
        self.assertEqual(self.call('recall', {'query': 'python', 'subjectIds': ['project:demo']})[0], 403)

    def test_v2_revocation_cannot_be_bypassed_by_component_match(self):
        saved = self.save(content='合成解释器 python3.13')
        self.assertTrue(self.call('recall', {'query': 'python'})[1]['data']['items'])
        status, revoked = self.call('revoke-source', {'expectedGeneration': saved['memoryGeneration'],
            'idempotencyKey': 'revoke-component',
            'sourceRefs': [{'subjectId': 'project:demo', 'sourceId': 'source-1'}]})
        self.assertEqual(status, 200, revoked)
        self.assertEqual(self.call('recall', {'query': 'python'})[1]['data']['items'], [])
