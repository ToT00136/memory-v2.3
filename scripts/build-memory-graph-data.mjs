#!/usr/bin/env node
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import {spawn} from 'node:child_process';
import {createInterface} from 'node:readline';
import {fileURLToPath} from 'node:url';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';

if (process.argv.length !== 2) throw new Error('This builder accepts no arguments; it always uses its isolated synthetic fixture.');

const HERE=path.dirname(fileURLToPath(import.meta.url));
const ROOT=path.resolve(HERE,'..');
const PY=path.join(ROOT,'runtime','python313','python.exe');
const FIXTURE=path.join(ROOT,'tests','working-memory-store-fixture.py');
const DEST=path.join(ROOT,'visualization','memory-graph','data.js');
const ACCOUNT_A='a'.repeat(64),ACCOUNT_B='b'.repeat(64),SUBJECT_P='c'.repeat(64),SUBJECT_Q='d'.repeat(64);
const PRIVATE='wechat:private:99123401',GROUP='wechat:group:99123403';
const FIXED_NOW=1793117270000;
const SCOPE={
  ap:{id:'scope:A-private-P',account:ACCOUNT_A,chat:PRIVATE,subject:SUBJECT_P,label:'Account A · private · member P'},
  aq:{id:'scope:A-private-Q',account:ACCOUNT_A,chat:PRIVATE,subject:SUBJECT_Q,label:'Account A · private · member Q'},
  ag:{id:'scope:A-group-P',account:ACCOUNT_A,chat:GROUP,subject:SUBJECT_P,label:'Account A · group · member P'},
  bp:{id:'scope:B-private-P',account:ACCOUNT_B,chat:PRIVATE,subject:SUBJECT_P,label:'Account B · private · member P'},
};
const CONFIG={memory:{enabled:true,maxContextChars:1800,halfLifeDays:14,timeZone:'Europe/London',timeoutMs:800,
  extractTimeoutMs:1500,minCharsToExtract:8,emotion:{enabled:false},wormhole:{enabled:true,limit:2},
  retrieval:{enabled:true,candidateLimit:12,implicitLimit:2,explicitLimit:5,contextLimit:5,evidenceLimit:0,evidenceChars:0,minRerankScore:.05,explicitMinRerankScore:.005},
  chats:{[PRIVATE]:true,[GROUP]:true}},
  wechat:{whitelist:{private:['99123401','99123402'],groups:['99123403']}}};

function sourceId(n){return BigInt(n).toString(16).padStart(64,'0');}
function apiMemoryId(value){return typeof value==='string'&&value?`memory:${value}`:null;}
function topicId(scopeId,topic){return `topic:${scopeId}:${Buffer.from(topic,'utf8').toString('hex')}`;}
function isoTimestamp(value){return Number.isFinite(value)?new Date(value).toISOString():null;}

async function launchFixture(){
  const child=spawn(PY,['-B',FIXTURE],{stdio:['pipe','pipe','pipe']});
  const lines=createInterface({input:child.stdout}),buffer=[],waiters=[];let stderr='';
  child.stderr.setEncoding('utf8').on('data',chunk=>stderr+=chunk);
  lines.on('line',line=>{const waiter=waiters.shift();if(waiter)waiter.resolve(line);else buffer.push(line);});
  const readLine=label=>buffer.length?Promise.resolve(buffer.shift()):new Promise((resolve,reject)=>{
    const timer=setTimeout(()=>reject(new Error(`fixture timeout (${label}); ${stderr}`)),10000);
    waiters.push({resolve:value=>{clearTimeout(timer);resolve(value);}});
  });
  const send=async command=>{
    if(child.exitCode!==null)throw new Error(`fixture exited ${child.exitCode}; ${stderr}`);
    child.stdin.write(JSON.stringify(command)+'\n');
    return JSON.parse(await readLine(command.op==='http'?command.route:command.op));
  };
  const ready=JSON.parse(await readLine('ready'));
  if(!ready.ready)throw new Error('fixture did not become ready');
  try{await send({op:'configure_association',enabled:true,fixedNowMs:FIXED_NOW});}
  catch(error){try{child.kill();}catch{};throw error;}
  return {child,ready,send,close:async()=>{
    try{await send({op:'stop'});}catch{}
    child.stdin.end();
    if(child.exitCode===null)await new Promise(resolve=>child.once('exit',resolve));
    lines.close();
  }};
}

