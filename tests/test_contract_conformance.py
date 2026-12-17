"""One source + generated adapters + differential Python/Node authority vectors."""
import copy
import hashlib
import json
from pathlib import Path
import shutil
import unittest
from typing import get_type_hints

from core.contracts import SCHEMA, WIRE, LIMITS, allowed_fields
from core.contracts.generate import outputs
from core.contracts.wire import canonical, execution_binding, source_revoke_request, source_status_request
from core.memory.ExecutionAuthority import HmacExecutionVerifier, ExecutionDenied
from core.utf8_io import run_utf8
from memory_sdk import MemoryClient
from memory_sdk import types
from memory_service.v2 import ALLOWED, CAPABILITY, SAFE
from memory_core.contract import V2Contract

ROOT = Path(__file__).resolve().parents[1]
A, S, SRC, LOGICAL, BATCH = (c * 64 for c in 'abcde')
CHAT, NOW = 'wechat:private:7', 1800000000000
SECRET = 'synthetic cross-runtime producer secret!'


def execution_body():
    return {'accountScope': A, 'chatKey': CHAT, 'logicalId': LOGICAL, 'subjectIds': [S],
        'sourceIds': [SRC, 'f' * 64, SRC], 'batchId': BATCH, 'expectedGeneration': 2, 'observedAt': NOW,
        'execution': {'capability': 'web_page_text', 'outcome': 'success', 'executorId': '1' * 64,
            'executionId': '2' * 64, 'modelKey': '3' * 64,
            'toolId': hashlib.sha256(b'web_reader_read@local-tool-boundary-v2').hexdigest(),
            'adapter': 'local-tool-boundary-v2', 'independent': True, 'influencedBy': [],
            'result': {'version': 2, 'reason': 'completed', 'scope': 'page_text',
                       **{key: str(i) * 64 for i, key in enumerate(('resourceKey', 'sessionKey', 'turnKey', 'callKey'), 4)}}}}


def python_results(cases):
    methods = {'execution': execution_binding, 'source': source_revoke_request, 'status': source_status_request}
    results = []
    for case in cases:
        try:
            results.append({'valid': True, 'canonical': canonical(methods[case['kind']](case['body']))})
        except (ValueError, TypeError, KeyError, OverflowError):
            results.append({'valid': False})
    return results


class GeneratedContractTests(unittest.TestCase):
    def test_all_generated_sources_match_exactly(self):
        for name, expected in outputs().items():
            with self.subTest(file=name):
                self.assertEqual((ROOT / name).read_text(encoding='utf-8'), expected)

    def test_server_fields_caps_and_disabled_safety_actions_come_from_spec(self):
        self.assertEqual(ALLOWED, allowed_fields())
        self.assertEqual(CAPABILITY, {k: v['capability'] for k, v in WIRE['operations'].items() if v['capability']})
        self.assertEqual(SAFE, {k for k, v in WIRE['operations'].items() if v['safeWhenDisabled']})
        self.assertEqual(V2Contract().content_max, LIMITS['contentChars'])
        self.assertEqual(V2Contract().source_record_max, LIMITS['sourceRecordChars'])

    def test_generated_request_types_include_every_schema_property(self):
        for record in WIRE['operations'].values():
            request_type = getattr(types, record['schema'] + 'Request')
            schema = SCHEMA['$defs'][record['schema']]
            self.assertEqual(set(get_type_hints(request_type)), set(schema['properties']))
            self.assertEqual(request_type.__required_keys__, set(schema['required']))
            if record['python'] and not record.get('queryScope'):
                self.assertIs(get_type_hints(getattr(MemoryClient, record['python']))['request'], request_type)
        self.assertIs(get_type_hints(types.SourceRecord)['kind'], str)
        self.assertEqual(set(get_type_hints(types.ForgetSelector)), {'memoryIds', 'subjectIds'})
        self.assertNotIn('ForgetSelector = unknown', (ROOT / 'sdk/js/index.d.ts').read_text(encoding='utf-8'))
        selector = next(line for line in (ROOT / 'sdk/js/index.d.ts').read_text(encoding='utf-8').splitlines()
                        if line.startswith('export type ForgetSelector'))
        self.assertIn('subjectIds?: never', selector)
        self.assertIn('memoryIds?: never', selector)

    def test_sdk_package_manifest_includes_its_generated_import_dependencies(self):
        manifest = json.loads((ROOT / 'sdk/js/package.json').read_text(encoding='utf-8'))
        self.assertTrue({'index.mjs', 'wire.generated.mjs', 'operations.generated.mjs'} <= set(manifest['files']))


