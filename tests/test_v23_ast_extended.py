import hashlib
import json
from pathlib import Path
import threading
import time
import unittest
import zlib

from memory_service.security import APIError, canonical
from plugins.ast.javascript import JavaScriptAdapter
from plugins.ast.worker import IndexWorker, RepositoryWatcher
from tests.test_v23_ast import ASTFixture, PRINCIPAL, SCOPE
import tests.test_v23_ast_api as ast_api
import tests.test_v23_api as api


class JavaScriptTests(ASTFixture):
    def test_js_ts_and_tsx_publish_with_partial_not_false_exactness(self):
        self.write('api.ts', 'export interface Input { value: number }\nexport function send(x: Input) { return x.value; }')
        self.write('client.js', 'import {send} from "./api";\nexport const run = () => send({value: 3});')
        self.write('view.tsx', 'export const View = () => <div>synthetic</div>;')
        result = self.index()
        self.assertEqual(result['status'], 'partial')
        self.assertIn('partial_js_ts_semantics', result['coverageDetails']['reasons'])
        self.assertIn('typescript', result['capabilities']['languages'])
        self.assertTrue(self.find('send'))
        self.assertEqual(result['coverageDetails']['filesIndexed'], 3)

    def test_stdlib_fallback_ignores_comment_and_literal_declarations(self):
        adapter = JavaScriptAdapter(tree_sitter=False)
        parsed = adapter.extract(b'// function fake() {}\nconst text = "function nope() {}";\nfunction real() { return text; }', 'a.js')
        names = [s['name'] for s in parsed['symbols']]
        self.assertIn('real', names)
        self.assertNotIn('fake', names)
        self.assertNotIn('nope', names)
        self.assertEqual(parsed['parser'], 'stdlib-tokenizer')
        self.assertTrue(parsed['partial'])

    def test_js_unicode_ranges_and_node_budget(self):
        adapter = JavaScriptAdapter(tree_sitter=False)
        parsed = adapter.extract('// 合成\nfunction send() {}\n'.encode(), 'api.mjs')
        symbol = next(s for s in parsed['symbols'] if s['name'] == 'send')
        self.assertEqual(parsed['text'].encode()[symbol['range']['startByte']:symbol['range']['startByte']+8], b'function')
        with self.assertRaisesRegex(ValueError, 'budget'):
            adapter.extract(b'function x() { return y(); }', 'a.js', max_nodes=2)


def git_object(directory, kind, data):
    encoded = kind.encode() + b' ' + str(len(data)).encode() + b'\0' + data
    oid = hashlib.sha1(encoded).hexdigest()  # Git's object addressing, not a workspace hash check.
    path = directory / 'objects' / oid[:2] / oid[2:]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(zlib.compress(encoded))
    return oid


class GitSnapshotTests(ASTFixture):
    def make_git(self, source=b'def committed():\n return 1\n'):
        directory = self.repo / 'synthetic-git'
        (directory / 'refs/heads').mkdir(parents=True)
        (directory / 'HEAD').write_text('ref: refs/heads/main\n', encoding='utf-8')
        (directory / 'config').write_text('[core]\nrepositoryformatversion = 0\nbare = true\n', encoding='utf-8')
        blob = git_object(directory, 'blob', source)
        tree = git_object(directory, 'tree', b'100644 api.py\0' + bytes.fromhex(blob))
        commit = git_object(directory, 'commit',
            f'tree {tree}\nauthor Synthetic <synthetic@example.invalid> 1767225600 +0000\ncommitter Synthetic <synthetic@example.invalid> 1767225600 +0000\n\nSynthetic revision\n'.encode())
        (directory / 'refs/heads/main').write_text(commit + '\n', encoding='utf-8')
        next(iter(self.plugin.repos.values()))['gitDirectory'] = str(directory)
        return commit

    def test_real_git_reads_synthetic_objects_without_checkout_or_commit_commands(self):
        commit = self.make_git()
        self.write('api.py', 'def worktree_only():\n return 2\n')
        result = self.index(revision='HEAD')
        self.assertTrue(self.find('committed'))
        self.assertFalse(self.find('worktree_only'))
        snapshot = self.call('get_snapshot', snapshotId=result['snapshotId'])
        self.assertIn(commit, json.dumps(snapshot))
        self.assertIn('worktree_only', (self.repo / 'api.py').read_text(encoding='utf-8'))

    def test_revision_option_injection_and_unknown_revision_rejected(self):
        self.make_git()
        self.assert_code('unsupported_revision', 'index', expectedIndexGeneration=0, idempotencyKey='bad', revision='--help')
        self.assert_code('git_revision_unavailable', 'index', expectedIndexGeneration=0, idempotencyKey='missing', revision='missing')

    def test_git_file_budget_rejects_without_publishing(self):
        self.make_git()
        next(iter(self.plugin.repos.values()))['limits'] = {'maxTotalBytes': 2}
        self.assert_code('request_too_large', 'index', expectedIndexGeneration=0, idempotencyKey='budget', revision='HEAD')
        self.assertEqual(self.plugin.db.execute('SELECT COUNT(*) FROM generations').fetchone()[0], 0)

    def test_git_config_include_is_rejected_before_expanding_paths(self):
        self.make_git()
        (self.repo / 'synthetic-git/config').write_text('[include]\npath = ../outside-synthetic-file\n', encoding='utf-8')
        self.assert_code('unsafe_repository_path', 'index', expectedIndexGeneration=0, idempotencyKey='include', revision='HEAD')


