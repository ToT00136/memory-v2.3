import {AssistantTasks} from '../platform/packages/dsh-social-bridge-plugin/assistant-tasks.mjs';
import {AssistantNotifications} from '../platform/packages/dsh-social-bridge-plugin/assistant-notifications.mjs';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';import path from 'node:path';import crypto from 'node:crypto';import {spawnPythonSync} from './python-runtime.mjs';
import {sourceRevokeRequest,createSourceRevocationControl,consumeSourceGeneration,localTransportAuthenticated} from '../core/memory/SourceRevocation.mjs';
import {createWorkModeSlots} from '../platform/packages/dsh-social-bridge-plugin/work-modes.mjs';
import {MessageBuffer,recordSourceRevocation,rawMessageSource} from '../platform/components/qq-bridge/src/core/message-buffer.js';
import {ProactiveEngine} from '../platform/components/qq-bridge/src/core/proactive-engine.js';
import {proactivePolicy,proactivePolicyKey} from '../platform/components/qq-bridge/src/core/proactive-policy.js';
import {executionReporter,fileExecutionResult,webExecutionResult,EXECUTION_ADAPTER,withExecutionContext} from '../core/memory/ExecutionResult.mjs';
import {createGrowthEvidence} from '../core/memory/GrowthEvidence.mjs';
import {executionAuthority} from './growth-producer.mjs';
const ROOT=path.resolve(import.meta.dirname,'..'),BASE=path.join(ROOT,'runtime/test-data/node-integrated');
const H=x=>crypto.createHash('sha256').update(String(x)).digest('hex'),A='a'.repeat(64),S='b'.repeat(64),KEY='wechat:private:123';
function fixture(t){fs.mkdirSync(BASE,{recursive:true});const dir=fs.mkdtempSync(path.join(BASE,'case-'));t.after(()=>{assert.ok(dir.startsWith(BASE+path.sep));fs.rmSync(dir,{recursive:true,force:true});});return dir;}
test('local transport token does not accept claimed owner authority',()=>{
 assert.equal(localTransportAuthenticated('synthetic','Bearer forged'),false);assert.equal(localTransportAuthenticated('synthetic','Bearer synthetic'),true);
 assert.throws(()=>sourceRevokeRequest({conversationKey:KEY,subjectId:S,messageId:'1',expectedGeneration:0,owner:true}));
 assert.equal(sourceRevokeRequest({conversationKey:KEY,subjectId:S,messageId:'1',expectedGeneration:0}).sourceId,H(KEY+'\0'+S+'\0'+'1'));
});
test('commit then local failure remains fenced on retry and restart',async()=>{
 let generation=0,failed=true;const calls=[];
 const control=createSourceRevocationControl({isAllowed:()=>true,invalidate:()=>calls.push('invalidate'),bridge:{revokeSource:async()=>{generation=1;return {ok:true,sourceRevoked:true,generation};}},persistRevocation:()=>{if(failed)throw Error('synthetic disk failure');}});
 const request={conversationKey:KEY,subjectId:S,messageId:'1',expectedGeneration:0};
 await assert.rejects(control.revoke(request),/disk failure/);assert.equal(generation,1);assert.ok(calls.length);
 const profiles={[KEY]:{sourceGeneration:0}},mappings={[KEY]:'old'},slots={};let retired=0;
 consumeSourceGeneration({profiles,mappings,slots,key:KEY,invalidate(){},retire(){retired++;delete mappings[KEY];},persist(){}},{ok:true,generation:1});
 assert.equal(retired,1);assert.equal(profiles[KEY].sourceGeneration,1);assert.equal(mappings[KEY],undefined);
 failed=false;assert.equal((await control.revoke(request)).sourceRevoked,true);
});
test('unknown recovered sessions retire and authority regression fails closed',()=>{
 const profiles={[KEY]:{}},mappings={[KEY]:'old'},state={profiles,mappings,key:KEY,invalidate(){},retire(){delete mappings[KEY];},persist(){}};
 assert.equal(consumeSourceGeneration(state,{ok:true,generation:3}).retired,true);
 assert.throws(()=>consumeSourceGeneration(state,{ok:true,generation:2}),/REGRESSED/);
 assert.throws(()=>consumeSourceGeneration(state,{ok:false}),/UNAVAILABLE/);
});
test('mode switching cannot recover a pre-revoke slot',async()=>{
 const profiles={[KEY]:{workMode:'social',generation:8,sourceGenerationFloor:8,sourceGeneration:4,sourceRevocationEpoch:2}},mappings={[KEY]:'social-8'};
 const slots={[KEY]:{assistant:{sessionId:'assistant-2',profile:{generation:2}}}};
 const modes=createWorkModeSlots({profiles,mappings,slots,identity:(key,generation,mode)=>mode+'-'+generation,persist(){},isBusy:()=>false,release:async()=>{}});
 await modes.select(KEY,'assistant');assert.equal(mappings[KEY],undefined);assert.equal(profiles[KEY].sourceGeneration,4);assert.equal(profiles[KEY].sourceRevocationEpoch,2);assert.equal(profiles[KEY].generation,8);
});
test('revocation ledger is durable and removes only the exact incoming message',t=>{
 const root=fixture(t),file=path.join(root,'messages.json'),buffer=new MessageBuffer(file);
 const row={platform:'wechat',kind:'private',conversation_id:'123',sender_id:'123',self_id:'999',message_id:'1',text:'synthetic',timestamp:Date.now()/1000};
 buffer.append(row);buffer.append({...row,message_id:'2'});const source=rawMessageSource(KEY,row),revision=buffer.sourceRevision(KEY);
 recordSourceRevocation(file,{conversationKey:KEY,...source});assert.notEqual(buffer.sourceRevision(KEY),revision);assert.equal(buffer.recent(KEY).length,1);
 assert.equal(new MessageBuffer(file).recent(KEY).length,1);assert.equal(buffer.append(row),null);
});
test('proactive result cannot be cached or sent after source revocation',async t=>{
 const root=fixture(t),file=path.join(root,'messages.json'),buffer=new MessageBuffer(file),row={platform:'wechat',kind:'private',conversation_id:'123',sender_id:'123',self_id:'999',message_id:'1',text:'synthetic',timestamp:1};
 buffer.append(row);let resolve,started;const entered=new Promise(done=>started=done),wait=new Promise(done=>resolve=done),sends=[];
 const settings={wechat:{whitelist:{private:['123']},proactive:{enabled:true}}},policy=proactivePolicy(settings.wechat,KEY),revision=buffer.sourceRevision(KEY);
 const engine=new ProactiveEngine({stateFile:path.join(root,'proactive.json'),buffer,social:{},settingsFor:async()=>settings,personaFor:async()=>({persona:'synthetic',personaName:'x'}),selfIdFor:()=> '999',decide:async()=>{started();return wait;},send:async(...args)=>sends.push(args)});
 const item={nextAt:0,cycles:0,history:[],signature:proactivePolicyKey(policy),sourceRevision:revision};engine.state.chats[KEY]=item;
 const running=engine.run(KEY,policy,item);await entered;recordSourceRevocation(file,{conversationKey:KEY,...rawMessageSource(KEY,row)});resolve('RESPOND: synthetic late output');await running;
 assert.equal(sends.length,0);assert.equal(item.job,null);assert.deepEqual(item.history,[]);
});
test('tool classifiers do not turn partial/queue/quotes into capability success',()=>{
 assert.equal(webExecutionResult({text:'text',truncated:true}).outcome,'partial');
 assert.equal(webExecutionResult({text:'quote'},{quotes:true}).outcome,'unknown');
 assert.equal(fileExecutionResult('wechat_file_receive',{status:'pending'}).outcome,'accepted');
 assert.equal(fileExecutionResult('wechat_file_receive',null,{aborted:true}).outcome,'cancelled');
 assert.equal(fileExecutionResult('wechat_file_receive',{status:'ready',path:'synthetic',size:1,id:H('f')}).outcome,'success');
});
function python(code,args=[],input=''){
 const child=spawnPythonSync(['-B','-c','import sys;sys.path.insert(0,'+JSON.stringify(ROOT)+');'+code,...args],{input,encoding:'utf8',windowsHide:true,cwd:ROOT});
 assert.equal(child.status,0,child.stderr);return JSON.parse(child.stdout.trim());
}
test('actual v2 file boundary -> authenticated runtime -> SQLite -> selection -> raw revoke',async t=>{
 const root=fixture(t),source=H('actual-v2-source');fs.mkdirSync(path.join(root,'config'),{recursive:true});fs.mkdirSync(path.join(root,'state/weflow'),{recursive:true});
 fs.writeFileSync(path.join(root,'config/wechatagent.json'),JSON.stringify({memory:{enabled:true,growth:{enabled:true}},wechat:{whitelist:{private:['123'],groups:[]}}}));
 fs.writeFileSync(path.join(root,'state/weflow/active-account.json'),JSON.stringify({id:A}));fs.writeFileSync(path.join(root,'state/memory-token.txt'),'synthetic-token');
 const setup="import sys,json;from pathlib import Path;from core.memory.MemoryStore import MemoryStore;from core.memory.GrowthMemory import migrate;root=Path(sys.argv[1]);s=MemoryStore(root/'state/memory/memory.sqlite3');migrate(s,synthetic=True);a='a'*64;c='wechat:private:123';u='b'*64;src=sys.argv[2];s.remember({'accountScope':a,'chatKey':c,'requestId':'seed','expectedGeneration':0,'items':[{'subjectId':u,'subject':'synthetic','kind':'event','content':'用户正在处理文件任务','sourceIds':[src]}],'sourceRecords':[{'subjectId':u,'sourceId':src,'text':'我正在处理文件任务。','observedAt':s.now()}]});s.close();print('{}')";
 python(setup,[root,source]);
 const runtime=`import sys,json
sys.path.insert(0,${JSON.stringify(path.join(ROOT,'tests'))})
from authenticated_growth_runtime_fixture import run_as_host
try: result=run_as_host(sys.argv[1],sys.argv[2],json.load(sys.stdin))
except ValueError as exc: result={'ok':False,'error':str(exc)}
print(json.dumps(result,ensure_ascii=False))
`;
 let executionEnvelope;
 const runImpl=async(action,body)=>{const payload=JSON.stringify(body),authentication=crypto.createHmac('sha256','synthetic-token').update('growth/producer/v1\0'+payload).digest('hex');const envelope={payload,authentication};if(action==='ingest'&&body.type==='execution')executionEnvelope=envelope;return python(runtime,[path.join(root,'state/memory/memory.sqlite3'),action],JSON.stringify(envelope));};
 const growth=createGrowthEvidence({root,accountScope:A,provider:'synthetic',model:'synthetic',enabled:()=>true,allowed:()=>true,runImpl,executionAuthority});
 t.after(()=>growth.dispose());const batchId=H('batch'),turnId='turn-1';let completed;
 const report=executionReporter(event=>event.phase==='start'?growth.callStarted(KEY,{sessionId:'session-1',turnId,callId:'call-1',batchId,generation:0,toolId:event.toolName,adapter:event.adapter,resourceKey:event.resourceKey,observations:[{subjectId:S,sourceId:source,at:Date.now()}]}):(completed=growth.completed(KEY,withExecutionContext(event,{batchId,turnId}))),{toolName:'wechat_file_receive',capability:'file_receive',resource:'SYNTHETIC_RAW_FILENAME'});
 report(fileExecutionResult('wechat_file_receive',{status:'ready',path:'SYNTHETIC_PRIVATE_PATH',size:3,id:H('file')}));assert.equal((await completed).ok,true);await growth.drain();
 const selected=await growth.select(KEY,{subjectIds:[S],expectedGeneration:0,query:'你能接收文件吗'});assert.equal(selected.ok,true);assert.ok(selected.items.some(item=>item.predicate==='capability.file_receive'));
 // The transport token authenticates bytes, while the independent host
 // producer supplies execution authority. Exercise both fail-closed boundaries.
 assert.equal(python(runtime,[path.join(root,'state/memory/memory.sqlite3'),'ingest'],JSON.stringify({...executionEnvelope,authentication:'0'.repeat(64)})).error,'producer authentication failed');
 const untrustedRuntime=`import sys,json
from core.memory.GrowthRuntime import run
try: result=run(sys.argv[1],'ingest',json.load(sys.stdin))
except ValueError as exc: result={'ok':False,'error':str(exc)}
print(json.dumps(result))
`;
 assert.equal(python(untrustedRuntime,[path.join(root,'state/memory/memory.sqlite3')],JSON.stringify(executionEnvelope)).error,'trusted_execution_producer_required');
 const revoke="import sys,json;from core.memory.MemoryStore import MemoryStore;s=MemoryStore(sys.argv[1]);print(json.dumps(s.revoke_source({'accountScope':'a'*64,'chatKey':'wechat:private:123','subjectId':'b'*64,'sourceId':sys.argv[2],'expectedGeneration':0})));s.close()";
 assert.equal(python(revoke,[path.join(root,'state/memory/memory.sqlite3'),source]).sourceRevoked,true);
 const after=await growth.select(KEY,{subjectIds:[S],expectedGeneration:1,query:'你能接收文件吗'});assert.deepEqual(after.items,[]);
 const dump="import sys,sqlite3,json;d=sqlite3.connect(sys.argv[1]);print(json.dumps(' '.join(str(r) for n in ['growth_events','growth_versions','growth_refs'] for r in d.execute('SELECT * FROM '+n))));d.close()";
 const data=python(dump,[path.join(root,'state/memory/memory.sqlite3')]);assert.ok(!data.includes('SYNTHETIC_PRIVATE_PATH'));assert.ok(!data.includes('SYNTHETIC_RAW_FILENAME'));
});
test('assistant task late completion and notifications cannot restore revoked content',async t=>{
 const root=fixture(t),file=path.join(root,'tasks.json');let resolve,entered;
 const started=new Promise(done=>entered=done),waiting=new Promise(done=>resolve=done);
 const tasks=new AssistantTasks({file,allowed:()=>true,execute:async()=>{entered();return waiting;}});
 t.after(()=>tasks.close());const job=tasks.submit({conversationKey:KEY,assistantSender:'synthetic',batchId:H('task-batch'),message:'SYNTHETIC_REVOKED_RAW'});
 await started;tasks.revokeConversation(KEY);resolve({text:'SYNTHETIC_LATE_RESULT'});await new Promise(done=>setTimeout(done,10));
 assert.equal(tasks.get(job.id).state,'cancelled');assert.equal(tasks.get(job.id).output,undefined);
 assert.ok(!fs.readFileSync(file,'utf8').includes('SYNTHETIC_REVOKED_RAW'));assert.ok(!fs.readFileSync(file,'utf8').includes('SYNTHETIC_LATE_RESULT'));
 const notices=new AssistantNotifications(path.join(root,'notices.json'),()=>true);notices.queue({id:'1',key:KEY,sender:'synthetic',text:'SYNTHETIC_NOTICE'});notices.revokeConversation(KEY);
 assert.deepEqual(notices.list(),[]);assert.ok(!fs.readFileSync(notices.file,'utf8').includes('SYNTHETIC_NOTICE'));
});
test('empty observations read the real scoped clock instead of synthesizing zero',async t=>{
 const root=fixture(t);fs.mkdirSync(path.join(root,'state'),{recursive:true});fs.writeFileSync(path.join(root,'state/memory-token.txt'),'synthetic');
 const seen=[];const bridge=createMemoryBridge({root,accountScope:A,isAllowed:()=>true,settings:{memory:{enabled:false}},fetchImpl:async(url,options)=>{
  seen.push(JSON.parse(options.body));return new Response(JSON.stringify({ok:true,generation:9,revokedSourceIds:[]}),{status:200});
 }});t.after(()=>bridge.dispose());
 const result=await bridge.sourceStatus(KEY,[]);assert.equal(result.generation,9);assert.equal(seen.length,1);assert.deepEqual(seen[0].sourceIds,[]);
});

