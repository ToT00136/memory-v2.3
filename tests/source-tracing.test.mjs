import test from 'node:test';
import assert from 'node:assert/strict';
import {boundedSource, memoryObservations} from '../core/memory/SourceEvidence.mjs';
import {makeExtractionContract} from '../core/memory/FactExtraction.mjs';
import {classifyMemoryWrite} from '../core/memory/WritePolicy.mjs';
const original='我喜欢咖啡\n\t<verbatim>\0'+'☕'.repeat(1400);
test('bounded excerpts retain the complete original through write policy',()=>{
 const b=boundedSource(original);
 assert.equal(b.originalText,original);
 const result=classifyMemoryWrite([{subjectId:'a'.repeat(64),sourceId:'b'.repeat(64),text:'我喜欢咖啡并且希望你记住这个偏好',role:'user',...b,at:1700000000000}]);
 assert.equal(result.observations[0].originalText,original);
});
test('synthetic incoming source gets explicit user role and original',()=>{
 const [o]=memoryObservations('wechat:private:123',[{sender_id:'123',message_id:'1',text:original,timestamp:1700000000000}],{includeSourceText:true});
 assert.equal(o.role,'user'); assert.equal(o.originalText,original);
});
test('extraction snapshots source role and rebinds trusted source references',()=>{
 for(const role of ['user','assistant','third-party','system']){
  const o={subjectId:'a'.repeat(64),sourceId:'b'.repeat(64),text:original,at:1700000000000,role};
  const contract=makeExtractionContract({observations:[o]}); o.role='system';
  assert.equal(contract.modelPayload.observations[0].role,role);
  const {items}=contract.rebind([{subjectId:'p1',sourceIds:['s1'],sourceReferences:[{role:'forged'}]}]);
  assert.deepEqual(items[0].sourceReferences,[{subjectId:o.subjectId,sourceId:o.sourceId,observedAt:o.at,role}]);
 }
});
test('missing transport timestamp retains the observation with explicit fallback provenance',()=>{
 const before=Date.now();
 const [o]=memoryObservations('wechat:private:123',[{sender_id:'123',message_id:'2',text:'我喜欢咖啡而且希望记住'}]);
 assert.equal(o.timeUnknown,true); assert.ok(o.at>=before&&o.at<=Date.now());
});
test('an already truncated excerpt is never advertised as the full original',()=>{
 assert.equal(boundedSource('excerpt',{truncated:true,originalLength:4000}).originalText,undefined);
});
test('conflicting duplicate source metadata cannot be rebound',()=>{
 const base={subjectId:'a'.repeat(64),sourceId:'b'.repeat(64),text:'我喜欢咖啡',at:1700000000000,role:'user'};
 const c=makeExtractionContract({observations:[base,{...base,role:'assistant',at:base.at+1}]});
 assert.equal(c.rebind([{subjectId:'p1',sourceIds:['s2']}]).invalid,1);
});
for(const missingTime of [false,true])test(`offline bridge processes ${missingTime?'timestamp-less':'dated'} observations with honest provenance`,async()=>{
 const fs=await import('node:fs/promises');
 const path=await import('node:path');
 const {createMemoryBridge}=await import('../core/memory/MemoryRecall.mjs');
 const realNow=Date.now; Date.now=()=>Date.parse('2026-11-03T12:00:00Z');
 const root=await fs.mkdtemp(path.join(process.cwd(),'.synthetic-source-'));
 const A='a'.repeat(64),S='b'.repeat(64),key='wechat:private:123',at=1700000000000;
 let saved,extracted;
 await fs.mkdir(path.join(root,'state'));
 await fs.writeFile(path.join(root,'state/memory-token.txt'),'synthetic-not-a-credential');
 const config={memory:{enabled:true,retrieval:{enabled:true},arbiter:{enabled:false},reranker:{enabled:false},extractTimeoutMs:2000},wechat:{whitelist:{private:['123'],groups:[]}}};
 const bridge=createMemoryBridge({root,accountScope:A,config,isAllowed:()=>true,log:{debug(){}},
  fetchImpl:async(url,init)=>{
   if(String(url).endsWith('/remember'))saved=JSON.parse(init.body);
   return new Response(JSON.stringify({ok:true,generation:0,items:[],evidence:[],stored:1,plan:{action:'recall',intent:'profile_context'}}));
  },extractImpl:async input=>{
   extracted=input.observations[0];
   return {items:[{subjectId:A,subject:'Synthetic',kind:'fact',content:'喜欢咖啡',sourceIds:[S],importance:.8,confidence:.9}]};
  }});
 try{
  const obs=[{subjectId:A,subject:'Synthetic',sourceId:S,text:'我喜欢咖啡，请记住这个偏好',role:'user',...(missingTime?{}:{at}),...boundedSource(original)}];
  const state=await bridge.recallTurn(key,obs,'synthetic-source-trace');
  assert.equal(bridge.scheduleExtract(key,obs,'','synthetic-source-trace',state),true);
  await bridge.drain();
  assert.ok(saved);
  assert.equal(extracted.role,'user');
  if(missingTime){assert.equal(extracted.timeUnknown,true);assert.ok(Number.isFinite(extracted.at));assert.equal(saved.sourceRecords[0].timeUnknown,true);assert.equal(saved.sourceRecords[0].anchorDate,undefined);}
  else assert.equal(extracted.at,at);
  assert.equal(saved.sourceRecords[0].role,'user');
  assert.equal(saved.sourceRecords[0].observedAt,extracted.at);
  assert.equal(saved.sourceRecords[0].originalText,original);
 }finally{Date.now=realNow;bridge.dispose();await fs.rm(root,{recursive:true,force:true});}
});

