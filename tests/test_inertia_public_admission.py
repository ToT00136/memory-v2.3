"""Public inertia restatement uses current user evidence, with RAM SQLite only."""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
import unittest

from core.memory.MemoryStore import MemoryStore


ACCOUNT, SUBJECT, SOURCE = 'a' * 64, 'b' * 64, 'c' * 64
CHAT = 'wechat:private:600007'
SCOPE = {'accountScope': ACCOUNT, 'chatKey': CHAT}


class InertiaPublicAdmission(unittest.TestCase):
    def setUp(self):
        self.clock = [1800000000000]
        self.store = MemoryStore(':memory:', now=lambda: self.clock[0],
                                 inertia={'enabled': True})
        self.addCleanup(self.store.close)

    def remember(self, request='seed', source=SOURCE, role='user',
                 content='用户喜欢咖啡', text='我喜欢咖啡。', kind='event',
                 supersedes=None, original=None, **extra):
        item = {'subjectId': SUBJECT, 'subject': 'fixture', 'kind': kind,
                'content': content, 'sourceIds': [source], 'confidence': .8,
                'importance': .7, 'claimText': text, **extra}
        if supersedes is not None:
            item['supersedes'] = supersedes
        record = {'subjectId': SUBJECT, 'sourceId': source,
                  'text': text, 'observedAt': self.clock[0]}
        if role is not None:
            record['role'] = role
        if original is not None:
            record.update(originalText=original, truncated=True,
                          originalLength=len(original))
        result = self.store.remember({**SCOPE, 'requestId': request,
            'expectedGeneration': self.store.stats(SCOPE)['generation'],
            'sourceRecords': [record], 'items': [item]})
        return result['memoryIds'][0]

    def admit(self, memory_id, **extra):
        return self.store.inertia.public_admission(ACCOUNT, CHAT, memory_id,
            SUBJECT, expected_generation=self.store.stats(SCOPE)['generation'], **extra)

    def test_current_user_source_admits_without_increasing_factual_confidence(self):
        mid = self.remember()
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_inertia').fetchone()[0], 0)
        before = dict(self.store._db.execute('SELECT * FROM memories').fetchone())
        writes = self.store._db.total_changes
        result = self.admit(mid)
        self.assertTrue(result['allowed'])
        self.assertEqual(result['reason'], 'current_user_support')
        self.assertEqual(result['sourceIds'], [SOURCE])
        self.assertFalse(result['evidence'])
        self.assertEqual(len(result['memoryBasis']), 64)
        # stats() maintains the scope row before the read; admission itself writes nothing.
        self.assertEqual(self.store._db.total_changes, writes)
        self.assertEqual(dict(self.store._db.execute('SELECT * FROM memories').fetchone()), before)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_inertia').fetchone()[0], 0)

    def test_assistant_only_recalls_and_self_outputs_do_not_admit(self):
        mid = self.remember(role='assistant')
        for index in range(8):
            self.store.inertia.record(ACCOUNT, CHAT, SUBJECT, mid, 'recall',
                context_key='context-' + str(index), event_id='turn-' + str(index),
                expected_generation=0)
        self.store.inertia.record(ACCOUNT, CHAT, SUBJECT, mid, 'self_output',
            event_id='echo', expected_generation=0)
        self.assertGreater(self.store.inertia.load([mid])[mid]['strength'], 0)
        self.assertEqual(self.admit(mid)['reason'], 'user_support_required')

    def test_unknown_and_missing_source_roles_cannot_earn_positive_inertia(self):
        for index, role in enumerate((None, 'unknown')):
            with self.subTest(role=role):
                mid = self.remember(request='unattributed-' + str(index),
                    source=str(index + 1) * 64, role=role, content='用户喜欢咖啡' + str(index))
                before = self.store._db.total_changes
                for signal in ('recall', 'restated'):
                    result = self.store.inertia.record(ACCOUNT, CHAT, SUBJECT, mid, signal,
                        context_key='unknown-context', event_id=signal,
                        expected_generation=0)
                    self.assertFalse(result['recorded'])
                    self.assertEqual(result['reason'], 'unknown_source_role')
                    self.assertEqual(result['state'], 'pending-review')
                self.assertEqual(self.store._db.total_changes, before)
                result = self.store.record_inertia({**SCOPE, 'expectedGeneration': 0,
                    'eventId': 'public-recall', 'contextKey': 'unknown-context',
                    'items': [{'memoryId': mid, 'subjectId': SUBJECT, 'signal': 'recall'}]})
                self.assertEqual(result['recorded'], 0)
                self.assertEqual(result['rejected'], [{'memoryId': mid,
                    'reason': 'unknown_source_role', 'state': 'pending-review'}])
                self.assertEqual(self.store.inertia.load([mid]), {})
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_inertia').fetchone()[0], 0)

    def test_adding_known_source_leaves_unknown_support_pending_review(self):
        mid = self.remember(role='unknown')
        self.assertEqual(mid, self.remember('known-source', source='d' * 64))
        before = self.store._db.total_changes
        for signal in ('recall', 'restated'):
            result = self.store.inertia.record(ACCOUNT, CHAT, SUBJECT, mid, signal,
                context_key='known-context', event_id=signal, expected_generation=0)
            self.assertFalse(result['recorded'])
            self.assertEqual(result['state'], 'pending-review')
        self.assertEqual(self.store._db.total_changes, before)
        self.assertEqual(self.store.inertia.load([mid]), {})

    def test_role_downgrade_suppresses_existing_positive_ledger_without_writing(self):
        mid = self.remember()
        self.store.inertia.record(ACCOUNT, CHAT, SUBJECT, mid, 'recall',
            context_key='known-context', event_id='known-recall', expected_generation=0)
        self.assertGreater(self.store.inertia.load([mid])[mid]['strength'], 0)
        self.store._db.execute("UPDATE source_records SET role='unknown'")
        self.store._db.commit()
        before = self.store._db.total_changes
        self.assertEqual(self.store.inertia.load([mid]), {})
        self.assertEqual(self.store._db.total_changes, before)
        result = self.store.inertia.record(ACCOUNT, CHAT, SUBJECT, mid, 'recall',
            event_id='late-recall', expected_generation=0)
        self.assertFalse(result['recorded'])
        self.assertEqual(result['state'], 'pending-review')
        self.assertEqual(self.store._db.total_changes, before)

    def test_unknown_source_self_output_never_adds_positive_weight_or_context(self):
        mid = self.remember(role='unknown')
        before = self.store._db.total_changes
        result = self.store.inertia.record(ACCOUNT, CHAT, SUBJECT, mid, 'self_output',
            context_key='unknown-context', event_id='unknown-output', expected_generation=0)
        self.assertFalse(result['recorded'])
        self.assertEqual(result['state'], 'pending-review')
        self.assertEqual(self.store._db.total_changes, before)
        row = self.store._db.execute('SELECT * FROM memory_inertia WHERE memory_id=?', (mid,)).fetchone()
        self.assertIsNone(row)
        self.assertEqual(self.store.inertia.load([mid]), {})
        self.assertFalse(self.admit(mid)['allowed'])

    def test_known_source_self_output_reduces_strength_without_context_novelty(self):
        mid = self.remember()
        self.store.inertia.record(ACCOUNT, CHAT, SUBJECT, mid, 'recall',
            context_key='known-context', event_id='known-recall', expected_generation=0)
        before = self.store.inertia.load([mid])[mid]
        self.store.inertia.record(ACCOUNT, CHAT, SUBJECT, mid, 'self_output',
            context_key='echo-context', event_id='known-output', expected_generation=0)
        after = self.store.inertia.load([mid])[mid]
        self.assertLess(after['strength'], before['strength'])
        self.assertEqual(after['signals']['contexts'], before['signals']['contexts'])

    def test_unknown_third_party_and_system_authors_do_not_admit(self):
        for index, role in enumerate(('unknown', 'third-party', 'system')):
            with self.subTest(role=role):
                mid = self.remember(request=role, source=str(index + 1) * 64,
                    role=role, content='用户喜欢咖啡' + str(index), text='我喜欢咖啡。')
                self.assertFalse(self.admit(mid)['allowed'])

    def test_mixed_support_uses_only_current_user_source(self):
        mid = self.remember(role='assistant')
        again = self.remember('user-source', source='d' * 64, role='user')
        self.assertEqual(mid, again)
        result = self.admit(mid)
        self.assertTrue(result['allowed'])
        self.assertEqual(result['sourceIds'], ['d' * 64])

    def test_literal_ordinary_event_from_user_is_supported(self):
        mid = self.remember(content='synthetic mountain walk', text='synthetic mountain walk')
        self.assertTrue(self.admit(mid)['allowed'])

    def test_literal_questions_conditions_quotes_and_reports_are_not_assertions(self):
        for index, text in enumerate(('周五开会？', '周五开会吗。', '如果周五开会，就带咖啡。',
                                      '“周五开会。”', '我引用周五开会。', '朋友周五开会。')):
            with self.subTest(text=text):
                mid = self.remember(request='literal-' + str(index),
                    source=str(index + 1) * 64, content=text, text=text)
                self.assertFalse(self.admit(mid)['allowed'])

    def test_quoted_reported_uncertain_and_contradicting_sources_stay_private(self):
        for index, text in enumerate(('“我喜欢咖啡。”', '朋友说我喜欢咖啡。',
                                      '我可能喜欢咖啡。', '我不喜欢咖啡。')):
            with self.subTest(text=text):
                mid = self.remember(request='source-' + str(index), source=str(index + 1) * 64,
                    text=text, content='用户喜欢咖啡' + str(index))
                self.assertFalse(self.admit(mid)['allowed'])

    def test_full_original_correction_cannot_be_hidden_by_supporting_excerpt(self):
        original = '我喜欢咖啡。不过更正：我不喜欢咖啡。'
        mid = self.remember(text='我喜欢咖啡。', original=original)
        self.assertFalse(self.admit(mid)['allowed'])

    def test_same_generation_role_change_invalidates_prior_admission(self):
        mid = self.remember()
        old = self.admit(mid)
        self.store._db.execute("UPDATE source_records SET role='assistant'")
        self.store._db.commit()
        self.assertEqual(self.admit(mid, memory_basis=old['memoryBasis'])['reason'], 'changed_basis')
        self.assertEqual(self.admit(mid)['reason'], 'user_support_required')

    def test_same_generation_source_edit_invalidates_prior_admission(self):
        mid = self.remember()
        old = self.admit(mid)
        self.store._db.execute("UPDATE source_records SET text='我不喜欢咖啡。',original_text='我不喜欢咖啡。'")
        self.store._db.commit()
        self.assertEqual(self.admit(mid, memory_basis=old['memoryBasis'])['reason'], 'changed_basis')
        self.assertFalse(self.admit(mid)['allowed'])

    def test_pending_user_correction_suppresses_before_canonical_write(self):
        mid = self.remember()
        result = self.admit(mid, observations=[{'subjectId': SUBJECT, 'role': 'user',
                                               'text': '我不喜欢咖啡了。'}])
        self.assertEqual(result['reason'], 'current_user_correction')
        self.assertTrue(self.admit(mid)['allowed'])

    def test_pending_correction_respects_subject_and_question_reporting_boundaries(self):
        mid = self.remember()
        for text in ('我不喜欢咖啡吗？', '朋友说我不喜欢咖啡。', '“我不喜欢咖啡。”',
                     '明天不要下雨，记得带伞。'):
            with self.subTest(text=text):
                self.assertTrue(self.admit(mid, query=text)['allowed'])
        self.assertTrue(self.admit(mid, query='我不喜欢咖啡了。', observations=[
            {'subjectId': 'd' * 64, 'role': 'user', 'text': '我不喜欢咖啡了。'}])['allowed'])

    def test_pending_revocation_request_suppresses_old_belief(self):
        mid = self.remember()
        self.assertEqual(self.admit(mid, query='忘记用户喜欢咖啡这件事。')['reason'],
                         'current_user_correction')

    def test_current_reply_style_request_takes_precedence(self):
        mid = self.remember(content='用户喜欢简短回答', text='我喜欢简短回答。',
                            kind='preference', slot='reply_style')
        self.assertFalse(self.admit(mid, query='这次请详细解释。')['allowed'])
        self.assertTrue(self.admit(mid, query='请简短回答。')['allowed'])

    def test_canonical_conflict_and_explicit_correction_revoke_old_admission(self):
        mid = self.remember(kind='preference', slot='drink')
        self.clock[0] += 1000
        changed = self.remember('new', source='d' * 64, kind='preference', slot='drink',
            content='用户不喜欢咖啡', text='我不喜欢咖啡。', claimText='我不喜欢咖啡。')
        self.assertFalse(self.admit(mid)['allowed'])
        self.assertFalse(self.admit(changed)['allowed'])
        current = self.remember('corrected', source='e' * 64, kind='preference', slot='drink',
            content='用户不喜欢咖啡', text='更正：我不喜欢咖啡，之前说喜欢的作废。',
            claimText='更正：我不喜欢咖啡，之前说喜欢的作废。', supersedes=mid)
        self.assertEqual(changed, current)
        self.assertFalse(self.admit(mid)['allowed'])
        self.assertTrue(self.admit(current)['allowed'])

    def test_source_revocation_forget_and_stale_generation_reject(self):
        mid = self.remember()
        old = self.admit(mid)
        self.store.revoke_source({**SCOPE, 'subjectId': SUBJECT, 'sourceId': SOURCE,
                                  'expectedGeneration': 0})
        self.assertFalse(self.admit(mid)['allowed'])
        stale = self.store.inertia.public_admission(ACCOUNT, CHAT, mid, SUBJECT,
            expected_generation=old['generation'], memory_basis=old['memoryBasis'])
        self.assertEqual(stale['reason'], 'stale_generation')
        next_id = self.remember('fresh', source='f' * 64)
        self.assertTrue(self.admit(next_id)['allowed'])
        self.store.forget({**SCOPE, 'memoryId': next_id})
        self.assertFalse(self.admit(next_id)['allowed'])

    def test_scope_subject_and_view_do_not_borrow_user_support(self):
        mid = self.remember()
        for account, chat, subject, view in (
                ('d' * 64, CHAT, SUBJECT, 'self'),
                (ACCOUNT, 'wechat:private:9999', SUBJECT, 'self'),
                (ACCOUNT, CHAT, 'd' * 64, 'self'),
                (ACCOUNT, CHAT, SUBJECT, 'user')):
            with self.subTest(account=account, chat=chat, subject=subject, view=view):
                result = self.store.inertia.public_admission(account, chat, mid, subject,
                    perspective=view, expected_generation=0)
                self.assertFalse(result['allowed'])

    def reinforcement(self, memory_id, **extra):
        return self.store.inertia.reinforcement_admission(ACCOUNT, CHAT,
            memory_id, subject_id=SUBJECT, **extra)

    def record(self, memory_id, signal='recall', event='first', **extra):
        return self.store.inertia.record(ACCOUNT, CHAT, SUBJECT, memory_id,
            signal, context_key='synthetic-context', event_id=event,
            expected_generation=self.store.stats(SCOPE)['generation'], **extra)

    def recalled(self):
        return self.store.recall({**SCOPE, 'query': '用户喜欢咖啡',
                                 'subjectIds': [SUBJECT]})['items']

    def test_first_recall_admits_without_prior_ledger_and_separates_reinforcement(self):
        user = self.remember()
        unknown = self.remember('unknown-first', source='d' * 64,
            role='unknown', content='用户喜欢咖啡和远足')
        self.assertEqual(self.store._db.execute(
            'SELECT count(*) FROM memory_inertia').fetchone()[0], 0)
        # Ordinary recall keeps its existing compatibility rules. Factual
        # answer-context admission remains the separate current-user gate.
        items = {item['id']: item for item in self.recalled()}
        self.assertEqual(set(items), {user, unknown})
        self.assertTrue(items[user]['inertiaAdmission']['allowed'])
        self.assertFalse(items[unknown]['inertiaAdmission']['allowed'])
        self.assertEqual(items[unknown]['inertiaAdmission']['state'], 'pending-review')
        writes = self.store._db.total_changes
        self.assertTrue(self.reinforcement(user)['allowed'])
        self.assertFalse(self.reinforcement(unknown)['allowed'])
        self.assertTrue(self.admit(user)['allowed'])
        self.assertFalse(self.admit(unknown)['allowed'])
        self.assertEqual(self.store._db.total_changes, writes)
        self.assertEqual(self.store._db.execute(
            'SELECT count(*) FROM memory_inertia').fetchone()[0], 0)

    def test_unknown_role_never_records_any_signal_or_guesses_authorship(self):
        mid = self.remember(role='unknown')
        before = dict(self.store._db.execute(
            'SELECT * FROM memories WHERE id=?', (mid,)).fetchone())
        for signal in ('recall', 'restated', 'self_output'):
            with self.subTest(signal=signal):
                result = self.record(mid, signal=signal, event=signal)
                self.assertFalse(result['recorded'])
                self.assertEqual(result['reason'], 'unknown_source_role')
                self.assertEqual(result['state'], 'pending-review')
        response = self.store.record_inertia({**SCOPE,
            'expectedGeneration': 0, 'eventId': 'public-route',
            'items': [{'memoryId': mid, 'subjectId': SUBJECT, 'signal': 'recall'}]})
        self.assertEqual(response['recorded'], 0)
        self.assertEqual(response['rejected'][0]['reason'], 'unknown_source_role')
        self.assertEqual(response['rejected'][0]['state'], 'pending-review')
        self.assertEqual(self.store.inertia.load([mid]), {})
        self.assertEqual(self.store._db.execute(
            'SELECT count(*) FROM memory_inertia').fetchone()[0], 0)
        self.assertEqual(self.store._db.execute(
            'SELECT role FROM source_records WHERE source_id=?', (SOURCE,)).fetchone()[0], 'unknown')
        self.assertEqual(dict(self.store._db.execute(
            'SELECT * FROM memories WHERE id=?', (mid,)).fetchone()), before)
        validated = self.store.revalidate({**SCOPE, 'subjectIds': [SUBJECT],
            'memoryIds': [mid], 'expectedGeneration': 0})['items'][0]
        self.assertEqual(validated['inertiaAdmission']['state'], 'pending-review')

    def test_missing_and_legacy_null_roles_stay_pending_review(self):
        mid = self.remember(role='unknown')
        self.store._db.execute('ALTER TABLE source_records DROP COLUMN role')
        self.store._db.execute('ALTER TABLE source_records ADD COLUMN role TEXT')
        self.store._db.commit()
        self.assertEqual(self.reinforcement(mid)['state'], 'pending-review')
        self.assertFalse(self.record(mid)['recorded'])
        self.assertIsNone(self.store._db.execute(
            'SELECT role FROM source_records WHERE source_id=?', (SOURCE,)).fetchone()[0])
        # Missing excerpts were legal before role metadata existed. They can
        # still be recalled, but cannot serve as reinforcement evidence.
        self.store._db.execute('DELETE FROM source_records WHERE source_id=?', (SOURCE,))
        self.store._db.commit()
        self.assertEqual([item['id'] for item in self.recalled()], [mid])
        self.assertEqual(self.reinforcement(mid)['state'], 'pending-review')
        self.assertFalse(self.record(mid, event='without-record')['recorded'])

    def test_mixed_known_and_unknown_sources_do_not_reinforce(self):
        mid = self.remember()
        self.assertEqual(self.remember('unknown-added', source='d' * 64,
            role='unknown'), mid)
        self.assertTrue(self.admit(mid)['allowed'], 'existing user support still admits public use')
        self.assertEqual(self.reinforcement(mid)['state'], 'pending-review')
        self.assertFalse(self.record(mid)['recorded'])
        self.assertEqual(self.store.inertia.load([mid]), {})

    def test_omitted_role_and_opaque_legacy_reference_remain_recallable_pending_review(self):
        for index, legacy in enumerate((False, True)):
            with self.subTest(legacy=legacy):
                source = 'legacy-reference' if legacy else 'd' * 64
                records = [] if legacy else [{'subjectId': SUBJECT,
                    'sourceId': source, 'text': '我喜欢咖啡。',
                    'observedAt': self.clock[0]}]
                result = self.store.remember({**SCOPE,
                    'requestId': 'incomplete-' + str(index), 'expectedGeneration': 0,
                    'sourceRecords': records, 'items': [{'subjectId': SUBJECT,
                        'subject': 'fixture', 'kind': 'event',
                        'content': '用户喜欢咖啡' + str(index), 'sourceIds': [source]}]})
                mid = result['memoryIds'][0]
                item = next(item for item in self.recalled() if item['id'] == mid)
                self.assertEqual(item['sourceReferences'][0]['role'], 'unknown')
                self.assertEqual(item['inertiaAdmission']['state'], 'pending-review')
                self.assertFalse(self.record(mid, event=source)['recorded'])
                self.assertFalse(self.admit(mid)['allowed'])

    def test_known_roles_reinforce_first_signal_without_changing_facts(self):
        for index, role in enumerate(('user', 'assistant', 'third-party', 'system')):
            with self.subTest(role=role):
                mid = self.remember(role, source=str(index + 1) * 64,
                    role=role, content='用户喜欢咖啡' + str(index))
                before = dict(self.store._db.execute(
                    'SELECT * FROM memories WHERE id=?', (mid,)).fetchone())
                self.assertTrue(self.reinforcement(mid)['allowed'])
                first = self.record(mid, event=role)
                self.assertTrue(first['recorded'])
                self.assertEqual(first['recalls'], 1)
                self.assertFalse(self.record(mid, event=role)['recorded'])
                self.assertTrue(self.record(mid, event=role)['duplicate'])
                loaded = self.store.inertia.load([mid])[mid]
                self.assertEqual(loaded['signals']['recalls'], 1)
                self.assertEqual(loaded['signals']['contexts'], 1)
                self.assertGreater(loaded['strength'], 0)
                self.assertEqual(dict(self.store._db.execute(
                    'SELECT * FROM memories WHERE id=?', (mid,)).fetchone()), before)

    def test_role_downgrade_retires_existing_reinforcement_on_same_generation(self):
        mid = self.remember()
        self.record(mid)
        self.assertGreater(self.store.inertia.load([mid])[mid]['strength'], 0)
        self.store._db.execute("UPDATE source_records SET role='unknown' WHERE source_id=?", (SOURCE,))
        self.store._db.commit()
        self.assertEqual(self.store._generation(ACCOUNT, CHAT), 0)
        self.assertEqual(self.store.inertia.load([mid]), {})
        self.assertFalse(self.record(mid, event='after-downgrade')['recorded'])
        self.assertEqual(self.recalled()[0]['inertiaAdmission']['state'], 'pending-review')

    def test_revoked_source_never_passes_either_decision(self):
        mid = self.remember()
        self.record(mid)
        revoked = self.store.revoke_source({**SCOPE, 'subjectId': SUBJECT,
            'sourceId': SOURCE, 'expectedGeneration': 0})
        self.assertEqual(self.recalled(), [])
        self.assertFalse(self.reinforcement(mid)['allowed'])
        with self.assertRaises(ValueError):
            self.record(mid, event='revoked')
        self.assertEqual(self.store.inertia.load([mid]), {})
        self.assertEqual(self.store.revalidate({**SCOPE, 'subjectIds': [SUBJECT],
            'memoryIds': [mid], 'expectedGeneration': revoked['generation']})['items'], [])

    def test_tombstoned_source_is_blocked_even_if_legacy_links_remain(self):
        mid = self.remember()
        self.store._db.execute(
            'INSERT INTO source_record_tombstones(account,chat,subject_id,source_id,revoked_at,generation) VALUES(?,?,?,?,?,?)',
            (ACCOUNT, CHAT, SUBJECT, SOURCE, self.clock[0], 0))
        self.store._db.commit()
        self.assertEqual(self.recalled(), [])
        self.assertFalse(self.reinforcement(mid)['allowed'])
        with self.assertRaises(ValueError):
            self.record(mid)
        self.assertFalse(self.admit(mid)['allowed'])
        self.assertEqual(self.store.revalidate({**SCOPE, 'subjectIds': [SUBJECT],
            'memoryIds': [mid], 'expectedGeneration': 0})['items'], [])
        self.assertEqual(self.store.working_set({**SCOPE, 'subjectIds': [SUBJECT],
            'expectedGeneration': 0, 'selectors': [
                {'subjectId': SUBJECT, 'kind': 'event', 'slot': None}]})['items'], [])

    def test_public_admission_cannot_borrow_revoked_user_support_from_mixed_memory(self):
        for index, tombstone in enumerate(('source', 'perspective')):
            with self.subTest(tombstone=tombstone):
                user_source = str(index + 1) * 64
                assistant_source = str(index + 3) * 64
                content = 'synthetic coffee record ' + str(index)
                mid = self.remember('mixed-user-' + str(index),
                    source=user_source, content=content, text=content)
                self.assertEqual(self.remember('mixed-assistant-' + str(index),
                    source=assistant_source, role='assistant',
                    content=content, text=content), mid)
                self.assertTrue(self.admit(mid)['allowed'])
                if tombstone == 'source':
                    self.store._db.execute(
                        'INSERT INTO source_record_tombstones(account,chat,subject_id,source_id,revoked_at,generation) VALUES(?,?,?,?,?,?)',
                        (ACCOUNT, CHAT, SUBJECT, user_source, self.clock[0], 0))
                else:
                    self.store._db.execute(
                        'INSERT INTO perspective_source_tombstones VALUES(?,?,?,?,?)',
                        (ACCOUNT, CHAT, 'self', SUBJECT, user_source))
                self.store._db.commit()
                # Partial legacy revocation leaves the original rows behind;
                # assistant evidence keeps this memory structurally eligible.
                self.assertEqual(self.store._db.execute(
                    'SELECT count(*) FROM sources WHERE memory_id=?', (mid,)).fetchone()[0], 2)
                self.assertEqual(self.store._db.execute(
                    'SELECT role FROM source_records WHERE source_id=?', (user_source,)).fetchone()[0], 'user')
                self.assertTrue(self.reinforcement(mid)['allowed'])
                self.assertEqual(self.reinforcement(mid)['sourceIds'], [assistant_source])
                self.assertEqual([item['id'] for item in self.store.recall({**SCOPE,
                    'query': content, 'subjectIds': [SUBJECT]})['items'] if item['id'] == mid], [mid])
                decision = self.admit(mid)
                self.assertFalse(decision['allowed'])
                self.assertEqual(decision['reason'], 'user_support_required')
                self.assertEqual(decision['sourceIds'], [])

    def test_invalid_source_record_or_link_passes_neither_decision(self):
        for index, (sql, value) in enumerate((
                ('UPDATE source_records SET text=? WHERE source_id=?', ''),
                ('UPDATE source_records SET source_start=? WHERE source_id=?', -1),
                ('UPDATE source_records SET role=? WHERE source_id=?', 'invented-role'),
                ('UPDATE sources SET source_id=? WHERE source_id=?', ''),
                ('UPDATE sources SET subject_id=? WHERE source_id=?', 'f' * 64))):
            with self.subTest(sql=sql):
                source = str(index + 1) * 64
                mid = self.remember('invalid-' + str(index), source=source,
                    content='用户喜欢咖啡' + str(index))
                self.store._db.execute(sql, (value, source))
                self.store._db.commit()
                self.assertNotIn(mid, [item['id'] for item in self.recalled()])
                self.assertFalse(self.reinforcement(mid)['allowed'])
                with self.assertRaises(ValueError):
                    self.record(mid, event='invalid-' + str(index))
                self.assertFalse(self.admit(mid)['allowed'])

    def test_invalid_scope_view_or_generation_never_records(self):
        mid = self.remember()
        for account, chat, subject, view, generation in (
                ('d' * 64, CHAT, SUBJECT, 'self', 0),
                (ACCOUNT, 'wechat:private:9999', SUBJECT, 'self', 0),
                (ACCOUNT, CHAT, 'd' * 64, 'self', 0),
                (ACCOUNT, CHAT, SUBJECT, 'user', 0),
                (ACCOUNT, CHAT, SUBJECT, 'self', 1)):
            with self.subTest(account=account, chat=chat, subject=subject,
                              view=view, generation=generation):
                with self.assertRaises(ValueError):
                    self.store.inertia.record(account, chat, subject, mid,
                        'recall', event_id='wrong-scope', perspective=view,
                        expected_generation=generation)
        self.assertEqual(self.store._db.execute(
            'SELECT count(*) FROM memory_inertia').fetchone()[0], 0)

    def test_inactive_archived_and_disputed_status_never_reinforces(self):
        for index, status in enumerate(('inactive', 'archived', 'disputed')):
            with self.subTest(status=status):
                mid = self.remember(status, source=str(index + 1) * 64,
                    content='用户喜欢咖啡' + str(index))
                self.record(mid, event=status)
                if status == 'inactive':
                    self.store._db.execute('UPDATE memories SET active=0 WHERE id=?', (mid,))
                elif status == 'archived':
                    self.store._db.execute(
                        'INSERT INTO memory_archives(memory_id,account,chat,subject_id,archived_at,reason) VALUES(?,?,?,?,?,?)',
                        (mid, ACCOUNT, CHAT, SUBJECT, self.clock[0], 'synthetic review'))
                else:
                    self.store._db.execute(
                        "INSERT INTO memory_claims(memory_id,predicate,value,claim_state) VALUES(?,?,?,'disputed') "
                        "ON CONFLICT(memory_id) DO UPDATE SET claim_state='disputed'",
                        (mid, 'synthetic', 'coffee'))
                self.store._db.commit()
                self.assertFalse(self.reinforcement(mid)['allowed'])
                with self.assertRaises(ValueError):
                    self.record(mid, event=status + '-late')
                self.assertEqual(self.store.inertia.load([mid]), {})


if __name__ == '__main__':
    unittest.main()
