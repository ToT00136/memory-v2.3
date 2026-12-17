import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import vm from 'node:vm';
import {spawnPython,PYTHON} from './python-runtime.mjs';
import {executionAuthority} from './growth-producer.mjs';
import {SocialEngine} from '../platform/components/qq-bridge/src/core/social-engine.js';
import {MessageBuffer} from '../platform/components/qq-bridge/src/core/message-buffer.js';
import {memoryObservations} from '../core/memory/SourceEvidence.mjs';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
import {createGrowthEvidence} from '../core/memory/GrowthEvidence.mjs';
import {syncInstructionSlot,retireInstructionSlot,renewInstructionSlot} from '../platform/packages/dsh-social-bridge-plugin/prompt-context.mjs';
import {withExecutionContext} from '../core/memory/ExecutionResult.mjs';
import {bindFileTools} from '../platform/packages/dsh-social-bridge-plugin/file-tools.mjs';
const ROOT=path.resolve(import.meta.dirname,'..'),FIXTURE=path.join(ROOT,'tests/growth_store_fixture.py'),H=s=>crypto.createHash('sha256').update(String(s)).digest('hex'),A='a'.repeat(64),KEY='wechat:private:123',S=H('private\0'+KEY+'\0'+'123');
const native=fs.readFileSync(path.join(ROOT,'platform/packages/dsh-social-bridge-plugin/native-context.mjs'),'utf8');
async function callPython(file,args,input){return new Promise((resolve,reject)=>{let output='',error='';const child=spawnPython(['-B',file,...args],{stdio:['pipe','pipe','pipe'],windowsHide:true});child.stdout.setEncoding('utf8').on('data',x=>output+=x);child.stderr.setEncoding('utf8').on('data',x=>error+=x);child.on('error',reject);child.on('close',()=>{try{resolve(JSON.parse(output));}catch{reject(Error(error||output));}});child.stdin.end(JSON.stringify(input));});}
async function setup(t,{enabled=true,managed=false}={}){
 const base=path.join(ROOT,'runtime/test-data');fs.mkdirSync(base,{recursive:true});const root=fs.mkdtempSync(path.join(base,'growth-node-')),bridges=[];
 t.after(async()=>{for(const b of bridges){await b.drain?.();b.dispose?.();}assert.ok(root.startsWith(base+path.sep));fs.rmSync(root,{recursive:true,force:true});});
 const cfg={memory:{enabled:true,timeoutMs:1000,extractTimeoutMs:1500,minCharsToExtract:8,maxContextChars:1800,growth:{enabled,maxPromptChars:480,maxPromptBytes:1440},arbiter:{enabled:false,timeoutMs:1000},retrieval:{enabled:true,candidateLimit:12,implicitLimit:2,explicitLimit:5,contextLimit:5,evidenceLimit:0,evidenceChars:0,minRerankScore:.05},chats:{[KEY]:true}},wechat:{whitelist:{private:['123'],groups:[]},webReader:{enabled:true}}};
 fs.mkdirSync(path.join(root,'config'),{recursive:true});fs.mkdirSync(path.join(root,'state'),{recursive:true});fs.writeFileSync(path.join(root,'config/wechatagent.json'),'\uFEFF'+JSON.stringify(cfg));fs.writeFileSync(path.join(root,'state/memory-token.txt'),'synthetic-growth-token');fs.mkdirSync(path.join(root,'state/weflow'),{recursive:true});fs.writeFileSync(path.join(root,'state/weflow/active-account.json'),JSON.stringify({id:A}));
 const direct=body=>callPython(FIXTURE,[root],body);assert.equal((await direct({action:'init',managed})).ok,true);const fetchCalls=[];
 const fetchImpl=async(url,options)=>{const route=new URL(url).pathname;fetchCalls.push(route);const result=await direct({action:'http',route,request:JSON.parse(options.body)});return new Response(JSON.stringify(result),{status:200});};
 const hostExecutionAuthority=managed?{attest:async body=>{const registered=await direct({action:'host_register_executor',request:{accountScope:A,chatKey:KEY,logicalId:body.logicalId,executorId:body.execution.executorId}});assert.equal(registered.ok,true);return executionAuthority.attest(body);}}:executionAuthority;
 const make=(options={})=>{const bridge=createMemoryBridge({root,accountScope:A,provider:'synthetic-provider',model:options.model??'synthetic-model',isAllowed:key=>key===KEY,settings:options.cfg??cfg,fetchImpl,extractImpl:options.extractImpl,executionAuthority:hostExecutionAuthority,log:{debug(){},warn(){}}});bridges.push(bridge);return bridge;};
 const seed=async(n=1,supersedes)=>direct({action:'http',route:'/remember',request:{accountScope:A,chatKey:KEY,requestId:'seed-'+n,expectedGeneration:0,items:[{subjectId:S,subject:'用户',kind:'preference',slot:'reply_style',confidence:.9,importance:.7,content:n===1?'用户偏好简洁回复':'用户偏好详细回复',claimText:n===1?'我平时喜欢简洁回复。':'更正，我平时希望详细回复。',sourceIds:[H('source'+n)],...(supersedes?{supersedes}:{})}],sourceRecords:[{subjectId:S,sourceId:H('source'+n),role:'user',text:n===1?'我平时喜欢简洁回复。':'更正，我平时希望详细回复。',observedAt:Date.now()}]}});
 const sourceBuffer=new MessageBuffer(path.join(root,'state/social-messages.json'));
 const obs=(text,n=1)=>{const row=sourceBuffer.append({platform:'wechat',kind:'private',conversation_id:'123',sender_id:'123',self_id:'101',message_id:String(n),text,timestamp:Date.now()/1000});return memoryObservations(KEY,[row],{includeSourceText:true});};
 return {root,cfg,direct,make,seed,obs,sourceBuffer,fetchCalls,bridges};
}
async function prepareFile(fx){
 fx.cfg.wechat.workModes={[KEY]:'assistant'};fx.cfg.wechat.assistant={administrators:['synthetic_admin'],fileTransferChats:{[KEY]:true}};fs.writeFileSync(path.join(fx.root,'config/wechatagent.json'),JSON.stringify(fx.cfg));
 const accountRoot=path.join(fx.root,'synthetic-account'),source=path.join(accountRoot,'msg/file/source.bin'),bytes=Buffer.from('synthetic verified file bytes');fs.mkdirSync(path.dirname(source),{recursive:true});fs.writeFileSync(source,bytes);
 fs.writeFileSync(path.join(fx.root,'state/wechat-io-config.json'),JSON.stringify({reader_base_url:'http://127.0.0.1:19999/',reader_token:'synthetic-reader-only'}));const id=H('file-id');
 fx.transferFixture={status:'ready',id,conversationKey:KEY,senderWxid:'synthetic_admin',name:'source.bin',size:bytes.length,sha256:H(bytes),md5:crypto.createHash('md5').update(bytes).digest('hex'),accountRoot,path:source};
 return {id,bytes};
}
function endOf(text,open){let depth=0,quote='',escaped=false,line=false,block=false;for(let i=open;i<text.length;i++){const c=text[i],n=text[i+1];if(line){if(c==='\n')line=false;continue;}if(block){if(c==='*'&&n==='/'){block=false;i++;}continue;}if(quote){if(escaped){escaped=false;continue;}if(c==='\\'){escaped=true;continue;}if(c===quote)quote='';continue;}if(c==='/'&&n==='/'){line=true;i++;continue;}if(c==='/'&&n==='*'){block=true;i++;continue;}if(['"',"'",'`'].includes(c)){quote=c;continue;}if(c==='{')depth++;if(c==='}'&&--depth===0)return i+1;}throw Error('unclosed hook');}
function hookSource(name='agent/pre-step'){const start=native.indexOf("ctx.on('"+name+"'"),arrow=native.indexOf('=>',start),open=native.indexOf('{',arrow);return native.slice(native.indexOf(',',start)+1,endOf(native,open)).trim();}
function binderSource(){const start=native.indexOf('async function bindConversationTools('),open=native.indexOf('{',start);return native.slice(start,endOf(native,open));}
function host(fx,bridge,{query='你了解我的回复习惯吗？',batch=H('batch-one'),sessionId='session-one',messageOverhead=0,persisted=false}={}){
 const item={batchId:batch,memoryObservations:fx.obs(query,batch),webReaderTurn:{urls:new Set(['https://example.com/']),used:new Map(),calls:0,controller:new AbortController()},fileTurn:{controller:new AbortController()}},pending=new Map([[sessionId,item]]),turns=new Map([[sessionId,{id:'turn-'+batch}]]),tools=new Map();
 const events=persisted?[{seq:1,type:'system/message',data:{role:'system',content:[{type:'text',text:'unchanged role'}]}}]:[],nodes=persisted?[1]:[];
 const session={id:sessionId,header:{cwd:fx.root},surface:{nodes},snapshotEvents:()=>events,append(type,data,options={}){const seq=events.length+1;events.push({seq,type,data});const op=options.surfaceOp;if(op==='append')nodes.push(seq);else if(op?.op==='replace'){const at=nodes.findIndex(n=>n>=op.startSeq);const removed=nodes.filter(n=>n>=op.startSeq&&n<=op.endSeq);for(const n of removed)nodes.splice(nodes.indexOf(n),1);nodes.splice(at<0?nodes.length:at,0,seq);}return {seq,type,data};}},agent={session,ctx:{tools:{register:tool=>{tools.set(tool.name,tool);return ()=>tools.delete(tool.name);}}}};
 const env={keyFor:()=>KEY,profiles:{[KEY]:{workMode:'social'}},pending,turns,memoryBridge:bridge,createUserMessage:data=>({role:'user',...data,...(messageOverhead?{testFixtureEnvelopeMetadata:'x'.repeat(messageOverhead)}:{})}),syncInstructionSlot,retireInstructionSlot,renewInstructionSlot,withExecutionContext,retireSocialToolMetadata(){},reconcilePersona(){},contextState:()=>({initialized:true}),dedupePreviousReply:(_s,m)=>m,refreshSearchToolBaseline(){},syncExtensions:async()=>{},staged:new Set(),log:{warn(){}},webReaderBindings:new Map(),fileBindings:new Map(),modelSearchBindings:new Map(),extensionBindings:new Map(),dshBindings:new Map(),memeBindings:new Map(),memberMemoryBindings:new Map(),extensions:async()=>null,ASSISTANT_ACCESS:Symbol('assistant'),readWorkMode:()=> 'social',root:fx.root,accountReady:()=>true,assistantSenderAllowed:()=>false,fs,ctx:{},memeLibrary:{},memberMemory:{},bindFileTools:(...args)=>{if(fx.transferFixture)args[5]={...args[5],fetchImpl:async()=>{if(fx.transferGate)await fx.transferGate;return new Response(JSON.stringify(fx.transferFixture),{status:200});}};return bindFileTools(...args);},bindDshAccess:()=>({}),bindMemeLibrary:()=>({}),bindMemberMemory:()=>({}),bindModelSearch:()=>({}),
 bindWebReader:()=>()=>{}};
 const context=vm.createContext(env),pre=vm.runInContext('('+hookSource()+')',context),bind=vm.runInContext('('+binderSource()+')',context),request=vm.runInContext('('+hookSource('agent/request')+')',context);
 const input={role:'user',content:[{type:'text',text:query}],source:{kind:'wechat-social-bridge',socialBatchId:batch}};
 return {item,agent,tools,retry:()=>request({agent},async()=>({})),bind:()=>bind(agent,KEY,sessionId),pre:()=>pre({agent},async()=>({kind:'enter',messages:[structuredClone(input)]})),input};
}

