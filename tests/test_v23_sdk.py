
from core.utf8_io import run_utf8
import unittest
import pathlib
import subprocess
import shutil
import json
from typing import get_type_hints
from memory_sdk import MemoryClient, MemoryError
from memory_sdk import types


class SDKTests(unittest.TestCase):
    def test_six_operations_publish_types_and_shared_schemas(self):
        for name, request_type in (('remember', types.RememberRequest), ('recall', types.RecallRequest),
                ('forget', types.ForgetRequest), ('revoke', types.RevokeRequest),
                ('working_set', types.WorkingSetRequest), ('evidence', types.EvidenceRequest)):
            with self.subTest(operation=name):
                hints = get_type_hints(getattr(MemoryClient, name))
                self.assertIs(hints['request'], request_type)
                self.assertIn('scope', request_type.__required_keys__)
                self.assertIs(hints['return'], types.Versioned)
        root = pathlib.Path(__file__).resolve().parents[1]
        self.assertEqual(json.loads((root / 'memory_sdk/v2.schema.json').read_text(encoding='utf-8')),
                         json.loads((root / 'sdk/js/v2.schema.json').read_text(encoding='utf-8')))

    def test_token_injection_and_same_payload_retry_are_host_controlled(self):
        calls = []
        def transport(method, url, headers, body):
            calls.append((method, url, headers, body))
            return 409, {'ok': False, 'error': {'code': 'generation_conflict'}}
        client = MemoryClient('http://localhost:5032', lambda: 'synthetic-credential', transport=transport)
        payload = {'idempotencyKey': 'operation-1', 'expectedGeneration': 0}
        with self.assertRaises(MemoryError) as error:
            client.remember(payload)
        self.assertEqual(error.exception.code, 'generation_conflict')
        self.assertEqual(len(calls), 1)
        self.assertIs(calls[0][3], payload)
        self.assertNotIn('Authorization', payload)
        self.assertEqual(calls[0][2]['Authorization'], 'Bearer synthetic-credential')

    def test_sdk_rejects_unsupported_major_version(self):
        with self.assertRaises(ValueError):
            MemoryClient('http://localhost:5032', lambda: 'synthetic', api_version='1')

    @unittest.skipUnless(shutil.which('node'), 'Node is required for JavaScript SDK contract')
    def test_javascript_sdk_uses_same_routes_and_host_credentials(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        script = r'''
import assert from 'node:assert/strict';
import {MemoryClient, MemoryError} from './sdk/js/index.mjs';
const calls = [];
const client = new MemoryClient({baseUrl: 'http://local.invalid', tokenProvider: async () => 'synthetic',
  fetch: async (url, options) => { calls.push({url, options}); return {ok: true, status: 200,
    json: async () => ({ok: true, apiVersion: '2', data: {}})}; }});
const request = {scope: {tenantId:'t',workspaceId:'w',namespace:'n'}, idempotencyKey:'same'};
for (const method of ['remember','recall','forget','revoke','revokeSource','workingSet','evidence','sourceStatus']) await client[method](request);
assert.deepEqual(calls.map(x => new URL(x.url).pathname), ['/v2/remember','/v2/recall','/v2/forget','/v2/revoke-source','/v2/revoke-source','/v2/working-set','/v2/evidence','/v2/source-status']);
assert(calls.every(x => x.options.headers.Authorization === 'Bearer synthetic'));
assert(calls.every(x => x.options.redirect === 'error'));
assert.equal(request.Authorization, undefined);
await client.ast.queryRefs(request);
assert.equal(calls.at(-1).options.headers['X-Memory-Preview'], 'ast-2026-11');
await client.recall({...request, query:'symbol', retrieval:{code:{repoId:'synthetic'}}});
assert.equal(calls.at(-1).options.headers['X-Memory-Preview'], 'ast-2026-11');
await client.ast.getJob({scope:request.scope, repoId:'synthetic', jobId:'job-1'});
assert.equal(new URL(calls.at(-1).url).pathname, '/v2/jobs/job-1');
assert.equal(calls.at(-1).options.method, 'GET');
await client.ast.getSnapshot({scope:request.scope, repoId:'synthetic', snapshotId:'snapshot-1'});
assert.equal(new URL(calls.at(-1).url).pathname, '/v2/ast/snapshots/snapshot-1');
assert.equal(calls.at(-1).options.method, 'GET');
await client.capabilities(request.scope);
assert.equal(calls.at(-1).options.method, 'GET');
assert.equal(calls.at(-1).options.body, undefined);
client.fetch = async () => ({ok:false,status:409,json:async()=>({ok:false,error:{code:'generation_conflict'}})});
await assert.rejects(client.remember(request), error => error instanceof MemoryError && error.code === 'generation_conflict');
'''
        result = run_utf8(['node', '--input-type=module', '-e', script], cwd=root,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
