import {test as nodeTest} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import {spawnPython} from './python-runtime.mjs';
import {createInterface} from 'node:readline';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
import {createMemoryBridge as createPluginMemoryBridge} from '../platform/packages/dsh-social-bridge-plugin/memory-bridge.mjs';
import {syncInstructionSlot,retireInstructionSlot,renewInstructionSlot} from '../platform/packages/dsh-social-bridge-plugin/prompt-context.mjs';

const ROOT=path.resolve(import.meta.dirname,'..'),A='a'.repeat(64),S='b'.repeat(64),C='wechat:private:600006',NOW=1761609600000;
const test=(name,fn)=>nodeTest(name,{timeout:15000},fn);
const native=fs.readFileSync(path.join(ROOT,'platform/packages/dsh-social-bridge-plugin/native-context.mjs'),'utf8');
const deferred=()=>{let resolve;const promise=new Promise(r=>{resolve=r;});return {promise,resolve};};
const observe=(text='我去爬山了',n='1')=>[{subjectId:S,subject:'fixture',sourceId:n.padStart(64,'0'),text,sourceText:text,at:NOW,role:'user'}];

async function fixture(t,{inertia=true,gestalt=true,maxContextChars=1800,transport}={}){
 const child=spawnPython(['-B',path.join(ROOT,'tests/cognitive_answer_fixture.py')],{cwd:ROOT,stdio:['pipe','pipe','pipe'],env:{...process.env,PYTHONDONTWRITEBYTECODE:'1'}});
 let stderr='',failure;const queued=[],waiting=[];
 child.stderr.setEncoding('utf8').on('data',chunk=>stderr+=chunk);
 const lines=createInterface({input:child.stdout});
 lines.on('line',line=>{const waiter=waiting.shift();if(waiter)waiter.resolve(line);else queued.push(line);});
 const rejectAll=error=>{failure=error;while(waiting.length)waiting.shift().reject(error);};
 child.on('error',rejectAll);const exited=new Promise(resolve=>child.on('close',(code,signal)=>{rejectAll(Error(`synthetic Python fixture exited: ${code}/${signal}: ${stderr}`));resolve(code);}));
 const send=cmd=>{
  if(failure)return Promise.reject(failure);
  const response=queued.length?Promise.resolve(queued.shift()):new Promise((resolve,reject)=>waiting.push({resolve,reject}));
  child.stdin.write(JSON.stringify(cmd)+'\n');
  return response.then(line=>{const value=JSON.parse(line);assert.ok(!value.fixtureError,JSON.stringify(value));return value;});
 };
 assert.equal((await send({op:'init',inertia,gestalt})).ok,true);
 const config={memory:{enabled:true,maxContextChars,timeoutMs:2000,journal:{enabled:false},arbiter:{enabled:false},growth:{enabled:false},inertia:{enabled:inertia},gestalt:{enabled:gestalt},retrieval:{enabled:true,contextLimit:1,evidenceLimit:0,evidenceChars:0}},wechat:{whitelist:{private:['600006']}}};
 const calls=[],bridges=[],debug=[];
 const direct=async(route,body)=>{const result=await send({op:'http',route,body});assert.equal(result.status,200,JSON.stringify(result));return result.body;};
 const make=({plugin=false}={})=>{
  const bridge=(plugin?createPluginMemoryBridge:createMemoryBridge)({accountScope:A,config,isAllowed:key=>key===C,log:{debug(...args){debug.push(args);}},authorityTransport:async(route,body)=>{
   calls.push({route,body:structuredClone(body)});
   const run=()=>direct(route,body);
   return transport?transport(route,body,run):run();
  }});
  bridges.push(bridge);return bridge;
 };
 t.after(async()=>{for(const bridge of bridges)bridge.dispose();if(!failure){await send({op:'stop'});child.stdin.end();}await exited;lines.close();assert.equal(stderr,'');});
 const seed=options=>send({op:'seed',...options});
 const pair=async({role='user',donorRole='user'}={})=>{
  const donor=await seed({label:'donor',content:'我去爬山了并欣赏山景',slot:'mountain_trip',importance:.6,role:donorRole});
  const base=await seed({label:'seed',role});return {seed:base,donor};
 };
 return {send,direct,make,seed,pair,calls,config,debug};
}

