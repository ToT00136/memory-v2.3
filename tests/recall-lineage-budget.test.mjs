// New coverage: diagnostics off/on crossed with actual association off/on.
// Reuses existing corpus; records source/selection events, not invented model runs.
import test from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import {spawnPython} from './python-runtime.mjs';
import {createInterface} from 'node:readline';
import {associationAblationCases} from './association-ablation-cases.mjs';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';

const ROOT=path.resolve(import.meta.dirname,'..'),A='a'.repeat(64),P='c'.repeat(64),CHAT='wechat:private:99123401',FIXED=1793117270000;
const budgets={candidateLimit:12,contextLimit:5,maxContextChars:1800,associationLimit:2,maxScan:128};
async function fixture(enabled){
 const child=spawnPython(['-B',path.join(ROOT,'tests/working-memory-store-fixture.py')],{windowsHide:true,stdio:['pipe','pipe','pipe'],env:{...process.env,PYTHONUTF8:'1',PYTHONDONTWRITEBYTECODE:'1'}});
 const exited=new Promise(resolve=>child.once('exit',resolve)),rl=createInterface({input:child.stdout}),queue=[],pending=[];let stderr='';child.stderr.setEncoding('utf8').on('data',x=>stderr+=x);rl.on('line',x=>{const next=pending.shift();next?next(x):queue.push(x);});
 const read=()=>queue.length?Promise.resolve(queue.shift()):new Promise((resolve,reject)=>{const t=setTimeout(()=>reject(Error('fixture timeout '+stderr)),15000);pending.push(x=>{clearTimeout(t);resolve(x);});});
 const send=async data=>{child.stdin.write(JSON.stringify(data)+'\n');const out=JSON.parse(await read());assert.equal(out.fixtureError,undefined,JSON.stringify(out));return out;};
 const ready=JSON.parse(await read());assert.equal(ready.ready,true);await send({op:'configure_association',enabled,fixedNowMs:FIXED});
 return {ready,send,async close(){try{await send({op:'stop'});}finally{child.stdin.end();await exited;rl.close();assert.equal(stderr,'');}}};
}
async function arm(c,association,diagnostic){
 const fx=await fixture(association);let bridge;
 try{
  const receipts=[];for(const record of c.records){
   const requestId=c.name+':'+record.label,sourceId=record.sourceIds[0],content=record.content,raw=record.sourceText??content;
   const written=await fx.send({op:'http',route:'/remember',deterministicSeed:requestId,request:{accountScope:A,chatKey:CHAT,requestId,expectedGeneration:0,timeZone:'Europe/London',items:[{subjectId:P,subject:'合成成员',kind:record.kind??'event',slot:record.slot??'project_event',topicKey:record.topicKey,content,claimText:content,importance:.8,confidence:.95,sourceIds:[sourceId],observedAt:FIXED}],sourceRecords:[{subjectId:P,sourceId,text:raw,observedAt:FIXED,originalLength:Array.from(raw).length}]}});
   assert.equal(written.status,200,JSON.stringify(written));assert.equal(written.body.memoryIds.length,1);receipts.push({requestId,sourceId,memoryId:written.body.memoryIds[0],databaseGeneration:written.body.generation});
  }
  const knownIds=new Set(receipts.map(x=>x.memoryId)),calls=[];
  const config={memory:{enabled:true,maxContextChars:1800,emotion:{enabled:false},journal:{enabled:false},wormhole:{enabled:association,limit:2},retrieval:{enabled:true,candidateLimit:12,contextLimit:5,implicitLimit:2,explicitLimit:5,evidenceLimit:0,evidenceChars:0,minRerankScore:.05},reranker:{enabled:false},organization:{enabled:false},arbiter:{enabled:false},timeZone:'Europe/London',timeoutMs:1500},wechat:{whitelist:{private:[99123401],groups:[]}}};
  bridge=createMemoryBridge({root:fx.ready.root,accountScope:A,config,isAllowed:()=>true,log:{debug(){}},fetchImpl:async(url,init)=>{const route=new URL(url).pathname,body=JSON.parse(init.body),out=await fx.send({op:'http',route,request:body,captureAssociation:association&&route==='/recall'});calls.push({route,body,out});return new Response(JSON.stringify(out.body),{status:out.status});}});
  const query=c.records.find(x=>x.label==='seed').content;
  const state=await bridge.recallTurn(CHAT,[{subjectId:P,subject:'合成成员',sourceId:'f'.repeat(64),text:query,sourceText:query,at:FIXED}],'lineage-query',{includeDiagnostics:diagnostic});
  assert.equal(calls.length,1);assert.equal(calls[0].route,'/recall');const observed=calls[0].out;assert.equal(observed.status,200);
  const primaryIds=[...new Set(observed.storeRecallCalls.flatMap(x=>x.returnedIds))],returnedIds=observed.body.items.map(x=>x.id),rawIds=[...new Set((observed.observedAssociationRaw??[]).flatMap(x=>x.result.items.map(y=>y.id)))],adoptedIds=[...new Set((observed.body.associationLinks??[]).map(x=>x.memoryId))],rejectedIds=observed.body.associationDiagnostics?.identityRejectedIds??[];
  assert.ok(primaryIds.length>0,'real direct retrieval must reach a seed');for(const id of [...primaryIds,...returnedIds,...rawIds,...adoptedIds,...rejectedIds,...state.contextItemIds])assert.ok(knownIds.has(id),'unknown lineage ID');
  assert.ok(adoptedIds.every(id=>rawIds.includes(id)));assert.ok(state.contextItemIds.every(id=>returnedIds.includes(id)));assert.ok(state.associationItemIds.every(id=>adoptedIds.includes(id)));assert.ok(rejectedIds.every(id=>!state.contextItemIds.includes(id)));assert.equal(new Set(state.contextItemIds).size,state.contextItemIds.length);
  assert.deepEqual(state.diagnostics.injectedIds,state.contextItemIds);assert.ok(state.contextItemIds.length<=5);assert.ok(state.associationItemIds.length<=2);assert.ok(state.text.length<=1800);assert.ok((observed.body.associationDiagnostics?.rowsRead??0)<=128);assert.doesNotMatch(state.text+state.replyBoundary,/recallDiagnostics|traceTruncated|identityRejectedIds/);
  for(const item of observed.body.items){assert.equal(item.subjectId,P);assert.equal(item.status,'current');assert.equal(item.hasEvidence,true);}
  // Post-request evidence audit is explicit test I/O, not part of recall timing
  // or an extra retrieval hidden in the measured request.
  const evidence=await fx.send({op:'http',route:'/evidence',request:{accountScope:A,chatKey:CHAT,subjectIds:[P],memoryIds:returnedIds,expectedGeneration:state.generation,limit:8,maxChars:4000}});assert.equal(evidence.status,200);
  for(const id of returnedIds){const receipt=receipts.find(x=>x.memoryId===id);assert.ok(evidence.body.items.some(x=>x.subjectId===P&&x.sourceId===receipt.sourceId&&(x.memoryId===id||x.memoryIds?.includes(id))));}
  const stats=await fx.send({op:'http',route:'/stats',request:{accountScope:A,chatKey:CHAT}});assert.equal(stats.status,200);assert.equal(stats.body.active,c.records.length,'derived association must not become another stored fact');
  const normalized=structuredClone(state);delete normalized.recallDiagnostics;const request=structuredClone(calls[0].body);delete request.includeDiagnostics;
  return {receipts,normalized,request,nativeCalls:observed.storeRecallCalls,validations:observed.revalidateCalls,validationCount:observed.nativeRevalidateCount,primaryIds,returnedIds,rawIds,adoptedIds,rejectedIds,injectedIds:state.contextItemIds,associationInjectedIds:state.associationItemIds,contextChars:state.text.length,rowsRead:observed.body.associationDiagnostics?.rowsRead??0,queryCount:observed.body.associationDiagnostics?.queryCount??0,diagnosticPresent:'recallDiagnostics' in state,modelRunRef:null,modelStage:'not_run',extraEvidenceAuditCalls:1,extraStatsAuditCalls:1};
 }finally{bridge?.dispose();await fx.close();}
}

