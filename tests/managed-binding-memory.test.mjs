import test from 'node:test';import assert from 'node:assert/strict';import {spawnPython} from './python-runtime.mjs';import {createInterface} from 'node:readline';import path from 'node:path';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
import {createWorkingMemory} from '../core/memory/WorkingMemory.mjs';
import {markResidentResult} from '../core/memory/ResidentBinding.mjs';
import {renewInstructionSlot,syncInstructionSlot} from '../platform/packages/dsh-social-bridge-plugin/prompt-context.mjs';
const A='a'.repeat(64),S='b'.repeat(64),C='wechat:private:123',ROOT=path.resolve(import.meta.dirname,'..');
const cfg={memory:{enabled:true,maxContextChars:1800,port:5032,timeoutMs:1000,minCharsToExtract:100,emotion:{enabled:false},wormhole:{enabled:false,limit:2},growth:{enabled:false},journal:{enabled:false},retrieval:{enabled:true,candidateLimit:12,implicitLimit:2,explicitLimit:5,contextLimit:5,evidenceLimit:0,evidenceChars:0,minRerankScore:.05},chats:{[C]:true}},wechat:{whitelist:{private:['123'],groups:[]}}};
const obs=n=>[{subjectId:S,subject:'用户',sourceId:String(n).padStart(64,'0'),text:'我现在学习什么语言？',sourceText:'我现在学习什么语言？',at:Date.now()}];
function bounded(promise,label,ms=5000){let timer;return Promise.race([promise,new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error(label+' timed out after '+ms+'ms')),ms);})]).finally(()=>clearTimeout(timer));}
function defer(){let resolve;const promise=bounded(new Promise(done=>resolve=done),'RAM authority gate');promise.catch(()=>{});return {promise,resolve};}
async function fixture(t){
 const child=spawnPython(['-B',path.join(ROOT,'tests/test_managed_binding_memory.py'),'--pipe'],{stdio:['pipe','pipe','pipe'],windowsHide:true,env:{...process.env,PYTHONDONTWRITEBYTECODE:'1'}});let stderr='',queue=Promise.resolve();const lines=[],waiters=[];
 child.stderr.on('data',v=>stderr+=v);createInterface({input:child.stdout}).on('line',line=>{if(waiters.length)waiters.shift()(line);else lines.push(line);});
 const send=command=>{const next=queue.then(async()=>{child.stdin.write(JSON.stringify(command)+'\n');const raw=lines.length?lines.shift():await new Promise((resolve,reject)=>{const timer=setTimeout(()=>reject(Error('RAM fixture timeout '+stderr)),5000);waiters.push(v=>{clearTimeout(timer);resolve(v);});});return JSON.parse(raw);});queue=next.catch(()=>{});return next;};
 const calls=[];let mutate=x=>x,blocked=null;
 const call=async(route,body)=>{calls.push(route);let result=await send({op:'call',route,body});if(blocked){const gate=blocked;blocked=null;gate.enter.resolve();await gate.release.promise;}if(result.ok!==true)throw Error(result.error);return mutate(structuredClone(result),route);};
 const bridge=createMemoryBridge({accountScope:A,config:cfg,isAllowed:()=>true,log:{debug(...args){if(args[0]==='memory recall skipped:')process.stderr.write(args.join(' ')+'\n');}},authorityTransport:call,residency:{enabled:true,validate:request=>call('/v1/working-set',request)}});
 t.after(async()=>{bridge.dispose();try{await bounded(queue,'RAM RPC drain');child.stdin.end();if(child.exitCode===null)await bounded(new Promise(done=>child.once('exit',done)),'RAM subprocess exit');assert.equal(child.exitCode,0,'RAM fixture exits successfully');}finally{if(child.exitCode===null)child.kill();}});
 return {send,bridge,calls,setMutation:fn=>mutate=fn,block(){const gate={enter:defer(),release:defer()};blocked=gate;return gate;},cold:()=>send({op:'boundCold'})};
}
test('real managed cold then hot succeeds with matching physical and identity bindings',async t=>{
 const f=await fixture(t);const one=await f.bridge.recallTurn(C,obs(1),'one');assert.match(one.text,/Rust/);assert.equal(one.residency.hit,false);assert.equal(one.residency.needsFreshRead,true);
 const two=await f.bridge.recallTurn(C,obs(2),'two');assert.equal(two.residency.hit,true);assert.match(two.text,/Rust/);assert.deepEqual(f.calls,['/recall','/v1/working-set']);
});
test('same-generation A to B clears A and cold falls back before B hot reuse',async t=>{
 const f=await fixture(t),one=await f.bridge.recallTurn(C,obs(1),'one');await f.send({op:'switch',name:'B'});
 const two=await f.bridge.recallTurn(C,obs(2),'two');assert.equal(one.generation,two.generation);assert.equal(two.residency.hit,false);assert.match(two.text,/Go/);assert.doesNotMatch(two.text,/Rust/);
 assert.equal((await f.bridge.recallTurn(C,obs(3),'three')).residency.hit,true);
});
test('missing/malformed/changed identity, admission, epoch or revision cannot hot return',async t=>{
 const f=await fixture(t);let n=1;
 for(const field of ['identityBinding','physicalScopeBinding','storeEpoch','revision','missing']){
  await f.bridge.recallTurn(C,obs(n++),'seed'+n);
  f.setMutation((result,route)=>{if(route.includes('working-set')){if(field==='missing')delete result.coverage.admission;else result.coverage.admission[field]='f'.repeat(64);}return result;});
  const current=await f.bridge.recallTurn(C,obs(n++),'try'+n);assert.equal(current.residency.hit,false,field);assert.match(current.text,/Rust/);f.setMutation(x=>x);
 }
});
test('old/untrusted admissions cannot retain candidate facts or old text',async t=>{
 const f=await fixture(t),raw=await f.cold(),wm=createWorkingMemory({accountScope:A,residency:{enabled:true}});
 wm.accept({chatKey:C,observations:obs(1),result:markResidentResult({...raw,query:obs(1)[0].text}),requestId:'one',residencySource:'retrieval'});assert.equal(wm.residentPlan({chatKey:C,observations:obs(2),query:obs(2)[0].text}).eligible,true);
 wm.residentInvalidate({chatKey:C,observations:obs(2),memoryIds:raw.items.map(x=>x.id)});assert.deepEqual(wm.plan({chatKey:C,observations:obs(2),query:'那现在呢'}).referenceIds,[]);
 wm.accept({chatKey:C,observations:obs(1),result:markResidentResult({...raw,query:obs(1)[0].text}),requestId:'restored',residencySource:'retrieval'});
 const legacy={...raw};delete legacy.residentBindings;assert.equal(wm.accept({chatKey:C,observations:obs(2),result:legacy}),false);assert.equal(wm.residentPlan({chatKey:C,observations:obs(3),query:obs(3)[0].text}).eligible,false);assert.deepEqual(wm.plan({chatKey:C,observations:obs(3),query:'那现在呢'}).referenceIds,[]);
});
test('same-generation new facts and epoch reload require cold fallback',async t=>{
 const f=await fixture(t);await f.bridge.recallTurn(C,obs(1),'one');await f.send({op:'reload'});assert.equal((await f.bridge.recallTurn(C,obs(2),'two')).residency.hit,false);
 const before=await f.cold();
 await f.send({op:'seed',text:'我现在学习 Python'});const after=await f.cold();
 assert.equal(before.generation,after.generation);assert.equal(before.residentBindings.study_language.storeEpoch,after.residentBindings.study_language.storeEpoch);
 assert.notEqual(before.residentBindings.study_language.revision,after.residentBindings.study_language.revision,'real source/record changes must change the fact-scope revision');
 assert.equal((await f.bridge.recallTurn(C,obs(3),'three')).residency.hit,false);
 assert.equal(f.calls.filter(route=>route==='/recall').length,3,'record and epoch changes use full recall, not an old hot lease');
});
test('missing provider rejects cold fallback and retained snapshot renewal clears text',async t=>{
 const f=await fixture(t),observations=obs(1),one=await f.bridge.recallTurn(C,observations,'one');await f.send({op:'missing'});
 const fresh=await f.bridge.revalidateResident(C,one,{observations,batchId:'one'});assert.equal(one.text,'');assert.equal(fresh.text,'');assert.equal(fresh.items?.length??0,0);
});
test('late A transport result after B read cannot restore A context',async t=>{
 const f=await fixture(t),gate=f.block();const late=f.bridge.recallTurn(C,obs(1),'late');await gate.enter.promise;await f.send({op:'switch',name:'B'});const current=await f.bridge.recallTurn(C,obs(2),'current');assert.match(current.text,/Go/);gate.release.resolve();assert.equal((await late).text,'');
});
test('unmanaged cold and hot remain supported',async t=>{
 const f=await fixture(t);await f.send({op:'unmanaged'});assert.match((await f.bridge.recallTurn(C,obs(1),'one')).text,/Rust/);assert.equal((await f.bridge.recallTurn(C,obs(2),'two')).residency.hit,true);
});
function surface(){
 const events=[{seq:1,type:'system/message',data:{content:[]}}];
 return {surface:{nodes:[1]},snapshotEvents:()=>events,append(type,data,options={}){
  const event={seq:events.length+1,type,data};events.push(event);
  if(options.surfaceOp?.op==='replace'){
   const start=this.surface.nodes.indexOf(options.surfaceOp.startSeq),end=this.surface.nodes.indexOf(options.surfaceOp.endSeq);this.surface.nodes.splice(start,end-start+1,event.seq);
  }else this.surface.nodes.push(event.seq);
  return event;
 },current(){return this.surface.nodes.map(seq=>events.find(e=>e.seq===seq));}};
}
test('actual renewal helper clears effective session and both message arrays before identity switch await',async t=>{
 const f=await fixture(t),observations=obs(1),one=await f.bridge.recallTurn(C,observations,'one');
 const make=x=>x,session=surface(),previous=[],current=[];syncInstructionSlot(session,make,'long-term-memory',one.text,previous);
 const slot={source:{kind:'wechat-social-bridge',socialInstructionSlot:'long-term-memory'},content:[{type:'text',text:one.text}]};previous.push(slot);current.push(structuredClone(slot));
 await f.send({op:'switch',name:'B'});const waiting=f.block();const renewal=renewInstructionSlot(session,make,'long-term-memory',current,previous,()=>f.bridge.revalidateResident(C,one,{observations,batchId:'one'}));
 await waiting.enter.promise;assert.equal(previous.length,0);assert.equal(current.length,0);assert.equal(one.text,'');assert.equal(session.current().some(n=>JSON.stringify(n.data).includes('Rust')),false);
 waiting.release.resolve();const fresh=await renewal;assert.match(fresh.text,/Go/);syncInstructionSlot(session,make,'long-term-memory',fresh.text,current);assert.equal(session.current().some(n=>JSON.stringify(n.data).includes('Rust')),false);
});