function closeBrace(text,open){let depth=0,quote='',escaped=false,line=false,block=false;for(let i=open;i<text.length;i++){const c=text[i],next=text[i+1];if(line){if(c==='\n')line=false;continue;}if(block){if(c==='*'&&next==='/'){block=false;i++;}continue;}if(quote){if(escaped){escaped=false;continue;}if(c==='\\'){escaped=true;continue;}if(c===quote)quote='';continue;}if(c==='/'&&next==='/'){line=true;i++;continue;}if(c==='/'&&next==='*'){block=true;i++;continue;}if(['"',"'",'`'].includes(c)){quote=c;continue;}if(c==='{')depth++;if(c==='}'&&--depth===0)return i+1;}throw Error('unclosed native hook');}
function hookSource(name){const start=native.indexOf("ctx.on('"+name+"'"),arrow=native.indexOf('=>',start),open=native.indexOf('{',arrow);assert.ok(start>=0);return native.slice(native.indexOf(',',start)+1,closeBrace(native,open)).trim();}
function host(bridge,{query='我去爬山了',batch='cognitive-batch',persisted=false}={}){
 const item={batchId:batch,memoryObservations:observe(query)},sid='cognitive-native-session',pending=new Map([[sid,item]]),profiles={[C]:{workMode:'social'}},events=persisted?[{seq:1,type:'system/message',data:{role:'system',content:[{type:'text',text:'synthetic stable role'}]}}]:[],nodes=persisted?[1]:[];
 const session={id:sid,surface:{nodes},snapshotEvents:()=>events,append(type,data,options={}){const seq=events.length+1;events.push({seq,type,data});const op=options.surfaceOp;if(op==='append')nodes.push(seq);else if(op?.op==='replace'){const at=nodes.findIndex(n=>n>=op.startSeq),removed=nodes.filter(n=>n>=op.startSeq&&n<=op.endSeq);for(const n of removed)nodes.splice(nodes.indexOf(n),1);nodes.splice(at<0?nodes.length:at,0,seq);}return {seq,type,data};}};
 const agent={session,ctx:{}},env={keyFor:()=>C,profiles,pending,memoryBridge:bridge,createUserMessage:data=>({role:'user',...data}),syncInstructionSlot,retireInstructionSlot,renewInstructionSlot,retireSocialToolMetadata(){},reconcilePersona(){},contextState:()=>({initialized:true}),dedupePreviousReply:(_session,message)=>message,refreshSearchToolBaseline(){},syncExtensions:async()=>{},staged:new Set(),log:{warn(){}},taskFault:code=>Object.assign(Error(code),{code})};
 const context=vm.createContext(env),pre=vm.runInContext('('+hookSource('agent/pre-step')+')',context),request=vm.runInContext('('+hookSource('agent/request')+')',context);
 const input={role:'user',content:[{type:'text',text:query}],source:{kind:'wechat-social-bridge',socialBatchId:batch}};
 return {item,agent,pre:()=>pre({agent},async()=>({kind:'enter',messages:[structuredClone(input)]})),retry:()=>request({agent},async()=>({})),active:()=>session.surface.nodes.map(seq=>events.find(e=>e.seq===seq)).filter(e=>e?.data.source?.socialInstructionSlot==='long-term-memory'&&!e.data.source?.socialInstructionRetired).map(e=>e.data)};
}
const slot=messages=>messages.filter(m=>m.source?.socialInstructionSlot==='long-term-memory'&&!m.source?.socialInstructionRetired);
const text=messages=>messages.flatMap(m=>m.content??[]).map(b=>b.text??'').join('\n');

