// Actual memory bridge with a RAM-only transport: no filesystem writes or sockets.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import vm from 'node:vm';
import {spawnPython} from './python-runtime.mjs';
import {createInterface} from 'node:readline';
import {syncInstructionSlot,retireInstructionSlot,renewInstructionSlot,dedupePreviousReply} from '../platform/packages/dsh-social-bridge-plugin/prompt-context.mjs';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
import {physicalScopeBinding} from '../core/memory/ResidentBinding.mjs';
const H=x=>crypto.createHash('sha256').update(typeof x==='string'?x:JSON.stringify(x)).digest('hex');
const A='a'.repeat(64),S='b'.repeat(64),KEY='wechat:private:123';
const row=text=>({id:'ram-fact',subjectId:S,subject:'用户',kind:'preference',slot:'study_language',topicKey:'study_language',status:'current',claimState:'current',hasEvidence:true,archived:false,content:text});
// Injected authority responses test bridge consumption, not Store revision
// derivation. A synthetic revision is intentionally reused in the legacy
// Rust/Go/Python/Java rendering cases; that is NOT valid real R2 evolution.
// Real Store identity/content changes are covered by managed-binding-memory.
const binding=(namespace=A)=>({version:2,needKey:'study_language',managed:false,physicalScopeBinding:physicalScopeBinding(A,KEY,[S],'study_language'),identityBinding:H(['injected-authority-identity',namespace]),storeEpoch:'1'.repeat(64),revision:H('injected-authority-admission')});
const reply=(text,bound=true)=>({ok:true,generation:7,items:[row(text)],...(bound?{readIdentity:binding().identityBinding,residentBindings:{study_language:binding()}}:{}),plan:{action:'recall',intent:'profile',includeSuperseded:false,expandEvidence:false}});
const observation=n=>[{subjectId:S,sourceId:H('turn-'+n),subject:'用户',text:'我现在学什么语言？',sourceText:'我现在学什么语言？',at:Date.now()}];
function coverage(request,namespace=A){const admission=binding(namespace);return {...reply('用户现在在学Go'),budgetExhausted:false,coverage:{version:1,basis:'authoritative_slot_snapshot',sourceContract:'literal_profile_v3',snapshotOnly:true,proofScope:'bounded_literal_active_records',needKey:request.needKey,scopeBinding:H(['resident_profile_v1',namespace,KEY,[S],request.needKey]),physicalScopeBinding:admission.physicalScopeBinding,identityBinding:admission.identityBinding,admission,storeEpoch:admission.storeEpoch,revision:admission.revision,complete:true,cardinality:1,truncated:false}};}
function fixture(t,{validate,isAllowed=()=>true,recallText=()=>'用户现在在学Rust',bound=true,recallResponse}={}){
 const root=path.resolve(import.meta.dirname,'..','__ram_only_no_files'),token=path.join(root,'state','memory-token.txt');const original=fs.promises.readFile;
 fs.promises.readFile=async file=>{assert.equal(String(file),token,'only the synthetic transport credential is requested');return 'SYNTHETIC_RAM_ONLY';};
 const calls=[],config={memory:{enabled:true,chats:{[KEY]:true},timeoutMs:500,emotion:{enabled:false},growth:{enabled:false},journal:{enabled:false},arbiter:{enabled:false,timeoutMs:500},retrieval:{enabled:true,candidateLimit:12,implicitLimit:2,explicitLimit:5,contextLimit:5,evidenceLimit:0,evidenceChars:0,minRerankScore:.05}},wechat:{whitelist:{private:['123'],groups:[]}}};
 const bridge=createMemoryBridge({root,accountScope:A,config,isAllowed,residency:{enabled:true,validate},log:{debug(){}},fetchImpl:async(url,options)=>{const route=new URL(url).pathname;calls.push(route);if(route==='/recall')return new Response(JSON.stringify(recallResponse?recallResponse():reply(recallText(),bound)));if(route==='/v1/source-status')return new Response(JSON.stringify({ok:true,generation:7,revokedSourceIds:[]}));if(route==='/v1/revoke-source')return new Response(JSON.stringify({ok:true,sourceRevoked:true,generation:8}));throw Error('Unexpected RAM route '+route);}});
 const admitted=new Map();t.after(()=>{bridge.dispose();fs.promises.readFile=original;});return {bridge,calls,ask:n=>{const observations=observation(n);admitted.set(n,observations);return bridge.recallTurn(KEY,observations,'ram-'+n);},context:n=>({observations:admitted.get(n),batchId:'ram-'+n,workMode:'social'})};
}
function bounded(promise,label,ms=2000){let timer;return Promise.race([promise,new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error(label+' timed out after '+ms+'ms')),ms);})]).finally(()=>clearTimeout(timer));}
function deferred(){let resolve;const promise=bounded(new Promise(r=>resolve=r),'validator gate');promise.catch(()=>{});return {promise,resolve};}
test('joint coverage uses a fresh authoritative body through the ordinary rendering path',async t=>{
 const f=fixture(t,{validate:async request=>coverage(request)});const cold=await f.ask(1);assert.match(cold.text,/Rust/);const hot=await f.ask(2);assert.equal(hot.residency.hit,true);assert.match(hot.text,/Go/);assert.doesNotMatch(hot.text,/Rust/);assert.equal(f.calls.filter(x=>x==='/recall').length,1);
});
test('joint managed namespace mismatch safely falls back rather than trusting physical scope',async t=>{
 const f=fixture(t,{validate:async request=>coverage(request,H('host-resolved-namespace'))});await f.ask(1);const next=await f.ask(2);assert.equal(next.residency.hit,false);assert.equal(next.residency.reason,'validation_rejected');assert.equal(f.calls.filter(x=>x==='/recall').length,2);
});
test('joint revoke while coverage is awaited blocks the hot return and does not report a hit',async t=>{
 const entered=deferred(),finished=deferred();const f=fixture(t,{validate:async request=>{entered.resolve(request);return finished.promise;}});await f.ask(1);const pending=f.ask(2);const request=await entered.promise;
 await f.bridge.revokeSource(KEY,{subjectId:S,sourceId:H('turn-2'),expectedGeneration:7});finished.resolve(coverage(request));const next=await pending;assert.equal(next.text,'');assert.equal(next.residency.hit,false);assert.equal(next.residency.reason,'source_changed');assert.equal(f.calls.filter(x=>x==='/recall').length,1);
});
test('joint host applicability denial precedes hot return and fallback reads',async t=>{
 const entered=deferred(),finished=deferred();let applicable=true;const f=fixture(t,{isAllowed:()=>applicable,validate:async request=>{entered.resolve(request);return finished.promise;}});await f.ask(1);const pending=f.ask(2);const request=await entered.promise;applicable=false;finished.resolve(coverage(request));const next=await pending;assert.equal(next.text,'');assert.equal(next.residency.hit,false);assert.equal(f.calls.filter(x=>x==='/recall').length,1);
});


