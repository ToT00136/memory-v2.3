
from core.utf8_io import run_utf8
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from urllib.parse import urlsplit

from adapters.host import HostBinding, HostMemoryAdapter
from adapters.ownership import Ownership
from adapters.graph import V2GraphReader
from memory_sdk import MemoryClient
from services.MemoryGraphService import MemoryGraphApplication
from scripts.rehearse_upgrade import rehearse
import tests.test_v23_api as api


class HostCutoverTests(unittest.TestCase):
    setUp = api.V2ApiTests.setUp
    call = api.V2ApiTests.call
    payload = api.V2ApiTests.payload
    save = api.V2ApiTests.save

    def client(self):
        def transport(method, url, headers, body):
            parsed = urlsplit(url); out = []
            self.app.v2_service().handle(method, parsed.path + ('?' + parsed.query if parsed.query else ''),
                headers, body, lambda status, result: out.extend((status, result)))
            return tuple(out)
        return MemoryClient('http://synthetic.invalid', lambda: 'synthetic-host-token', transport=transport)

    def test_all_hosts_default_legacy_then_one_owner_for_both_readers(self):
        self.save()
        for name in ('wechat', 'qq', 'dsh'):
            with self.subTest(host=name):
                owner = Ownership(Path(self.tmp.name) / (name + '-owners.sqlite3'))
                try:
                    binding = HostBinding(name, 'a' * 64, name + ':private:7', api.SCOPE, {'b' * 64: 'project:demo'})
                    calls = []
                    def legacy(op, body): calls.append(op); return {'legacy': True}
                    adapter = HostMemoryAdapter(binding, legacy, ownership=owner, client=self.client(), enabled=True)
                    body = {'accountScope': binding.account, 'chatKey': binding.chat, 'subjectIds': ['b' * 64], 'query': '合成项目'}
                    self.assertTrue(adapter.call_legacy('recall', body)['legacy'])
                    owner.handoff(binding.key, 'frozen', expected_revision=0)
                    owner.handoff(binding.key, 'v2', expected_revision=1)
                    old = adapter.call_legacy('recall', body)
                    new = adapter.call_v2('recall', {'scope': api.SCOPE, 'query': '合成项目'})
                    self.assertEqual(old['items'][0]['id'], new['data']['items'][0]['memoryId'])
                    self.assertEqual(calls, ['recall'])
                    with self.assertRaises(PermissionError):
                        adapter.call_legacy('recall', {**body, 'chatKey': 'other'})
                finally:
                    owner.close()

    def test_disabled_host_fails_closed_after_owner_changes(self):
        owner = Ownership(Path(self.tmp.name) / 'owners.sqlite3')
        try:
            binding = HostBinding('qq', 'a', 'qq:private:7', api.SCOPE, {'s': 'project:demo'})
            host = HostMemoryAdapter(binding, lambda *args: {}, ownership=owner)
            owner.handoff(binding.key, 'frozen', expected_revision=0)
            owner.handoff(binding.key, 'v2', expected_revision=1)
            with self.assertRaises(RuntimeError):
                host.call_legacy('recall', {'accountScope': 'a', 'chatKey': binding.chat, 'query': 'x'})
        finally:
            owner.close()

    def test_v2_reader_defaults_to_binding_not_broader_token_subjects(self):
        payload = self.payload()
        payload['items'][0]['subjectId'] = 'project:other'
        payload['items'][0]['sourceRefs'][0]['subjectId'] = 'project:other'
        payload['sourceRecords'][0]['subjectId'] = 'project:other'
        self.assertEqual(self.call('remember', payload)[0], 200)
        owner = Ownership(Path(self.tmp.name) / 'restricted-owners.sqlite3')
        try:
            binding = HostBinding('qq', 'a', 'qq:private:7', api.SCOPE, {'s': 'project:demo'})
            host = HostMemoryAdapter(binding, lambda *args: {}, ownership=owner, client=self.client(), enabled=True)
            owner.handoff(binding.key, 'frozen', expected_revision=0)
            owner.handoff(binding.key, 'v2', expected_revision=1)
            result = host.call_v2('recall', {'scope': api.SCOPE, 'query': '合成项目'})
            self.assertEqual(result['data']['items'], [])
        finally:
            owner.close()

    def test_existing_graph_http_shape_uses_v2_no_legacy_db_and_revocation(self):
        saved = self.save()
        reader = V2GraphReader(self.client(), api.SCOPE, ['project:demo'])
        viewer = MemoryGraphApplication(v2_reader=reader)
        status, _, raw = viewer.response('GET', '/memory/graph', {'Host': '127.0.0.1:5033'}, '127.0.0.1:5033')
        self.assertEqual(status, 200)
        body = json.loads(raw)
        self.assertEqual(body['format'], 'memory-graph-live')
        self.assertEqual(len(body['facts']), 1)
        self.assertEqual(body['sources'][0]['text'], '')
        self.assertIsNone(viewer.db_path)
        self.call('forget', {'expectedGeneration': saved['memoryGeneration'], 'idempotencyKey': 'remove',
                            'selector': {'memoryIds': saved['data']['memoryIds']}})
        self.assertEqual(reader.export()['facts'], [])

    @unittest.skipUnless(shutil.which('node'), 'Node required for existing graph consumer')
    def test_v2_graph_payload_feeds_existing_node_ui_loader(self):
        self.save()
        payload = V2GraphReader(self.client(), api.SCOPE, ['project:demo']).export()
        script = r'''
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const context=vm.createContext({TextEncoder});
for(const name of ['graph-model.js','data.js']) vm.runInContext(fs.readFileSync('visualization/memory-graph/'+name,'utf8'),context);
const raw=fs.readFileSync(0,'utf8');
const result=await context.MemoryGraphLoader.load({fetch:async()=>({ok:true,text:async()=>raw})});
assert.equal(result.mode,'live',result.error);
const nodes=result.model.scenarios.flatMap(s=>[...s.nodes]);
assert.equal(nodes.filter(n=>n.type==='memory').length,1);
assert(nodes.filter(n=>n.type==='source').every(n=>n.sourceRole==='unknown'));
'''
        result = run_utf8(['node', '--input-type=module', '-e', script],
            cwd=Path(__file__).resolve().parents[1], input=json.dumps(payload, ensure_ascii=False),
            capture_output=True, text=True, encoding='utf-8', timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_rehearsal_uses_only_its_generated_copy_and_restores_owner(self):
        result = rehearse(Path(self.tmp.name) / 'rehearsal')
        self.assertTrue(result['syntheticOnly'])
        self.assertTrue(result['sharedRead'])
        self.assertEqual(result['owner'], {'owner': 'legacy', 'revision': 4})
        self.assertEqual(result['rollback'], 'rolled-back')
        with self.assertRaises(ValueError): rehearse(Path(self.tmp.name))

    @unittest.skipUnless(shutil.which('node'), 'Node required for host adapter')
    def test_js_host_switch_and_native_lifecycle_without_services(self):
        root = Path(__file__).resolve().parents[1]
        script = r'''
import assert from 'node:assert/strict';
import {createHostMemory, createV2TurnBridge} from './adapters/host-memory.mjs';
const scope={tenantId:'synthetic',workspaceId:'host',namespace:'notes'};
for(const host of ['wechat','qq','dsh']) {
  let old=0,newCalls=0,owner='legacy';
  const legacy=()=>{old++;return 'old';};
  const disabled=createHostMemory({host,legacy});
  assert.equal(await disabled.call('recall',{}),'old');
  const client={recall:async()=>{newCalls++;return 'new';}};
  const adapter=createHostMemory({host,legacy,enabled:true,client,binding:{scope,subjectIds:['s']},ownerLease:fn=>fn(owner)});
  assert.equal(await adapter.call('recall',{scope,query:'synthetic'}),'old');
  owner='v2';assert.equal(await adapter.call('recall',{scope,query:'synthetic'}),'new');
  assert.equal(old,2);assert.equal(newCalls,1);
  await assert.rejects(adapter.call('recall',{scope:{...scope,namespace:'other'},query:'x'}));
  client.recall=async()=>{throw Error('fake failure');};
  await assert.rejects(adapter.call('recall',{scope,query:'x'}));assert.equal(old,2);
}
let writes=0,openedLegacy=0;
const obs=[{subjectId:'old',sourceId:'source',text:'synthetic selected fact',at:1767225600000}];
const client={recall:async()=>({memoryGeneration:0,data:{items:[]}}),
  capabilities:async()=>({memoryGeneration:0}),remember:async r=>{writes++;assert.equal(r.sourceRecords[0].sourceId,'source');return {ok:true};}};
const bridge=createV2TurnBridge({configuration:{client,bindingForChat:()=>({scope,subjectMap:{old:'s'}}),
  ownerLease:(_key,fn)=>fn('v2'),verifyObservations:async(_key,x)=>x,
  selectItems:async()=>[{subjectId:'old',sourceIds:['source'],kind:'fact',content:'synthetic selected fact'}]},
  legacyFactory:()=>{openedLegacy++;throw Error('legacy must not open');}});
const recalled=await bridge.recallTurn('qq:private:7',obs,'batch');
assert.equal(bridge.scheduleExtract('qq:private:7',obs,'','batch',recalled),true);
assert.equal(await bridge.drain(),true);assert.equal(writes,1);assert.equal(openedLegacy,0);
bridge.dispose();assert.equal(bridge.scheduleExtract('qq:private:7',obs,'','later',recalled),false);
'''
        result = run_utf8(['node', '--input-type=module', '-e', script], cwd=root, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
