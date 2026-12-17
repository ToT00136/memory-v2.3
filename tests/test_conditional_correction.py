"""Conditional correction regressions use in-memory databases and no services."""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
import unittest

from conditional_correction_fixture import apply_case, CONDITIONAL_CORRECTION_CASES
from core.memory.SourceAssessment import assess_source, correction_is_conditional
from core.memory.MemoryStore import MemoryStore
from conditional_correction_fixture import ACCOUNT, SUBJECT, SOURCE, NOW


def correction(**overrides):
    return {'kind': 'preference', 'slot': 'diet_preference', 'content': '用户不喜欢辣味',
            'claimText': '我不喜欢辣味', 'supersedes': 'old', **overrides}


class ConditionalCorrectionTests(unittest.TestCase):
    def test_extended_chinese_conditions_never_supersede(self):
        for text in CONDITIONAL_CORRECTION_CASES:
            with self.subTest(text=text):
                self.assertTrue(correction_is_conditional('用户不喜欢辣味', text, '我不喜欢辣味'))
                self.assertTrue(assess_source('用户不喜欢辣味', text, '我不喜欢辣味')['uncertain'])
                result = apply_case(text, correction())
                self.assertEqual(result['oldActive'], 1)
                self.assertEqual(result['edges'], 0)
                self.assertEqual(result['response']['memoryIds'], [])
                self.assertEqual(result['response']['rejected'][0]['reason'],
                                 'conditional source cannot supersede memory')

    def test_conditional_supersedes_is_rejected_through_the_leased_journal(self):
        for text in ('如果我说错了，其实我不喜欢辣味。',
                     '要是我说错了，就不是喜欢辣味，更正为我不喜欢辣味。',
                     '假如搬家，更正：我不喜欢辣味。',
                     '我如果搬家，天气很好，更正：我不喜欢辣味。',
                     'If I were wrong, correction: I dislike spicy food.'):
            candidate = correction()
            if text.startswith('If'):
                candidate.update(content='I dislike spicy food', claimText='I dislike spicy food')
            with self.subTest(text=text):
                result = apply_case(text, candidate)
                self.assertEqual(result['oldActive'], 1)
                self.assertEqual(result['edges'], 0)
                self.assertEqual(result['response']['memoryIds'], [])
                self.assertEqual(result['response']['rejected'][0]['reason'],
                                 'conditional source cannot supersede memory')
                self.assertEqual(result['jobStatus'], 'stored')

    def test_explicit_corrections_and_scope_resets_still_supersede(self):
        for text in ('更正：我不喜欢辣味。',
                     '如果下雨，我喜欢咖啡。更正：我不喜欢辣味。',
                     '如果下雨，我喜欢咖啡，但我现在更正：我不喜欢辣味。',
                     '如果下雨，我喜欢咖啡，现在明确按不喜欢辣味来记。'):
            with self.subTest(text=text):
                result = apply_case(text, correction())
                self.assertEqual(result['oldActive'], 0)
                self.assertEqual(result['edges'], 1)
                self.assertEqual(result['response']['rejected'], [])

    def test_narrowed_claim_and_excerpt_cannot_drop_original_condition(self):
        text = '如果我说错了，更正：我不喜欢辣味。'
        result = apply_case(text, correction(), excerpt='我不喜欢辣味。')
        self.assertEqual(result['oldActive'], 1)
        self.assertEqual(result['edges'], 0)

    def test_persisted_conditional_source_wins_over_changed_replay(self):
        result = apply_case('更正：我不喜欢辣味。', correction(),
                            persisted_text='如果我说错了，更正：我不喜欢辣味。')
        self.assertEqual(result['oldActive'], 1)
        self.assertEqual(result['edges'], 0)

    def test_source_scope_helper_keeps_conditions_local(self):
        for text, expected in (
            ('如果我说错了，其实是辣味。', True),
            ('如果我错了...更正：我不喜欢辣味。', True),
            ('如果我错了，我现在如果改口，更正：我不喜欢辣味。', True),
            ('“如果我错了”，更正：我不喜欢辣味。', False),
            ('更正：我不喜欢辣味，如果以后变了再更新。', False),
            ('如果下雨，我喜欢咖啡；更正：我不喜欢辣味。', False),
        ):
            with self.subTest(text=text):
                self.assertEqual(correction_is_conditional('用户不喜欢辣味', text, '我不喜欢辣味'), expected)

    def test_source_less_legacy_writes_cannot_use_a_conditional_claim_or_content(self):
        cases = [
            (correction(claimText='如果我说错了，其实我不喜欢辣味。'), False),
            ({'kind': 'preference', 'slot': 'diet_preference',
              'content': '如果我说错了，其实用户不喜欢辣味', 'supersedes': 'old'}, False),
            (correction(claimText='更正：我不喜欢辣味。'), True),
        ]
        for selected, allowed in cases:
            with self.subTest(selected=selected):
                store = MemoryStore(':memory:', now=lambda: NOW)
                try:
                    scope = {'accountScope': ACCOUNT, 'chatKey': 'wechat:private:12345'}
                    old = {'subjectId': SUBJECT, 'subject': '用户', 'kind': 'preference',
                           'content': '用户喜欢辣味', 'sourceIds': ['d' * 64]}
                    previous = store.remember({**scope, 'requestId': 'old', 'expectedGeneration': 0,
                                               'items': [old]})['memoryIds'][0]
                    result = store.remember({**scope, 'requestId': 'new', 'expectedGeneration': 0,
                        'items': [{**selected, 'subjectId': SUBJECT, 'subject': '用户',
                                   'sourceIds': [SOURCE], 'supersedes': previous}]})
                    self.assertEqual(store._db.execute('SELECT active FROM memories WHERE id=?',
                                                      (previous,)).fetchone()[0], 0 if allowed else 1)
                    self.assertEqual(len(result['rejected']), 0 if allowed else 1)
                finally:
                    store.close()

    def test_condition_beyond_profile_assessment_window_still_fences_correction(self):
        source = '背景' * 2500 + '。如果我说错了，更正：我不喜欢辣味。'
        self.assertTrue(correction_is_conditional('用户不喜欢辣味', source, '我不喜欢辣味'))

    def test_bare_current_and_past_words_cannot_clear_a_conditional_correction(self):
        for text in ('如果我说错了，其实我现在不喜欢辣味。',
                     '如果我说错了，以前我不喜欢辣味。',
                     '要是我说错了，目前我不喜欢辣味。'):
            with self.subTest(text=text):
                self.assertTrue(correction_is_conditional('用户不喜欢辣味', text, '我不喜欢辣味'))
                result = apply_case(text, correction())
                self.assertEqual(result['oldActive'], 1)
                self.assertEqual(result['edges'], 0)
                self.assertEqual(result['response']['memoryIds'], [])

    def test_postposed_hypothetical_qualifies_the_preceding_correction(self):
        for text in ('我不喜欢辣味，这只是假设。',
                     '更正：我不喜欢辣味，这只是假设。'):
            with self.subTest(text=text):
                result = apply_case(text, correction())
                self.assertEqual(result['oldActive'], 1)
                self.assertEqual(result['edges'], 0)
                self.assertEqual(result['response']['memoryIds'], [])
        quoted = '更正：我不喜欢辣味，“这只是假设”是文章标题。'
        self.assertFalse(correction_is_conditional('用户不喜欢辣味', quoted, '我不喜欢辣味'))
        self.assertEqual(apply_case(quoted, correction())['oldActive'], 0)

    def test_conditional_candidate_cannot_borrow_unconditional_source_authority(self):
        for candidate in (
            correction(claimText='如果我说错了，其实我不喜欢辣味。'),
            correction(content='如果我说错了，其实用户不喜欢辣味'),
        ):
            with self.subTest(candidate=candidate):
                result = apply_case('更正：我不喜欢辣味。', candidate)
                self.assertEqual(result['oldActive'], 1)
                self.assertEqual(result['edges'], 0)
                self.assertEqual(result['response']['rejected'][0]['reason'],
                                 'conditional source cannot supersede memory')


if __name__ == '__main__':
    unittest.main()