test('growth off and no-related growth preserve the previous answer context',async t=>{
 const fx=await setup(t),off=fx.make({cfg:{...fx.cfg,memory:{...fx.cfg.memory,growth:{enabled:false}}}}),on=fx.make();const o=fx.obs('你好，先做当前任务',1),a=await off.recallTurn(KEY,o,H('off')),b=await on.recallTurn(KEY,o,H('on'));assert.equal(a.text,b.text);assert.equal(a.replyBoundary,b.replyBoundary);assert.equal(b.growth.items.length,0);
});

test('actual native pre-step consumes persisted understandings once and bounds the complete serialized message delta',async t=>{
 const fx=await setup(t);assert.equal((await fx.seed()).ok,true);const bridge=fx.make(),h=host(fx,bridge);const first=await h.pre();assert.ok(h.item.memoryRecall.growth.items.length);assert.equal(new Set(h.item.memoryRecall.growth.items.map(x=>x.content)).size,h.item.memoryRecall.growth.items.length);assert.equal(first.messages.filter(m=>m.source?.socialInstructionSlot==='long-term-memory').length,1);assert.equal(first.messages[0].content[0].text,h.input.content[0].text);assert.ok(h.item.memoryRecall.growth.budget.incrementChars<=480);assert.ok(h.item.memoryRecall.growth.budget.incrementBytes<=1440);
 const twice=await h.pre();assert.equal(fx.fetchCalls.filter(x=>x==='/recall').length,1);assert.equal(twice.messages.filter(m=>m.source?.socialInstructionSlot==='long-term-memory').length,1);assert.equal(JSON.stringify(twice.messages).split('可修订的背景认识').length-1,1);
});