async function http(fx,scope,route,payload,seed){
  const request={accountScope:scope.account,chatKey:scope.chat,...payload};
  const response=await fx.send({op:'http',route,request,...(seed?{deterministicSeed:seed}:{})});
  assert.equal(response.status,200,`${route} failed: ${JSON.stringify(response.body)}`);
  return response.body;
}

async function remember(fx,scope,{n,content,topic,raw,slot='project_event',kind='event',supersedes,backed=true,native=false}){
  const sid=sourceId(n),item={subjectId:scope.subject,subject:'Synthetic member',kind,slot,content,topicKey:topic,sourceIds:[sid]};
  if(supersedes)item.supersedes=supersedes;
  if(backed)item.claimText=raw;
  const request={accountScope:scope.account,chatKey:scope.chat,requestId:`graph-${n}-${scope.id}`,
    expectedGeneration:0,items:[item],...(backed?{sourceRecords:[{subjectId:scope.subject,sourceId:sid,text:raw,observedAt:FIXED_NOW,originalLength:raw.length}]}:{})};
  const result=native
    ?(await fx.send({op:'remember_native',request,deterministicSeed:`graph-seed-${n}-${scope.id}`})).result
    :(await http(fx,scope,'/remember',request,`graph-seed-${n}-${scope.id}`));
  assert.ok(result.ok,`remember failed: ${JSON.stringify(result)}`);
  assert.equal(result.memoryIds.length,1);
  return {id:result.memoryIds[0],sourceId:sid};
}

async function snapshot(fx,scope){
  const response=await fx.send({op:'scope_snapshot',account:scope.account,chat:scope.chat,subjectIds:[scope.subject]});
  assert.equal(response.ok,true,'scope_snapshot failed');
  return response.result;
}

async function directRecall(fx,scope,query,scenarioId){
  if(scope.account!==ACCOUNT_A)return {query:'',items:[],contextItemIds:[],diagnostics:{contextChars:0},elapsedMs:0,apiRecallIds:[],note:'Account B scenario is only a read-only native synthetic storage snapshot; no HTTP recall route was invoked or authorized.'};
  const responses=[];const bridge=createMemoryBridge({root:fx.ready.root,accountScope:scope.account,config:CONFIG,isAllowed:()=>true,log:{debug(){}},
    fetchImpl:async(url,init)=>{
      const route=new URL(String(url)).pathname;
      const response=await fx.send({op:'http',route,request:JSON.parse(init.body),...(route==='/recall'?{captureAssociation:true}:{})});
      if(route==='/recall')responses.push(response);
      return new Response(JSON.stringify(response.body),{status:response.status,headers:{'content-type':'application/json'}});
    }});
  const start=performance.now();
  try{
    const source=sourceId(900000+scenarioId.length+scenarioId.charCodeAt(0));
    const state=await bridge.recallTurn(scope.chat,[{subjectId:scope.subject,sourceId:source,subject:'Synthetic member',text:query,sourceText:query,at:FIXED_NOW}],`graph-query-${scenarioId}`);
    const response=responses.at(-1)??{};const body=response.body??{};const observed=response.observedAssociationRaw?.at(-1)??null;
    const apiRecallIds=[...new Set((response.storeRecallCalls??[]).flatMap(x=>x.returnedIds??[]))];
    const adoptedLinks=body.associationLinks??[];
    return {query,items:state.items,contextItemIds:state.contextItemIds,diagnostics:state.diagnostics,elapsedMs:performance.now()-start,
      handlerElapsedMs:response.handlerElapsedMs??null,apiRecallIds,rawAssociationResult:observed?.result??null,rawAssociationElapsedMs:observed?.rawElapsedMs??null,
      associationCallCount:(response.observedAssociationRaw??[]).length,storeRecallCallCount:(response.storeRecallCalls??[]).length,
      recallRequestCount:responses.length,adoptionCallCount:Number.isInteger(body.associationDiagnostics?.identityValidationCalls)?1:0,
      identityValidationCalls:body.associationDiagnostics?.identityValidationCalls??0,
      adoptedAssociationLinks:adoptedLinks,plan:state.plan};
  }finally{bridge.dispose();}
}