test('actual native answer slot consumes labelled gestalt hypotheses with donor provenance, without changing facts',async t=>{
 const f=await fixture(t),pair=await f.pair(),before=await f.send({op:'counts'}),bridge=f.make(),h=host(bridge),decision=await h.pre();
 assert.ok(h.item.memoryRecall?.text.includes('我去爬山了'),JSON.stringify({state:h.item.memoryRecall,calls:f.calls,debug:f.debug}));
 assert.equal(slot(decision.messages).length,1);
 const final=text(slot(decision.messages));assert.match(final,/mountain_trip/);assert.match(final,/派生|derived/i);assert.match(final,/假设|hypothesis/i);
 assert.ok(final.includes(pair.donor.id),'the rendered hypothesis names the donor');
 assert.ok(final.includes(pair.seed.id),'the rendered hypothesis names its seed');
 assert.ok(h.item.memoryRecall.cognition.gestalts.length>0);
 assert.ok(h.item.memoryRecall.cognition.gestalts.every(x=>x.evidence===false));
 assert.ok(!h.item.memoryRecall.items.some(x=>x.content==='mountain_trip'));
 assert.deepEqual(await f.send({op:'counts'}),before,'derived repair never writes canonical facts or sources');
 const twice=await h.pre();assert.equal(slot(twice.messages).length,1);assert.equal(text(slot(twice.messages)).split('mountain_trip').length-1,1);
 assert.equal(f.calls.filter(x=>x.route==='/recall').length,1);
});

test('assistant-only seed cannot become public factual context even when recall gives it inertia',async t=>{
 const f=await fixture(t),record=await f.seed({label:'assistant-only',role:'assistant'});
 await f.direct('/inertia/record',{accountScope:A,chatKey:C,expectedGeneration:0,eventId:'assistant-recalled',contextKey:'synthetic',items:[{memoryId:record.id,subjectId:S,signal:'recall'}]});
 const h=host(f.make()),decision=await h.pre();assert.doesNotMatch(text(slot(decision.messages)),/我去爬山了/);
 assert.ok(!h.item.memoryRecall.items.some(x=>x.id===record.id));
 assert.ok(f.calls.some(x=>x.route==='/inertia/admit'));
});

test('first valid recall passes public admission before asynchronous inertia reinforcement',async t=>{
 const admissionEntered=deferred(),releaseAdmission=deferred(),recordEntered=deferred(),releaseRecord=deferred(),recordDone=deferred();
 const f=await fixture(t,{gestalt:false,transport:async(route,_body,run)=>{
  if(route==='/inertia/admit'){const result=await run();admissionEntered.resolve(result);await releaseAdmission.promise;return result;}
  if(route==='/inertia/record'){recordEntered.resolve();await releaseRecord.promise;const result=await run();recordDone.resolve(result);return result;}
  return run();
 }});
 t.after(()=>{releaseAdmission.resolve();releaseRecord.resolve();});
 const record=await f.seed({label:'first-valid'}),before=await f.send({op:'counts'}),bridge=f.make();
 let returned=false;
 const recalling=bridge.recallTurn(C,observe(),'first-valid-recall').then(state=>{returned=true;return state;});
 const admission=await admissionEntered.promise;
 assert.equal(returned,false,'the first recall waits for admission');
 assert.deepEqual(admission.allowedMemoryIds,[record.id]);
 assert.ok(!f.calls.some(x=>x.route==='/inertia/record'),'no signal precedes the first admission');
 releaseAdmission.resolve();
 const state=await recalling;
 await recordEntered.promise;
 assert.match(state.text,/我去爬山了/);
 assert.deepEqual(state.items.map(x=>x.id),[record.id]);
 assert.equal(returned,true,'recall returns while the asynchronous recording request is held');
 assert.deepEqual(f.calls.map(x=>x.route),['/recall','/inertia/admit','/inertia/record']);
 releaseRecord.resolve();
 const reinforced=await recordDone.promise;
 assert.equal(reinforced.recorded,1);
 assert.deepEqual(reinforced.rejected,[]);
 assert.deepEqual(await f.send({op:'counts'}),before,'reinforcement changes no canonical facts or source roles');
});

