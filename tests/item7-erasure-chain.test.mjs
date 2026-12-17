import {fileURLToPath} from 'node:url';
import test from 'node:test';
import assert from 'node:assert/strict';
import {spawnPython} from './python-runtime.mjs';
import {createInterface} from 'node:readline';
import {once} from 'node:events';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
import {createWorkingMemory} from '../core/memory/WorkingMemory.mjs';
import {markResidentResult} from '../core/memory/ResidentBinding.mjs';

const A='a'.repeat(64),S='b'.repeat(64),SRC='c'.repeat(64),KEY='wechat:private:123';
const TEXT='我现在在学 Rust。';
const config={memory:{enabled:true,chats:{[KEY]:true},timeoutMs:1500,journal:{enabled:false},growth:{enabled:false},emotion:{enabled:false},wormhole:{enabled:false},arbiter:{enabled:false},retrieval:{enabled:true,candidateLimit:12,implicitLimit:2,explicitLimit:5,contextLimit:5,evidenceLimit:0,evidenceChars:0,minRerankScore:.05}},wechat:{whitelist:{private:['123'],groups:[]}}};

test('offline chain: SQLite write → forget → revoke → working/resident clear → recall and logical export', {timeout:15000}, async t=>{
 const child=spawnPython(['-B','tests/test_item7_erasure.py','--fixture'],{cwd:fileURLToPath(new URL('..',import.meta.url)),stdio:['pipe','pipe','pipe'],env:{...process.env,PYTHONPATH:fileURLToPath(new URL('..',import.meta.url))+(process.env.PYTHONPATH?((process.platform==='win32'?';':':')+process.env.PYTHONPATH):'')}});
 const lines=createInterface({input:child.stdout});
 const reader=lines[Symbol.asyncIterator]();
 let stderr='';child.stderr.setEncoding('utf8').on('data',s=>stderr+=s);
 child.on('error',()=>{});
 const send=async command=>{
  child.stdin.write(JSON.stringify(command)+'\n');
  const line=await reader.next();
  assert.equal(line.done,false,stderr);
  return JSON.parse(line.value);
 };
 let bridge, residentResult;
 t.after(async()=>{
  bridge?.dispose();child.stdin.end();
  const timer=setTimeout(()=>child.kill(),2000);
  try {if(child.exitCode===null)await once(child,'exit');assert.equal(child.exitCode,0,stderr);assert.equal(stderr,'');}
  finally {clearTimeout(timer);lines.close();}
 });
 const call=(route,body)=>send({op:'call',route,body});
 const body=extra=>({accountScope:A,chatKey:KEY,subjectIds:[S],...extra});
 const observations=[{subjectId:S,subject:'Synthetic user',sourceId:'f'.repeat(64),text:'我现在学什么语言？',sourceText:'我现在学什么语言？',at:1793620800000}];
 const written=await send({op:'seed'});
 assert.equal(written.stored,1);
 const before=await send({op:'inspect'});
 assert.ok(before.logicalExport.includes(TEXT));
 assert.ok(before.rows.memory_write_jobs.some(row=>Object.values(row).some(value=>typeof value==='string'&&value.includes(TEXT))),'journal payload was populated');
 bridge=createMemoryBridge({accountScope:A,config,isAllowed:()=>true,authorityTransport:call,log:{debug(){}},residency:{enabled:true,validate:async request=>{residentResult=await call('/v1/working-set',request);return residentResult;}}});
 const cold=await bridge.recallTurn(KEY,observations,'cold');
 assert.ok(cold.text.includes('Rust'));
 const hot=await bridge.recallTurn(KEY,observations,'hot');
 assert.equal(hot.residency.hit,true,'prove the resident shortcut was populated');
 // Inspect the real working-memory module as well as the bridge's rendered cache.
 const working=createWorkingMemory({accountScope:A,residency:{enabled:true}});
 const admission=residentResult.coverage.admission;
 const recalled={...residentResult,readIdentity:admission.identityBinding,residentBindings:{study_language:admission}};
 working.accept({chatKey:KEY,observations,result:markResidentResult({...recalled,query:'我现在学什么语言？'})});
 assert.ok(working.residentSnapshot({chatKey:KEY,observations}).entries.length);
 assert.ok(working.size);
 const forgotten=await call('/forget',body({subjectId:S}));
 assert.equal(forgotten.forgotten,1);
 const revoked=await bridge.revokeSource(KEY,{subjectId:S,sourceId:SRC,expectedGeneration:forgotten.generation});
 assert.equal(revoked.sourceRevoked,true);
 working.clear();
 assert.equal(working.size,0);
 assert.deepEqual(working.residentSnapshot({chatKey:KEY,observations}).entries,[]);
 assert.deepEqual(working.plan({chatKey:KEY,observations,query:'那现在呢？'}).referenceIds,[]);
 const checked=await bridge.revalidateResident(KEY,hot,{observations,batchId:'hot',workMode:'social'});
 assert.equal(checked.text,'');
 assert.equal(hot.text,'');
 assert.ok(!JSON.stringify(hot).includes('Rust'),'revalidated resident result retains no copied content');
 const fresh=await bridge.recallTurn(KEY,observations,'after');
 assert.equal(fresh.items.length,0);
 assert.ok(!JSON.stringify(fresh).includes('Rust'));
 const after=await send({op:'inspect'});
 assert.ok(!after.logicalExport.includes('Rust'));
 assert.ok(!JSON.stringify(after.rows).includes('Rust'));
 assert.equal(after.vectorCache,'{}');
 assert.deepEqual(after.foreignKeys,[]);
 assert.equal(after.rows.memories.length,1,'independent subject survives');
 assert.ok(after.rows.memory_write_jobs.every(row=>row.payload===null),'journal payloads erased');
 assert.equal(bridge.diagnostics().queuedWrites,0);
});