function graphFromSnapshot({scenarioId,scope,state,snapshot:shot,query,trace,notes=[]}){
  const nodes=[],edges=[];const known=new Set();
  const addNode=node=>{if(!node||!node.id||known.has(node.id))return;known.add(node.id);nodes.push(node);};
  const addEdge=edge=>{if(edge&&edge.from&&edge.to)edges.push({id:`edge:${scenarioId}:${edges.length}`,scopeId:scope.id,evidenceIds:[],accepted:true,...edge});};
  const memoryById=new Map();
  for(const row of shot.memories){
    const id=apiMemoryId(row.id);memoryById.set(row.id,id);
    const status=row.archived?'archived':row.status??(row.active?'current':'superseded');
    addNode({id,scopeId:scope.id,type:'memory',recordType:row.kind,label:row.content,status,content:row.content,topicKey:row.topicKey??null,
      memoryId:row.id,hasEvidence:row.hasEvidence===true,...(row.hasEvidence===true&&Number.isFinite(row.confidence)?{confidence:row.confidence}:{}),observedAt:isoTimestamp(row.observedAt),createdAt:isoTimestamp(row.createdAt),updatedAt:isoTimestamp(row.updatedAt),
      eventStart:row.temporal?.eventStart??null,eventEnd:row.temporal?.eventEnd??null,supersedes:row.supersedes??null,supersededBy:row.supersededBy??null});
    if(row.topicKey){const tid=topicId(scope.id,row.topicKey);addNode({id:tid,scopeId:scope.id,type:'topic',recordType:'episode_topic',label:row.topicKey,topicKey:row.topicKey});addEdge({from:id,to:tid,type:'topic_member',label:'topic'});}
  }
  for(const row of shot.sources){
    const id=`source:${row.sourceId}`;addNode({id,scopeId:scope.id,type:'source',recordType:'source_record',label:'Synthetic source excerpt',sourceId:row.sourceId,
      sourceText:row.text,observedAt:isoTimestamp(row.observedAt),sourceStart:row.sourceStart,sourceLength:row.sourceLength,truncated:row.truncated});
    for(const rawId of row.memoryIds){const from=memoryById.get(rawId);if(from)addEdge({from,to:id,type:'supports',label:'source evidence',evidenceIds:[id]});}
  }
  for(const row of shot.memories){if(row.supersedes&&memoryById.has(row.supersedes))addEdge({from:memoryById.get(row.id),to:memoryById.get(row.supersedes),type:'supersedes',label:'corrects prior version'});}
  for(const item of shot.tombstones){
    const memoryId=apiMemoryId(item.memory_id),id=memoryId;
    addNode({id,scopeId:scope.id,type:'tombstone',recordType:'memory_forget',status:'deleted',label:'Forgotten memory (content unavailable)',memoryId:item.memory_id,tombstoneAt:isoTimestamp(item.forgotten_at),generation:item.generation});
  }
  for(const item of shot.sourceRecordTombstones){
    const id=`tombstone:source:${item.source_id}`;
    addNode({id,scopeId:scope.id,type:'tombstone',recordType:'source_revocation',status:'revoked',label:'Revoked source excerpt (text unavailable)',sourceId:item.source_id,tombstoneAt:isoTimestamp(item.revoked_at),generation:item.generation});
  }
  const queryNodeId=Object.hasOwn(trace,'queryNodeId')?trace.queryNodeId:(state==='empty'?null:`query:${scenarioId}`);
  if(queryNodeId)addNode({id:queryNodeId,scopeId:scope.id,type:'query',recordType:'retrieval_query',label:query,content:query});
  const retrievedIds=[...new Set((trace.retrievedIds??[]).filter(Boolean))];
  const rawIds=[...new Set((trace.rawAssociationIds??[]).filter(Boolean))];
  const adoptedIds=[...new Set((trace.adoptedIds??[]).filter(Boolean))];
  const injectedIds=[...new Set((trace.injectedIds??[]).filter(Boolean))];
  for(const mid of retrievedIds){const to=memoryById.get(mid);if(queryNodeId&&to)addEdge({from:queryNodeId,to,type:'retrieval',label:'retrieved'});}
  const rawLinks=trace.rawLinks??[],adoptedLinks=trace.adoptedLinks??[];
  for(const link of rawLinks){const from=memoryById.get(link.seedId),to=memoryById.get(link.memoryId);if(from&&to)addEdge({from,to,type:'association_raw',label:link.anchor??'raw association',basis:link.linkType,evidenceIds:[],accepted:adoptedIds.includes(link.memoryId)});}
  for(const link of adoptedLinks){const from=memoryById.get(link.seedId),to=memoryById.get(link.memoryId);if(from&&to)addEdge({from,to,type:'association_adopted',label:link.anchor??'adopted association',basis:link.linkType,evidenceIds:[],accepted:true});}
  for(const mid of injectedIds){const to=memoryById.get(mid);if(queryNodeId&&to)addEdge({from:queryNodeId,to,type:'injected',label:state==='unbacked'?'Legacy source-ID-only item injected; excerpt missing, unverified':'rendered into context',basis:state==='unbacked'?'legacy-no-excerpt':null});}
  return {id:scenarioId,label:scenarioId.replaceAll('-',' '),state,scopeId:scope.id,snapshotAt:new Date().toISOString(),query,
    notes, nodes, edges,trace:{queryNodeId,retrievedIds:retrievedIds.map(apiMemoryId).filter(Boolean),rawAssociationIds:rawIds.map(apiMemoryId).filter(Boolean),
      adoptedIds:adoptedIds.map(apiMemoryId).filter(Boolean),injectedIds:injectedIds.map(apiMemoryId).filter(Boolean),steps:trace.steps??[]}};
}