test('same-generation correction removes old answer material before the next model step and new sessions use the corrected fact',async t=>{
 const fx=await setup(t),seed=await fx.seed(),bridge=fx.make(),h=host(fx,bridge);await h.pre();assert.ok(h.item.memoryRecall.text.includes('简洁'));const changed=await fx.seed(2,seed.memoryIds[0]);assert.equal(changed.generation,0);const after=await h.pre();assert.equal(JSON.stringify(after.messages).includes('简洁'),false);const next=host(fx,fx.make(),{batch:H('new-session'),sessionId:'session-two'});await next.pre();assert.ok(next.item.memoryRecall.text.includes('详细'));
});

test('source forget invalidates a pending answer and cannot be revived by its old growth references',async t=>{
 const fx=await setup(t),seed=await fx.seed(),bridge=fx.make(),h=host(fx,bridge);await h.pre();await fx.direct({action:'http',route:'/forget',request:{accountScope:A,chatKey:KEY,memoryId:seed.memoryIds[0]}});const after=await h.pre();assert.equal(JSON.stringify(after.messages.filter(m=>m.source?.socialInstructionSlot==='long-term-memory')).includes('简洁'),false);assert.equal(h.item.memoryRecall.growth.items.length,0);
});

test('registered real file receive verifies bytes, forms self/shared evidence and is consumed after restart',async t=>{
 const fx=await setup(t);const {id,bytes}=await prepareFile(fx);
 const bridge=fx.make(),h=host(fx,bridge,{query:'帮我接收本轮文件',batch:H('receive-task')});h.item.fileTurn.sender='synthetic_admin';h.item.fileTurn.files=[{id}];h.item.fileTurn.batchId=h.item.batchId;await h.pre();await h.bind();const receive=h.tools.get('wechat_file_receive');assert.ok(receive);const result=await receive.execute({id},{});assert.equal(result.isError,false);const returned=JSON.parse(result.content);assert.deepEqual(fs.readFileSync(path.join(fx.root,returned.path)),bytes);await bridge.drain();bridge.dispose();
 const next=host(fx,fx.make(),{query:'我们上次一起接收文件的经历是什么？你能接收文件吗？',batch:H('recall-task'),sessionId:'new-session'});await next.pre();assert.ok(next.item.memoryRecall.growth.items.some(x=>x.family==='shared'));assert.ok(next.item.memoryRecall.growth.items.some(x=>x.family==='self'));assert.ok(next.item.memoryRecall.growth.items.every(x=>x.executorIds.length));
 const other=host(fx,fx.make({model:'different-model'}),{query:'你能接收文件吗？',batch:H('other-model'),sessionId:'other-model'});await other.pre();assert.equal(other.item.memoryRecall.growth.items.some(x=>x.predicate.startsWith('capability.')),false);
});

