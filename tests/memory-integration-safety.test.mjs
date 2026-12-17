import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import {spawnPython} from './python-runtime.mjs';
import {createInterface} from 'node:readline';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';

const ROOT=path.resolve(import.meta.dirname,'..');
const hash=x=>crypto.createHash('sha256').update(x).digest('hex');
const config={memory:{enabled:true,maxContextChars:1800,emotion:{enabled:false},journal:{enabled:false},wormhole:{enabled:false,limit:2},
 retrieval:{enabled:true,candidateLimit:12,contextLimit:5,implicitLimit:2,explicitLimit:5,evidenceLimit:0,evidenceChars:0,minRerankScore:.05},
 arbiter:{enabled:false},timeoutMs:1500,extractTimeoutMs:1500},wechat:{whitelist:{private:[99123401,99123402],groups:[99123403]}}};
async function fixture(){
 const child=spawnPython(['-B',path.join(ROOT,'tests/working-memory-store-fixture.py')],{windowsHide:true,stdio:['pipe','pipe','pipe']});
 const rl=createInterface({input:child.stdout}),pending=[],queued=[];let stderr='';child.stderr.setEncoding('utf8').on('data',x=>stderr+=x);
 rl.on('line',line=>{const next=pending.shift();if(next)next(line);else queued.push(line);});
 const read=()=>queued.length?Promise.resolve(queued.shift()):new Promise((resolve,reject)=>{const timer=setTimeout(()=>reject(Error('fixture timeout: '+stderr)),10000);pending.push(x=>{clearTimeout(timer);resolve(x);});});
 const send=async command=>{child.stdin.write(JSON.stringify(command)+'\n');return JSON.parse(await read());};
 const ready=JSON.parse(await read());assert.equal(ready.ready,true);const [chat]=ready.chats,[subject]=ready.members,account=ready.account;
 const calls=[],rpc=async(route,body={})=>{const answer=await send({op:'http',route,request:{accountScope:account,chatKey:chat,...body}});assert.equal(answer.status,200,JSON.stringify(answer));calls.push({route,...answer});return answer.body;};
 return {ready,chat,subject,account,send,calls,rpc,
  makeBridge:options=>createMemoryBridge({root:ready.root,accountScope:account,config,isAllowed:()=>true,log:{debug(){}},...options,
   fetchImpl:async(url,init)=>{const route=new URL(url).pathname,body=JSON.parse(init.body),answer=await send({op:'http',route,request:body});calls.push({route,...answer,request:body});return new Response(JSON.stringify(answer.body),{status:answer.status});}}),
  async close(){try{if(child.exitCode===null)await send({op:'stop'});}finally{child.stdin.end();if(child.exitCode===null)await new Promise(resolve=>child.once('exit',resolve));rl.close();}assert.equal(stderr,'');}};
}
const observation=(fx,text,key)=>[{subjectId:fx.subject,subject:'测试成员',sourceId:hash(key),text,sourceText:text,at:Date.now()}];