async function buildScenario({id,label=id,state,scope,seedFacts=[],native=false,unbacked=false,correction,deleteSubject=false,revokeSource=false,
  query='星河计划现在有什么进展？',notes=[]}={}){
  const fx=await launchFixture();
  try{
    const seeded=[];
    for(const fact of seedFacts)seeded.push(await remember(fx,scope,{...fact,native}));
    if(unbacked){
      const fact=await remember(fx,scope,{n:seedFacts.length?seedFacts.at(-1).n+1:8801,content:'月光计划演示定在周四',topic:'月光计划演示',raw:'月光计划演示定在周四。',backed:false,native});seeded.push(fact);
    }
    if(correction){
      const target=seeded[correction.targetIndex??0];
      assert.ok(target,'correction target memory missing');
      const corrected=await remember(fx,scope,{...correction.fact,supersedes:target.id,native});seeded.push(corrected);
    }
    if(deleteSubject){await http(fx,scope,'/forget',{subjectId:scope.subject});}
    if(revokeSource){
      const target=seeded.at(-1);assert.ok(target,'revocation target missing');
      const response=await fx.send({op:'revoke_source',account:scope.account,chat:scope.chat,subjectId:scope.subject,sourceId:target.sourceId});
      assert.equal(response.ok,true);notes=[...notes,'Source revocation is simulated by scoped test SQL DELETE of the source link; content is not restored into the graph.'];
    }
    const recall=await directRecall(fx,scope,query,id);
    if(state==='unbacked'&&(recall.contextItemIds??[]).length){
      notes=[...notes,'旧格式仅来源ID无原文，实际仍被注入：兼容差异，不代表已核实'];
    }
    const snapshotStarted=performance.now();
    const shot=await snapshot(fx,scope);
    const snapshotElapsedMs=performance.now()-snapshotStarted;
    const raw=recall.rawAssociationResult??{};const adoptedLinks=recall.adoptedAssociationLinks??[];
    const trace={retrievedIds:recall.apiRecallIds??[],rawAssociationIds:(raw.items??[]).map(x=>x.id),adoptedIds:adoptedLinks.map(x=>x.memoryId),
      injectedIds:recall.contextItemIds??[],rawLinks:raw.links??[],adoptedLinks,steps:[]};
    if(recall.associationCallCount)trace.steps.push({name:'association_raw',count:recall.associationCallCount,elapsedMs:recall.rawAssociationElapsedMs});
    if(recall.adoptionCallCount){
      trace.steps.push({name:'association_adopted',count:recall.adoptionCallCount,elapsedMs:null});
      trace.steps.push({name:'association_identity_validation',count:recall.identityValidationCalls,elapsedMs:null});
    }
    if(scope.account===ACCOUNT_B)trace.steps.push({name:'native_scope_snapshot',count:shot.memories.length,elapsedMs:snapshotElapsedMs});
    else {
      if(recall.storeRecallCallCount)trace.steps.push({name:'store_recall',count:recall.storeRecallCallCount,elapsedMs:null});
      if(recall.recallRequestCount)trace.steps.push({name:'memory_recall_and_render',count:recall.recallRequestCount,elapsedMs:recall.elapsedMs??null});
    }
    if(recall.note)notes=[...notes,recall.note];
    return graphFromSnapshot({scenarioId:id,scope,state,snapshot:shot,query:scope.account===ACCOUNT_B?'':query,trace:scope.account===ACCOUNT_B?{...trace,queryNodeId:null}:trace,notes});
  }finally{await fx.close();}
}