class WorkerTests(ASTFixture):
    def worker(self, **kwargs):
        worker = IndexWorker(self.plugin, **kwargs)
        self.addCleanup(worker.close)
        return worker

    def body(self, key='async'):
        return {'scope': SCOPE, 'repoId': 'fixture', 'expectedIndexGeneration': 0, 'idempotencyKey': key}

    def test_async_queue_persistent_job_and_idempotent_submit(self):
        self.write('a.py', 'def a():\n pass\n')
        worker = self.worker()
        job = worker.submit(self.body(), PRINCIPAL)
        worker.queue.join()
        status = self.call('get_job', jobId=job['jobId'])
        self.assertEqual(status['status'], 'succeeded')
        self.assertEqual(worker.submit(self.body(), PRINCIPAL)['jobId'], job['jobId'])

    def test_queue_bound_and_failure_are_reported(self):
        worker = self.worker(max_pending=1)
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def block(): entered.set(); release.wait(5); raise APIError(403, 'forbidden')
        first = worker.submit(self.body('one'), PRINCIPAL, execute=block)
        self.assertTrue(entered.wait(2))
        worker.submit(self.body('two'), PRINCIPAL, execute=lambda: {})
        with self.assertRaises(APIError): worker.submit(self.body('three'), PRINCIPAL)
        release.set(); worker.queue.join()
        self.assertEqual(self.call('get_job', jobId=first['jobId'])['error'], 'forbidden')

    def test_watcher_detects_change_uses_cache_and_stops(self):
        self.write('a.py', 'def a():\n pass\n')
        worker = self.worker()
        watcher = RepositoryWatcher(self.plugin, worker, {'scope': SCOPE, 'repoId': 'fixture'}, PRINCIPAL, interval=.05)
        self.addCleanup(watcher.close)
        self.assertIsNotNone(watcher.poll())
        worker.queue.join()
        self.assertIsNone(watcher.poll())
        self.write('a.py', 'def a():\n return 3\n')
        self.assertIsNotNone(watcher.poll())
        worker.queue.join()
        watcher.start(); watcher.close()
        self.assertFalse(watcher.thread.is_alive())

    def test_restart_marks_unfinished_job_interrupted_without_replay(self):
        with self.plugin.db:
            self.plugin.db.execute('INSERT INTO jobs VALUES(?,?,?,?,?)',
                ('ast_job_orphan', canonical(SCOPE), 'fixture', PRINCIPAL['principalId'],
                 json.dumps({'jobId': 'ast_job_orphan', 'status': 'queued'})))
        worker = self.worker()
        self.assertEqual(self.call('get_job', jobId='ast_job_orphan')['status'], 'interrupted')
        self.assertTrue(worker.queue.empty())


class ASTBudgetStressTests(ASTFixture):
    def test_many_files_full_incremental_and_repeated_publication(self):
        for i in range(300):
            self.write(f'pkg/f{i:04}.py', f'def function_{i}(x):\n return x + {i}\n')
        first = self.index()
        self.assertEqual(first['filesParsed'], 300)
        second = self.index()
        self.assertEqual(second['filesReused'], 300)
        self.write('pkg/f0001.py', 'def function_1(x):\n return x + 999\n')
        third = self.index()
        self.assertEqual((third['filesParsed'], third['filesReused']), (1, 299))
        for _ in range(4):
            self.assertEqual(self.index()['filesReused'], 300)

    def test_total_nodes_and_files_limits_preserve_prior_generation(self):
        self.write('a.py', 'def a():\n return 1\n')
        self.index()
        registration = next(iter(self.plugin.repos.values()))
        registration['limits'] = {'maxTotalNodes': 1}
        self.assert_code('budget_exhausted', 'index', expectedIndexGeneration=1, idempotencyKey='nodes')
        self.assertEqual(self.plugin.db.execute('SELECT MAX(generation) FROM generations').fetchone()[0], 1)
        registration['limits'] = {'maxFiles': 1}
        self.write('b.ts', 'export function b() {}')
        self.assert_code('request_too_large', 'index', expectedIndexGeneration=1, idempotencyKey='files')


class AsyncServiceTests(unittest.TestCase):
    setUp = ast_api.ASTApiTests.setUp
    call = api.V2ApiTests.call
    ast = ast_api.ASTApiTests.ast

    def test_service_async_index_is_integrated_with_existing_jobs_endpoint(self):
        self.config.value['credentials'][0]['grants'][0]['capabilities'].append('jobs:read')
        status, response = self.ast('index', **{'async': True, 'expectedIndexGeneration': 0, 'idempotencyKey': 'async'})
        self.assertEqual(status, 200, response)
        worker = next(iter(self.app.v2.workers.values()))
        worker.queue.join()
        job = next(iter(self.app.v2.plugins.values())).db.execute('SELECT payload FROM jobs WHERE id=?',
            (response['data']['jobId'],)).fetchone()
        self.assertEqual(json.loads(job[0])['status'], 'succeeded')
        status, result = self.ast('jobs', jobId=response['data']['jobId'])
        self.assertEqual(status, 200, result)
        self.assertEqual(result['data']['status'], 'succeeded')

    def test_service_watcher_is_explicit_and_stops_with_service(self):
        service = self.app.v2_service()
        self.assertEqual(service.watchers, {})
        watcher = service.watch_repository(api.SCOPE, 'demo', 'Bearer synthetic-host-token', interval=.05)
        # close joins capture/index activity, including startup races.
        watcher.close()
        self.assertFalse(watcher.thread.is_alive())