test('response text and unpaired/accepted tool-looking data cannot create execution competence',async t=>{
 const fx=await setup(t),bridge=fx.make();assert.equal((await bridge.observeExecutionResult(KEY,{executionId:H('unpaired'),batchId:H('bad'),turnId:'none',capability:'web_page_text',outcome:'success'})).ignored,true);const h=host(fx,bridge,{query:'我已经完成了所有事情，这是助手自己的台词吗？',batch:H('no-proof')});await h.pre();assert.equal(h.item.memoryRecall.growth.items.some(x=>x.family==='self'),false);
});

test('paired deterministic task control preserves tool result and current request without adding hard rules',async t=>{
 const outcomes=[],frames=[];
 for(const enabled of [false,true]){
  const fx=await setup(t,{enabled}),{id,bytes}=await prepareFile(fx),bridge=fx.make(),h=host(fx,bridge,{query:'接收文件，继续完成当前任务',batch:H('paired-task')});h.item.fileTurn.sender='synthetic_admin';h.item.fileTurn.files=[{id}];h.item.fileTurn.batchId=h.item.batchId;const input=await h.pre();frames.push(input.messages);await h.bind();const result=await h.tools.get('wechat_file_receive').execute({id},{});assert.equal(result.isError,false);const data=JSON.parse(result.content);assert.deepEqual(fs.readFileSync(path.join(fx.root,data.path)),bytes);outcomes.push(data);await bridge.drain();
 }
 assert.deepEqual(outcomes[0],outcomes[1]);assert.deepEqual(JSON.parse(JSON.stringify(frames[0])),JSON.parse(JSON.stringify(frames[1])));
});

test('existing fact extractor and journal-compatible Store commit feed durable growth without using the assistant reply as evidence',async t=>{
 const fx=await setup(t);let extractionCalls=0;const bridge=fx.make({extractImpl:async payload=>{extractionCalls++;const o=payload.observations[0];return {items:[{subjectId:o.subjectId,subject:o.subject,kind:'preference',slot:'reply_style',content:'用户偏好简洁回复',claimText:'我平时喜欢简洁回复。',sourceIds:[o.sourceId],importance:.7,confidence:.9}]};}}),obs=fx.obs('我平时喜欢简洁回复。',99),batch=H('existing-extractor');
 const state=await bridge.recallTurn(KEY,obs,batch);bridge.scheduleExtract(KEY,obs,'助手声称自己无所不能，这不是用户证据。',batch,state);assert.equal(await bridge.drain(),true);assert.equal(extractionCalls,1);
 const next=host(fx,fx.make(),{query:'你了解我的回复习惯吗？',batch:H('after-extraction')});await next.pre();if(!next.item.memoryRecall.growth.items.length)t.diagnostic(JSON.stringify({diagnostics:bridge.diagnostics(),calls:fx.fetchCalls,state:next.item.memoryRecall.growth}));assert.ok(next.item.memoryRecall.growth.items.length);assert.equal(next.item.memoryRecall.text.includes('无所不能'),false);
});

test('logical continuity is consumed by the real answer hook and revoking its grant removes dependent context',async t=>{
 const fx=await setup(t,{managed:true}),{id}=await prepareFile(fx),first=fx.make(),task=host(fx,first,{query:'请接收这个文件',batch:H('inherit-task')});task.item.fileTurn.sender='synthetic_admin';task.item.fileTurn.files=[{id}];task.item.fileTurn.batchId=task.item.batchId;await task.pre();await task.bind();await task.tools.get('wechat_file_receive').execute({id},{});await first.drain();
 const own=host(fx,first,{query:'你能接收文件吗？',batch:H('before-inherit')});await own.pre();const claim=own.item.memoryRecall.growth.items.find(x=>x.family==='self');assert.ok(claim);const target=H('next-logical'),grant=await fx.direct({action:'host_grant',request:{accountScope:A,chatKey:KEY,subjectIds:[S],fromLogicalId:H(A+'\0assistant'),logicalId:target,claimIds:[claim.id]}});assert.equal(grant.ok,true);assert.ok(grant.grantIds.length);
 assert.equal((await fx.direct({action:'host_select',request:{accountScope:A,chatKey:KEY,logicalId:target}})).ok,true);
 const cfg={...fx.cfg,memory:{...fx.cfg.memory,growth:{...fx.cfg.memory.growth,logicalId:target}}},child=fx.make({cfg}),next=host(fx,child,{query:'你能接收文件吗？',batch:H('inherited-answer')});await next.pre();assert.ok(next.item.memoryRecall.growth.items.some(x=>x.family==='self'));assert.deepEqual(next.item.memoryRecall.growth.items.find(x=>x.family==='self').executorIds,claim.executorIds);
 assert.equal((await fx.direct({action:'host_revoke_grant',request:{accountScope:A,chatKey:KEY,grantIds:grant.grantIds}})).ok,true);const after=await next.pre();assert.equal(next.item.memoryRecall.growth.items.length,0);assert.equal(JSON.stringify(after.messages).includes('已核验结果'),false);
});