test('real handler and SQLite persist two same-source event tags without cross-binding',async()=>{
 const fx=await fixture();let bridge;
 try{
  const p=path.join(fx.ready.root,'config/wechatagent.json'),cfg=JSON.parse((await fs.readFile(p,'utf8')).replace(/^\uFEFF/,''));cfg.memory.emotion={enabled:true};await fs.writeFile(p+'.tmp',JSON.stringify(cfg));await fs.rename(p+'.tmp',p);
  const claims=['星河项目复审申请没通过','月光项目申请通过了'],topics=['星河项目复审申请','月光项目申请'];
  bridge=fx.makeBridge({config:{...config,memory:{...config.memory,emotion:{enabled:true}}},extractImpl:async input=>({items:claims.map((claim,i)=>({subjectId:fx.subject,subject:'测试成员',kind:'event',slot:'project_stage',content:claim,claimText:claim,topicKey:topics[i],sourceIds:[input.observations[0].sourceId],importance:.8,confidence:.95}))})});
  const obs=observation(fx,'星河项目复审申请没通过。我非常失望。月光项目申请通过了。我非常兴奋。','real-double-event');
  const state=await bridge.recallTurn(fx.chat,obs,'real-double-event');assert.equal(bridge.scheduleExtract(fx.chat,obs,'RESPOND: 收到。','real-double-event',state),true);assert.equal(await bridge.drain(),true);
  const write=fx.calls.find(x=>x.route==='/remember');assert.ok(write,JSON.stringify(bridge.diagnostics()));assert.equal(write.body.stored,2);assert.deepEqual(write.request.items.map(x=>x.emotion.label),['disappointed','excited']);
  const working=await fx.rpc('/working-set',{subjectIds:[fx.subject],expectedGeneration:write.body.generation,selectors:[{subjectId:fx.subject,kind:'event',slot:null}],limit:24});
  for(const [index,label] of ['disappointed','excited'].entries()){
   const row=working.items.find(x=>x.content===claims[index]);assert.ok(row);
   const history=await fx.rpc('/emotion-history',{subjectIds:[fx.subject],memoryIds:[row.id],expectedGeneration:working.generation,limit:4});
   assert.deepEqual(history.items.flatMap(x=>x.emotions.map(e=>e.label)),[label]);
  }
 }finally{bridge?.dispose();await fx.close();}
});

test('ordinary external same-slot write at unchanged generation forces complete recall despite valid cached ID',async()=>{
 const fx=await fixture();let bridge;const validated=[];
 try{
  async function remember(name,key){const text='我的兴趣爱好是'+name+'。',source=hash(key);return fx.rpc('/remember',{requestId:key,expectedGeneration:0,items:[{subjectId:fx.subject,subject:'测试成员',kind:'preference',slot:'hobby',content:text,claimText:text,sourceIds:[source],importance:.8,confidence:.95}],sourceRecords:[{subjectId:fx.subject,sourceId:source,text,observedAt:Date.now()}]});}
  const first=await remember('摄影','hobby-photography');
  bridge=fx.makeBridge({residency:{enabled:true,validate:async request=>{const r=await fx.send({op:'validate',request});validated.push(r.body);return r.body;}}});
  const before=await bridge.recallTurn(fx.chat,observation(fx,'你还记得我的兴趣爱好吗？','recall-1'),'recall-1');assert.deepEqual(before.contextItemIds,first.memoryIds);
  const added=await remember('阅读','hobby-reading');assert.equal(added.generation,first.generation,'ordinary writes do not supply a collection revision');
  const working=await fx.rpc('/working-set',{subjectIds:[fx.subject],expectedGeneration:added.generation,selectors:[{subjectId:fx.subject,kind:'preference',slot:'hobby'}],limit:24});assert.equal(working.items.length,2);
  const after=await bridge.recallTurn(fx.chat,observation(fx,'你还记得我的兴趣爱好吗？','recall-2'),'recall-2');
  assert.equal(validated.length,1);assert.equal(validated[0].ok,true);assert.deepEqual(validated[0].items.map(x=>x.id),first.memoryIds,'old fact is still valid, but this is not completeness');
  // ID-only validation is rejected by the current coverage protocol.
  assert.equal(after.residency.hit,false);assert.equal(after.residency.reason,'validation_rejected');assert.equal(after.residency.fullRecallCalls,1);
  assert.equal(fx.calls.filter(x=>x.route==='/recall').length,2);assert.ok(after.contextItemIds.includes(added.memoryIds[0]));assert.ok(after.contextItemIds.includes(first.memoryIds[0]));
  assert.ok(after.text.length<=1800);assert.ok(after.contextItemIds.length<=5);assert.doesNotMatch(after.replyBoundary,/completeness_unproven|residency|generation|validationCalls/);
 }finally{bridge?.dispose();await fx.close();}
});
