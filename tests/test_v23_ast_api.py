"""Core + AST + SDK handler integration with an in-memory HTTP transport."""
import pathlib
import unittest
from unittest.mock import patch
from urllib.parse import urlencode, urlsplit
from memory_sdk import MemoryClient

import tests.test_v23_api as api
from tests.v23_helpers import request


class ASTApiTests(unittest.TestCase):
    call = api.V2ApiTests.call
    capabilities = api.V2ApiTests.capabilities

    def setUp(self):
        api.V2ApiTests.setUp(self)
        self.repo = pathlib.Path(self.tmp.name) / 'synthetic-repo'
        self.repo.mkdir()
        (self.repo / 'api.py').write_text('# synthetic API\ndef send(value):\n return value\n', encoding='utf-8')
        (self.repo / 'client.py').write_text('from api import send as deliver\ndef run():\n return deliver(3)\n', encoding='utf-8')
        self.config.value['scopes'][0]['ast'] = {'enabled': True,
            'repos': [{'repoId': 'demo', 'root': str(self.repo)}]}

    def ast(self, action, **body):
        return self.call('ast/' + action, {'repoId': 'demo', **body}, headers={'X-Memory-Preview': 'ast-2026-11'})

    def index(self):
        status, result = self.ast('index', expectedIndexGeneration=0, idempotencyKey='index-1')
        self.assertEqual(status, 200, result)
        return result

    def code(self, indexed, **extra):
        return self.call('recall', {'query': 'send', 'retrieval': {'code': {'repoId': 'demo',
            'snapshotId': indexed['data']['snapshotId'], 'indexGeneration': indexed['data']['indexGeneration'],
            'paths': ['api.py'], **extra}}}, headers={'X-Memory-Preview': 'ast-2026-11'})

    def test_index_refs_impact_and_snapshot_diff(self):
        first = self.index()
        self.assertEqual(first['previewVersion'], 'ast-2026-11')
        self.assertEqual(first['memoryGeneration'], 0)
        status, refs = self.ast('query-refs', qualifiedName='api.send', relations=['calls'])
        self.assertEqual(status, 200, refs)
        self.assertEqual(len(refs['data']['edges']), 1)
        target = refs['data']['edges'][0]['toSymbolId']
        status, impact = self.ast('impact', baseSnapshotId=first['data']['snapshotId'],
            baseIndexGeneration=1, symbolId=target,
            proposedSignature={'parameters': [{'name': 'value', 'kind': 'positional_or_keyword', 'required': True},
                {'name': 'scope', 'kind': 'keyword_only', 'required': True}]})
        self.assertEqual(status, 200, impact)
        self.assertTrue(impact['data']['confirmedAffected'])
        (self.repo / 'api.py').write_text('# new comment\ndef send(value, *, scope):\n return value + 1\n', encoding='utf-8')
        status, second = self.ast('index', expectedIndexGeneration=1, idempotencyKey='index-2')
        self.assertEqual(status, 200, second)
        status, diff = self.ast('snapshot-diff', baseSnapshotId=first['data']['snapshotId'],
            baseIndexGeneration=1, targetSnapshotId=second['data']['snapshotId'], targetIndexGeneration=2)
        self.assertEqual(status, 200, diff)
        kinds = {kind for change in diff['data']['changes'] for kind in change['changes']}
        self.assertTrue({'comment_changed', 'declaration_changed', 'implementation_changed'} <= kinds)

    def test_code_recall_and_shared_evidence_budget(self):
        indexed = self.index()
        status, recall = self.code(indexed)
        self.assertEqual(status, 200, recall)
        self.assertTrue(recall['data']['codeItems'])
        hit = next(h for h in recall['data']['codeItems'] if h['name'] == 'send')
        status, evidence = self.call('evidence', {'expectedGeneration': 0, 'subjectIds': ['repo:demo'],
            'evidenceIds': [hit['evidence']['evidenceId']], 'includeOriginal': True, 'maxChars': 20})
        self.assertEqual(status, 200, evidence)
        self.assertTrue(evidence['data']['items'])
        self.assertLessEqual(sum(len(i['excerpt']) + len(i.get('original', '')) for i in evidence['data']['items']), 20)

    def test_revoke_masks_snapshot_and_evidence_even_if_cleanup_is_paused(self):
        indexed = self.index()
        recalled = self.code(indexed)[1]
        hit = next(h for h in recalled['data']['codeItems'] if h['name'] == 'send')
        status, revoked = self.call('revoke-source', {'expectedGeneration': 0, 'idempotencyKey': 'revoke-code',
            'sourceRefs': [hit['sourceRef']]})
        self.assertEqual(status, 200, revoked)
        plugin = next(iter(self.app.v2.plugins.values()))
        with patch.object(plugin, 'purge_sources', side_effect=OSError('synthetic paused cleanup')):
            status, refs = self.ast('query-refs', qualifiedName='api.send', relations=['calls'])
            self.assertEqual(status, 200, refs)
            self.assertNotEqual(refs['data']['targetStatus'], 'resolved')
            self.assertEqual(refs['data']['edges'], [])
            self.assertEqual(self.code(indexed)[1]['data']['codeItems'], [])
            status, evidence = self.call('evidence', {'subjectIds': ['repo:demo'], 'expectedGeneration': 1,
                'evidenceIds': [hit['evidence']['evidenceId']], 'includeOriginal': True})
            self.assertEqual(status, 200, evidence)
            self.assertEqual(evidence['data']['items'], [])
        runtime = next(iter(self.app.v2.runtimes.values()))
        self.assertTrue(runtime.db.execute('SELECT count(*) FROM v2_outbox WHERE processed=0').fetchone()[0])
        self.ast('query-refs', qualifiedName='api.send')
        self.assertEqual(runtime.db.execute('SELECT count(*) FROM v2_outbox WHERE processed=0').fetchone()[0], 0)

    def test_preview_scope_subject_and_plugin_switch(self):
        self.assertEqual(self.call('ast/index', {'repoId': 'demo', 'expectedIndexGeneration': 0, 'idempotencyKey': 'x'})[0], 400)
        self.assertEqual(self.ast('index', repoId='unregistered', expectedIndexGeneration=0, idempotencyKey='x')[0], 404)
        self.assertEqual(self.ast('index', expectedIndexGeneration=0, idempotencyKey='x', root='/not-authorized')[0], 400)
        self.config.value['credentials'][0]['grants'][0]['subjectIds'] = ['project:demo']
        self.assertEqual(self.ast('index', expectedIndexGeneration=0, idempotencyKey='x')[0], 403)
        self.config.value['scopes'][0]['ast']['enabled'] = False
        self.assertEqual(self.call('recall', {'query': 'ordinary memory'})[0], 200)

    def test_get_snapshot_and_job_reauthorize(self):
        indexed = self.index()
        query = urlencode({**api.SCOPE, 'repoId': 'demo'})
        headers = {'X-Memory-Preview': 'ast-2026-11'}
        status, listing = request(self.app, '/v2/ast/snapshots?' + query, method='GET',
                                 token='synthetic-host-token', headers=headers)
        self.assertEqual(status, 200, listing)
        self.assertEqual(len(listing['data']['snapshots']), 1)
        job = indexed['data']['jobId']
        path = '/v2/jobs/' + job + '?' + query
        self.assertEqual(request(self.app, path, method='GET', token='synthetic-host-token', headers=headers)[0], 403)
        self.config.value['credentials'][0]['grants'][0]['capabilities'] = [*api.CAPS, 'jobs:read']
        status, result = request(self.app, path, method='GET', token='synthetic-host-token', headers=headers)
        self.assertEqual(status, 200, result)

    def test_sdk_code_recall_snapshot_and_job_use_preview_contract(self):
        self.config.value['credentials'][0]['grants'][0]['capabilities'] = [*api.CAPS, 'jobs:read']
        def transport(method, url, headers, body):
            parsed = urlsplit(url)
            return request(self.app, parsed.path + ('?' + parsed.query if parsed.query else ''), body,
                method=method, token='synthetic-host-token', headers={'X-Memory-Preview': headers.get('X-Memory-Preview', '')})
        client = MemoryClient('http://synthetic.invalid', lambda: 'synthetic-host-token', transport=transport)
        indexed = client.ast.index({'scope': api.SCOPE, 'repoId': 'demo',
            'expectedIndexGeneration': 0, 'idempotencyKey': 'sdk-index'})['data']
        recall = client.recall({'scope': api.SCOPE, 'query': 'send', 'retrieval': {'code': {
            'repoId': 'demo', 'snapshotId': indexed['snapshotId'], 'indexGeneration': 1, 'paths': ['api.py']}}})
        self.assertTrue(recall['data']['codeItems'])
        self.assertEqual(recall['previewVersion'], 'ast-2026-11')
        snapshot = client.ast.get_snapshot({'scope': api.SCOPE, 'repoId': 'demo', 'snapshotId': indexed['snapshotId']})
        self.assertEqual(snapshot['data']['indexStatus'], 'published')
        job = client.ast.get_job({'scope': api.SCOPE, 'repoId': 'demo', 'jobId': indexed['jobId']})
        self.assertEqual(job['data']['status'], 'succeeded')