test('joint source contract rejects legacy or mixed completeness declarations',async t=>{
 const cases=[['missing-contract',c=>delete c.sourceContract],['wrong-contract',c=>c.sourceContract='literal_profile_v2'],['missing-snapshot',c=>delete c.snapshotOnly],['not-snapshot',c=>c.snapshotOnly=false],['missing-scope',c=>delete c.proofScope],['unbounded-scope',c=>c.proofScope='universal_semantic_completeness']];
 for(const [name,change] of cases)await t.test(name,async child=>{
  const f=fixture(child,{validate:async request=>{const result=coverage(request);change(result.coverage);return result;}});await f.ask(1);const next=await f.ask(2);assert.equal(next.residency.hit,false);assert.equal(next.residency.reason,'validation_rejected');assert.equal(f.calls.filter(x=>x==='/recall').length,2);
 });
});
test('joint empty canonical slot proof never authorizes a semantic negative hot answer',async t=>{
 const f=fixture(t,{validate:async request=>{const result=coverage(request);result.items=[];result.coverage.cardinality=0;result.coverage.revision=null;return result;}});await f.ask(1);const next=await f.ask(2);assert.equal(next.residency.hit,false);assert.equal(f.calls.filter(x=>x==='/recall').length,2);assert.match(next.text,/Rust/);
});


test('joint unknown recent-change wording falls back without discarding ordinary data',async t=>{
 let canonical='用户现在在学Rust';const f=fixture(t,{recallText:()=>canonical,validate:async request=>{canonical='我最近改学 Go 了。';const result=coverage(request);result.items=[];result.coverage.complete=false;result.coverage.revision=null;result.coverage.reason='unclassified_profile';return result;}});
 await f.ask(1);const next=await f.ask(2);assert.equal(next.residency.hit,false);assert.equal(f.calls.filter(x=>x==='/recall').length,2);assert.match(next.text,/最近改学 Go 了/);
});