test('selection budget includes replyBoundary and exact final-envelope overhead; tiny budget leaves the original task intact',async t=>{
 const fx=await setup(t);await fx.seed();const cfg={...fx.cfg,memory:{...fx.cfg.memory,growth:{...fx.cfg.memory.growth,maxPromptChars:0,maxPromptBytes:0}}},bridge=fx.make({cfg}),h=host(fx,bridge,{query:'本轮请详细解释当前问题，不要套以前的简短习惯',batch:H('tiny-budget')});const result=await h.pre();assert.equal(h.item.memoryRecall.growth.items.length,0);assert.equal(result.messages[0].content[0].text,h.input.content[0].text);assert.equal(JSON.stringify(result.messages).includes('可修订的背景认识'),false);
});


test('ambiguous participant attribution does not assign one execution to unrelated members',async t=>{
 const fx=await setup(t),bridge=fx.make();const observations=[...fx.obs('请处理当前任务',1),{...fx.obs('另一个成员的独立发言',2)[0],subjectId:'c'.repeat(64)}];const token=bridge.beginExecution(KEY,{batchId:H('ambiguous'),sessionId:'s',turnId:'t',toolId:'wechat_file_receive',generation:0,observations});assert.equal(token,null);assert.equal((await bridge.observeExecutionResult(KEY,{executionId:H('unattributed'),batchId:H('ambiguous'),turnId:'t',capability:'file_receive',outcome:'success'})).ignored,true);
});


test('an actual registered execution finishing after subject forget cannot let its old worker regrow memory',async t=>{
 const fx=await setup(t),{id}=await prepareFile(fx),bridge=fx.make(),h=host(fx,bridge,{query:'接收本轮文件',batch:H('old-execution')});h.item.fileTurn.sender='synthetic_admin';h.item.fileTurn.files=[{id}];h.item.fileTurn.batchId=h.item.batchId;await h.pre();await h.bind();let release;fx.transferGate=new Promise(done=>release=done);const execution=h.tools.get('wechat_file_receive').execute({id},{});await bridge.drain();
 const forgotten=await fx.direct({action:'http',route:'/forget',request:{accountScope:A,chatKey:KEY,subjectId:S}});assert.equal(forgotten.generation,1);release();assert.equal((await execution).isError,false);await bridge.drain();
 const next=host(fx,fx.make(),{query:'我们上次一起接收文件的经历，你能接收文件吗？',batch:H('after-old-worker')});await next.pre();assert.equal(next.item.memoryRecall.growth.items.length,0);
});


test('a stale derived assessment cannot erase separately revalidated factual context',async t=>{
 const fx=await setup(t);await fx.seed();const bridge=fx.make(),h=host(fx,bridge,{query:'用户偏好简洁回复',batch:H('fact-preservation')});await h.pre();const before=h.item.memoryRecall.growth.baseText,boundary=h.item.memoryRecall.replyBoundary,events=[...new Set(h.item.memoryRecall.growth.items.flatMap(x=>x.evidence.map(e=>e.eventId)))];assert.ok(before.includes('简洁'));await bridge.revokeGrowth(KEY,{subjectIds:[S],eventIds:events});await h.pre();assert.equal(h.item.memoryRecall.growth.items.length,0);assert.equal(h.item.memoryRecall.text,before);assert.equal(h.item.memoryRecall.replyBoundary,boundary);
});

test('an explicit correction in the current turn suppresses old derived preferences before extraction commits',async t=>{
 const fx=await setup(t);await fx.seed();const bridge=fx.make(),h=host(fx,bridge,{query:'更正，我以后希望你详细回复，本轮先认真解释',batch:H('current-correction')});const result=await h.pre();assert.equal(h.item.memoryRecall.growth.items.length,0);assert.equal(JSON.stringify(result.messages).includes('可修订的背景认识'),false);assert.equal(result.messages[0].content[0].text,h.input.content[0].text);
});


test('untrusted direct runtime envelopes and invented sources cannot sign their own execution success',async t=>{
 const fx=await setup(t),db=path.join(fx.root,'state/memory/memory.sqlite3'),runtime=path.join(ROOT,'core/memory/GrowthRuntime.py');
 const forged=await callPython(runtime,['--database',db,'--action','ingest'],{accountScope:A,chatKey:KEY,subjectIds:[S],type:'execution',outcome:'success',verified:true});assert.equal(forged.ok,false);assert.equal(forged.error,'invalid_growth_request');
 const bridge=fx.make();const token=bridge.beginExecution(KEY,{batchId:H('invented'),sessionId:'s',turnId:'t',toolId:'wechat_file_receive',generation:0,observations:[{subjectId:S,sourceId:H('never-observed'),at:Date.now()}]});const result=await bridge.observeExecutionResult(KEY,{executionId:token,batchId:H('invented'),turnId:'t',capability:'file_receive',outcome:'success'});assert.equal(result.ok,false);
 const next=host(fx,fx.make(),{query:'你能接收文件吗？',batch:H('after-forged')});await next.pre();assert.equal(next.item.memoryRecall.growth.items.length,0);
});