function rebind(roles,kind='preference') {
 const observations=roles.map((role,i)=>({subjectId:'user-subject',subject:'Synthetic user',sourceId:`source-${i}`,text:'I prefer synthetic coffee',at:1700000000000,...(role===undefined?{}:{role})}));
 const contract=makeExtractionContract({observations});
 return contract.rebind([{subjectId:'p1',kind,sourceIds:roles.map((_,i)=>`s${i+1}`),sourceReferences:[{role:'user'}]}]);
}
test('rejects fact/preference supported only by trusted assistant sources',()=>{
 for(const kind of ['fact','preference']) {
  assert.deepEqual(rebind(['assistant'],kind),{items:[],invalid:1});
  assert.deepEqual(rebind(['assistant','assistant'],kind),{items:[],invalid:1});
 }
});
test('preserves user, mixed, legacy and non-profile behavior',()=>{
 for(const roles of [['user'],['user','assistant'],[undefined],[null],['assistant',undefined]]) {
  const result=rebind(roles);
  assert.equal(result.invalid,0);
  assert.equal(result.items.length,1);
 }
 assert.equal(rebind(['assistant'],'event').items.length,1);
});

test('journal admission omits anchors for fallback message time at a fixed clock',async()=>{
 const fs=await import('node:fs/promises'),path=await import('node:path');
 const {createMemoryBridge}=await import('../core/memory/MemoryRecall.mjs');
 const root=await fs.mkdtemp(path.join(process.cwd(),'.journal-time-'));
 const realNow=Date.now;Date.now=()=>Date.parse('2026-11-03T12:00:00Z');
 let admitted;
 await fs.mkdir(path.join(root,'state'));
 await fs.writeFile(path.join(root,'state/memory-token.txt'),'synthetic-not-a-credential');
 const config={memory:{enabled:true,journal:{enabled:true},retrieval:{enabled:true},arbiter:{enabled:false},reranker:{enabled:false}},wechat:{whitelist:{private:['123'],groups:[]}}};
 const bridge=createMemoryBridge({root,accountScope:'a'.repeat(64),config,isAllowed:()=>true,foregroundBusy:()=>true,log:{debug(){}},fetchImpl:async(url,init)=>{
  if(String(url).endsWith('/writes/enqueue'))admitted=JSON.parse(init.body);
  return new Response(JSON.stringify({ok:true,status:'pending',generation:0,items:[],evidence:[],plan:{action:'recall',intent:'profile_context'}}));
 }});
 try{
  const text='我昨天去了伦敦。';
  await bridge.recallTurn('wechat:private:123',[{subjectId:'b'.repeat(64),subject:'Synthetic',sourceId:'c'.repeat(64),text,role:'user',...boundedSource(text)}],'unknown-time');
  assert.ok(admitted);
  assert.equal(admitted.observations[0].at,Date.now());
  assert.equal(admitted.observations[0].timeUnknown,true);
  assert.equal(admitted.observations[0].anchorDate,undefined);
 }finally{bridge.dispose();Date.now=realNow;await fs.rm(root,{recursive:true,force:true});}
});