test('joint next tool injection retires the old snapshot and reuses the ordinary fresh rendering path',async t=>{
 let language='Go',validations=0;const f=fixture(t,{validate:async request=>{validations++;const result=coverage(request);result.items=[row('用户现在在学'+language)];result.coverage.revision=H(language);return result;}});
 await f.ask(1);const first=await f.ask(2);assert.match(first.text,/Go/);language='Python';const pending=f.bridge.revalidateResident(KEY,first,f.context(2));assert.equal(first.text,'');const second=await pending;assert.match(second.text,/Python/);assert.doesNotMatch(second.text,/Go/);
 language='Java';const third=await f.bridge.revalidateResident(KEY,second,f.context(2));assert.equal(second.text,'');assert.match(third.text,/Java/);assert.equal(validations,3);assert.equal(f.calls.filter(x=>x==='/recall').length,1);
});
test('joint repeated injection after revocation clears a retained view without another read',async t=>{
 let validations=0;const f=fixture(t,{validate:async request=>{validations++;return coverage(request);}});await f.ask(1);const hot=await f.ask(2);await f.bridge.revokeSource(KEY,{subjectId:S,sourceId:H('turn-2'),expectedGeneration:7});const next=await f.bridge.revalidateResident(KEY,hot,f.context(2));assert.equal(next.text,'');assert.equal(hot.text,'');assert.equal(next.residency.hit,false);assert.equal(validations,1);assert.equal(f.calls.filter(x=>x==='/recall').length,1);
});
test('joint revalidation refuses cloned snapshots and changed batch context',async t=>{
 let validations=0;const f=fixture(t,{validate:async request=>{validations++;return coverage(request);}});await f.ask(1);const hot=await f.ask(2);const clone=JSON.parse(JSON.stringify(hot));const unknown=await f.bridge.revalidateResident(KEY,clone,f.context(2));assert.equal(unknown.text,'');assert.equal(unknown.residency.reason,'unknown_resident_snapshot');
 const changed=await f.bridge.revalidateResident(KEY,hot,{...f.context(2),batchId:'different-batch'});assert.equal(changed.text,'');assert.equal(validations,1);
});
test('joint revocation during a later injection cannot revive the consumed snapshot',async t=>{
 const entered=deferred(),finished=deferred();let validations=0;const f=fixture(t,{validate:async request=>{if(++validations===1)return coverage(request);entered.resolve(request);return finished.promise;}});await f.ask(1);const hot=await f.ask(2);const pending=f.bridge.revalidateResident(KEY,hot,f.context(2));assert.equal(hot.text,'');const request=await entered.promise;await f.bridge.revokeSource(KEY,{subjectId:S,sourceId:H('turn-2'),expectedGeneration:7});finished.resolve(coverage(request));const next=await pending;assert.equal(next.text,'');assert.equal(next.residency.hit,false);assert.equal(f.calls.filter(x=>x==='/recall').length,1);
});
test('joint native hooks renew only resident consumption and never inject or enable a validator',()=>{
 const source=fs.readFileSync(path.resolve(import.meta.dirname,'../platform/packages/dsh-social-bridge-plugin/native-context.mjs'),'utf8');const pre=source.slice(source.indexOf("ctx.on('agent/pre-step'"),source.indexOf("ctx.on('agent/request'"));const request=source.slice(source.indexOf("ctx.on('agent/request'"));assert.match(pre,/residentReuse/);assert.match(pre,/await memoryBridge\.revalidateResident/);assert.match(request,/await memoryBridge\.revalidateResident/);assert.doesNotMatch(source,/residency:\s*\{\s*enabled:\s*true/);
});


test('joint unparsed refresh uses ordinary fallback but does not turn that snapshot into a lease',async t=>{
 let unknown=false,canonical='用户现在在学Rust',validations=0;const f=fixture(t,{recallText:()=>canonical,validate:async request=>{validations++;const result=coverage(request);if(unknown){result.items=[];result.coverage.complete=false;result.coverage.revision=null;}return result;}});
 await f.ask(1);const hot=await f.ask(2);unknown=true;canonical='我最近改学 Go 了。';const first=await f.bridge.revalidateResident(KEY,hot,f.context(2));assert.equal(first.residency.hit,false);assert.equal(first.residency.needsFreshRead,true);assert.match(first.text,/最近改学 Go 了/);
 const second=await f.bridge.revalidateResident(KEY,first,f.context(2));assert.equal(first.text,'');assert.match(second.text,/最近改学 Go 了/);assert.equal(validations,3);assert.equal(f.calls.filter(x=>x==='/recall').length,3);
});


// Run the actual registered native callback body, not a test copy of its logic.
function nativeHook(name,globals){
 const text=fs.readFileSync(path.resolve(import.meta.dirname,'../platform/packages/dsh-social-bridge-plugin/native-context.mjs'),'utf8');const start=text.indexOf("ctx.on('"+name+"'"),arrow=text.indexOf('=>',start),open=text.indexOf('{',arrow);let depth=0,quote='',escaped=false,line=false,block=false,end=-1;
 for(let i=open;i<text.length;i++){const c=text[i],n=text[i+1];if(line){if(c==='\n')line=false;continue;}if(block){if(c==='*'&&n==='/'){block=false;i++;}continue;}if(quote){if(escaped){escaped=false;continue;}if(c==='\\'){escaped=true;continue;}if(c===quote)quote='';continue;}if(c==='/'&&n==='/'){line=true;i++;continue;}if(c==='/'&&n==='*'){block=true;i++;continue;}if(['"',"'",'`'].includes(c)){quote=c;continue;}if(c==='{')depth++;if(c==='}'&&--depth===0){end=i+1;break;}}
 assert.ok(start>=0&&end>open);return vm.runInNewContext('('+text.slice(text.indexOf(',',start)+1,end).trim()+')',globals);
}
function ramSession(headed){
 const events=[],nodes=[];const session={id:'native-ram-session',surface:{nodes},snapshotEvents:()=>events,append(type,data,options={}){const seq=events.length+1,event={seq,type,data};events.push(event);const op=options.surfaceOp;if(op==='append')nodes.push(seq);else if(op?.op==='replace'){const at=nodes.findIndex(n=>n>=op.startSeq&&n<=op.endSeq);const next=nodes.filter(n=>!(n>=op.startSeq&&n<=op.endSeq));nodes.splice(0,nodes.length,...next);nodes.splice(at<0?nodes.length:at,0,seq);}return event;}};
 if(headed)session.append('system/message',{content:[{type:'text',text:'unchanged persona'}]},{surfaceOp:'append'});return session;
}
const makeMessage=data=>({role:'user',...data});
const memoryMessages=messages=>messages.filter(m=>m.source?.socialInstructionSlot==='long-term-memory').flatMap(m=>m.content??[]).map(b=>b.text??'');
const surfaceMemory=session=>memoryMessages(session.snapshotEvents().filter(e=>session.surface.nodes.includes(e.seq)).map(e=>e.data));
function nativeHarness(f,state,headed,admissions){
 let currentMessages;
 const session=ramSession(headed),item={memoryRecallDone:true,memoryRecall:state,memoryObservations:f.context(2)?.observations??f.context(1).observations,batchId:f.context(2)?.observations?'ram-2':'ram-1'},pending=new Map([[session.id,item]]),profiles={[KEY]:{workMode:'social',sourceRevocationEpoch:0,digest:'unchanged',instructionsDigest:'unchanged'}};
 // Seed both supported native carriers using the real slot implementation.
 syncInstructionSlot(session,makeMessage,'long-term-memory',state.text,admissions);
 if(headed)syncInstructionSlot(ramSession(false),makeMessage,'long-term-memory',state.text,admissions);
 if(state.residency?.hit===true||state.residency?.needsFreshRead===true)item.residentAdmissionRef=new WeakRef(admissions);
 const globals={profiles,pending,keyFor:()=>KEY,memoryBridge:f.bridge,createUserMessage:makeMessage,syncInstructionSlot,retireInstructionSlot,renewInstructionSlot,dedupePreviousReply,retireSocialToolMetadata(){},reconcilePersona(){},contextState:()=>({initialized:true}),refreshSearchToolBaseline(){},syncExtensions:async(_agent,_key,messages)=>{if(Array.isArray(messages))currentMessages=messages;},staged:new Set(),taskFault:(code,status)=>Object.assign(Error(code),{code,status}),log:{warn(){}},initialization(){throw Error('unexpected persona initialization');}};
 const agent={session,ctx:{}},pre=nativeHook('agent/pre-step',globals),request=nativeHook('agent/request',globals);
 return {session,item,currentMessages:()=>currentMessages??item.residentAdmissionRef?.deref()??[],pre:messages=>bounded(pre({agent},async()=>({kind:'enter',messages})),'native pre-step'),request:()=>bounded(request({agent},async()=>({maxTokens:100})),'native request')};
}
test('joint real native slots clear hot-to-fallback strings before a later renewal failure',async t=>{
 for(const headed of [true,false])for(const phase of ['step','request'])await t.test((headed?'surface':'admission')+'-'+phase,async child=>{
  // Unlike legacy rendering cases, cold and hot seed bodies are identical.
  let unknown=false,canonical='用户现在在学Go';const f=fixture(child,{recallText:()=>canonical,validate:async request=>{const result=coverage(request);if(unknown){result.items=[];result.coverage.complete=false;result.coverage.revision=null;}return result;}});
  await f.ask(1);const hot=await f.ask(2);const direct=makeMessage({content:[{type:'text',text:'我现在学什么语言？'}],source:{kind:'wechat-social-bridge',socialBatchId:'ram-2'}}),initial=[direct];const h=nativeHarness(f,hot,headed,initial);
  unknown=true;canonical='我最近改学 Go 了。';const first=await h.pre(initial);assert.equal(h.item.memoryRecall.residency.hit,false);assert.equal(h.item.memoryRecall.residency.needsFreshRead,true);assert.ok([...surfaceMemory(h.session),...memoryMessages(first.messages)].some(x=>x.includes('最近改学 Go 了')));
  f.bridge.revalidateResident=async()=>{throw Error('synthetic renewal failed before state cleanup');};let second;
  if(phase==='step')second=await h.pre(first.messages.map(message=>structuredClone(message)));else await h.request();
  assert.equal(h.item.memoryRecall,null);assert.equal([...surfaceMemory(h.session),...memoryMessages(first.messages),...memoryMessages(second?.messages??[])].some(x=>x.includes('最近改学 Go 了')||x.includes('用户现在在学Go')),false);
  const user=(second?.messages??first.messages).find(m=>m.source?.socialBatchId==='ram-2');assert.equal(user.content[0].text,'我现在学什么语言？');
 });
});
test('joint native nonresident memory is unchanged and does not call the validator',async t=>{
 let validations=0;const f=fixture(t,{bound:false,validate:async request=>{validations++;return coverage(request);}});const ordinary=await f.ask(1);assert.equal(ordinary.residency.hit,false);const text=ordinary.text,admissions=[makeMessage({content:[{type:'text',text:'我现在学什么语言？'}],source:{kind:'wechat-social-bridge',socialBatchId:'ram-1'}})],h=nativeHarness(f,ordinary,true,admissions),count=h.session.snapshotEvents().length;
 const result=await h.pre(admissions);assert.equal(h.item.memoryRecall,ordinary);assert.equal(h.item.memoryRecall.text,text);assert.equal(h.session.snapshotEvents().length,count);assert.equal(validations,0);assert.ok(surfaceMemory(h.session).includes(text));assert.ok(memoryMessages(result.messages).includes(text));
});

test('joint native callbacks consume a matching double-bound snapshot',async t=>{
 for(const headed of [true,false])await t.test(headed?'surface':'admission',async child=>{
  let validations=0;const f=fixture(child,{recallText:()=>'用户现在在学Go',validate:async request=>{validations++;return coverage(request);}});
  const cold=await f.ask(1),hot=await f.ask(2);assert.equal(cold.residency.needsFreshRead,true);assert.equal(hot.residency.hit,true);assert.equal(cold.text,hot.text);
  const messages=[makeMessage({content:[{type:'text',text:'我现在学什么语言？'}],source:{kind:'wechat-social-bridge',socialBatchId:'ram-2'}})],h=nativeHarness(f,hot,headed,messages);
  const next=await h.pre(messages);assert.equal(h.item.memoryRecall.residency.hit,true);assert.equal(validations,2);assert.match(h.item.memoryRecall.text,/Go/);
  await h.request();assert.equal(h.item.memoryRecall.residency.hit,true);assert.equal(validations,3);assert.equal(f.calls.filter(x=>x==='/recall').length,1);
  assert.ok([...surfaceMemory(h.session),...memoryMessages(next.messages)].some(x=>x.includes('用户现在在学Go')));
 });
});

test('joint native callbacks retire both carriers while source revocation is awaited',async t=>{
 for(const headed of [true,false])for(const phase of ['step','request'])await t.test((headed?'surface':'admission')+'-'+phase,async child=>{
  const entered=deferred(),released=deferred();let validations=0;
  const f=fixture(child,{recallText:()=>'用户现在在学Go',validate:async request=>{if(++validations===1)return coverage(request);entered.resolve(request);return released.promise;}});
  const cold=await f.ask(1),hot=await f.ask(2),previous=[makeMessage({content:[{type:'text',text:'我现在学什么语言？'}],source:{kind:'wechat-social-bridge',socialBatchId:'ram-2'}})],h=nativeHarness(f,hot,headed,previous),messages=phase==='step'?previous.map(message=>structuredClone(message)):previous;
  assert.equal(cold.text,hot.text);assert.equal(hot.residency.hit,true);
  const pending=phase==='step'?h.pre(messages):h.request(),request=await entered.promise,current=h.currentMessages();
  if(phase==='step')assert.notEqual(current,previous,'actual pre-step admission and prior admission are distinct');
  assert.equal(hot.text,'');assert.deepEqual(surfaceMemory(h.session),headed?['本轮临时扩展资料已清理。']:[]);assert.deepEqual(memoryMessages(current),[]);assert.deepEqual(memoryMessages(previous),[]);
  await f.bridge.revokeSource(KEY,{subjectId:S,sourceId:H('turn-2'),expectedGeneration:7});released.resolve(coverage(request));const next=await pending;
  assert.equal(h.item.memoryRecall.text,'');assert.equal(h.item.memoryRecall.residency.hit,false);assert.equal(h.item.memoryRecall.residency.reason,'source_changed');
  assert.deepEqual(surfaceMemory(h.session),headed?['本轮临时扩展资料已清理。']:[]);assert.deepEqual(memoryMessages(current),[]);assert.deepEqual(memoryMessages(previous),[]);assert.deepEqual(memoryMessages(next?.messages??[]),[]);
  assert.equal(messages.find(m=>m.source?.socialBatchId==='ram-2').content[0].text,'我现在学什么语言？');assert.equal(f.calls.filter(x=>x==='/recall').length,1);
 });
});

// The following seam uses the existing real RAM Store/Pipeline/Handler fixture.
// No socket, database file, provider SDK or production service is involved.
async function realRamFixture(t){
 const root=path.resolve(import.meta.dirname,'..'),child=spawnPython(['-B',path.join(root,'tests/test_managed_binding_memory.py'),'--pipe'],{stdio:['pipe','pipe','pipe'],windowsHide:true,env:{...process.env,PYTHONDONTWRITEBYTECODE:'1'}});
 let stderr='',queue=Promise.resolve(),gate=null;const lines=[],waiters=[],calls=[],admitted=new Map();
 child.stderr.on('data',chunk=>stderr+=chunk);child.on('error',error=>{for(const waiter of waiters.splice(0))waiter.reject(error);});
 createInterface({input:child.stdout}).on('line',line=>{if(waiters.length)waiters.shift().resolve(line);else lines.push(line);});
 const send=command=>{const next=queue.then(async()=>{
  child.stdin.write(JSON.stringify(command)+'\n');let waiter;
  try{return JSON.parse(lines.length?lines.shift():await bounded(new Promise((resolve,reject)=>{waiter={resolve,reject};waiters.push(waiter);}),'real RAM RPC '+command.op+' '+stderr,5000));}
  finally{if(waiter){const at=waiters.indexOf(waiter);if(at>=0)waiters.splice(at,1);}}
 });queue=next.catch(()=>{});return next;};
 const call=async(route,body)=>{calls.push(route);const result=await send({op:'call',route,body});if(result.ok!==true)throw Error(result.error);return result;};
 const config={memory:{enabled:true,chats:{[KEY]:true},timeoutMs:1000,journal:{enabled:false},growth:{enabled:false},emotion:{enabled:false},arbiter:{enabled:false},retrieval:{enabled:true,candidateLimit:12,implicitLimit:2,explicitLimit:5,contextLimit:5,evidenceLimit:0,evidenceChars:0,minRerankScore:.05}},wechat:{whitelist:{private:['123'],groups:[]}}};
 const bridge=createMemoryBridge({accountScope:A,config,isAllowed:()=>true,authorityTransport:call,log:{debug(){}},residency:{enabled:true,validate:async request=>{if(gate){const waiting=gate;gate=null;waiting.entered.resolve();await waiting.released.promise;}return call('/v1/working-set',request);}}});
 t.after(async()=>{bridge.dispose();try{await bounded(queue,'real RAM RPC drain',5000);child.stdin.end();if(child.exitCode===null)await bounded(new Promise(done=>child.once('exit',done)),'real RAM subprocess exit',5000);assert.equal(child.exitCode,0,'real RAM fixture exits successfully');}finally{if(child.exitCode===null)child.kill();}});
 return {bridge,calls,send,context:n=>({observations:admitted.get(n),batchId:'ram-'+n,workMode:'social'}),ask:n=>{const observations=observation(n);admitted.set(n,observations);return bounded(bridge.recallTurn(KEY,observations,'ram-'+n),'real RAM recall',5000);},block(){gate={entered:deferred(),released:deferred()};return gate;}};
}

test('joint native callbacks reject old identity during a real RAM authority read',async t=>{
 for(const headed of [true,false])for(const phase of ['step','request'])await t.test((headed?'surface':'admission')+'-'+phase,async child=>{
  const f=await realRamFixture(child),cold=await f.ask(1),hot=await f.ask(2);assert.equal(hot.residency.hit,true);assert.equal(cold.text,hot.text);assert.match(hot.text,/Rust/);
  const previous=[makeMessage({content:[{type:'text',text:'我现在学什么语言？'}],source:{kind:'wechat-social-bridge',socialBatchId:'ram-2'}})],h=nativeHarness(f,hot,headed,previous),messages=phase==='step'?previous.map(message=>structuredClone(message)):previous,gate=f.block();
  const pending=phase==='step'?h.pre(messages):h.request();await gate.entered.promise;const current=h.currentMessages();
  if(phase==='step')assert.notEqual(current,previous,'actual pre-step admission and prior admission are distinct');
  assert.equal(hot.text,'');assert.deepEqual(surfaceMemory(h.session),headed?['本轮临时扩展资料已清理。']:[]);assert.deepEqual(memoryMessages(current),[]);assert.deepEqual(memoryMessages(previous),[]);
  await f.send({op:'switch',name:'B'});gate.released.resolve();const next=await pending,fresh=h.item.memoryRecall;
  assert.equal(fresh.residency.hit,false);assert.equal(fresh.residency.needsFreshRead,true);assert.match(fresh.text,/Go/);assert.doesNotMatch(fresh.text,/Rust/);
  const visible=[...surfaceMemory(h.session),...memoryMessages(current),...memoryMessages(previous),...memoryMessages(next?.messages??[])];assert.equal(visible.some(text=>text.includes('Rust')),false);assert.ok(visible.some(text=>text.includes('Go')));
  assert.equal(f.calls.filter(route=>route==='/recall').length,2);assert.equal(messages.find(m=>m.source?.socialBatchId==='ram-2').content[0].text,'我现在学什么语言？');
 });
});

test('joint cold array subject cannot leave a previous memory slot after an independent empty source check',async t=>{
 const f=fixture(t,{bound:false}),old=await f.ask(1),previous=[makeMessage({content:[{type:'text',text:'new user message'}],source:{kind:'wechat-social-bridge',socialBatchId:'ram-3'}})],h=nativeHarness(f,old,true,previous);
 h.item.sourceReferences=[];h.item.memoryRecallDone=false;h.item.batchId='ram-3';h.item.memoryObservations=[{...observation(3)[0],subjectId:[S]}];h.item.residentAdmissionRef=new WeakRef(previous);
 assert.equal((await f.bridge.assertSourcesCurrent(KEY,h.item.sourceReferences)).ok,true);
 assert.ok(surfaceMemory(h.session).some(text=>text.includes('Rust')));
 const next=await h.pre(previous.map(message=>structuredClone(message)));
 assert.equal([...surfaceMemory(h.session),...memoryMessages(previous),...memoryMessages(next.messages)].some(text=>text.includes('Rust')),false);
 assert.equal(h.item.memoryRecall,null);assert.equal(h.item.residentAdmissionRef,undefined);
 assert.equal(next.messages.find(message=>message.source?.socialBatchId==='ram-3').content[0].text,'new user message');
});

const malformedIds=id=>[['array',[id]],['object',{toString(){throw Error('identity coercion must not run');}}],['boxed',new String(id)],['null',null],['undefined',undefined],['number',123],['boolean',true],['bigint',1n],['symbol',Symbol('identity')]];
const nonMemory=messages=>messages.filter(message=>message.source?.socialInstructionSlot!=='long-term-memory');
const surfaceOther=session=>session.snapshotEvents().filter(event=>session.surface.nodes.includes(event.seq)&&event.data.source?.socialInstructionSlot!=='long-term-memory').map(event=>event.data);
function oldCarriers(f,state,headed){
 const previous=[makeMessage({content:[{type:'text',text:'current user message'}],source:{kind:'wechat-social-bridge',socialBatchId:'ram-new'}})],h=nativeHarness(f,state,headed,previous);
 syncInstructionSlot(h.session,makeMessage,'extensions','keep extension instructions',previous);
 if(headed)syncInstructionSlot(ramSession(false),makeMessage,'extensions','keep extension instructions',previous);
 h.item.sourceReferences=[];h.item.batchId='ram-new';h.item.residentAdmissionRef=new WeakRef(previous);
 return {h,previous,other:structuredClone(nonMemory(previous)),surface:structuredClone(surfaceOther(h.session))};
}
function assertCleared(caseState,current){
 const {h,previous,other,surface}=caseState;
 assert.equal([...surfaceMemory(h.session),...memoryMessages(previous),...memoryMessages(current)].some(text=>text.includes('Rust')),false);
 assert.deepEqual(memoryMessages(previous),[]);assert.deepEqual(memoryMessages(current),[]);assert.equal(h.item.memoryRecall,null);assert.equal(h.item.residentAdmissionRef,undefined);
 assert.deepEqual(nonMemory(previous),other);assert.deepEqual(nonMemory(current),other);assert.deepEqual(surfaceOther(h.session),surface);
}

test('joint native input types clear only memory after a separate empty source check',async t=>{
 for(const field of ['subjectId','sourceId'])for(const [name,value]of malformedIds(field==='subjectId'?S:H('new-source')))for(const phase of ['step','request'])for(const headed of [true,false])await t.test(field+'-'+name+'-'+phase+'-'+(headed?'surface':'admission'),async child=>{
  let validations=0;const f=fixture(child,{bound:true,validate:async request=>{validations++;return coverage(request);}}),old=await f.ask(1),state=oldCarriers(f,old,headed),{h,previous}=state;
  h.item.memoryRecallDone=phase!=='step';h.item.memoryObservations=[{...observation(3)[0],[field]:value}];
  assert.equal((await f.bridge.assertSourcesCurrent(KEY,h.item.sourceReferences)).ok,true);
  const next=phase==='step'?await h.pre(previous.map(message=>structuredClone(message))):await h.request(),current=next?.messages??previous;
  assertCleared(state,current);assert.equal(validations,0);assert.equal(f.calls.filter(route=>route==='/recall').length,1);
 });
});

test('joint cold failures and valid empty reads preserve non-memory carriers',async t=>{
 for(const outcome of ['raw-read-throws','raw-throw-null','transport-throws','rejected','denied','valid-empty'])for(const bound of [false,true])for(const headed of [true,false])await t.test(outcome+'-'+bound+'-'+headed,async child=>{
  let active=false,allowed=true;const f=fixture(child,{bound,isAllowed:()=>allowed,recallResponse:()=>{if(!active)return reply('用户现在在学Rust',bound);if(outcome==='transport-throws')throw Error('synthetic transport failure');if(outcome==='rejected')return {ok:false,stale:true,items:[]};if(outcome==='valid-empty')return {...reply('用户现在在学Rust',bound),items:[]};return reply('用户现在在学Rust',bound);}});
  const old=await f.ask(1),state=oldCarriers(f,old,headed),{h,previous,other,surface}=state;h.item.memoryRecallDone=false;h.item.memoryObservations=observation(3);
  assert.equal((await f.bridge.assertSourcesCurrent(KEY,h.item.sourceReferences)).ok,true);active=true;
  if(outcome==='raw-read-throws'||outcome==='raw-throw-null')Object.defineProperty(h.item.memoryObservations[0],'subjectId',{get(){throw outcome==='raw-throw-null'?null:Error('synthetic raw field access failure');}});
  if(outcome==='denied')allowed=false;
  const next=await h.pre(previous.map(message=>structuredClone(message)));
  if(outcome==='valid-empty'){
   assert.equal(h.item.memoryRecall.generation,7);assert.equal(h.item.memoryRecall.text,'');assert.notEqual(h.item.memoryRecall,old);
   assert.deepEqual(memoryMessages(previous),[]);assert.deepEqual(memoryMessages(next.messages),[]);assert.deepEqual(nonMemory(next.messages),other);assert.deepEqual(surfaceOther(h.session),surface);
  }else assertCleared(state,next.messages);
  assert.equal([...surfaceMemory(h.session),...memoryMessages(previous),...memoryMessages(next.messages)].some(text=>text.includes('Rust')),false);
  await h.request();assert.equal([...surfaceMemory(h.session),...memoryMessages(previous),...memoryMessages(h.currentMessages())].some(text=>text.includes('Rust')),false);
 });
});

test('joint cold legitimate strings and safe fallback remain usable',async t=>{
 for(const bound of [false,true])for(const rejectHot of [false,true])for(const headed of [true,false])await t.test(bound+'-'+rejectHot+'-'+headed,async child=>{
  let validations=0;const f=fixture(child,{bound,recallText:()=>'用户现在在学Go',validate:async request=>{validations++;const result=coverage(request);if(rejectHot)result.coverage.complete=false;return result;}});
  const old=await f.ask(1),state=oldCarriers(f,old,headed),{h,previous,other,surface}=state,count=h.session.snapshotEvents().length;
  h.item.memoryRecallDone=false;h.item.memoryObservations=[{...observation(3)[0],subjectId:S.toUpperCase(),sourceId:H('source-3').toUpperCase()}];
  assert.equal((await f.bridge.assertSourcesCurrent(KEY,h.item.sourceReferences)).ok,true);const next=await h.pre(previous.map(message=>structuredClone(message)));
  // The bridge still has a warm seed: the native batch's first read and its
  // injection renewal each validate it. Rejected proofs each use full recall.
  assert.match(h.item.memoryRecall.text,/Go/);assert.notEqual(h.item.memoryRecall,old);assert.equal(validations,bound?2:0);assert.equal(h.item.memoryRecall.residency.hit,bound&&!rejectHot);
  assert.equal(f.calls.filter(route=>route==='/recall').length,bound?(rejectHot?3:1):2);assert.deepEqual(surfaceOther(h.session),surface);
  assert.deepEqual(nonMemory(previous),other);assert.equal(next.messages.find(message=>message.source?.socialBatchId==='ram-new').content[0].text,'current user message');
  assert.ok([...surfaceMemory(h.session),...memoryMessages(next.messages)].some(text=>text.includes('Go')));
  if(bound&&headed)assert.ok(h.session.snapshotEvents().length>count,'trusted bound cold injection must renew authority; zero-event unbound control is separate');
 });
});

test('joint request cannot reuse an unread batch or an exception from real MemoryRecall',async t=>{
 for(const unread of [false,true])for(const bound of [false,true])for(const headed of [true,false])await t.test(unread+'-'+bound+'-'+headed,async child=>{
  const f=fixture(child,{bound}),old=await f.ask(1),state=oldCarriers(f,old,headed),{h}=state;h.item.memoryRecallDone=!unread;h.item.memoryObservations=observation(3);
  assert.equal((await f.bridge.assertSourcesCurrent(KEY,h.item.sourceReferences)).ok,true);
  if(!unread)Object.defineProperty(h.item.memoryObservations[0],'subjectId',{get(){throw Error('synthetic raw field access failure');}});
  await h.request();assertCleared(state,state.previous);assert.equal(f.calls.filter(route=>route==='/recall').length,1);
 });
});