test('actual envelope overhead beyond budget drops only optional growth and preserves the current task',async t=>{
 const fx=await setup(t);await fx.seed();const bridge=fx.make(),h=host(fx,bridge,{messageOverhead:900,batch:H('large-envelope')});const result=await h.pre();assert.equal(h.item.memoryRecall.growth.budget.accepted,false);assert.equal(h.item.memoryRecall.growth.budget.incrementChars,0);assert.ok(h.item.memoryRecall.growth.budget.attemptedIncrementChars>480);assert.equal(h.item.memoryRecall.growth.items.length,0);assert.equal(result.messages[0].content[0].text,h.input.content[0].text);assert.equal(JSON.stringify(result.messages).includes('可修订的背景认识'),false);
});


test('persisted native surface keeps one active memory slot through tool steps, request retries and revocation',async t=>{
 const fx=await setup(t),seed=await fx.seed(),bridge=fx.make(),h=host(fx,bridge,{persisted:true,batch:H('persisted-surface')});await h.pre();await h.pre();await h.retry();
 const active=()=>{const set=new Set(h.agent.session.surface.nodes);return h.agent.session.snapshotEvents().filter(e=>set.has(e.seq));};
 assert.equal(active().filter(e=>e.data.source?.socialInstructionSlot==='long-term-memory').length,1);assert.equal(JSON.stringify(active()).split('可修订的背景认识').length-1,1);assert.equal(fx.fetchCalls.filter(x=>x==='/recall').length,1);
 await fx.direct({action:'http',route:'/forget',request:{accountScope:A,chatKey:KEY,memoryId:seed.memoryIds[0]}});await h.retry();assert.equal(JSON.stringify(active()).includes('简洁'),false);assert.equal(JSON.stringify(active()).includes('可修订的背景认识'),false);assert.equal(active().filter(e=>e.data.source?.socialInstructionSlot==='long-term-memory').length,1);
});


test('growth source readers use bounded buffer replacement compatibility without enabling receipt capture',async t=>{
 if(process.platform!=='win32'){t.diagnostic('Windows source sharing path only');return;}
 const fx=await setup(t),engine=new SocialEngine({buffer:fx.sourceBuffer,receiptCorrelation:{enabled:false,root:fx.root},decide:async()=>{throw Error('no model calls');},send:async()=>{throw Error('no sends');}});t.after(async()=>{engine.stop();await engine.receiptCorrelation.disable();});assert.equal(engine.receiptCorrelation.enabled,false);assert.equal(fx.sourceBuffer.receiptReadGuard(),true);const rename=fs.renameSync;let denied=0;
 try{fs.renameSync=(from,to,...args)=>{if(to===fx.sourceBuffer.file&&denied++===0)throw Object.assign(Error('source reader sharing conflict'),{code:'EPERM'});return rename(from,to,...args);};fx.obs('新的真实入站夹具消息',909);}
 finally{fs.renameSync=rename;}
 assert.equal(denied,2);assert.equal(engine.receiptCorrelation.enabled,false);fx.cfg.memory.growth.enabled=false;fs.writeFileSync(path.join(fx.root,'config/wechatagent.json'),JSON.stringify(fx.cfg));assert.equal(fx.sourceBuffer.receiptReadGuard(),false);
});


test('revoking a source link cannot leave its old evidence or growth summary in an active answer',async t=>{
 const fx=await setup(t),seed=await fx.seed(),bridge=fx.make(),h=host(fx,bridge,{query:'用户偏好简洁回复',batch:H('source-link-revoke')});await h.pre();assert.ok(h.item.memoryRecall.text.includes('简洁'));
 await fx.direct({action:'erase_source_links',request:{accountScope:A,chatKey:KEY,subjectId:S,memoryId:seed.memoryIds[0]}});const after=await h.pre();assert.equal(JSON.stringify(after.messages.filter(m=>m.source?.socialInstructionSlot==='long-term-memory')).includes('简洁'),false);assert.equal(h.item.memoryRecall.growth.items.length,0);
});


test('raw evidence loss is not silently downgraded to a legacy fact in a pending answer',async t=>{
 const fx=await setup(t);await fx.seed();const bridge=fx.make(),h=host(fx,bridge,{query:'用户偏好简洁回复',batch:H('evidence-only-revoke')});await h.pre();assert.ok(h.item.memoryRecall.growth.baseText.includes('简洁'));
 await fx.direct({action:'erase_source_records',request:{accountScope:A,chatKey:KEY,subjectId:S}});const after=await h.pre();assert.equal(JSON.stringify(after.messages.filter(m=>m.source?.socialInstructionSlot==='long-term-memory')).includes('简洁'),false);assert.equal(h.item.memoryRecall.growth.items.length,0);assert.equal(after.messages[0].content[0].text,h.input.content[0].text);
});

