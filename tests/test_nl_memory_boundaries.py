"""Synthetic, in-memory probes; no provider, model, or service is used."""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
import sqlite3
import unittest

from core.memory.SourceAssessment import assess_source
from core.memory.TextIndex import scoped_lexical_ranks


class SourceBoundaries(unittest.TestCase):
    def test_plural_self_does_not_establish_individual_profile(self):
        for source in ('我们喜欢咖啡', '我们在学习Rust编程'):
            with self.subTest(source=source):
                content = source.replace('我们', '用户')
                self.assertFalse(assess_source(content, source)['eligible'])
        self.assertTrue(assess_source('用户喜欢咖啡', '我喜欢咖啡')['eligible'])

    def test_hypothetical_is_not_certain_self_evidence(self):
        for source in ('我如果搬家就喜欢简洁回复', 'I would prefer concise replies if I moved'):
            with self.subTest(source=source):
                content = '用户喜欢简洁回复' if source.startswith('我') else 'I prefer concise replies'
                result = assess_source(content, source)
                self.assertTrue(not result['eligible'] or result['uncertain'])
        self.assertFalse(assess_source('用户喜欢咖啡', '我喜欢咖啡')['uncertain'])

    def test_past_scope_must_not_be_erased_or_replaced_with_current(self):
        for cue in ('以前', '曾经', 'used to'):
            source = f'我{cue}喜欢咖啡' if cue != 'used to' else 'I used to like coffee'
            for content in ('用户喜欢咖啡', '用户现在喜欢咖啡') if cue != 'used to' else ('I like coffee', 'I currently like coffee'):
                with self.subTest(source=source, content=content):
                    self.assertFalse(assess_source(content, source)['eligible'])
            self.assertTrue(assess_source(source, source)['eligible'])
        self.assertTrue(assess_source('用户现在喜欢咖啡', '我现在喜欢咖啡')['eligible'])

    def test_clause_local_and_negation_controls(self):
        self.assertTrue(assess_source('用户现在喜欢咖啡',
                                     '我以前喜欢咖啡；我现在喜欢咖啡')['eligible'])
        self.assertFalse(assess_source('用户喜欢咖啡', '我不喜欢咖啡')['eligible'])
        self.assertTrue(assess_source('用户不喜欢咖啡', '我不喜欢咖啡')['eligible'])
        self.assertFalse(assess_source('用户喜欢咖啡', '“我喜欢咖啡。”')['eligible'])
        self.assertFalse(assess_source('I like coffee', 'We like coffee')['eligible'])
        self.assertFalse(assess_source('用户喜欢咖啡', '我朋友喜欢咖啡')['eligible'])

    def test_compound_preference_keeps_clause_local_polarity(self):
        for text in ('不吃辣，喜欢清淡的面食', '喜欢清淡，不吃辣'):
            with self.subTest(text=text):
                result = assess_source(text, text)
                self.assertTrue(result['eligible'], result)
                self.assertNotEqual(result['classification'], 'source_polarity_mismatch')
        # True antonym mismatches stay rejected.
        self.assertFalse(assess_source('用户喜欢辣', '我不喜欢辣')['eligible'])
        self.assertFalse(assess_source('用户不喜欢辣', '我喜欢辣')['eligible'])
        self.assertEqual(assess_source('用户喜欢辣', '我不喜欢辣')['classification'],
                         'source_polarity_mismatch')