for(const name of ['cross-topic-shared-entity','same-name-lexical-ambiguity'])test('actual source/selection lineage and fixed budgets survive diagnostic toggle: '+name,async()=>{
 const c=associationAblationCases.find(x=>x.name===name),results=[];
 for(const association of [false,true]){
  const off=await arm(c,association,false),on=await arm(c,association,true);results.push(off,on);
  assert.deepEqual(on.receipts,off.receipts);assert.deepEqual(on.request,off.request);assert.deepEqual(on.normalized,off.normalized);assert.deepEqual(on.nativeCalls,off.nativeCalls);assert.deepEqual(on.validations,off.validations);assert.equal(on.validationCount,off.validationCount);assert.deepEqual(on.rawIds,off.rawIds);assert.deepEqual(on.adoptedIds,off.adoptedIds);assert.deepEqual(on.injectedIds,off.injectedIds);assert.equal(off.diagnosticPresent,false);assert.equal(on.diagnosticPresent,true);
 }
 assert.ok(results.every(x=>JSON.stringify(x.receipts)===JSON.stringify(results[0].receipts)));assert.deepEqual(results[2].primaryIds,results[0].primaryIds);assert.ok(results[0].injectedIds.every(id=>results[2].injectedIds.includes(id)),'association cannot displace a directly injected base fact');
 if(name==='cross-topic-shared-entity')assert.ok(results[2].associationInjectedIds.length>0,'the positive arm must actually use association');
 else{assert.ok(results[2].rawIds.length>0,'the negative arm must actually read the decoys');assert.ok(results[2].rejectedIds.length>0);assert.deepEqual(results[2].associationInjectedIds,[]);}
 console.log('RECALL_LINEAGE_MATRIX='+JSON.stringify({case:name,kind:'synthetic_actual_handler_not_model_answers',sourceFactRefs:results[0].receipts,budgets,arms:results.map((x,i)=>({association:i>=2,diagnostics:i%2===1,databaseGeneration:x.receipts[0].databaseGeneration,primaryIds:x.primaryIds,rawIds:x.rawIds,adoptedIds:x.adoptedIds,rejectedIds:x.rejectedIds,injectedIds:x.injectedIds,contextChars:x.contextChars,rowsRead:x.rowsRead,queryCount:x.queryCount,validationCalls:x.validationCount,modelStage:x.modelStage,modelRunRef:x.modelRunRef,recallRequests:1,extraEvidenceAuditCalls:x.extraEvidenceAuditCalls,extraStatsAuditCalls:x.extraStatsAuditCalls}))}));
});
