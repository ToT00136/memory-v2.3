import test from 'node:test';
import assert from 'node:assert/strict';
import {projectBoundary,contextBufferVersion} from './session_boundary_projection.mjs';

const CHAT='wechat:private:99110004',SID='synthetic-session-1',N=1792497600000;
const settings={whitelist:{private:[99110004],groups:[]},context:{enabled:true,maxTokens:4000,idleSeconds:60}};
const rows=()=>[{message_id:'user-1',text:'合成消息',outgoing:false,processed:true,timestamp:N/1000},{message_id:'assistant-1',text:'合成回复',outgoing:true,processed:true,timestamp:N/1000,delivery_status:'confirmed'}];
const event=(seq=3,kind='completed')=>({type:'turn/end',seq,data:{turn:'synthetic-turn',reason:{kind}}});
function input(extra={}){const r=rows();return {sessionId:SID,eventSessionId:SID,lastEvent:event(),chatKey:CHAT,rows:r,expectedBufferVersion:contextBufferVersion(r),now:N+60000,wechat:settings,pendingReply:false,pendingTask:false,delivery:{sessionId:SID,turnId:'synthetic-turn',messageId:'assistant-1',status:'confirmed'},...extra};}

test('turn completion alone is not a session close or memory settlement',()=>{
 const first=projectBoundary(input({now:N+1000}));assert.equal(first.candidate,false);assert.equal(first.reason,'busy_or_unconfirmed');assert.equal(first.memorySettlement,'not_implemented');
 const second=projectBoundary(input({lastEvent:event(7),now:N+2000}));assert.equal(second.candidate,false);assert.equal(second.memorySettlement,'not_implemented');
});

test('actual idle and buffer-version helpers can identify a candidate, never a settled session',()=>{
 const atBoundary=projectBoundary(input());assert.equal(atBoundary.candidate,true);assert.equal(atBoundary.authority,'candidate_only');assert.equal(atBoundary.memorySettlement,'not_implemented');assert.match(atBoundary.candidateKey,/^[a-f0-9]{64}$/u);assert.equal('settled' in atBoundary,false);
 assert.equal(projectBoundary(input({now:N+59999})).candidate,false);
});

test('new user message invalidates the previous candidate even after a later idle interval',()=>{
 const before=input(),candidate=projectBoundary(before);assert.equal(candidate.candidate,true);
 const changed=[...before.rows,{message_id:'user-2',text:'新合成消息',outgoing:false,processed:false,timestamp:(N+61000)/1000}];
 assert.equal(projectBoundary({...before,rows:changed,now:N+62000}).candidate,false);
 changed.at(-1).processed=true;const stale=projectBoundary({...before,rows:changed,now:N+130000});assert.equal(stale.candidate,false);assert.equal(stale.reason,'buffer_changed');
 changed.push({message_id:'assistant-2',text:'新的合成回复',outgoing:true,processed:true,delivery_status:'confirmed',timestamp:(N+65000)/1000});
 const next=projectBoundary({...before,rows:changed,expectedBufferVersion:contextBufferVersion(changed),lastEvent:{...event(9),data:{turn:'synthetic-turn-2',reason:{kind:'completed'}}},delivery:{sessionId:SID,turnId:'synthetic-turn-2',messageId:'assistant-2',status:'confirmed'},now:N+130000});assert.equal(next.candidate,true);assert.notEqual(next.candidateKey,candidate.candidateKey);
});

test('pending replies/tasks and unconfirmed delivery block a candidate',()=>{
 for(const extra of [{pendingReply:true},{pendingTask:true},{rows:[...rows().slice(0,1),{...rows()[1],delivery_status:'unconfirmed'}]}]){
  const result=projectBoundary(input(extra));assert.equal(result.candidate,false);assert.ok(['busy_or_unconfirmed','delivery_unconfirmed'].includes(result.reason));
 }
});

test('failed cancelled and non-turn events do not become consolidation success',()=>{
 for(const kind of ['failed','cancelled','error']){const r=projectBoundary(input({lastEvent:event(3,kind)}));assert.equal(r.candidate,false);assert.equal(r.reason,'no_completed_turn');}
 assert.equal(projectBoundary(input({lastEvent:{type:'compaction/end',seq:3,data:{}}})).candidate,false);
});

test('session migration needs a current-session completion, and produces a distinct candidate',()=>{
 const old=projectBoundary(input());const changed=projectBoundary(input({sessionId:'synthetic-session-2'}));assert.equal(changed.candidate,false);assert.equal(changed.reason,'session_changed');
 const next=projectBoundary(input({sessionId:'synthetic-session-2',eventSessionId:'synthetic-session-2',delivery:{sessionId:'synthetic-session-2',turnId:'synthetic-turn',messageId:'assistant-1',status:'confirmed'}}));assert.equal(next.candidate,true);assert.notEqual(next.candidateKey,old.candidateKey);
});

test('pure recomputation is deterministic, but is not durable retry or restart settlement',()=>{
 const data=input(),before=structuredClone(data);assert.deepEqual(projectBoundary(data),projectBoundary(structuredClone(data)));assert.deepEqual(data,before);assert.equal(projectBoundary(data).memorySettlement,'not_implemented');assert.doesNotMatch(JSON.stringify(projectBoundary(data)),/合成消息|合成回复/);
});

test('disabled scope or empty buffer cannot invent a boundary',()=>{
 for(const extra of [{rows:[]},{chatKey:'wechat:group:99110004'},{wechat:{whitelist:settings.whitelist,context:{enabled:false}}}])assert.equal(projectBoundary(input(extra)).candidate,false);
});

test('unknown pending or delivery states are not treated as confirmed absence',()=>{
 const missingDelivery=[{...rows()[1],delivery_status:undefined}];
 for(const extra of [{pendingReply:undefined},{pendingTask:null},{rows:missingDelivery,expectedBufferVersion:contextBufferVersion(missingDelivery)}]){
  const result=projectBoundary(input(extra));assert.equal(result.candidate,false);assert.ok(['pending_status_unknown','delivery_unconfirmed'].includes(result.reason));
 }
});

test('no outgoing row or a prior-turn delivery is not proof of this turn delivery',()=>{
 for(const extra of [{rows:rows().slice(0,1),expectedBufferVersion:contextBufferVersion(rows().slice(0,1))},{delivery:null},{delivery:{sessionId:SID,turnId:'prior-turn',messageId:'assistant-1',status:'confirmed'}},{delivery:{sessionId:'prior-session',turnId:'synthetic-turn',messageId:'assistant-1',status:'confirmed'}}]){
  const result=projectBoundary(input(extra));assert.equal(result.candidate,false);assert.equal(result.reason,'delivery_unconfirmed');assert.equal(result.memorySettlement,'not_implemented');
 }
});

test('missing turn or message identifiers cannot pass by matching two undefined values',()=>{
 assert.equal(projectBoundary(input({lastEvent:{type:'turn/end',seq:3,data:{reason:{kind:'completed'}}},delivery:{sessionId:SID,messageId:'assistant-1',status:'confirmed'}})).candidate,false);
 const missingId=rows().map((r,i)=>i?{...r,message_id:undefined}:r);const result=projectBoundary(input({rows:missingId,expectedBufferVersion:contextBufferVersion(missingId),delivery:{sessionId:SID,turnId:'synthetic-turn',status:'confirmed'}}));assert.equal(result.candidate,false);assert.equal(result.reason,'delivery_unconfirmed');
});