test('the canonical local validation path preserves explicitly requested superseded history',async t=>{
 const fx=await setup(t),seed=await fx.seed();await fx.seed(2,seed.memoryIds[0]);const client=createGrowthEvidence({python:PYTHON,root:fx.root,accountScope:A,provider:'synthetic-provider',model:'synthetic-model',enabled:()=>true,allowed:()=>true});fx.bridges.push({drain:()=>client.drain(),dispose:()=>client.dispose()});const checked=await client.validateFacts(KEY,{subjectIds:[S],memoryIds:seed.memoryIds,expectedGeneration:0,includeSuperseded:true});assert.equal(checked.ok,true,JSON.stringify(checked));assert.equal(checked.items[0].status,'superseded');const row=checked.items[0],base='明确请求的历史背景：'+row.content;
 const state={generation:0,subjectIds:[S],contextItemIds:[row.id],items:[],evidence:[],replyBoundary:'原有历史答复边界',plan:{includeSuperseded:true},text:base,growth:{baseText:base,query:'以前的说法',items:[],revision:null,factVersions:[{id:row.id,status:row.status,hasEvidence:row.hasEvidence,signature:H(JSON.stringify([row.content,row.kind,row.slot??null,row.status,row.claimState??'current']))}]}};await fx.make().revalidateGrowth(KEY,state);assert.equal(state.text,base);assert.equal(state.replyBoundary,'原有历史答复边界');
});


test('ordinary recent-buffer eviction does not erase verified typed experience, while explicit subject forget still revokes it',async t=>{
 const fx=await setup(t),{id}=await prepareFile(fx),bridge=fx.make(),task=host(fx,bridge,{query:'接收本轮文件',batch:H('durable-typed-task')});task.item.fileTurn.sender='synthetic_admin';task.item.fileTurn.files=[{id}];task.item.fileTurn.batchId=task.item.batchId;await task.pre();await task.bind();await task.tools.get('wechat_file_receive').execute({id},{});await bridge.drain();
 fs.writeFileSync(path.join(fx.root,'state/social-messages.json'),JSON.stringify({version:1,chats:{[KEY]:[]}}));const next=host(fx,fx.make(),{query:'我们上次一起接收文件的经历，你能接收文件吗？',batch:H('after-buffer-eviction')});await next.pre();assert.ok(next.item.memoryRecall.growth.items.some(x=>x.family==='shared'));assert.ok(next.item.memoryRecall.growth.items.some(x=>x.family==='self'));
 await fx.direct({action:'http',route:'/forget',request:{accountScope:A,chatKey:KEY,subjectId:S}});await next.pre();assert.equal(next.item.memoryRecall.growth.items.length,0);
});


test('repair: a current explicit detailed task does not receive an opposing old brief-style understanding',async t=>{
 const fx=await setup(t);await fx.seed();const bridge=fx.make(),h=host(fx,bridge,{query:'请详细展开这段代码，并给出完整推导步骤',batch:H('opposing-style')});const result=await h.pre();assert.equal(h.item.memoryRecall.growth.items.some(x=>x.content.includes('简洁')),false);assert.equal(result.messages[0].content[0].text,h.input.content[0].text);
});


test('repair: trusted source uncertainty cannot leak back through the ordinary fact context',async t=>{
 const fx=await setup(t);await fx.direct({action:'http',route:'/remember',request:{accountScope:A,chatKey:KEY,requestId:'uncertain-source',expectedGeneration:0,items:[{subjectId:S,subject:'用户',kind:'preference',slot:'diet_preference',content:'用户喜欢柠檬',claimText:'我可能喜欢柠檬。',sourceIds:[H('uncertain-lemon')],importance:.8,confidence:.99}],sourceRecords:[{subjectId:S,sourceId:H('uncertain-lemon'),text:'我可能喜欢柠檬。',observedAt:Date.now()}]}});const h=host(fx,fx.make(),{query:'用户喜欢柠檬',batch:H('uncertain-consumption')});await h.pre();assert.equal(h.item.memoryRecall.text.includes('用户喜欢柠檬'),false);assert.equal(h.item.memoryRecall.growth.items.length,0);assert.equal(h.input.content[0].text,'用户喜欢柠檬');
});

test('repair: current brief request omits an old detailed style, while ordinary tasks keep compatible references',async t=>{
 const fx=await setup(t);await fx.seed(2);const brief=host(fx,fx.make(),{query:'请只给一句话结论',batch:H('brief-current')});await brief.pre();assert.equal(brief.item.memoryRecall.growth.items.some(x=>x.content.includes('详细')),false);
 const ordinary=host(fx,fx.make(),{query:'帮我列三个可行选项',batch:H('ordinary-no-extra-constraint')});const result=await ordinary.pre();assert.ok(ordinary.item.memoryRecall.growth.items.some(x=>x.predicate==='style.adaptation'));assert.equal(result.messages[0].content[0].text,ordinary.input.content[0].text);
});


