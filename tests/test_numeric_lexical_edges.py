"""Literal, SQL and weak-fragment paths share intact numeric/version edges."""
import unittest

from core.memory.TextIndex import _literal_match, identifier_lexical_match, short_fragment_coverage
import tests.test_short_fragments_and_subject_defaults as fragments
import tests.test_v23_api as api


class NumericLexicalEdgeTests(unittest.TestCase):
    setUp = fragments.ShortFragmentTests.setUp
    put = fragments.ShortFragmentTests.put
    recall = fragments.ShortFragmentTests.recall

    def test_strict_and_fragment_paths_reject_partial_dotted_numbers(self):
        for query, text in [('3', '12.3'), ('12', '12.3'), ('3', '3.12'),
                            ('13', '3.13'), ('2.3', '2.3.4'), ('3.1', '3.1.5'),
                            ('12.3', '12.3.4'), ('3kg', '2.3kg')]:
            with self.subTest(query=query, text=text):
                self.assertFalse(_literal_match(query, text))
                self.assertIsNone(short_fragment_coverage(query, text))
                self.assertIsNone(identifier_lexical_match(query, text))
        for query, text in [('3', '计数3个'), ('3', '3.'), ('3', '(3)'),
                            ('12.3', '版本12.3。'), ('2026', '2026-11-06')]:
            with self.subTest(query=query, text=text):
                self.assertTrue(_literal_match(query, text))
        self.assertEqual(identifier_lexical_match('3.13', 'python3.13').kind, 'identifier-component')

    def test_store_keeps_exact_number_and_whole_version_only(self):
        exact = self.put('合成计数 3')
        decimal = self.put('合成数值 12.3')
        self.put('合成版本 12.3.4')
        self.put('合成数值 3.12')
        self.assertEqual([x['id'] for x in self.recall('3')['items']], [exact])
        self.assertEqual([x['id'] for x in self.recall('12.3')['items']], [decimal])
        self.assertTrue(self.recall('12.3')['items'][0]['lexicalHit'])
        self.assertFalse(self.recall('12.3')['items'][0]['partialHit'])

    def test_fts_absence_and_failure_cannot_restore_truncated_version_hits(self):
        exact = self.put('合成版本 2.3')
        self.put('合成版本 2.3.4')
        self.assertEqual([x['id'] for x in self.recall('2.3')['items']], [exact])
        self.store._has_fts = False
        self.assertEqual([x['id'] for x in self.recall('2.3')['items']], [exact])
        self.store._db.execute('DROP TABLE memory_fts')
        self.store._db.commit()
        self.store._has_fts = True
        self.assertEqual([x['id'] for x in self.recall('2.3')['items']], [exact])

    def test_invalid_numeric_prefixes_are_filtered_before_candidate_limit(self):
        for i in range(205):
            self.put(f'合成版本 12.3.4 条目{i}')
        exact = self.put('合成完整数值 12.3')
        result = self.recall('12.3', limit=1)
        self.assertEqual([x['id'] for x in result['items']], [exact])
        self.assertFalse(result['budgetExhausted'])


class V2NumericLexicalEdgeTests(unittest.TestCase):
    setUp = api.V2ApiTests.setUp
    call = api.V2ApiTests.call
    payload = api.V2ApiTests.payload
    save = api.V2ApiTests.save

    def test_lexical_v2_does_not_return_decimal_suffix_as_whole_integer(self):
        self.config.value['memory']['embedding'] = {'enabled': False}
        self.save(content='合成数值 12.3')
        status, response = self.call('recall', {'query': '3'})
        self.assertEqual(status, 200, response)
        self.assertEqual(response['data']['items'], [])
        self.assertTrue(response['data']['abstain'])
        exact = self.call('recall', {'query': '12.3'})[1]['data']
        self.assertGreater(len(exact['items']), 0)
        self.assertTrue(exact['items'][0]['retrievalSignals']['lexicalHit'])
