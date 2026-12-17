import {fileURLToPath} from 'node:url';
import test from 'node:test';
import assert from 'node:assert/strict';
import {spawnPython} from './python-runtime.mjs';
import {createInterface} from 'node:readline';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
const A='a'.repeat(64),P='b'.repeat(64),S='c'.repeat(64),CHAT='wechat:private:12345';
const config={memory:{enabled:true,journal:{enabled:true},retrieval:{enabled:true},arbiter:{enabled:false}},wechat:{whitelist:{private:[12345]}}};
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return {promise,resolve};};
const proposal={items:[{subjectId:P,subject:'person',kind:'fact',slot:'study_language',content:'正在学习 Rust 编程',claimText:'最近开始学习 Rust 编程',importance:.7,confidence:.9,sourceIds:[S]}]};
async function fixture(t){
 const child=spawnPython(['-B',fileURLToPath(new URL('./item8-journal-fixture.py',import.meta.url))],{stdio:['pipe','pipe','pipe']});
 const rl=createInterface({input:child.stdout});let pending=null,stderr='';
 child.stderr.on('data',x=>stderr+=x);
 rl.on('line',line=>{const p=pending;pending=null;p?.resolve(JSON.parse(line));});
 child.on('error',e=>pending?.reject(e));
 child.on('exit',()=>pending?.reject(Error('fixture exited: '+stderr)));
 const send=async(route,body={})=>{
  assert.equal(pending,null,'fixture calls must be serialized');
  const result=await new Promise((resolve,reject)=>{
   if(child.exitCode!==null||child.stdin.destroyed||child.stdin.writableEnded){
    reject(Error('fixture stdin closed'+(stderr?': '+stderr:'')));return;
   }
   pending={resolve,reject};
   const ok=child.stdin.write(JSON.stringify({route,body})+'\n',err=>{
    if(err){const p=pending;pending=null;p?.reject(err);}
   });
   if(ok===false){
    child.stdin.once('error',err=>{const p=pending;pending=null;p?.reject(err);});
   }
  });
  assert.equal(result.fixtureError,undefined,JSON.stringify(result));return result;
 };
 t.after(async()=>{child.stdin.end();await new Promise(r=>child.exitCode!==null?r():child.once('exit',r));rl.close();assert.equal(stderr,'');});
 await send('/writes/enqueue',{accountScope:A,chatKey:CHAT,requestId:'item8',expectedGeneration:0,subjectIds:[P],sourceIds:[S],text:'最近开始学习 Rust 编程',observations:[{subjectId:P,subject:'person',sourceId:S,text:'最近开始学习 Rust 编程',sourceText:'最近开始学习 Rust 编程',at:1800000000000}]});
 return send;
}
function bridge(t,transport,extractImpl=async()=>proposal){
 const b=createMemoryBridge({accountScope:A,config,authorityTransport:transport,extractImpl,log:{debug(){}}});t.after(()=>b.dispose());return b;
}

for(const boundary of ['rotation','dispose'])test('late working-set callback after '+boundary+' cannot write', {timeout:10000},async t=>{
 const send=await fixture(t),entered=deferred(),release=deferred();const calls=[];let reads=0;
 const b=bridge(t,async(route,body)=>{
  calls.push(route);
  if(route==='/working-set'&&++reads===2){const result=await send(route,body);entered.resolve();await release.promise;return result;}
  if(route==='/remember')return {ok:true,generation:0,facts:[]}; // write transport is a deliberate sentinel stub
  return send(route,body);
 });
 const draining=b.drain();await entered.promise;
 assert.equal(calls.includes('/remember'),false,'barrier must precede write');
 if(boundary==='rotation')b.invalidateSourceState(CHAT);else b.dispose();
 release.resolve();await draining;
 assert.equal(calls.includes('/remember'),false,'late callback must not write');
 assert.equal(calls.includes('/writes/finish'),false,'late callback must not finish');
});

test('late failed remember callback after rotation cannot retry', {timeout:10000},async t=>{
 const send=await fixture(t),entered=deferred(),release=deferred();let writes=0;
 const b=bridge(t,async(route,body)=>{
  if(route==='/remember'){writes++;entered.resolve();await release.promise;throw Error('fetch failed');}
  return send(route,body);
 });
 const draining=b.drain();await entered.promise;b.invalidateSourceState(CHAT);release.resolve();await draining;
 assert.equal(writes,1,'rotation must fence retry of a late failed write');
 assert.equal(b.diagnostics().lastErrorStage,null,'stale failure must not contaminate current diagnostics');
});

test('crash mid-extraction recovers with a new lease; late callback cannot finish recovered job', {timeout:10000},async t=>{
 const send=await fixture(t),entered=deferred(),release=deferred();const oldCalls=[],newCalls=[];let oldLease,newLease;
 const first=bridge(t,async(route,body)=>{oldCalls.push(route);const result=await send(route,body);if(route==='/writes/recover')oldLease=result.items[0];return result;},async()=>{entered.resolve();await release.promise;return {items:[]};});
 const abandoned=first.drain();await entered.promise;first.dispose();await send('advance');
 const second=bridge(t,async(route,body)=>{newCalls.push(route);const result=await send(route,body);if(route==='/writes/recover')newLease=result.items[0];return result;},async()=>({items:[]}));
 assert.equal(await second.drain(),true);
 assert.deepEqual(newCalls,['/writes/recover','/working-set','/writes/finish']);
 assert.equal(newLease.jobId,oldLease.jobId);assert.notEqual(newLease.leaseToken,oldLease.leaseToken);
 const state=await send('/writes/status',{accountScope:A,chatKey:CHAT,requestId:'item8'});assert.equal(state.status,'ignored');
 release.resolve();await abandoned;
 assert.equal(oldCalls.includes('/writes/finish'),false);
 assert.equal((await send('/writes/status',{accountScope:A,chatKey:CHAT,requestId:'item8'})).status,'ignored');
});

test('barrier ordering: finish remains pending until extraction callback resolves', {timeout:10000},async t=>{
 const send=await fixture(t),entered=deferred(),release=deferred();const events=[];
 const b=bridge(t,async(route,body)=>{events.push(route);return send(route,body);},async()=>{
  events.push('callback-enter');entered.resolve();await release.promise;events.push('callback-return');return {items:[]};
 });
 const draining=b.drain();await entered.promise;
 assert.equal(events.includes('/writes/finish'),false);
 assert.equal((await send('/writes/status',{accountScope:A,chatKey:CHAT,requestId:'item8'})).status,'processing');
 release.resolve();assert.equal(await draining,true);
 assert.deepEqual(events,['/writes/recover','/working-set','callback-enter','callback-return','/writes/finish']);
 assert.equal((await send('/writes/status',{accountScope:A,chatKey:CHAT,requestId:'item8'})).status,'ignored');
});
