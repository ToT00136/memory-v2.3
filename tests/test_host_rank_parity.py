"""Real synthetic loopback Core -> Python SDK / JS SDK + host, no provider."""
import json
from http.server import ThreadingHTTPServer
from pathlib import Path
import threading
import unittest

from core.utf8_io import run_utf8
from memory_sdk import MemoryClient
from services.MemoryService import Handler
import tests.test_v23_api as api


class HostRankParityTests(unittest.TestCase):
    setUp=api.V2ApiTests.setUp
    call=api.V2ApiTests.call
    save=api.V2ApiTests.save
    payload=api.V2ApiTests.payload

    def test_python_sdk_and_each_v2_host_preserve_core_order_before_and_after_revoke(self):
        generation=0
        for i,content in enumerate(['合成检索项目采用 SQLite','合成检索项目周五提交论文','合成检索项目回复需要简短']):
            generation=self.save(content=content,key='save'+str(i),source='source'+str(i),generation=generation)['memoryGeneration']
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler);server.app=self.app
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(thread.join,3);self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        url='http://127.0.0.1:'+str(server.server_port)
        client=MemoryClient(url,lambda:'synthetic-host-token')
        script=r'''
import fs from 'node:fs';
import {MemoryClient} from './sdk/js/index.mjs';
import {createV2TurnBridge} from './adapters/host-memory.mjs';
const input=JSON.parse(fs.readFileSync(0,'utf8'));
const client=new MemoryClient({baseUrl:input.url,tokenProvider:()=> 'synthetic-host-token'});
const results=[];
for(const host of ['wechat','qq','dsh']) {
 const bridge=createV2TurnBridge({configuration:{client,
   bindingForChat:()=>({scope:input.scope,subjectMap:{old:'project:demo'}}),
   ownerLease:(_key,fn)=>fn('v2'),verifyObservations:async(_key,obs)=>obs},
   legacyFactory:()=>{throw Error('legacy must never rank a v2 request');}});
 const value=await bridge.recallTurn(host+':private:synthetic',
   [{subjectId:'old',sourceId:'synthetic',text:input.query,at:1800000000000}], 'synthetic-batch');
 results.push(value.items.map(item=>item.memoryId));bridge.dispose();
}
console.log(JSON.stringify(results));
'''
        for phase in (0,1):
            for query in ('合成检索','论文','SQLite','完全无关的月球旅行'):
                expected=client.recall({'scope':api.SCOPE,'subjectIds':['project:demo'],'query':query,'limit':6})
                ids=[item['memoryId'] for item in expected['data']['items']]
                result=run_utf8(['node','--input-type=module','-e',script],cwd=Path(__file__).resolve().parents[1],
                    input=json.dumps({'url':url,'scope':api.SCOPE,'query':query}),capture_output=True,timeout=15)
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertEqual(json.loads(result.stdout),[ids,ids,ids])
            if phase==0:
                self.assertEqual(self.call('revoke-source',{'expectedGeneration':generation,'idempotencyKey':'parity-revoke',
                    'sourceRefs':[{'subjectId':'project:demo','sourceId':'source1'}]})[0],200)