test('unknown source role stays visible and pending review in normal recall without reinforcement',async t=>{
 const f=await fixture(t,{gestalt:false}),record=await f.seed({label:'unknown-role',role:'unknown'});
 const request={accountScope:A,chatKey:C,subjectIds:[S],query:'我去爬山了'};
 const normal=await f.direct('/recall',request),item=normal.items.find(x=>x.id===record.id);
 assert.ok(item,'existing normal recall rules still permit this memory');
 assert.equal(item.inertiaAdmission.allowed,false);
 assert.equal(item.inertiaAdmission.reason,'unknown_source_role');
 assert.equal(item.inertiaAdmission.state,'pending-review');
 assert.deepEqual(item.sourceReferences.map(x=>({sourceId:x.sourceId,role:x.role})),[{sourceId:record.sourceId,role:'unknown'}]);
 const rejected=await f.direct('/inertia/record',{accountScope:A,chatKey:C,expectedGeneration:normal.generation,eventId:'unknown-role-recall',items:[{memoryId:record.id,subjectId:S,signal:'recall'}]});
 assert.equal(rejected.recorded,0);
 assert.deepEqual(rejected.rejected,[{memoryId:record.id,reason:'unknown_source_role',state:'pending-review'}]);
 const admission=await f.direct('/inertia/admit',{...request,expectedGeneration:normal.generation,memoryIds:[record.id],observations:[{subjectId:S,role:'user',text:'我去爬山了'}]});
 assert.deepEqual(admission.allowedMemoryIds,[]);
 assert.equal(admission.items[0].reason,'user_support_required','public factual admission keeps its existing user-support rule');
 const state=await f.make().recallTurn(C,observe(),'unknown-role-first-recall');
 await new Promise(setImmediate);
 await f.send({op:'counts'});
 assert.doesNotMatch(state.text,/我去爬山了/);
 assert.ok(!state.items.some(x=>x.id===record.id));
 assert.ok(f.calls.some(x=>x.route==='/inertia/admit'));
 assert.ok(!f.calls.some(x=>x.route==='/inertia/record'));
 const again=await f.direct('/recall',request),retained=again.items.find(x=>x.id===record.id);
 assert.deepEqual(retained.inertiaAdmission,item.inertiaAdmission);
 assert.equal(retained.sourceReferences[0].role,'unknown','neither decision guesses a role');
});

test('an explicitly recorded valid user memory earns inertia reinforcement',async t=>{
 const f=await fixture(t,{gestalt:false}),record=await f.seed({label:'valid-record',role:'user'});
 const result=await f.direct('/inertia/record',{accountScope:A,chatKey:C,expectedGeneration:record.generation,eventId:'valid-record-recall',contextKey:'valid-context',items:[{memoryId:record.id,subjectId:S,signal:'recall'}]});
 assert.equal(result.recorded,1);
 assert.equal(result.duplicates,0);
 assert.deepEqual(result.rejected,[]);
});

test('revoked source passes neither normal recall nor public admission nor reinforcement at the current generation',async t=>{
 const f=await fixture(t,{gestalt:false}),record=await f.seed({label:'revoked-first-recall'});
 const revoked=await f.direct('/v1/revoke-source',{accountScope:A,chatKey:C,subjectId:S,sourceId:record.sourceId,expectedGeneration:record.generation});
 assert.equal(revoked.sourceRevoked,true);
 const scope={accountScope:A,chatKey:C,subjectIds:[S],expectedGeneration:revoked.generation};
 const normal=await f.direct('/recall',{...scope,query:'我去爬山了'});
 assert.equal(normal.generation,revoked.generation);
 assert.notEqual(normal.stale,true);
 assert.ok(!normal.items.some(x=>x.id===record.id));
 const admission=await f.direct('/inertia/admit',{...scope,memoryIds:[record.id],query:'我去爬山了'});
 assert.equal(admission.stale,false,'denial uses current source state, not an obsolete generation');
 assert.deepEqual(admission.allowedMemoryIds,[]);
 assert.ok(admission.items.every(x=>x.allowed===false));
 const result=await f.direct('/inertia/record',{...scope,eventId:'revoked-recall',items:[{memoryId:record.id,subjectId:S,signal:'recall'}]});
 assert.equal(result.recorded,0);
 assert.equal(result.rejected.length,1);
 assert.equal(result.rejected[0].memoryId,record.id);
 assert.ok(result.rejected[0].reason);
 assert.doesNotMatch(result.rejected[0].reason,/stale/i);
});

