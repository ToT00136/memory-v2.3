import json
import unittest

import tests.test_v23_api as api
import tests.test_v23_ast_api as ast_api
import tests.test_v23_router as router_tests
from memory_core.tasks import RemoteReflectionTask
from memory_service.security import APIError
from services.model_router import ModelRouter, Response


class StructureTaskTests(unittest.TestCase):
    setUp = ast_api.ASTApiTests.setUp
    call = api.V2ApiTests.call
    payload = api.V2ApiTests.payload
    save = api.V2ApiTests.save
    ast = ast_api.ASTApiTests.ast
    index = ast_api.ASTApiTests.index

    def test_automatic_link_on_remember_and_changed_index(self):
        self.index()
        saved = self.save(content='合成项目使用 api.py::send')
        self.assertEqual(saved['data']['cognitionTasks']['structure']['linked'], 1)
        (self.repo / 'api.py').write_text('def send(value):\n return value + 3\n', encoding='utf-8')
        status, result = self.ast('index', expectedIndexGeneration=1, idempotencyKey='second')
        self.assertEqual(status, 200, result)
        found = self.call('recall', {'query': 'api.py', 'includeInferences': True})[1]['data']['inferences']
        linked = [c for c in found if c['reason'] == 'ast_reference_mismatch']
        self.assertEqual(len(linked), 1)
        self.assertTrue(linked[0]['provenance']['structureEvidence'])
        self.assertEqual(linked[0]['epistemicStatus'], 'inferred')

    def test_unresolved_symbol_is_not_fabricated(self):
        self.index()
        saved = self.save(content='合成项目调用 api.py::missing')
        self.assertEqual(saved['data']['cognitionTasks']['structure']['linked'], 0)
        found = self.call('recall', {'query': 'api.py', 'includeInferences': True})[1]['data']['inferences']
        self.assertIn('ast_reference_mismatch', [c['reason'] for c in found])

    def test_no_ast_grant_does_not_link_or_disclose_structure(self):
        self.index()
        self.config.value['credentials'][0]['grants'][0]['capabilities'].remove('ast:read')
        saved = self.save(content='合成项目使用 api.py::send', generation=1)
        self.assertEqual(saved['data']['cognitionTasks'], {})

    def test_removed_ast_permission_hides_previously_linked_candidates(self):
        self.index()
        self.save(content='合成代码 api.py::send')
        (self.repo / 'api.py').write_text('def send(value):\n return value + 7\n', encoding='utf-8')
        self.ast('index', expectedIndexGeneration=1, idempotencyKey='changed')
        self.config.value['credentials'][0]['grants'][0]['capabilities'].remove('ast:read')
        status, result = self.call('recall', {'query': '合成代码', 'includeInferences': True})
        self.assertEqual(status, 200, result)
        self.assertNotIn('ast_reference_mismatch', [c['reason'] for c in result['data']['inferences']])


class RemoteTaskTests(unittest.TestCase):
    setUp = api.V2ApiTests.setUp
    call = api.V2ApiTests.call
    payload = api.V2ApiTests.payload
    save = api.V2ApiTests.save

    def make_task(self, mid, *, enabled=True, permit=lambda *args: True, budget=100000):
        cfg = router_tests.config()
        cfg['credentials'][0]['scopes'] = [api.SCOPE]
        cfg['profiles'][0]['allowedScopes'] = [api.SCOPE]
        response = router_tests.reply()
        response['choices'][0]['message']['content'] = json.dumps([{'memoryId': mid, 'content': '合成待复核建议'}])
        transport = router_tests.FakeTransport([Response(200, body=response)])
        router = ModelRouter(cfg, transport=transport, secret_provider=router_tests.FakeSecrets(),
            disclosure_check=lambda p, s, profile, ctx: {'id': 'synthetic-reflection-grant', 'tokenBudget': budget})
        self.addCleanup(router.close)
        return RemoteReflectionTask(router, lambda: 'router-test-token', 'model',
                                    enabled=enabled, permit=permit), transport

    def test_default_disabled_never_calls_provider(self):
        saved = self.save(); mid = saved['data']['memoryIds'][0]
        task, transport = self.make_task(mid, enabled=False)
        result = task.run(next(iter(self.app.v2.runtimes.values())), [mid])
        self.assertEqual(result['status'], 'disabled')
        self.assertEqual(transport.calls, [])

    def test_explicit_permission_and_router_budget_required(self):
        mid = self.save()['data']['memoryIds'][0]
        rt = next(iter(self.app.v2.runtimes.values()))
        for kwargs in ({'permit': None}, {'budget': 1}):
            task, transport = self.make_task(mid, **kwargs)
            with self.assertRaises(APIError): task.run(rt, [mid])
            self.assertEqual(transport.calls, [])

    def test_router_fake_result_is_pending_and_pins_sources(self):
        mid = self.save()['data']['memoryIds'][0]
        rt = next(iter(self.app.v2.runtimes.values()))
        task, transport = self.make_task(mid)
        self.assertEqual(task.run(rt, [mid])['candidates'], 1)
        self.assertEqual(len(transport.calls), 1)
        items = self.call('recall', {'query': '合成', 'includeInferences': True})[1]['data']['inferences']
        candidate = next(c for c in items if c['reason'] == 'remote_review')
        self.assertEqual(candidate['status'], 'pending')
        self.assertTrue(candidate['provenance']['sourceRefs'])

    def test_permission_revoked_during_fake_request_drops_result(self):
        mid = self.save()['data']['memoryIds'][0]
        calls = []
        def permit(*args): calls.append(1); return len(calls) == 1
        task, _ = self.make_task(mid, permit=permit)
        with self.assertRaises(APIError): task.run(next(iter(self.app.v2.runtimes.values())), [mid])

    def test_default_router_source_disclosure_rejects_static_grant(self):
        mid = self.save()['data']['memoryIds'][0]
        task, transport = self.make_task(mid)
        from services.model_router.router import configured_disclosure
        task.router.disclosure_check = configured_disclosure
        with self.assertRaises(APIError): task.run(next(iter(self.app.v2.runtimes.values())), [mid])
        self.assertEqual(transport.calls, [])

    def test_forged_model_dependency_is_rejected_not_promoted(self):
        mid = self.save()['data']['memoryIds'][0]
        task, _ = self.make_task('not-a-donor')
        with self.assertRaises(APIError): task.run(next(iter(self.app.v2.runtimes.values())), [mid])
        items = self.call('recall', {'query': '合成', 'includeInferences': True})[1]['data']['inferences']
        self.assertNotIn('remote_review', [c['reason'] for c in items])