test('failed authority renewal leaves real session and current messages empty',async()=>{
 const session=surface(),make=x=>x,previous=[],current=[],slot={source:{kind:'wechat-social-bridge',socialInstructionSlot:'long-term-memory'},content:[{type:'text',text:'synthetic Rust'}]};
 syncInstructionSlot(session,make,'long-term-memory','synthetic Rust');previous.push(slot);current.push(structuredClone(slot));
 await assert.rejects(renewInstructionSlot(session,make,'long-term-memory',current,previous,async()=>{throw Error('synthetic denial');}),/denial/);
 assert.equal(previous.length,0);assert.equal(current.length,0);assert.equal(session.current().some(n=>JSON.stringify(n.data).includes('Rust')),false);
});

test('missing identity marker plus absent provider cannot consume a cached unmanaged admission; exact recovery stays managed',async t=>{
 const f=await fixture(t);await f.send({op:'unmanaged'});
 const observations=obs(1),legacy=await f.bridge.recallTurn(C,observations,'legacy');assert.match(legacy.text,/Rust/);
 await f.send({op:'manageLegacy'});await f.send({op:'missing'});await f.send({op:'damageMarker'});
 const make=x=>x,session=surface(),previous=[],current=[];syncInstructionSlot(session,make,'long-term-memory',legacy.text);
 const slot={source:{kind:'wechat-social-bridge',socialInstructionSlot:'long-term-memory'},content:[{type:'text',text:legacy.text}]};previous.push(slot);current.push(structuredClone(slot));
 const denied=await renewInstructionSlot(session,make,'long-term-memory',current,previous,()=>f.bridge.revalidateResident(C,legacy,{observations,batchId:'legacy'}));
 assert.equal(legacy.text,'');assert.equal(denied.text,'');assert.equal(previous.length,0);assert.equal(current.length,0);assert.equal(session.current().some(n=>JSON.stringify(n.data).includes('Rust')),false);
 const raw=await f.send({op:'call',route:'/v1/working-set',body:{accountScope:A,chatKey:C,subjectIds:[S],expectedGeneration:0,coverageMode:'resident_profile_v1',needKey:'study_language'}});
 assert.equal(raw.ok,false);assert.match(raw.error,/identity_policy_unavailable/);assert.equal(raw.coverage,undefined);
 const coldDenied=await f.send({op:'call',route:'/recall',body:{accountScope:A,chatKey:C,subjectIds:[S],query:'Rust Go Python'}});assert.equal(coldDenied.ok,false);assert.match(coldDenied.error,/identity_policy_unavailable/);assert.equal(coldDenied.items,undefined);
 await f.send({op:'restoreMarker'});assert.equal((await f.bridge.recallTurn(C,obs(3),'still-no-provider')).text,'');
 await f.send({op:'restoreProvider'});const recovered=await f.bridge.recallTurn(C,obs(4),'recovered');assert.match(recovered.text,/Go/);assert.doesNotMatch(recovered.text,/Rust/);
 assert.equal((await f.bridge.recallTurn(C,obs(5),'managed-hot')).residency.hit,true);
});
test('late physical-scope result after management corruption cannot restore legacy text',async t=>{
 const f=await fixture(t);await f.send({op:'unmanaged'});const gate=f.block();const late=f.bridge.recallTurn(C,obs(1),'late-physical');await gate.enter.promise;
 await f.send({op:'manageLegacy'});await f.send({op:'missing'});await f.send({op:'damageMarker'});
 const denied=await f.bridge.recallTurn(C,obs(2),'new-policy-read');assert.equal(denied.text,'');gate.release.resolve();assert.equal((await late).text,'');
});
