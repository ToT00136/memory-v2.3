"""Only sqlite :memory: and pure functions. No files, HTTP or rename tests."""
import hashlib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.memory.MemoryStore import MemoryStore

A, S, CHAT = 'a' * 64, 'b' * 64, 'wechat:private:123'

# Every predicate equivalence class admitted by the finite grammar. Values,
# qualifiers and subjects are held fixed while testing each pair of surfaces.
PREDICATE_EXAMPLES = {}
for marker, suffix in [('', 'known'), ('语言', 'language'), ('编程语言', 'programming')]:
    PREDICATE_EXAMPLES['study_' + suffix] = ('study_language', ['我现在' + verb + marker + 'Rust' for verb in ('学', '学习')])
    PREDICATE_EXAMPLES['study_ongoing_' + suffix] = ('study_language', ['我现在在学' + marker + 'Rust'])
PREDICATE_EXAMPLES.update({
    'taste_is': ('diet_preference', ['我现在口味是清淡', '我现在口味为清淡']),
    'taste_lean': ('diet_preference', ['我现在口味偏清淡']),
    'diet_like': ('diet_preference', ['我现在喜欢清淡饮食']),
    'diet_prefer': ('diet_preference', ['我现在偏好清淡饮食']),
    'eat_avoid': ('diet_preference', ['我现在不吃辣']),
    'reply_like': ('reply_style', ['我现在喜欢简洁回复']),
    'reply_prefer': ('reply_style', ['我现在偏好简洁回复']),
    'reply_wish': ('reply_style', ['我现在希望简洁回复']),
    'hobby': ('hobby', ['我现在的' + noun + copula + '游泳' for noun in ('爱好', '兴趣爱好') for copula in ('是', '为')] + ['我现在喜欢游泳，这是我的兴趣爱好']),
    'interest': ('hobby', ['我现在的兴趣是游泳', '我现在的兴趣为游泳']),
})


class SourceContractTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore(':memory:')
        self.addCleanup(self.store.close)
        self.n = 0

    def seed(self, content, source, slot='study_language', kind='preference', subject=S, legacy=False):
        self.n += 1
        src = hashlib.sha256(str(self.n).encode()).hexdigest()
        result = self.store.remember({
            'accountScope': A, 'chatKey': CHAT, 'expectedGeneration': 0,
            'requestId': 'contract-' + str(self.n),
            'items': [{'subjectId': subject, 'subject': '用户', 'kind': kind,
                       'slot': slot, 'content': content, 'sourceIds': [src],
                       'importance': .7, 'confidence': .99}],
            'sourceRecords': [] if legacy else [{'subjectId': subject, 'sourceId': src,
                                                'text': source, 'observedAt': self.store.now()}],
        })
        if legacy:
            # Model an already-stored bad summary. New canonical writes reject
            # clear polarity mismatches, while resident reads must still audit
            # contradictory evidence retained by older stores.
            self.store._db.execute(
                'INSERT INTO source_records(account,chat,subject_id,source_id,text,observed_at,created_at,source_length) VALUES(?,?,?,?,?,?,?,?)',
                (A, CHAT, subject, src, source, self.store.now(), self.store.now(), len(source)))
            self.store._db.commit()
        return result['memoryIds'][0], src

    def view(self, need='study_language'):
        return self.store.working_set({'accountScope': A, 'chatKey': CHAT,
            'subjectIds': [S], 'expectedGeneration': 0,
            'coverageMode': 'resident_profile_v1', 'needKey': need})

    def rejected(self, need='study_language'):
        result = self.view(need)
        self.assertFalse(result['coverage']['complete'], result)
        self.assertEqual(result['items'], [])
        self.assertIsNone(result['coverage']['revision'])

    def test_wrong_entity_summary_cannot_authorize(self):
        self.seed('用户现在在学 Go', '我现在在学 Rust。')
        self.rejected()

    def test_negated_auxiliary_cannot_authorize_positive(self):
        self.seed('用户现在在学 Rust', '我现在没有在学 Rust。', legacy=True)
        self.rejected()

    def test_negation_families_do_not_depend_on_bag_of_words(self):
        for source in ['我现在不学Rust。', '我并没有在学Rust。',
                       '我不是在学Rust。', '我没有停止学Rust。',
                       '我不能说我在学Rust。', '我不知道自己是否在学Rust。']:
            with self.subTest(source=source):
                self.seed('用户现在在学 Rust', source, legacy=True)
                self.rejected()

    def test_each_source_is_checked_not_just_one_positive(self):
        self.seed('用户现在在学 Rust', '我现在在学Rust。')
        self.seed('用户现在在学 Rust', '我现在在学Go。')
        self.rejected()

    def test_wrong_known_slot_cannot_hide_another_learning_fact(self):
        self.seed('用户现在在学 Rust', '我现在在学 Rust。')
        self.seed('用户现在在学 Go', '我现在在学 Go。', slot='diet_preference')
        self.rejected()

    def test_misclassification_in_selected_slot_is_rejected(self):
        self.seed('用户现在在学 Rust', '我现在在学 Rust。', slot='diet_preference')
        self.rejected('diet_preference')

    def test_unrepresented_second_source_value_is_not_unique(self):
        self.seed('用户现在在学 Rust', '我现在在学Rust，也在学Go。')
        self.rejected()

    def test_multiple_clear_statements_do_not_hide_unextracted_value(self):
        self.seed('用户现在在学 Rust', '我现在在学Rust。我现在在学Go。')
        self.rejected()

    def test_quoted_or_third_party_source_is_not_self_proof(self):
        for source in ['“我现在在学Rust。”', '我朋友现在在学Rust。',
                       '我转述一句：我现在在学Rust。']:
            with self.subTest(source=source):
                self.seed('用户现在在学Rust', source)
                self.rejected()

    def test_uncertainty_and_history_are_not_current_certainty(self):
        for source in ['我可能现在在学Rust。', '我猜我在学Rust。',
                       '我以前在学Rust。', '我计划学Rust。', '我在学Rust吗？']:
            with self.subTest(source=source):
                self.seed('用户现在在学Rust', source)
                self.rejected()

    def test_unsupported_paraphrase_falls_back(self):
        self.seed('用户现在在学Rust', '我手头在看Rust教程。')
        self.rejected()

    def test_clear_language_fact_still_hot(self):
        mid, _ = self.seed('用户现在在学 Rust', '我现在在学 Rust。')
        result = self.view()
        self.assertTrue(result['coverage']['complete'])
        self.assertEqual([row['id'] for row in result['items']], [mid])

    def test_clear_mixed_supported_domains_remain_available(self):
        self.seed('用户现在在学Rust', '我现在在学Rust。')
        self.seed('用户的兴趣爱好是游泳', '我喜欢游泳，这是我的兴趣爱好。', slot='hobby')
        self.seed('用户平时的饮食口味偏清淡', '我平时口味偏清淡。', slot='diet_preference')
        self.seed('用户平时偏好简洁回复', '我平时偏好简洁回复。', slot='reply_style')
        for need in ('study_language', 'hobby', 'diet_preference', 'reply_style'):
            with self.subTest(need=need):
                self.assertTrue(self.view(need)['coverage']['complete'])

    def test_atomic_values_are_compared_whole_and_normalized(self):
        self.seed('用户现在在学 RUST', '我现在在学Rust。')
        self.assertTrue(self.view()['coverage']['complete'])

    def test_prefix_of_entity_is_not_equal(self):
        self.seed('用户现在在学Rust', '我现在在学RustPython。')
        self.rejected()

    def test_explicit_negative_diet_can_be_supported_without_polarity_loss(self):
        self.seed('用户不吃辣', '我不吃辣。', slot='diet_preference')
        self.assertTrue(self.view('diet_preference')['coverage']['complete'])

    def test_unclassified_active_event_prevents_semantic_overclaim(self):
        self.seed('用户现在在学Rust', '我现在在学Rust。')
        self.seed('用户周五开会', '我周五开会。', slot='project_stage', kind='event')
        self.rejected()

    def test_unrelated_member_does_not_disable_target_profile(self):
        self.seed('用户现在在学Rust', '我现在在学Rust。')
        self.seed('用户周五开会', '我周五开会。', slot='project_stage', kind='event', subject='c' * 64)
        self.assertTrue(self.view()['coverage']['complete'])

    def test_known_scope_scan_budget_fails_closed(self):
        for i in range(65):
            self.seed('用户现在在学Lang' + str(i), '我现在在学Lang' + str(i) + '。')
        result = self.view()
        self.assertFalse(result['coverage']['complete'])
        self.assertTrue(result['budgetExhausted'])
        self.assertEqual(result['coverage']['reason'], 'classification_budget_exceeded')

    def test_source_edit_requires_new_proof_on_next_read(self):
        _, src = self.seed('用户现在在学Rust', '我现在在学Rust。')
        first = self.view()
        self.assertTrue(first['coverage']['complete'])
        self.store._db.execute('UPDATE source_records SET text=? WHERE source_id=?', ('我现在在学Go。', src))
        self.store._db.commit()
        self.rejected()

    def test_coverage_is_read_only_and_explicit_snapshot(self):
        self.seed('用户现在在学Rust', '我现在在学Rust。')
        before = self.store._db.total_changes
        result = self.view()
        self.assertEqual(before, self.store._db.total_changes)
        self.assertTrue(result['coverage']['snapshotOnly'])
        self.assertEqual(result['coverage']['sourceContract'], 'literal_profile_v3')

    def test_old_working_set_shape_is_untouched(self):
        self.seed('用户现在在学Go', '我现在在学Rust。')
        result = self.store.working_set({'accountScope': A, 'chatKey': CHAT, 'subjectIds': [S],
            'expectedGeneration': 0, 'selectors': [{'subjectId': S, 'kind': 'preference', 'slot': 'study_language'}]})
        self.assertNotIn('coverage', result)
        self.assertTrue(result['items'])

    def test_arbitrary_literal_entity_pairs_not_a_language_wordlist(self):
        from core.memory.ResidentSourceProof import parse_assertions
        for i in range(80):
            value = 'lang' + str(i)
            source = parse_assertions('我现在在学语言 ' + value + '。', source=True)
            fact = parse_assertions('用户现在在学语言 ' + value.upper(), source=False)
            wrong = parse_assertions('用户现在在学语言 ' + value + 'x', source=False)
            self.assertEqual(source, fact)
            self.assertNotEqual(source, wrong)

    def test_no_subject_or_modality_is_stripped_to_make_a_match(self):
        from core.memory.ResidentSourceProof import parse_assertions
        for source in ['他在学Rust', '我朋友在学Rust', '我可能在学Rust',
                       '我希望在学Rust', '我不想不学Rust', '我假设我在学Rust',
                       '我说“我在学Rust”', '如果我在学Rust', '我在学Rust吗',
                       '我在学Rust？', '我在学Rust或者Go', '我在学Rust但不学Go']:
            with self.subTest(source=source):
                self.assertIsNone(parse_assertions(source, source=True))

    def test_empty_and_multislot_views_do_not_create_negative_biography(self):
        empty = self.view()
        self.assertEqual(empty['items'], [])
        self.assertEqual(empty['coverage']['cardinality'], 0)
        self.seed('用户平时偏好简洁回复', '我平时偏好简洁回复。', slot='reply_style')
        self.assertTrue(self.view('reply_style')['coverage']['complete'])
        self.assertEqual(self.view()['coverage']['cardinality'], 0)

    def test_multiple_canonical_values_are_not_truncated_into_unique(self):
        self.seed('用户现在在学Rust', '我现在在学Rust。')
        self.seed('用户现在在学Go', '我现在在学Go。')
        result = self.view()
        self.assertTrue(result['budgetExhausted'])
        self.assertTrue(result['coverage']['truncated'])
        self.assertFalse(result['coverage']['complete'])

    def test_missing_excerpt_and_restored_revoked_excerpt_cannot_prove(self):
        _, src = self.seed('用户现在在学Rust', '我现在在学Rust。')
        self.store._db.execute('INSERT INTO source_record_tombstones VALUES(?,?,?,?,?,?)', (A, CHAT, S, src, 1, 0))
        self.store._db.commit()
        self.rejected()

    def test_same_id_corrected_content_and_source_get_a_new_digest(self):
        mid, src = self.seed('用户现在在学Rust', '我现在在学Rust。')
        first = self.view()
        self.store._db.execute('UPDATE memories SET content=? WHERE id=?', ('用户现在在学Golang', mid))
        self.store._db.execute('UPDATE source_records SET text=?,source_length=? WHERE source_id=?', ('我现在在学Golang。', len('我现在在学Golang。'), src))
        self.store._db.commit()
        second = self.view()
        self.assertTrue(second['coverage']['complete'])
        self.assertEqual(first['generation'], second['generation'])
        self.assertNotEqual(first['coverage']['revision'], second['coverage']['revision'])

    def test_disputed_current_profile_is_still_rejected(self):
        mid, _ = self.seed('用户现在在学Rust', '我现在在学Rust。')
        # Not every ordinary fact has a decomposed claim. Explicitly create
        # the disputed state in this fixture rather than UPDATE zero rows.
        self.store._db.execute("INSERT INTO memory_claims(memory_id,predicate,value,claim_state) VALUES(?,?,?,'disputed') ON CONFLICT(memory_id) DO UPDATE SET claim_state='disputed'", (mid, 'study_language', 'Rust'))
        self.assertEqual(self.store._db.execute('SELECT claim_state FROM memory_claims WHERE memory_id=?', (mid,)).fetchone()[0], 'disputed')
        self.store._db.commit()
        self.rejected()

    def test_same_connection_write_in_snapshot_does_not_authorize(self):
        self.seed('用户现在在学Rust', '我现在在学Rust。')
        original = self.store._memory_metadata
        def interleave(row, account, chat):
            result = original(row, account, chat)
            self.store._db.execute('UPDATE memories SET confidence=.8 WHERE id=?', (row['id'],))
            return result
        self.store._memory_metadata = interleave
        result = self.view()
        self.assertTrue(result['stale'])
        self.assertEqual(result['coverage']['reason'], 'concurrent_change')
        self.assertEqual(result['items'], [])

    def test_no_schema_or_fact_changes_from_new_proof(self):
        self.seed('用户现在在学Rust', '我现在在学Rust。')
        before = [tuple(row) for row in self.store._db.execute('SELECT name,sql FROM sqlite_master ORDER BY name')]
        changes = self.store._db.total_changes
        self.view()
        after = [tuple(row) for row in self.store._db.execute('SELECT name,sql FROM sqlite_master ORDER BY name')]
        self.assertEqual(before, after)
        self.assertEqual(changes, self.store._db.total_changes)

    def test_unknown_slot_even_with_correct_source_does_not_become_a_known_one(self):
        self.seed('用户现在在学Rust', '我现在在学Rust。')
        self.seed('用户现在在学Go', '我现在在学Go。', slot='legacy_language')
        self.rejected()

    def test_bare_liking_does_not_prove_hobby_classification(self):
        self.seed('用户平时喜欢游泳', '我平时喜欢游泳。', slot='hobby')
        self.rejected('hobby')

    def test_non_language_learning_cannot_mint_language_coverage(self):
        self.seed('用户现在在学烘焙', '我现在在学烘焙。')
        self.rejected()

    def test_unknown_language_requires_explicit_source_type(self):
        self.seed('用户现在在学编程语言Zig', '我现在在学编程语言Zig。')
        self.assertTrue(self.view()['coverage']['complete'])

    def test_present_source_cannot_be_strengthened_to_continuous_preference(self):
        self.seed('用户一直喜欢简洁回复', '我现在喜欢简洁回复。', slot='reply_style')
        self.rejected('reply_style')

    def test_present_source_cannot_be_strengthened_to_long_term_study(self):
        self.seed('用户长期在学Rust', '我现在在学Rust。')
        self.rejected()

    def test_dropping_temporary_or_habitual_qualifiers_is_not_proven(self):
        for i, (content, source, slot, need) in enumerate([
            ('用户在学Rust', '我暂时在学Rust。', 'study_language', 'study_language'),
            ('用户偏好简洁回复', '我平时偏好简洁回复。', 'reply_style', 'reply_style'),
        ]):
            with self.subTest(source=source):
                # Separate logical subjects avoid canonical duplicate merging.
                subject = str(i + 1) * 64
                self.seed(content, source, slot=slot, subject=subject)
                result = self.store.working_set({'accountScope': A, 'chatKey': CHAT,
                    'subjectIds': [subject], 'expectedGeneration': 0,
                    'coverageMode': 'resident_profile_v1', 'needKey': need})
                self.assertFalse(result['coverage']['complete'])
                self.assertEqual(result['items'], [])

    def test_matching_temporal_dimensions_preserve_legal_hot_paths(self):
        pairs = [('现在', 'study_language', '在学Rust'),
                 ('一直', 'reply_style', '喜欢简洁回复'),
                 ('长期', 'study_language', '在学Rust'),
                 ('暂时', 'reply_style', '喜欢简洁回复'),
                 ('现在暂时', 'study_language', '在学Rust'),
                 ('平时', 'diet_preference', '口味偏清淡')]
        for i, (qualifier, slot, predicate) in enumerate(pairs):
            with self.subTest(qualifier=qualifier):
                subject = str(i + 1) * 64
                self.seed('用户' + qualifier + predicate, '我' + qualifier + predicate + '。', slot=slot, subject=subject)
                result = self.store.working_set({'accountScope': A, 'chatKey': CHAT,
                    'subjectIds': [subject], 'expectedGeneration': 0,
                    'coverageMode': 'resident_profile_v1', 'needKey': slot})
                self.assertTrue(result['coverage']['complete'])
                self.assertIn(qualifier, result['items'][0]['content'])

    def test_past_matching_fact_is_not_current_profile(self):
        for i, qualifier in enumerate(['以前', '过去', '曾经', '去年', '当时']):
            with self.subTest(qualifier=qualifier):
                subject = str(i + 1) * 64
                self.seed('用户' + qualifier + '在学Rust', '我' + qualifier + '在学Rust。', subject=subject)
                result = self.store.working_set({'accountScope': A, 'chatKey': CHAT,
                    'subjectIds': [subject], 'expectedGeneration': 0,
                    'coverageMode': 'resident_profile_v1', 'needKey': 'study_language'})
                self.assertFalse(result['coverage']['complete'])

    def test_unrecognized_qualifiers_are_not_silently_discarded(self):
        from core.memory.ResidentSourceProof import parse_assertions
        for source in ['我仅在周末在学Rust', '我每隔三天学Rust', '我偶尔喜欢简洁回复',
                       '我在这个项目中在学Rust', '我短期内在学Rust', '我现在只学Rust',
                       '我以后会学Rust', '我除了周五都在学Rust']:
            with self.subTest(source=source):
                self.assertIsNone(parse_assertions(source, source=True))

    def test_different_temporal_dimensions_are_not_collapsed(self):
        from core.memory.ResidentSourceProof import parse_assertions
        current = parse_assertions('我现在在学Rust', source=True)
        for qualifier in ['一直', '长期', '暂时', '平时', '过去', '正在']:
            with self.subTest(qualifier=qualifier):
                self.assertNotEqual(current, parse_assertions('我' + qualifier + '在学Rust', source=True))

    def test_a_wish_cannot_become_established_liking(self):
        self.seed('用户喜欢简洁回复', '我希望简洁回复。', slot='reply_style')
        self.rejected('reply_style')

    def test_all_non_equivalent_predicate_pairs_are_distinct(self):
        from core.memory.ResidentSourceProof import parse_assertions
        for target, (need, targets) in PREDICATE_EXAMPLES.items():
            for origin, (source_need, sources) in PREDICATE_EXAMPLES.items():
                if target == origin or need != source_need:
                    continue
                with self.subTest(target=target, source=origin):
                    self.assertNotEqual(parse_assertions(targets[0], source=True), parse_assertions(sources[0], source=True))

    def test_every_equivalent_surface_pair_has_positive_proof(self):
        from core.memory.ResidentSourceProof import parse_assertions
        for name, (_, forms) in PREDICATE_EXAMPLES.items():
            for first in forms:
                for second in forms:
                    with self.subTest(predicate=name, first=first, second=second):
                        parsed = parse_assertions(first, source=True)
                        self.assertIsNotNone(parsed)
                        self.assertEqual(parsed, parse_assertions(second, source=True))

    def test_all_non_equivalent_pairs_reject_in_actual_store(self):
        for target, (need, targets) in PREDICATE_EXAMPLES.items():
            for origin, (source_need, sources) in PREDICATE_EXAMPLES.items():
                if target == origin or need != source_need:
                    continue
                with self.subTest(target=target, source=origin):
                    subject = hashlib.sha256(('pair:' + target + ':' + origin).encode()).hexdigest()
                    self.seed(targets[0].replace('我', '用户', 1), sources[0] + '。', slot=need, subject=subject)
                    result = self.store.working_set({'accountScope': A, 'chatKey': CHAT, 'subjectIds': [subject],
                        'expectedGeneration': 0, 'coverageMode': 'resident_profile_v1', 'needKey': need})
                    self.assertFalse(result['coverage']['complete'])
                    self.assertEqual(result['items'], [])

    def test_established_predicates_survive_all_legal_surface_aliases(self):
        for name, (need, forms) in PREDICATE_EXAMPLES.items():
            for n, source in enumerate(forms):
                with self.subTest(predicate=name, source=source):
                    subject = hashlib.sha256(('positive:' + name + ':' + str(n)).encode()).hexdigest()
                    self.seed(forms[0].replace('我', '用户', 1), source + '。', slot=need, subject=subject)
                    result = self.store.working_set({'accountScope': A, 'chatKey': CHAT, 'subjectIds': [subject],
                        'expectedGeneration': 0, 'coverageMode': 'resident_profile_v1', 'needKey': need})
                    # A faithful wish remains a wish, but this read mode cannot
                    # turn an action request into an established profile fact.
                    self.assertEqual(result['coverage']['complete'], name != 'reply_wish')

    def test_bare_liking_summary_does_not_gain_hobby_category(self):
        self.seed('用户现在喜欢游泳', '我现在喜欢游泳，这是我的兴趣爱好。', slot='hobby')
        self.rejected('hobby')

    def test_unsupported_desire_and_plan_forms_fall_back(self):
        from core.memory.ResidentSourceProof import parse_assertions
        for source in ['我打算学Rust', '我想学Rust', '我计划学习Rust', '我希望在学Rust',
                       '我准备喜欢简洁回复', '我需要简洁回复', '我愿意吃清淡饮食']:
            with self.subTest(source=source):
                self.assertIsNone(parse_assertions(source, source=True))

    def test_matrix_covers_every_admitted_predicate_rule(self):
        from core.memory.ResidentSourceProof import PREDICATE_RULES
        names = [row[1] for row in PREDICATE_RULES]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(names), set(PREDICATE_EXAMPLES))

    def test_actor_and_nonsemantic_noun_frames_have_positive_controls(self):
        from core.memory.ResidentSourceProof import parse_assertions
        self.assertEqual(parse_assertions('我现在在学Rust', source=True),
                         parse_assertions('本人现在在学Rust', source=True))
        for actor in ['用户', '该用户', '本人', '我']:
            self.assertEqual(parse_assertions(actor + '现在在学Rust', source=False),
                             parse_assertions('我现在在学Rust', source=True))
        self.assertEqual(parse_assertions('我现在口味偏清淡', source=True),
                         parse_assertions('我现在的饮食口味偏清淡', source=True))

    def test_faithful_wish_remains_ordinary_data_without_hot_authority(self):
        self.seed('用户希望简洁回复', '我希望简洁回复。', slot='reply_style')
        self.rejected('reply_style')
        ordinary = self.store.working_set({'accountScope': A, 'chatKey': CHAT, 'subjectIds': [S],
            'expectedGeneration': 0, 'selectors': [{'subjectId': S, 'kind': 'preference', 'slot': 'reply_style'}]})
        self.assertEqual(ordinary['items'][0]['content'], '用户希望简洁回复')
        self.assertNotIn('coverage', ordinary)


if __name__ == '__main__':
    unittest.main()