test('assistant-only donor cannot support a publicly rendered completion',async t=>{
 const f=await fixture(t);await f.pair({donorRole:'assistant'});const h=host(f.make()),decision=await h.pre();
 assert.match(text(slot(decision.messages)),/我去爬山了/);assert.doesNotMatch(text(slot(decision.messages)),/mountain_trip/);
});

for(const mutation of ['role','correction','revocation'])test('native request retry retires stale cognitive answer material after '+mutation,async t=>{
 const f=await fixture(t),pair=await f.pair(),h=host(f.make(),{persisted:true});await h.pre();assert.match(text(h.active()),/mountain_trip/);
 if(mutation==='role')await f.send({op:'role',label:'seed',role:'assistant'});
 if(mutation==='correction')await f.seed({label:'correction',content:'更正，我去爬山的安排取消了',supersedes:pair.seed.id});
 if(mutation==='revocation')await f.direct('/v1/revoke-source',{accountScope:A,chatKey:C,subjectId:S,sourceId:pair.donor.sourceId,expectedGeneration:0});
 await h.retry();assert.doesNotMatch(text(h.active()),/mountain_trip/);
 if(mutation!=='revocation')assert.ok(!h.item.memoryRecall.items.some(x=>x.id===pair.seed.id));
});

test('a same-generation donor role change removes only the derived addition at the next native step',async t=>{
 const f=await fixture(t);await f.pair();const h=host(f.make(),{persisted:true});await h.pre();assert.match(text(h.active()),/mountain_trip/);
 const changed=await f.send({op:'role',label:'donor',role:'assistant'});assert.equal(changed.generation,0);
 await h.pre();assert.match(text(h.active()),/我去爬山了/);assert.doesNotMatch(text(h.active()),/mountain_trip/);
});

for(const mutation of ['forget','correction','revocation'])test('gestalt-only native retry cannot restore the base fact after seed '+mutation,async t=>{
 const f=await fixture(t,{inertia:false}),pair=await f.pair(),h=host(f.make(),{persisted:true});
 await h.pre();assert.match(text(h.active()),/我去爬山了/);assert.match(text(h.active()),/mountain_trip/);
 if(mutation==='forget')await f.direct('/forget',{accountScope:A,chatKey:C,memoryId:pair.seed.id});
 if(mutation==='correction')await f.seed({label:'seed-correction',content:'更正，我去爬山的安排取消了',supersedes:pair.seed.id});
 if(mutation==='revocation')await f.direct('/v1/revoke-source',{accountScope:A,chatKey:C,subjectId:S,sourceId:pair.seed.sourceId,expectedGeneration:0});
 await h.retry();assert.doesNotMatch(text(h.active()),/我去爬山了|mountain_trip/);
 assert.ok(!h.item.memoryRecall.items.some(x=>x.id===pair.seed.id));
 assert.ok(!f.calls.some(x=>x.route.startsWith('/inertia/')));
});

test('gestalt-only donor correction removes the repair and preserves its unchanged base fact',async t=>{
 const f=await fixture(t,{inertia:false}),pair=await f.pair(),h=host(f.make(),{persisted:true});
 await h.pre();assert.match(text(h.active()),/mountain_trip/);
 // Omit the slot so the correction inherits its donor's slot.
 const corrected=await f.seed({label:'donor-correction',content:'我去爬山了并欣赏湖景',supersedes:pair.donor.id});assert.equal(corrected.generation,0);
 await h.retry();assert.match(text(h.active()),/我去爬山了/);assert.doesNotMatch(text(h.active()),/mountain_trip|湖景/);
 assert.deepEqual(h.item.memoryRecall.items.map(x=>x.id),[pair.seed.id]);
});

