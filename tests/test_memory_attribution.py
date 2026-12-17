import sys
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from services.MemoryService import annotate_recall_diagnostics, RECALL_SOURCES

PRIORITY = ('association', 'emotion', 'temporal', 'rerank', 'fts', 'dense', 'unknown')


class AttributionTests(unittest.TestCase):
    def diagnostic(self, items, **extra):
        result = {'items': items, **extra}
        return annotate_recall_diagnostics(result)['diagnostics']

    def test_exclusive_priority_and_all_signals(self):
        rows = [
            ({'id': 'assoc', 'src': ['dense', 'fts', 'association']}, 'association'),
            ({'id': 'emotion', 'src': ['dense', 'emotion']}, 'emotion'),
            ({'id': 'temporal', 'src': ['fts', 'temporal']}, 'temporal'),
            ({'id': 'rerank', 'src': ['dense', 'rerank']}, 'rerank'),
            ({'id': 'fts', 'src': ['fts', 'dense']}, 'fts'),
            ({'id': 'dense', 'src': ['dense']}, 'dense'),
            ({'id': 'unknown', 'src': []}, 'unknown'),
        ]
        diag = self.diagnostic([row for row, _ in rows])
        sources = {entry['id']: entry for entry in diag['sources']}
        self.assertEqual([sources[row['id']]['primarySrc'] for row, _ in rows],
                         [expected for _, expected in rows])
        self.assertEqual(tuple(sources['assoc']['allSrc']), ('dense', 'fts', 'association'))
        self.assertEqual(tuple(sources['unknown']['allSrc']), ('unknown',))
        self.assertEqual(tuple(diag['primaryCounts']), RECALL_SOURCES)
        self.assertEqual(sum(diag['primaryCounts'].values()), len(diag['sources']))
        self.assertEqual(diag['counts']['dense'], 5)

    def test_links_temporal_signal_and_duplicate_id_are_unique(self):
        items = [
            {'id': 'shared', 'src': ['dense']},
            {'id': 'shared', 'src': ['fts']},
            {'id': 'other', 'src': ['dense']},
        ]
        diag = self.diagnostic(items, associationLinks=[
            {'memoryId': 'shared', 'timeBasis': 'event'}])
        rows = [x for x in diag['sources'] if x['id'] == 'shared']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['primarySrc'], 'association')
        self.assertEqual(set(rows[0]['allSrc']), {'dense', 'fts', 'association', 'temporal'})
        self.assertEqual(len(diag['sources']), len(set(x['id'] for x in diag['sources'])))
        self.assertEqual(sum(diag['primaryCounts'].values()), len(diag['sources']))
        self.assertEqual(diag['countMode'], 'overlapping_signals')
        self.assertEqual(diag['counts']['dense'], 2)

    def test_real_recall_response_has_exclusive_rows_without_prompt_fields(self):
        sys.path.insert(0, str(ROOT / 'tests'))
        from test_memory_context_api import ContextApiTests
        case = ContextApiTests('test_scoped_context_references_are_authoritative_and_forget_invalidates')
        case.setUp()
        try:
            mid = case.put(91, '现在学习 Rust 编程', slot='study_language',
                           source='我现在学习 Rust 编程', quote='我现在学习 Rust 编程')
            code, response = case.rpc('/recall', {'query': '那现在呢？', 'contextQuery': 'Rust study_language', 'referenceIds': [mid], 'referenceGeneration': 0, 'subjectIds': ['b' * 64]})
            self.assertEqual(code, 200)
            diag = response['diagnostics']
            sample = {'source': 'real loopback MemoryService /recall response',
                      'status': code, 'itemCount': len(response.get('items', [])),
                      'diagnostics': diag}
            sample_path = ROOT / 'runtime' / 'test-data' / 'baseline-prerequisite-kzs92tqi' / 'primary-recall-sample.json'
            sample_path.parent.mkdir(parents=True, exist_ok=True)
            sample_path.write_text(json.dumps(sample, ensure_ascii=False, indent=2), encoding='utf-8')
            self.assertIn(mid, diag['returnedIds'])
            self.assertEqual({x['id'] for x in diag['sources']}, set(diag['returnedIds']))
            self.assertEqual(sum(diag['primaryCounts'].values()), len(diag['sources']))
            for field in ('sources', 'primarySrc', 'allSrc', 'primaryCounts'):
                self.assertNotIn(field, response.get('text', ''))
        finally:
            case.tearDown()


if __name__ == '__main__':
    unittest.main(verbosity=2)
