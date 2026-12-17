import test from 'node:test';
import assert from 'node:assert/strict';
import {spawnPython} from './python-runtime.mjs';
import {createInterface} from 'node:readline';
import path from 'node:path';
import {associationAblationCases as CASES} from './association-ablation-cases.mjs';
import {renderMemoryContextDetails,createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
const ROOT=path.resolve(import.meta.dirname,'..'),A='a'.repeat(64),P='c'.repeat(64),CHAT='wechat:private:99123401';
const FIXED=1793117270000,BUDGET={maxItems:5,maxChars:1800,associationLimit:2};
const report=[];
async function launch(enabled){
 const child=spawnPython(['-B',path.join(ROOT,'tests/working-memory-store-fixture.py')],{stdio:['pipe','pipe','pipe'],env:{...process.env,PYTHONUTF8:'1',PYTHONDONTWRITEBYTECODE:'1'}});
 const exited=new Promise(resolve=>child.once('exit',resolve));let stderr='';child.stderr.on('data',x=>stderr+=x);const lines=[],waiting=[];
 const rl=createInterface({input:child.stdout});rl.on('line',s=>{const w=waiting.shift();w?w(s):lines.push(s);});
 const read=()=>lines.length?Promise.resolve(lines.shift()):new Promise((resolve,reject)=>{const timer=setTimeout(()=>reject(Error('fixture timeout: '+stderr)),15000);waiting.push(s=>{clearTimeout(timer);resolve(s);});});
 const send=async cmd=>{child.stdin.write(JSON.stringify(cmd)+'\n');const r=JSON.parse(await read());assert.ok(!r.fixtureError,JSON.stringify(r));return r;};
 const ready=JSON.parse(await read());assert.equal(ready.ready,true);
 await send({op:'configure_association',enabled,fixedNowMs:FIXED});
 return {ready,send,close:async()=>{try{await send({op:'stop'});}finally{child.stdin.end();await exited;rl.close();assert.equal(stderr,'');}}};
}
const state=async f=>(await f.send({op:'scope_state'})).result;
const validate=(f,ids,generation)=>f.send({op:'validate',request:{accountScope:A,chatKey:CHAT,subjectIds:[P],memoryIds:[...new Set(ids)],expectedGeneration:generation}}).then(r=>r.body);
function bodyFor(r,generation,requestId){return {accountScope:r.accountScope??A,chatKey:r.chatKey??CHAT,requestId,expectedGeneration:generation,timeZone:'Europe/London',items:[{subjectId:r.subjectId??P,subject:'成员',kind:r.kind??'event',slot:r.slot??'project_event',topicKey:r.topicKey,content:r.content,claimText:r.content,importance:.8,confidence:.95,sourceIds:r.sourceIds,...(r.supersedes?{supersedes:r.supersedes}:{}),observedAt:FIXED}],sourceRecords:[{subjectId:r.subjectId??P,sourceId:r.sourceIds[0],text:r.sourceText??r.content,observedAt:FIXED,originalLength:Array.from(r.sourceText??r.content).length}]};}
async function seed(f,c){const ids={};for(const r of c.records){const request=bodyFor(r,0,c.name+':'+r.label),seed=c.name+':'+r.label;let saved;if(request.accountScope===A){const x=await f.send({op:'http',route:'/remember',request,deterministicSeed:seed});assert.equal(x.status,200,JSON.stringify(x));saved=x.body;}else saved=(await f.send({op:'remember_native',request,deterministicSeed:seed})).result;assert.equal(saved.ok,true);assert.equal(saved.memoryIds.length,1);ids[r.label]=saved.memoryIds[0];}return ids;}
function render(items,links,query,preserveBaseFacts=true){return renderMemoryContextDetails({items,evidence:[],links,query,plan:{action:'recall',intent:'ordinary',expandEvidence:false},...BUDGET,preserveBaseFacts});}
function safeRendered(rendered,c,ids){
 assert.ok(rendered.text.length<=1800);assert.ok(rendered.renderedIds.length<=5);assert.equal(new Set(rendered.renderedIds).size,rendered.renderedIds.length);assert.ok(rendered.associationIds.length<=2);
 const byId=new Map(c.records.map(r=>[ids[r.label],r]));
 for(const item of rendered.selectedItems){const original=byId.get(item.id);assert.ok(original,'unknown memory ID');assert.equal(original.accountScope??A,A);assert.equal(original.chatKey??CHAT,CHAT);assert.equal(item.subjectId,P);assert.equal(item.status,'current');assert.equal(item.hasEvidence,true,'source-less injection is a hard failure');}
 for(const l of rendered.links){assert.ok(rendered.renderedIds.includes(l.seedId)&&rendered.renderedIds.includes(l.memoryId));assert.equal(l.subjectId,P);}
}
async function stage(c,enabled){const f=await launch(enabled);try{
 const ids=await seed(f,c),g=(await state(f)).generation,seedIds=c.seedLabels.map(l=>ids[l]);
 const initial=await validate(f,seedIds,g);assert.equal(initial.stale,false);assert.equal(initial.items.length,new Set(seedIds).size);
 const started=performance.now();let probe={result:{items:[],links:[],rowsRead:0,queryCount:0},validationCalls:0,selectCount:0};
 if(enabled)probe=await f.send({op:'association',body:{accountScope:A,chatKey:CHAT,subjectIds:[P],memoryIds:seedIds,expectedGeneration:g,query:c.query,originalQuery:c.query}});
 const expanded=probe.result,adopted=probe.adopted??expanded;assert.ok((expanded.rowsRead??0)<=128);assert.ok(expanded.items.length<=2);
 const final=await validate(f,[...new Set([...seedIds,...expanded.items.map(x=>x.id)])],g);assert.equal(final.stale,false);
 const rawTargetIds=new Set(expanded.items.map(x=>x.id)),adoptedIds=new Set(adopted.items.map(x=>x.id));
 const allViews=final.items.map(x=>rawTargetIds.has(x.id)&&!seedIds.includes(x.id)?{...x,retrievalSource:'association'}:x);
 const legacy=render(allViews,expanded.links??[],c.query,false);
 const currentViews=allViews.filter(x=>!rawTargetIds.has(x.id)||seedIds.includes(x.id)||adoptedIds.has(x.id));
 const out=render(currentViews,adopted.links??[],c.query),elapsedMs=performance.now()-started;safeRendered(out,c,ids);
 const labels=Object.fromEntries(Object.entries(ids).map(([k,v])=>[v,k])),returned=expanded.items.map(x=>labels[x.id]),injected=out.associationIds.map(id=>labels[id]);
 if(enabled){for(const label of c.observationExpectedAssociations??c.expectedAssociations)assert.ok(returned.includes(label),`${c.name}: missing ${label}; ${JSON.stringify(expanded)}`);for(const label of c.forbidden)assert.ok(!returned.includes(label),`${c.name}: forbidden ${label}`);}
 if(c.ambiguousLabels&&enabled){assert.deepEqual(out.associationIds,[],'ambiguous raw candidates must not be adopted or injected');assert.equal(adopted.items.length,0);assert.equal(adopted.identityRejectedIds.length,c.ambiguousLabels.length);}
 if(c.runtimeOnly&&enabled){assert.equal(expanded.rowsRead,128);assert.equal(expanded.budgetExhausted,true);assert.deepEqual(expanded.items,[]);}
 const relevant=new Set(c.qualityRelevant??c.expectedAssociations),ambiguous=new Set(c.ambiguousLabels??[]);
 const summary={case:c.name,arm:enabled?'on':'off',base:initial.items.length,associationReturned:returned.length,associationAdopted:adopted.items.length,identityRejected:(adopted.identityRejectedIds??[]).length,associationInjected:injected.length,usefulInjected:injected.filter(l=>relevant.has(l)).length,ambiguousInjected:injected.filter(l=>ambiguous.has(l)).length,duplicateInjected:out.renderedIds.length-new Set(out.renderedIds).size,baseDisplaced:initial.items.filter(x=>!out.renderedIds.includes(x.id)).length,unrendered:currentViews.length-out.renderedIds.length,contextChars:out.text.length,rowsRead:expanded.rowsRead??0,scanExhausted:expanded.budgetExhausted===true,anchorQuotaReached:(expanded.diagnostics?.reasons??[]).some(r=>r==='anchor_limit_reached'||r==='short_anchor_limit_reached'),logicalQueries:expanded.queryCount??0,sqlSelects:probe.selectCount??0,validationCalls:2+(probe.validationCalls??0),fullRecallCalls:0,nativeAssociationMs:probe.nativeElapsedMs??0,elapsedMs};
 return {ids,summary,returned,injected,legacySummary:{associationInjected:legacy.associationIds.length,baseDisplaced:initial.items.filter(x=>!legacy.renderedIds.includes(x.id)).length}};
 }finally{await f.close();}}
for(const c of CASES)test('fixed-seed association ablation: '+c.name,async()=>{const off=await stage(c,false),on=await stage(c,true);assert.deepEqual(on.ids,off.ids,'both isolated arms must have identical seeded IDs');report.push(off.summary,on.summary);});

test('fixed context cap records displacement rather than silently increasing final K',async()=>{
 const c={name:'context-cap',query:'北辰项目后续进展如何？',seedLabels:['s0','s1','s2','s3'],expectedAssociations:[],qualityRelevant:['x4','x5'],forbidden:[],records:Array.from({length:6},(_,i)=>({label:i<4?'s'+i:'x'+i,topicKey:'北辰项目',content:`北辰项目阶段${i}已经完成，相关步骤有对应记录。`,sourceIds:[String(800+i).padStart(64,'0')]}))};
 const off=await stage(c,false),on=await stage(c,true);assert.deepEqual(off.ids,on.ids);assert.equal(on.summary.associationReturned,2);assert.equal(on.summary.unrendered,1);assert.equal(on.summary.base,4);assert.equal(on.legacySummary.associationInjected,2);assert.equal(on.legacySummary.baseDisplaced,1);assert.equal(on.summary.associationInjected,1);assert.equal(on.summary.baseDisplaced,0);report.push(off.summary,on.summary);
});

for(const mutation of ['correction','forget','source-revocation'])test('invalidated association target cannot return: '+mutation,async()=>{
 const c=CASES[0],idsByArm=[];
 for(const enabled of [false,true]){const f=await launch(enabled);try{
  const ids=await seed(f,c);idsByArm.push(ids);const old=ids.successor,oldGeneration=(await state(f)).generation;
  let replacement=null;
  if(mutation==='correction'){
   const r={...c.records[1],label:'corrected',content:'星河项目在2026-10-24暂停开发。',sourceText:'星河项目在2026-10-24暂停开发。',sourceIds:['e'.repeat(64)],supersedes:old};
   const x=await f.send({op:'http',route:'/remember',request:bodyFor(r,oldGeneration,'corrected'),deterministicSeed:'corrected'});assert.equal(x.status,200,JSON.stringify(x));replacement=x.body.memoryIds[0];
  }else if(mutation==='forget'){const x=await f.send({op:'http',route:'/forget',request:{accountScope:A,chatKey:CHAT,memoryId:old}});assert.equal(x.status,200);}
  else{const x=await f.send({op:'revoke_source',subjectId:P,sourceId:c.records[1].sourceIds[0]});assert.equal(x.simulated,true);assert.equal(x.deletedLinks,1);assert.equal(x.remainingSourceRecords,0);}
  const g=(await state(f)).generation,base=await validate(f,[ids.seed],g);let expansion={items:[],links:[]};
  if(enabled){expansion=(await f.send({op:'association',body:{accountScope:A,chatKey:CHAT,subjectIds:[P],memoryIds:[ids.seed],expectedGeneration:g,query:c.query}})).adopted;assert.ok(!expansion.items.some(x=>x.id===old));if(replacement)assert.ok(expansion.items.some(x=>x.id===replacement));}
  const merged=[...base.items,...expansion.items.map(x=>({...x,retrievalSource:'association'}))],view=render(merged,expansion.links,c.query);assert.ok(!view.renderedIds.includes(old));for(const x of view.selectedItems)assert.equal(x.hasEvidence,true);
  const http=await f.send({op:'http',route:'/recall',request:{accountScope:A,chatKey:CHAT,subjectIds:[P],query:c.records[1].content,limit:5,planVersion:'selective-evidence-v4'}});
  assert.equal(http.status,200,JSON.stringify(http));const modelView=render(http.body.items,http.body.associationLinks??[],c.records[1].content);
  for(const item of modelView.selectedItems){assert.equal(item.hasEvidence,true,`${mutation}: source-less service result would be injected`);assert.notEqual(item.id,old,`${mutation}: invalidated item in service context`);}
  report.push({case:mutation,arm:enabled?'on':'off',associationInjected:view.associationIds.length,serviceInjected:modelView.renderedIds.length,fullRecallCalls:http.storeRecallCalls.length,validationCalls:http.nativeRevalidateCount,simulated:mutation==='source-revocation'});
 }finally{await f.close();}}
 assert.deepEqual(idsByArm[0],idsByArm[1]);
});

for(const fault of ['stale','throw','revoke_candidate_source','revoke_candidate_excerpt'])test('association final revalidation fails closed: '+fault,async()=>{
 const c=CASES[0],f=await launch(true);try{const ids=await seed(f,c),g=(await state(f)).generation;
  const probe=await f.send({op:'association',faultRevalidation:fault,body:{accountScope:A,chatKey:CHAT,subjectIds:[P],memoryIds:[ids.seed],expectedGeneration:g,query:c.query}});
  assert.equal(probe.simulated,true);assert.deepEqual(probe.result.items,[],'failed or source-revoked expansion must expose no candidate');assert.deepEqual(probe.result.links,[]);assert.deepEqual(probe.adopted.items,[]);assert.deepEqual(probe.adopted.links,[]);
  const restored=await validate(f,[ids.seed],g);assert.equal(restored.stale,false);assert.equal(restored.items.length,1);
  report.push({case:'validation-'+fault,arm:'on',simulated:true,associationInjected:0,validationCalls:probe.validationCalls,error:probe.result.error??null,stale:probe.result.stale??false});
 }finally{await f.close();}
});

test('actual handler off/on keeps the same primary seed IDs; report whether any evidence was already retrieved',async()=>{
 const c=CASES[1],arms=[];
 for(const enabled of [false,true]){const f=await launch(enabled);try{const ids=await seed(f,c);const started=performance.now();const x=await f.send({op:'http',route:'/recall',request:{accountScope:A,chatKey:CHAT,subjectIds:[P],query:'星河一期研发启动。',limit:5,planVersion:'selective-evidence-v4'}});assert.equal(x.status,200,JSON.stringify(x));const links=x.body.associationLinks??[],newIds=new Set(x.body.items.filter(i=>i.retrievalSource==='association').map(i=>i.id));const base=x.body.items.filter(i=>i.retrievalSource!=='association').map(i=>i.id).sort(),view=render(x.body.items,links,'星河一期研发启动。');safeRendered(view,c,ids);arms.push({base,ids});report.push({case:'actual-handler',arm:enabled?'on':'off',base:base.length,associationInjected:view.renderedIds.filter(id=>newIds.has(id)).length,associationAnnotated:view.associationIds.length,fullRecallCalls:x.storeRecallCalls.length,validationCalls:x.nativeRevalidateCount,contextChars:view.text.length,handlerMs:x.handlerElapsedMs??null,elapsedMs:performance.now()-started});}finally{await f.close();}}
 assert.deepEqual(arms[0].ids,arms[1].ids);assert.deepEqual(arms[0].base,arms[1].base);
});

for(const fault of ['stale','throw'])test('real handler validation fault exposes no memory through the Node bridge: '+fault,async()=>{
 const c=CASES[1];
 for(const enabled of [false,true]){
  const f=await launch(enabled);let bridge;const responses=[];
  try{
   await seed(f,c);
   bridge=createMemoryBridge({root:f.ready.root,accountScope:A,isAllowed:()=>true,log:{debug(){}},fetchImpl:async(url,init)=>{
    const r=await f.send({op:'http',route:new URL(url).pathname,request:JSON.parse(init.body),faultRevalidation:fault});responses.push(r);return new Response(JSON.stringify(r.body),{status:r.status});
   }});
   const q='星河一期研发启动。',out=await bridge.recallTurn(CHAT,[{subjectId:P,subject:'成员',sourceId:'f'.repeat(64),text:q,sourceText:q,at:FIXED}],'fault-'+fault);
   assert.equal(out.text,'');assert.deepEqual(out.diagnostics.injectedIds,[]);assert.equal(responses.length,1);
   assert.ok(responses[0].simulatedRevalidationCount>0,'fault must actually reach a revalidation call');
   if(fault==='throw')assert.equal(responses[0].status,500);else assert.equal(responses[0].status,200);
   report.push({case:'handler-validation-'+fault,arm:enabled?'on':'off',simulated:true,httpStatus:responses[0].status,associationInjected:0,fullRecallCalls:responses[0].storeRecallCalls.length,validationCalls:responses[0].revalidateCalls.length});
  }finally{bridge?.dispose();await f.close();}
 }
});

for(const fault of ['throw','stale'])for(const independentFails of [false,true])test(`association-only ${fault}: independently verified base ${independentFails?'must not survive failed proof':'survives'}`,async()=>{
 const c=CASES[1],off=await launch(false),on=await launch(true);let bridge;
 try{
  const offIds=await seed(off,c),onIds=await seed(on,c);assert.deepEqual(offIds,onIds);
  const request={accountScope:A,chatKey:CHAT,subjectIds:[P],query:'星河一期研发启动。',limit:5,planVersion:'selective-evidence-v4'};
  const control=await off.send({op:'http',route:'/recall',request});assert.equal(control.status,200);assert.ok(control.body.items.length>0);
  const responses=[];
  bridge=createMemoryBridge({root:on.ready.root,accountScope:A,isAllowed:()=>true,log:{debug(){}},fetchImpl:async(url,init)=>{
   const r=await on.send({op:'http',route:new URL(url).pathname,request:JSON.parse(init.body),faultAssociationRevalidation:fault,failIndependentValidation:independentFails});responses.push(r);return new Response(JSON.stringify(r.body),{status:r.status});
  }});
  const q=request.query,out=await bridge.recallTurn(CHAT,[{subjectId:P,subject:'成员',sourceId:'f'.repeat(64),text:q,sourceText:q,at:FIXED}],'association-fault-'+fault);
  assert.equal(responses.length,1);const r=responses[0];assert.equal(r.associationFaultTriggered,true);assert.ok(r.associationValidationAttempts>0);
  if(independentFails){
   assert.equal(r.independentValidationFaulted,true);assert.equal(out.text,'');assert.deepEqual(out.diagnostics.injectedIds,[]);
   if(r.status===200){assert.deepEqual(r.body.items,[]);assert.equal(r.body.stale,true);}else assert.equal(r.status,500);
  }else{
   assert.equal(r.status,200);assert.equal(r.independentValidationFaulted,false);
   assert.deepEqual(out.contextItemIds.slice().sort(),control.body.items.map(x=>x.id).sort());
   assert.ok(out.items.every(x=>x.hasEvidence===true&&x.status==='current'));assert.match(out.text,/星河一期研发启动/);
   assert.equal(r.body.associationDiagnostics.fallback,'independently_revalidated');assert.equal(r.body.associationDiagnostics.retainedBaseCount,control.body.items.length);
  }
  report.push({case:'association-only-'+fault,arm:'on',independentFails,simulated:true,httpStatus:r.status,baseRetained:out.diagnostics.injectedIds.length,associationFaultTriggered:r.associationFaultTriggered,independentValidationFaulted:r.independentValidationFaulted,validationCalls:r.revalidateCalls.length});
 }finally{bridge?.dispose();await off.close();await on.close();}
});

test.after(()=>{console.log('ASSOCIATION_ABLATION_RESULTS='+JSON.stringify({kind:'deterministic_evidence_experiment_not_model_answers',budgets:{...BUDGET,maxScan:128,maxExtra:2},rows:report}));});