test('the plugin memory bridge export carries cognitive results into the actual native hook',async t=>{
 const f=await fixture(t);await f.pair();const h=host(f.make({plugin:true})),decision=await h.pre();
 assert.equal(typeof createPluginMemoryBridge,'function');
 assert.deepEqual(Object.keys(f.make()).sort(),Object.keys(f.make({plugin:true})).sort(),'default plugin adapter preserves the legacy bridge surface, not function identity');
 assert.match(text(slot(decision.messages)),/mountain_trip/);assert.match(text(slot(decision.messages)),/派生|derived/i);
 assert.ok(h.item.memoryRecall.cognition.gestalts.length>0);
});

for(const persisted of [false,true])test('native renewal retires '+(persisted?'the active surface':'the previous admission list')+' before awaiting public admission',async t=>{
 const entered=deferred(),release=deferred();let hold=false;
 const f=await fixture(t,{transport:async(route,_body,run)=>{
  if(hold&&route==='/inertia/admit'){hold=false;entered.resolve();await release.promise;}
  return run();
 }});
 t.after(()=>release.resolve());await f.pair();const h=host(f.make(),{persisted}),first=await h.pre();
 assert.match(text(persisted?h.active():slot(first.messages)),/mountain_trip/);
 hold=true;const renewing=h.pre();await entered.promise;
 assert.doesNotMatch(text(persisted?h.active():slot(first.messages)),/mountain_trip|我去爬山了/);
 await f.send({op:'role',label:'seed',role:'assistant'});release.resolve();const next=await renewing;
 assert.doesNotMatch(text(persisted?h.active():slot(next.messages)),/mountain_trip|我去爬山了/);
});

test('disabled cognitive options retain ordinary context and issue no cognitive requests',async t=>{
 const f=await fixture(t,{inertia:false,gestalt:false});await f.pair({role:'assistant'});const h=host(f.make()),decision=await h.pre();
 assert.match(text(slot(decision.messages)),/我去爬山了/);assert.doesNotMatch(text(slot(decision.messages)),/mountain_trip/);
 assert.ok(!f.calls.some(x=>/^\/(?:inertia|gestalt)\//.test(x.route)));
});

test('derived completion respects the existing context cap',async t=>{
 const f=await fixture(t,{maxContextChars:300});await f.pair();const state=await f.make().recallTurn(C,observe(),'small-budget');
 assert.ok(state.text.length<=300);assert.match(state.text,/我去爬山了/);
 assert.ok(!state.text.includes('mountain_trip')||/派生|derived/i.test(state.text));
});

test('malformed public admission fails closed',async t=>{
 const f=await fixture(t,{transport:async(route,body,run)=>route==='/inertia/admit'?{ok:true,generation:0,allowedMemoryIds:[body.memoryIds[0]]}:run()});await f.pair();
 const state=await f.make().recallTurn(C,observe(),'malformed-admission');assert.doesNotMatch(state.text,/我去爬山了|mountain_trip/);
});

test('malformed derived output never enters the final answer slot',async t=>{
 const f=await fixture(t,{transport:async(route,_body,run)=>route==='/gestalt/complete'?{ok:true,enabled:true,gestalt:{id:'forged',status:'hypothesis',evidence:false,completions:[{field:'slot',value:'FORGED_REPAIR'}]}}:run()});await f.pair();
 const h=host(f.make()),decision=await h.pre();assert.match(text(slot(decision.messages)),/我去爬山了/);assert.doesNotMatch(text(slot(decision.messages)),/FORGED_REPAIR/);
});

for(const stop of ['superseded','disposed'])test('late cognitive completion is discarded when its recall is '+stop,async t=>{
 const entered=deferred(),release=deferred();let held=false;
 const f=await fixture(t,{transport:async(route,_body,run)=>{const result=await run();if(route==='/gestalt/complete'&&!held){held=true;entered.resolve();await release.promise;}return result;}});await f.pair();
 const bridge=f.make(),old=bridge.recallTurn(C,observe(),'old-recall');await entered.promise;
 if(stop==='disposed')bridge.dispose();else {const latest=await bridge.recallTurn(C,observe('我去爬山了','2'),'new-recall');assert.match(latest.text,/我去爬山了/);}
 release.resolve();const stale=await old;assert.equal(stale.text,'');
});