const FIXTURE_FACTS=[
  {n:101,content:'星河一期研发启动',topic:'星河一期研发',raw:'星河一期研发于2026-10-20启动。'},
  {n:102,content:'星河一期上线完成',topic:'星河一期上线',raw:'星河一期上线主题：于2026-10-24完成上线。'},
];
const factsFor=(scopeKey)=>FIXTURE_FACTS.map((fact,index)=>({...fact,n:1000+Object.keys(SCOPE).indexOf(scopeKey)*10+index+1,
  content:fact.content,raw:fact.raw}));

async function main(){
  const scopes=Object.values(SCOPE);
  const scenarios=[];
  // Four independent baseline fixtures demonstrate account/chat/member isolation with repeated literal topics.
  for(const [key,scope] of Object.entries(SCOPE)){
    const facts=key==='ap'?factsFor(key):[{n:2000+Object.keys(SCOPE).indexOf(key),content:'星河一期研发启动',topic:'星河一期研发',raw:`${scope.label} 的合成记录：星河一期研发启动。`}];
    scenarios.push(await buildScenario({id:`baseline-${key}`,state:'baseline',scope,seedFacts:facts,native:key==='bp',
      query:'星河一期研发启动',notes:key==='bp'?['Account B data was inserted and snapshotted through the native synthetic store path; no HTTP authorization was simulated.']:[]}));
  }
  // Additional scope-A/private/P state examples each use a fresh temporary fixture database.
  scenarios.push(await buildScenario({id:'empty-ap',state:'empty',scope:SCOPE.ap,query:'星河计划什么时候上线？',notes:['No facts were seeded in this isolated scenario.']}));
  scenarios.push(await buildScenario({id:'unbacked-ap',state:'unbacked',scope:SCOPE.ap,unbacked:true,query:'月光计划演示定在周四',notes:['Memory was written through the ordinary Handler without a source excerpt; graph contains no evidence node.']}));
  scenarios.push(await buildScenario({id:'corrected-ap',state:'corrected',scope:SCOPE.ap,
    seedFacts:[{n:3101,content:'星河计划原定周三上线',topic:'星河计划上线',raw:'星河计划上线主题：原定周三上线。'}],
    correction:{targetIndex:0,fact:{n:3102,content:'星河计划改为周五上线',topic:'星河计划上线',raw:'更正：星河计划上线主题改为周五上线。'}},
    query:'星河计划改为周五上线',notes:['Both versions are retained as distinct version nodes; the earlier version remains linked through the supersession edge.']}));
  scenarios.push(await buildScenario({id:'deleted-ap',state:'deleted',scope:SCOPE.ap,
    seedFacts:[{n:3201,content:'月光计划的演示日期是周四',topic:'月光计划演示',raw:'月光计划演示定在周四。'}],deleteSubject:true,
    query:'月光计划的演示日期是什么？',notes:['Forget used the existing Handler route; only tombstone IDs remain in this snapshot.']}));
  scenarios.push(await buildScenario({id:'revoked-ap',state:'revoked',scope:SCOPE.ap,
    seedFacts:[{n:3301,content:'月光计划由周五组负责',topic:'月光计划责任人',raw:'月光计划责任人是周五组。'}],revokeSource:true,
    query:'月光计划由哪个组负责？',notes:['The memory row remains but its source link and excerpt are revoked; only the revocation tombstone is exported.']}));

  const data={schemaVersion:1,synthetic:true,snapshotAt:new Date().toISOString(),scopes:scopes.map(({id,account,chat,subject,label})=>({id,account,chat,subject,label})),scenarios};
  const output='globalThis.MEMORY_GRAPH_DATA=JSON.parse('+JSON.stringify(JSON.stringify(data))+');\n';
  await fs.mkdir(path.dirname(DEST),{recursive:true});await fs.writeFile(DEST,output,'utf8');
  console.log(JSON.stringify({output:DEST,scenarios:scenarios.length,scopes:scopes.length,synthetic:data.synthetic,snapshotAt:data.snapshotAt}));
}

await main();