test('repair: continuity fallback cannot restore a style conflicting with the current request',async t=>{
 const fx=await setup(t);await fx.seed();let previous,recalls=0;
 const fetchImpl=async(url,options)=>{const route=new URL(url).pathname,result=await fx.direct({action:'http',route,request:JSON.parse(options.body)});if(route==='/recall'){recalls++;if(recalls===1)previous=result.items;else {result.items=[];result.continuityItems=previous;}}return new Response(JSON.stringify(result),{status:200});};
 const bridge=createMemoryBridge({root:fx.root,accountScope:A,provider:'synthetic-provider',model:'synthetic-model',isAllowed:key=>key===KEY,settings:fx.cfg,fetchImpl,log:{debug(){}}});fx.bridges.push(bridge);
 const first=await bridge.recallTurn(KEY,fx.obs('用户偏好简洁回复',501),H('prior-supported'));assert.ok(first.text.includes('简洁'));
 const next=await bridge.recallTurn(KEY,fx.obs('请详细展开当前代码',502),H('current-detail'));assert.equal(next.text.includes('简洁'),false);assert.equal(recalls,2);
});

test('repair: ordinary sourced event facts remain available without creating a derived personality claim',async t=>{
 const fx=await setup(t);await fx.direct({action:'http',route:'/remember',request:{accountScope:A,chatKey:KEY,requestId:'ordinary-event',expectedGeneration:0,items:[{subjectId:S,subject:'用户',kind:'fact',slot:'project_meeting',content:'用户周五开项目会',claimText:'周五开项目会。',sourceIds:[H('ordinary-event')],importance:.8,confidence:.95}],sourceRecords:[{subjectId:S,sourceId:H('ordinary-event'),text:'周五开项目会。',observedAt:Date.now()}]}});
 const state=await fx.make().recallTurn(KEY,fx.obs('用户周五开项目会',601),H('ordinary-event-recall'));assert.ok(state.text.includes('用户周五开项目会'));assert.equal(state.growth.items.length,0);
});


test('r3: guessed and whether-unknown sources cannot reappear as certain ordinary or growth context',async t=>{
 for(const [n,source] of ['我猜我平时喜欢柠檬。','我不清楚是否喜欢柠檬。'].entries()){
  const fx=await setup(t),id=H('r3-uncertain-'+n);await fx.direct({action:'http',route:'/remember',request:{accountScope:A,chatKey:KEY,requestId:'r3-uncertain-'+n,expectedGeneration:0,items:[{subjectId:S,subject:'用户',kind:'preference',slot:'diet_preference',content:'用户喜欢柠檬',claimText:source,sourceIds:[id],importance:.8,confidence:.99}],sourceRecords:[{subjectId:S,sourceId:id,text:source,observedAt:Date.now()}]}});
  const h=host(fx,fx.make(),{query:'用户喜欢柠檬',batch:H('r3-uncertain-answer-'+n)});const result=await h.pre();assert.equal(h.item.memoryRecall.text.includes('用户喜欢柠檬'),false);assert.equal(h.item.memoryRecall.growth.items.length,0);assert.equal(result.messages[0].content[0].text,h.input.content[0].text);
 }
});

test('r3: long-form and pointwise requests omit opposing old brief facts and growth before the native answer',async t=>{
 const fx=await setup(t);await fx.seed();const bridge=fx.make();
 for(const [n,query] of ['请长篇论述当前方案','请逐点说明每一个理由'].entries()){
  const h=host(fx,bridge,{query,batch:H('r3-detail-'+n),sessionId:'r3-detail-'+n});const result=await h.pre();assert.equal(h.item.memoryRecall.growth.items.some(x=>x.content.includes('简洁')),false);assert.equal(h.item.memoryRecall.growth.baseText.includes('简洁'),false);assert.equal(result.messages[0].content[0].text,h.input.content[0].text);
 }
 const ordinary=host(fx,bridge,{query:'帮我列三个可行选项',batch:H('r3-normal'),sessionId:'r3-normal'});await ordinary.pre();assert.ok(ordinary.item.memoryRecall.growth.items.some(x=>x.predicate==='style.adaptation'));
});

test('r3: negative long-form requests and lexical mentions retain a compatible brief preference',async t=>{
 const fx=await setup(t);await fx.seed();
 for(const [n,query] of ['不要长篇论述，给出结论','不必逐点说明，简洁即可','解释“长篇论述”这个词是什么意思','帮我推荐一部长篇小说'].entries()){
  const h=host(fx,fx.make(),{query,batch:H('r3-no-conflict-'+n),sessionId:'r3-no-conflict-'+n});const result=await h.pre();assert.ok(h.item.memoryRecall.growth.items.some(x=>x.content==='用户偏好简洁回复'&&['context_supported','adopted'].includes(x.state)&&x.evidence?.length>0),'query='+query+' writePolicy='+h.item.memoryRecall.writePolicy?.reason+' base='+h.item.memoryRecall.growth.baseText+' budget='+JSON.stringify(h.item.memoryRecall.growth.budget)+' boundaryChars='+h.item.memoryRecall.replyBoundary.length+' items='+JSON.stringify(h.item.memoryRecall.growth.items));assert.equal(result.messages[0].content[0].text,h.input.content[0].text);
 }
});