class LexicalBoundaries(unittest.TestCase):
    def test_fts_hits_without_content_keep_their_original_ranks(self):
        class Query:
            def fetchall(self):
                return [{'rowid': 1}, {'rowid': 2, 'content': 'RustPython'},
                        {'rowid': 3, 'content': None},
                        {'rowid': 4, 'content': 'Rust'},
                        {'rowid': 5, 'content': ''}]

        class Db:
            def execute(self, *args):
                return Query()

        self.assertEqual(scoped_lexical_ranks(
            Db(), 'Rust', 'a', 'c', False, False, None, [], True),
            {1: 1, 3: 3, 4: 4})

    def test_latin_names_and_numeric_units_are_whole_tokens_in_fallback(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        for query, yes, no in [('Go', '我在学Go语言', '我使用Django'),
                               ('Rust', '我在学Rust编程', '我使用RustPython'),
                               ('5kg', '包裹重5kg左右', '包裹重15kg')]:
            with self.subTest(query=query):
                rows = [{'rowid': 1, 'content': yes}, {'rowid': 2, 'content': no}]
                ranks = scoped_lexical_ranks(db, query, 'a', 'c', False, False, None, rows, False)
                self.assertEqual(set(ranks), {1})

    def test_trigram_fts_cannot_bypass_identifier_boundaries(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute('CREATE TABLE memories(id TEXT, account TEXT, chat TEXT, active INTEGER, subject_id TEXT, content TEXT)')
        db.execute('CREATE TABLE memory_archives(memory_id TEXT)')
        db.execute("CREATE VIRTUAL TABLE memory_fts USING fts5(content, tokenize='trigram')")
        for i, content in enumerate(('我在学Rust编程', '我使用RustPython'), 1):
            db.execute('INSERT INTO memories VALUES(?,?,?,?,?,?)', (str(i), 'a', 'c', 1, 's', content))
            db.execute('INSERT INTO memory_fts(rowid, content) VALUES(?,?)', (i, content))
        rows = db.execute('SELECT rowid, content FROM memories').fetchall()
        self.assertEqual(set(scoped_lexical_ranks(db, 'Rust', 'a', 'c', False, False, None, rows, True)), {1})


class SourceQualifierScopeTests(unittest.TestCase):
    def assert_certain(self, source, summary='用户喜欢咖啡'):
        assessment = assess_source(summary, source)
        self.assertTrue(assessment['eligible'], assessment)
        self.assertFalse(assessment['uncertain'], assessment)

    def test_leading_conditional_applies_to_every_comma_clause(self):
        for qualifier in ('如果', '假如', '要是', '假设'):
            for comma in ('，', ','):
                for consequence in ('我喜欢咖啡', '天气很好，我喜欢咖啡', '我明确确认喜欢咖啡'):
                    source = f'{qualifier}我住在意大利{comma}{consequence}。'
                    with self.subTest(source=source):
                        assessment = assess_source('用户喜欢咖啡', source, '我喜欢咖啡')
                        self.assertTrue(assessment['eligible'])
                        self.assertTrue(assessment['uncertain'])

    def test_leading_past_scope_cannot_be_erased_or_replaced_with_current(self):
        for qualifier in ('以前', '过去', '曾经', '小时候', '儿时', '童年时', '从前', '当年'):
            for comma in ('，', ','):
                source = f'{qualifier}{comma}我住在意大利{comma}我喜欢咖啡。'
                for summary in ('用户喜欢咖啡', '用户现在喜欢咖啡'):
                    with self.subTest(source=source, summary=summary):
                        self.assertFalse(assess_source(summary, source, '我喜欢咖啡')['eligible'])
                with self.subTest(source=source, retained_scope=True):
                    self.assert_certain(source, f'用户{qualifier}喜欢咖啡')

    def test_qualifiers_after_a_leading_self_subject_are_inherited(self):
        assessment = assess_source('用户喜欢咖啡', '我如果住在意大利，我喜欢咖啡。')
        self.assertTrue(assessment['uncertain'])
        self.assertFalse(assess_source('用户现在喜欢咖啡', '我以前住在意大利，我喜欢咖啡。')['eligible'])
        self.assert_certain('如果我住在意大利，我现在喜欢咖啡。', '用户现在喜欢咖啡')

    def test_current_markers_inside_a_clause_end_inherited_qualifiers(self):
        for prefix in ('如果我有钱', '要是我有钱', '假如我有钱', '以前，如果有空'):
            for marker in ('现在', '目前', '如今'):
                for current_clause in (f'{marker}我喜欢咖啡', f'我{marker}喜欢咖啡',
                                       f'我其实{marker}喜欢咖啡'):
                    source = f'{prefix}，我喜欢茶，{current_clause}。'
                    with self.subTest(source=source):
                        self.assert_certain(source)
                        tea = assess_source('用户喜欢茶', source)
                        self.assertTrue(not tea['eligible'] or tea['uncertain'], tea)

    def test_temporal_prefixes_do_not_hide_a_new_condition(self):
        for prefix in ('现在如果', '目前假如', '我现在如果', '现在我如果'):
            source = f'{prefix}我住在意大利，我喜欢咖啡。'
            with self.subTest(source=source):
                self.assertTrue(assess_source('用户喜欢咖啡', source)['uncertain'])
        source = '以前如果我住在意大利，我喜欢咖啡。'
        self.assertTrue(assess_source('用户以前喜欢咖啡', source)['uncertain'])
        source = '如果我住在意大利，我喜欢咖啡，现在如果搬到巴黎，我喜欢咖啡。'
        self.assertTrue(assess_source('用户喜欢咖啡', source)['uncertain'])

    def test_an_independent_current_qualifier_ends_inheritance(self):
        for source in (
            '以前不喜欢，现在我喜欢咖啡。',
            '以前，我喜欢茶，现在我喜欢咖啡。',
            '以前，我喜欢咖啡，我现在喜欢咖啡。',
            '以前，我喜欢咖啡，目前我喜欢咖啡。',
            '以前，我喜欢咖啡，如今我喜欢咖啡。',
            '以前，我喜欢茶，现在按喜欢咖啡来记。',
            '以前，我喜欢茶，现在明确按喜欢咖啡来记。',
            '如果我住在意大利，我喜欢咖啡，现在我喜欢咖啡。',
            '如果我住在意大利，我喜欢咖啡，但我现在喜欢咖啡。',
        ):
            with self.subTest(source=source):
                self.assert_certain(source)
        self.assert_certain('如果我住在意大利，我会喜欢红茶，不过我以前喜欢咖啡。',
                            '用户以前喜欢咖啡')

    def test_independent_contrast_ends_inherited_past_scope(self):
        self.assert_certain('以前我喜欢狗，但是我喜欢猫', '我喜欢猫')
        for source in ('以前我喜欢狗，但是我以前喜欢猫',
                       '以前我喜欢狗，但是我曾经喜欢猫'):
            with self.subTest(source=source):
                self.assertFalse(assess_source('我喜欢猫', source)['eligible'])

    def test_every_own_contrast_resets_past_with_or_without_comma(self):
        for qualifier in ('以前', '之前', '过去', '曾经'):
            for previous in (f'{qualifier}我喜欢狗', f'我{qualifier}喜欢狗'):
                for contrast in ('但是', '可是', '不过', '然而', '但'):
                    for comma in ('，', ',', ''):
                        source = f'{previous}{comma}{contrast}我喜欢猫'
                        with self.subTest(source=source):
                            self.assert_certain(source, '我喜欢猫')
                            self.assertFalse(assess_source('我喜欢狗', source)['eligible'])

    def test_contrast_reset_keeps_the_earlier_clause_historical(self):
        for qualifier in ('以前', '之前', '过去', '曾经'):
            for contrast in ('但是', '可是', '不过', '然而', '但'):
                for comma in ('，', ',', ''):
                    source = f'我{qualifier}喜欢狗{comma}{contrast}我喜欢猫'
                    with self.subTest(source=source):
                        self.assert_certain(source, f'我{qualifier}喜欢狗')
                        self.assertFalse(assess_source('我现在喜欢狗', source)['eligible'])

    def test_own_contrast_reapplies_its_own_past_scope(self):
        for qualifier in ('以前', '之前', '过去', '曾经'):
            for contrast in ('但是', '可是', '不过', '然而', '但'):
                for comma in ('，', ',', ''):
                    source = f'以前我喜欢狗{comma}{contrast}我{qualifier}喜欢猫'
                    with self.subTest(source=source):
                        self.assertFalse(assess_source('我喜欢猫', source)['eligible'])
                        self.assertFalse(assess_source('我现在喜欢猫', source)['eligible'])
                        self.assert_certain(source, f'我{qualifier}喜欢猫')

    def test_before_scope_is_inherited_without_an_own_contrast(self):
        for comma in ('，', ','):
            source = f'我之前喜欢狗{comma}我喜欢猫'
            with self.subTest(source=source):
                self.assertFalse(assess_source('我喜欢猫', source)['eligible'])
                self.assert_certain(source, '我之前喜欢猫')

    def test_bare_comma_conservatively_inherits_past_scope_across_topics(self):
        assessment = assess_source('我喜欢猫', '以前我住北京，我喜欢猫')
        self.assertFalse(assessment['eligible'], assessment)
        self.assertTrue(assessment['uncertain'], assessment)
        self.assertEqual(assessment['classification'], 'unresolved')

    def test_sentence_boundaries_end_inheritance_even_for_the_same_fact(self):
        for ending in ('。', '；', ';', '！', '!', '\n'):
            for prefix in ('如果我住在意大利，我喜欢咖啡', '以前，我喜欢咖啡'):
                source = prefix + ending + '我喜欢咖啡。'
                with self.subTest(source=source):
                    self.assert_certain(source)
        self.assert_certain('If I lived in Italy, I like coffee. I like coffee.', 'I like coffee')

    def test_decimal_points_and_ellipses_do_not_end_the_condition(self):
        for source in (
            '如果我住在意大利，我每天喝2.5杯茶，我喜欢咖啡。',
            '如果我住在意大利，我喜欢茶...我喜欢咖啡。',
            '如果我住在意大利... 我喜欢咖啡。',
        ):
            with self.subTest(source=source):
                self.assertTrue(assess_source('用户喜欢咖啡', source)['uncertain'])
        self.assertTrue(assess_source('I like coffee', 'If I lived in Italy... I like coffee.')['uncertain'])

    def test_later_or_quoted_qualifiers_do_not_taint_an_earlier_fact(self):
        for source in (
            '我喜欢咖啡，如果下雨就待在家里。',
            '我喜欢咖啡，以前我住在意大利。',
            '“如果我住在意大利”，我喜欢咖啡。',
            '“以前我住在意大利”，我喜欢咖啡。',
            '我喜欢咖啡。',
        ):
            with self.subTest(source=source):
                self.assert_certain(source)

    def test_polarity_reporting_and_lexical_hedges_keep_their_existing_limits(self):
        for source in (
            '以前，我喜欢茶，现在我不喜欢咖啡。',
            '以前，我喜欢茶，现在我朋友喜欢咖啡。',
            '以前，我喜欢茶，现在“我喜欢咖啡”。',
            '以前，我喜欢茶，现在我可能喜欢咖啡。',
            '我可能喜欢咖啡。现在我喜欢咖啡。',
        ):
            with self.subTest(source=source):
                assessment = assess_source('用户喜欢咖啡', source)
                self.assertTrue(not assessment['eligible'] or assessment['uncertain'])
