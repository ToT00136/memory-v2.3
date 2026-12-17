"""Real Store and authenticated Handler answer admission; RAM only, no sockets."""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
import hashlib
import json
import unittest
from contextlib import contextmanager
from io import BytesIO
from types import SimpleNamespace

from core.memory.MemoryStore import MemoryStore
from core.memory.IdentityConstitution import (IdentityConstitution, IdentityDenied,
    TrustedPrincipal, migrate as migrate_identity)
from services.MemoryService import ApiError, Handler


A, S, OTHER = 'a' * 64, 'b' * 64, 'd' * 64
C, AT = 'wechat:private:600006', 1793340000000
H = lambda value: hashlib.sha256(value.encode()).hexdigest()


class Principal:
    def selection_revision(self, **kwargs):
        return 0

    def resolve(self, *, account, chat, action):
        return TrustedPrincipal(S, account, chat, H('synthetic-instance'),
            frozenset({'memory.use', 'identity.manage'}), True)


class CognitiveAnswerRoutesTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore(':memory:', now=lambda: AT,
            inertia={'enabled': True}, gestalt={'enabled': True})
        self.addCleanup(self.store.close)

    def body(self, **kwargs):
        return {'accountScope': A, 'chatKey': C, 'subjectIds': [S],
                'expectedGeneration': 0, **kwargs}

    def remember(self, marker, content='我喜欢手冲咖啡', role='user',
                 kind='preference', slot='drink', store=None, **item_fields):
        store = store or self.store
        result = store.remember(self.body(requestId=marker,
            expectedGeneration=store.stats(self.body())['generation'],
            sourceRecords=[{'subjectId': S, 'sourceId': H(marker), 'text': content,
                            'observedAt': AT, 'role': role}],
            items=[{'subjectId': S, 'subject': 'synthetic user', 'content': content,
                'kind': kind, 'slot': slot, 'sourceIds': [H(marker)],
                **item_fields}]))
        return result['memoryIds'][0]

    def dispatch(self, route, body, *, token='synthetic-test-token', store=None):
        store = store or self.store

        @contextmanager
        def lease():
            yield store

        def policy(account, chat, **kwargs):
            if (account, chat) != (A, C):
                raise ApiError(403, 'synthetic_scope_denied')
            return {}, {'enabled': True, 'inertia': {'enabled': store.inertia is not None},
                        'gestalt': {'enabled': store.gestalt is not None}}

        app = SimpleNamespace(token='synthetic-test-token', policy=policy,
            store_lease=lease, _refresh_store=lambda: None)
        handler = Handler.__new__(Handler)
        handler.server = SimpleNamespace(app=app)
        handler.command, handler.path = 'POST', route
        raw = json.dumps(body).encode()
        handler.headers = {'Authorization': 'Bearer ' + token,
                           'Content-Length': str(len(raw))}
        handler.rfile, handler.wfile = BytesIO(raw), BytesIO()
        statuses = []
        handler.send_response = statuses.append
        handler.send_header = lambda *args: None
        handler.end_headers = lambda: None
        handler.dispatch_request()
        return statuses[-1], json.loads(handler.wfile.getvalue())

    def admit(self, ids, **kwargs):
        status, result = self.dispatch('/inertia/admit', self.body(memoryIds=ids, **kwargs))
        self.assertEqual(status, 200, result)
        return result

    def repair(self):
        seed = self.remember('seed', 'synthetic mountain walk', kind='event', slot=None)
        donor = self.remember('donor', 'synthetic mountain walk with companions',
                              kind='event', slot='mountain_trip')
        status, result = self.dispatch('/gestalt/complete', self.body(memoryId=seed))
        self.assertEqual(status, 200, result)
        return seed, donor, result['gestalt']

    def test_user_supported_admission_is_read_only_and_authors_are_not_interchangeable(self):
        user = self.remember('user-event', '周五开项目会', kind='event', slot=None)
        assistant = self.remember('assistant-event', '周六开项目会', role='assistant', kind='event', slot=None)
        unknown = self.remember('unknown-event', '周日开项目会', role='unknown', kind='event', slot=None)
        before = self.store._db.total_changes
        result = self.admit([user, assistant, unknown])
        self.assertEqual(result['allowedMemoryIds'], [user])
        self.assertEqual(self.store._db.total_changes, before)
        self.assertFalse(self.store._db.in_transaction)
        decisions = {d['memoryId']: d for d in result['items']}
        self.assertEqual(decisions[user]['sourceIds'], [H('user-event')])
        self.assertEqual(decisions[assistant]['reason'], 'user_support_required')
        self.assertEqual(decisions[unknown]['reason'], 'user_support_required')
        self.assertTrue(all(not d['evidence'] for d in result['items']))

    def test_repeated_recall_counts_never_admit_assistant_only_belief(self):
        mid = self.remember('assistant', '周六开项目会', role='assistant', kind='event', slot=None)
        confidence = self.store._db.execute('SELECT confidence FROM memories WHERE id=?',
            (mid,)).fetchone()[0]
        for turn in range(8):
            status, result = self.dispatch('/inertia/record', self.body(
                eventId='synthetic-turn-' + str(turn), contextKey='context-' + str(turn),
                items=[{'memoryId': mid, 'subjectId': S, 'signal': 'recall'}]))
            self.assertEqual(status, 200)
            self.assertEqual(result['recorded'], 1)
        self.assertGreater(self.store.inertia.load([mid])[mid]['strength'], 0)
        self.assertEqual(self.admit([mid])['allowedMemoryIds'], [])
        self.assertEqual(self.store._db.execute('SELECT confidence FROM memories WHERE id=?',
            (mid,)).fetchone()[0], confidence)

    def test_unknown_authorship_cannot_gain_recall_inertia_through_service_route(self):
        mid = self.remember('unknown-recall', '周日开项目会', role='unknown', kind='event', slot=None)
        before = self.store._db.total_changes
        status, result = self.dispatch('/inertia/record', self.body(
            eventId='unattributed-turn', contextKey='synthetic-context',
            items=[{'memoryId': mid, 'subjectId': S, 'signal': 'recall'}]))
        self.assertEqual(status, 200)
        self.assertEqual(result['recorded'], 0)
        self.assertEqual(result['rejected'], [{'memoryId': mid,
            'reason': 'unknown_source_role', 'state': 'pending-review'}])
        self.assertEqual(self.store._db.total_changes, before)
        self.assertEqual(self.store._db.execute('SELECT count(*) FROM memory_inertia').fetchone()[0], 0)

    def test_pending_user_corrections_and_revocations_suppress_old_answer(self):
        mid = self.remember('coffee')
        original = self.admit([mid])['items'][0]
        reference = [{'memoryId': mid, 'memoryBasis': original['memoryBasis']}]
        for text in ('我不喜欢手冲咖啡', '忘记我喜欢手冲咖啡这条记录'):
            with self.subTest(text=text):
                result = self.admit([mid], query=text, references=reference,
                    observations=[{'role': 'user', 'subjectId': S, 'text': text}])
                self.assertEqual(result['allowedMemoryIds'], [])
                self.assertEqual(result['items'][0]['reason'], 'current_user_correction')
        unaffected = self.admit([mid], subjectIds=[S, OTHER], query='我不喜欢手冲咖啡',
            observations=[{'role': 'user', 'subjectId': OTHER, 'text': '我不喜欢手冲咖啡'}])
        self.assertEqual(unaffected['allowedMemoryIds'], [mid])

    def test_same_generation_canonical_correction_and_role_downgrade_retire_admission(self):
        mid = self.remember('coffee')
        old = self.admit([mid])['items'][0]
        references = [{'memoryId': mid, 'memoryBasis': old['memoryBasis']}]
        self.store._db.execute("UPDATE source_records SET role='assistant' WHERE source_id=?", (H('coffee'),))
        self.store._db.commit()
        self.assertEqual(self.admit([mid], references=references)['allowedMemoryIds'], [])
        self.assertEqual(self.admit([mid])['allowedMemoryIds'], [])
        self.store._db.execute("UPDATE source_records SET role='user' WHERE source_id=?", (H('coffee'),))
        self.store._db.commit()
        self.remember('correction', '我现在喜欢红茶', supersedes=mid)
        self.assertEqual(self.store._generation(A, C), 0)
        self.assertEqual(self.admit([mid], references=references)['allowedMemoryIds'], [])

    def test_source_revocation_rejects_old_generation_and_current_reference(self):
        mid = self.remember('coffee')
        old = self.admit([mid])['items'][0]
        revoked = self.store.revoke_source(self.body(subjectId=S, sourceId=H('coffee')))
        self.assertTrue(self.admit([mid])['stale'])
        current = self.admit([mid], expectedGeneration=revoked['generation'],
            references=[{'memoryId': mid, 'memoryBasis': old['memoryBasis']}])
        self.assertEqual(current['allowedMemoryIds'], [])

    def test_gestalt_reference_route_preserves_derived_provenance_and_retires_role_change(self):
        seed, donor, item = self.repair()
        body = self.body(references=[{'id': item['id'], 'basis': item['basis']}])
        status, checked = self.dispatch('/v1/gestalt/revalidate', body)
        self.assertEqual(status, 200)
        self.assertEqual(len(checked['items']), 1)
        self.assertTrue(checked['items'][0]['derived'])
        self.assertFalse(checked['items'][0]['evidence'])
        self.assertEqual({d['memoryId'] for d in item['provenance']['dependencies']}, {seed, donor})
        self.assertEqual(self.admit([seed, donor])['allowedMemoryIds'], [seed, donor])
        self.store._db.execute("UPDATE source_records SET role='assistant' WHERE source_id=?", (H('donor'),))
        self.store._db.commit()
        self.assertEqual(self.dispatch('/gestalt/revalidate', body)[1]['items'], [])
        self.assertEqual(self.admit([seed, donor])['allowedMemoryIds'], [seed])

    def test_authentication_scope_and_subject_guards_apply_to_both_routes(self):
        seed, donor, item = self.repair()
        cases = [('/v1/inertia/admit', self.body(memoryIds=[seed])),
                 ('/gestalt/revalidate', self.body(references=[{'id': item['id'], 'basis': item['basis']}]))]
        for route, body in cases:
            with self.subTest(route=route):
                self.assertEqual(self.dispatch(route, body, token='incorrect')[0], 401)
                self.assertEqual(self.dispatch(route, {**body, 'accountScope': OTHER})[0], 403)
                self.assertEqual(self.dispatch(route, {**body, 'chatKey': 'wechat:private:600007'})[0], 403)
                status, result = self.dispatch(route, {**body, 'subjectIds': [OTHER]})
                self.assertEqual(status, 200)
                self.assertEqual(result['items'], [])

    def test_default_disabled_routes_grant_no_answer_permission(self):
        disabled = MemoryStore(':memory:', now=lambda: AT)
        self.addCleanup(disabled.close)
        mid = self.remember('disabled', store=disabled)
        for route, body in (('/inertia/admit', self.body(memoryIds=[mid])),
                            ('/gestalt/revalidate', self.body(references=[]))):
            status, result = self.dispatch(route, body, store=disabled)
            self.assertEqual(status, 200)
            self.assertFalse(result['enabled'])
            self.assertEqual(result['items'], [])

    def test_invalid_answer_admission_requests_fail_closed(self):
        mid = self.remember('coffee')
        for patch in ({'expectedGeneration': True}, {'subjectIds': []},
                      {'memoryIds': [False]}, {'observations': [{'role': 'assistant', 'subjectId': S, 'text': '我喜欢手冲咖啡'}]},
                      {'references': [{'memoryId': mid, 'memoryBasis': 'malformed'}]}):
            with self.subTest(patch=patch):
                status, result = self.dispatch('/inertia/admit', {**self.body(memoryIds=[mid]), **patch})
                self.assertEqual(status, 400)
                self.assertFalse(result['ok'])
        status, result = self.dispatch('/gestalt/revalidate', self.body(references=[{'id': 'missing'}]))
        self.assertEqual(status, 400)
        self.assertFalse(result['ok'])

    def test_managed_routes_require_current_identity_provider(self):
        managed = MemoryStore(':memory:', now=lambda: AT, trusted_identity=Principal(),
            inertia={'enabled': True}, gestalt={'enabled': True})
        self.addCleanup(managed.close)
        migrate_identity(managed, synthetic=True)
        IdentityConstitution(managed).provision(self.body(logicalId=H('synthetic-instance'),
            core={'personaDigest': H('persona'), 'identityDigest': H('identity')}))
        mid = self.remember('managed-coffee', store=managed)
        request = self.body(memoryIds=[mid], expectedGeneration=managed.stats(self.body())['generation'])
        self.assertEqual(managed.inertia_admit(request)['allowedMemoryIds'], [mid])
        managed.trusted_identity = None
        with self.assertRaises(IdentityDenied):
            managed.inertia_admit(request)
        for route, body in (('/inertia/admit', request),
                            ('/gestalt/revalidate', self.body(references=[]))):
            status, result = self.dispatch(route, body, store=managed)
            self.assertEqual(status, 403, result)
            self.assertFalse(result['ok'])


if __name__ == '__main__':
    unittest.main()