test('real memory bridge revoke clears disposable views and uses authoritative route',async t=>{
 const root=fixture(t);fs.mkdirSync(path.join(root,'state'),{recursive:true});fs.writeFileSync(path.join(root,'state/memory-token.txt'),'synthetic');
 const routes=[];const bridge=createMemoryBridge({root,accountScope:A,isAllowed:()=>true,settings:{memory:{enabled:true}},fetchImpl:async(url,options)=>{
  routes.push(new URL(url).pathname);return new Response(JSON.stringify({ok:true,sourceRevoked:true,generation:1,forgotten:0,memoryIds:[]}),{status:200});
 }});t.after(()=>bridge.dispose());
 assert.equal((await bridge.revokeSource(KEY,{subjectId:S,sourceId:H('source'),expectedGeneration:0})).sourceRevoked,true);
 assert.deepEqual(routes,['/v1/revoke-source']);
});
test('never-configured memory stays optional but observed revocation cannot lose authority',async t=>{
 const root=fixture(t);let calls=0;const bridge=createMemoryBridge({root,accountScope:A,isAllowed:()=>true,settings:{memory:{enabled:false}},fetchImpl:async()=>{calls++;throw Error('not expected');}});t.after(()=>bridge.dispose());
 const status=await bridge.sourceStatus(KEY,[]);assert.equal(status.notApplicable,true);assert.equal(calls,0);
 fs.mkdirSync(path.join(root,'state'),{recursive:true});fs.writeFileSync(path.join(root,'state/social-messages.json.revocations.json'),JSON.stringify({version:1,entries:[]}));await assert.rejects(()=>bridge.sourceStatus(KEY,[]));
 const state={profiles:{[KEY]:{sourceRevocationEpoch:1}},mappings:{[KEY]:'old'},key:KEY,invalidate(){},retire(){},persist(){}};
 assert.throws(()=>consumeSourceGeneration(state,status),/UNAVAILABLE/);
});
