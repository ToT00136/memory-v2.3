import {fileURLToPath} from 'node:url';
import test from 'node:test';
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import {spawnPython} from '../python-runtime.mjs';
import {createInterface} from 'node:readline';
import {memoryObservations} from '../../core/memory/SourceEvidence.mjs';
const A='a'.repeat(64),P='b'.repeat(64),AT=1700000000000,T='我正在学习 Rust。';
const hash=v=>crypto.createHash('sha256').update(v).digest('hex');
async function fixture(t,chatKey){
 const child=spawnPython(['-B',fileURLToPath(new URL('../task_c_identifier_fixture.py',import.meta.url))],{stdio:['pipe','pipe','pipe']});
 const lines=createInterface({input:child.stdout});let pending=null;
 lines.on('line',l=>{const p=pending;pending=null;p?.resolve(JSON.parse(l));});
 const send=(route,body={})=>new Promise(r=>{pending={resolve:r};child.stdin.write(JSON.stringify({route,body})+'\n');});
 t.after(()=>child.stdin.end());await send('/fixture/scope',{accountScope:A,chatKey});return send;
}
test('unsafe numeric message/sender IDs are rejected',()=>{
 const row={sender_id:'123',message_id:'1',text:T,timestamp:AT},key='wechat:private:123';
 for(const bad of [2**53,2**53+2,1e20,-(2**53),Number.MAX_SAFE_INTEGER+1,1.5,NaN,Infinity])
  assert.equal(memoryObservations(key,[{...row,message_id:bad}]).length,0,'message_id '+bad);
 for(const bad of [2**53,1e20])
  assert.equal(memoryObservations('wechat:group:123',[{...row,sender_key:P,sender_id:bad}]).length,0,'sender_id '+bad);
});
test('leading zeros / long digits / unicode string IDs are distinct and exact',()=>{
 const key='wechat:group:9223372036854775807',ids=['7','07','007','0','00','9'.repeat(40),'12345678901234567890123','消息-①','ｍｓｇ１'];
 const obs=memoryObservations(key,ids.map(message_id=>({sender_id:'1',sender_key:P,text:T,timestamp:AT,message_id})));
 assert.equal(obs.length,ids.length);
 obs.forEach((o,i)=>assert.equal(o.sourceId,hash(key+'\0'+P+'\0'+ids[i]),ids[i]));
});
for(const rid of ['00012345678901234567890','9223372036854775808123','消息ID-①ﬁ','0'])
 test('requestId string preserved JS->Python->JS: '+rid,{timeout:15000},async t=>{
  const chatKey='wechat:private:9223372036854775807',send=await fixture(t,chatKey);
  const sid='c'.repeat(64);
  const r=await send('/writes/enqueue',{accountScope:A,chatKey,requestId:rid,expectedGeneration:0,subjectIds:[P],sourceIds:[sid],text:T,
   observations:[{subjectId:P,subject:'s',sourceId:sid,text:T,sourceText:T,role:'user',at:AT}]});
  assert.equal(r.fixtureError,undefined,JSON.stringify(r));
  const rows=await send('/fixture/rows');
  assert.equal(rows.jobs[0].request_id,rid);assert.equal(rows.jobs[0].request_type,'text');
  const st=await send('/writes/status',{accountScope:A,chatKey,requestId:rid});assert.equal(st.fixtureError,undefined,JSON.stringify(st));
  const c=await send('/writes/recover',{workerId:'w'});assert.equal(c.items[0].requestId,rid);
 });