@unittest.skipUnless(shutil.which('node'), 'Node required for cross-runtime contracts')
class CrossRuntimeContracts(unittest.TestCase):
    def node(self, script, value):
        result = run_utf8(['node', '--input-type=module', '-e', script], cwd=ROOT,
                          input=json.dumps(value, ensure_ascii=True), capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def compare(self, cases):
        results = self.node(r'''
import fs from 'node:fs';
import {executionBindingShape,sourceRevokeShape,sourceStatusShape,canonical} from './core/contracts/wire.mjs';
const methods={execution:executionBindingShape,source:sourceRevokeShape,status:sourceStatusShape};
const cases=JSON.parse(fs.readFileSync(0,'utf8'));
console.log(JSON.stringify(cases.map(item=>{try{return {valid:true,canonical:canonical(methods[item.kind](item.body))};}catch{return {valid:false};}})));
''', cases)
        self.assertEqual(results, python_results(cases))

    def test_execution_shapes_canonicalization_and_mutation_matrix_agree(self):
        base = execution_body()
        cases = [{'kind': 'execution', 'body': base}]
        for field in ('accountScope', 'chatKey', 'logicalId', 'subjectIds', 'sourceIds', 'batchId', 'expectedGeneration', 'observedAt'):
            for value in (None, True, {}, [], -1, 2.5, 9007199254740992):
                bad = copy.deepcopy(base); bad[field] = value; cases.append({'kind': 'execution', 'body': bad})
        for field in ('capability', 'outcome', 'independent', 'toolId', 'influencedBy'):
            for value in (None, [], {}, 3):
                bad = copy.deepcopy(base); bad['execution'][field] = value; cases.append({'kind': 'execution', 'body': bad})
        bad = copy.deepcopy(base); bad['execution']['result']['scope'] = 'price_quotes'; cases.append({'kind': 'execution', 'body': bad})
        extra = copy.deepcopy(base); extra['owner'] = True; cases.append({'kind': 'execution', 'body': extra})
        integer_float = copy.deepcopy(base); integer_float['expectedGeneration'] = 2.0
        integer_float['execution']['result']['version'] = 2.0; cases.append({'kind': 'execution', 'body': integer_float})
        minimal = copy.deepcopy(base); minimal['execution'] = {'adapter': 'local-tool-boundary-v2', 'resourceKey': '4' * 64}
        cases.append({'kind': 'execution', 'body': minimal})
        self.compare(cases)

    def test_source_reference_utf8_ids_controls_lengths_and_scalar_types_agree(self):
        base = {'conversationKey': CHAT, 'subjectId': S.upper(), 'messageId': '合成🧪消息', 'expectedGeneration': 2}
        cases = [{'kind': 'source', 'body': base}]
        for field in base:
            for value in (None, [], {}, False, 2.5, '', '\n'):
                bad = dict(base); bad[field] = value; cases.append({'kind': 'source', 'body': bad})
        for message in ('🧪' * 128, '🧪' * 129, '\ud800', 'a\x7f', 'message\n'):
            cases.append({'kind': 'source', 'body': {**base, 'messageId': message}})
        for observations in ([], [{'subjectId': S.upper(), 'sourceId': SRC.upper()}] * 2,
                             [{'subjectId': S, 'sourceId': SRC}] * 21, [None], [{'subjectId': [S], 'sourceId': SRC}]):
            cases.append({'kind': 'status', 'body': {'conversationKey': CHAT, 'observations': observations}})
        self.compare(cases)

    def test_js_signature_is_verified_by_python_and_transport_token_cannot_substitute(self):
        body = execution_body()
        proof = self.node(r'''
import fs from 'node:fs';
import {createExecutionAttester,executionBinding} from './core/memory/ExecutionAuthority.mjs';
const value=JSON.parse(fs.readFileSync(0,'utf8'));
const attester=createExecutionAttester({secret:Buffer.from(value.secret),issuerId:'9'.repeat(64),accounts:[value.body.accountScope],now:()=>value.now});
console.log(JSON.stringify({binding:executionBinding(value.body),receipt:attester.attest(value.body)}));
''', {'body': body, 'secret': SECRET, 'now': NOW})
        verifier = HmacExecutionVerifier(secret=SECRET.encode(), issuer_id='9' * 64, accounts=[A], now=lambda: NOW)
        result = verifier.admission({**body, 'executionAttestation': proof['receipt']},
            account=A, chat=CHAT, logical=LOGICAL, subject=S)
        self.assertEqual(result['binding'], execution_binding(body))
        tampered = copy.deepcopy(body); tampered['expectedGeneration'] += 1
        with self.assertRaises(ExecutionDenied):
            verifier.admission({**tampered, 'executionAttestation': proof['receipt']}, account=A, chat=CHAT, logical=LOGICAL, subject=S)
        wrong = HmacExecutionVerifier(secret=b'memory transport token is not a signer', issuer_id='9' * 64, accounts=[A], now=lambda: NOW)
        with self.assertRaises(ExecutionDenied): wrong.record(proof)

    def test_both_sdks_emit_same_generated_routes_methods_aliases_and_payloads(self):
        scope = {'tenantId': 'synthetic', 'workspaceId': '中文空间', 'namespace': 'sdk'}
        calls = []
        def transport(method, url, headers, body):
            from urllib.parse import urlsplit, parse_qs
            parsed = urlsplit(url)
            calls.append({'method': method, 'path': parsed.path,
                'query': {k: v[0] for k, v in parse_qs(parsed.query).items()}, 'body': body,
                'preview': headers.get('X-Memory-Preview')})
            return 200, {'ok': True, 'apiVersion': WIRE['apiVersion'], 'data': {}}
        client = MemoryClient('http://synthetic.invalid', lambda: 'synthetic-token', transport=transport)
        for path, record in WIRE['operations'].items():
            if record['python']:
                for method in [record['python'], *record.get('pythonAliases', [])]:
                    getattr(client, method)(scope if record.get('queryScope') else {'scope': scope, 'probe': path})
        for method in WIRE['astMethods']:
            getattr(client.ast, method)({'scope': scope, 'repoId': 'synthetic'})
        observed = self.node(r'''
import fs from 'node:fs';
import {MemoryClient} from './sdk/js/index.mjs';
import {WIRE} from './sdk/js/wire.generated.mjs';
const scope=JSON.parse(fs.readFileSync(0,'utf8')),calls=[];
const client=new MemoryClient({baseUrl:'http://synthetic.invalid',tokenProvider:()=> 'synthetic-token',fetch:async(url,options)=>{
 const parsed=new URL(url);calls.push({method:options.method,path:parsed.pathname,query:Object.fromEntries(parsed.searchParams),
 body:options.body===undefined?null:JSON.parse(options.body),preview:options.headers['X-Memory-Preview']??null});
 return {ok:true,status:200,json:async()=>({ok:true,apiVersion:WIRE.apiVersion,data:{}})};}});
for(const [path,op] of Object.entries(WIRE.operations))if(op.javascript)for(const method of [op.javascript,...op.javascriptAliases??[]])await client[method](op.queryScope?scope:{scope,probe:path});
for(const op of Object.values(WIRE.astMethods))await client.ast[op.javascript]({scope,repoId:'synthetic'});
console.log(JSON.stringify(calls));
''', scope)
        self.assertEqual(sorted(observed, key=canonical), sorted(calls, key=canonical))

    def test_source_json_reader_rejects_invalid_utf8_instead_of_replacement_hashing(self):
        result = self.node(r'''
import {Readable} from 'node:stream';
import {readSourceManagementRequest} from './core/memory/SourceRevocation.mjs';
let code;
try{await readSourceManagementRequest(Readable.from([Buffer.from([0x7b,0xff,0x7d])]))}catch(error){code=error.code}
console.log(JSON.stringify(code));
''', None)
        self.assertEqual(result, 'SOURCE_REQUEST_INVALID_JSON')
