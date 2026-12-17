import test from 'node:test';
import assert from 'node:assert/strict';
import {createEmotionExpression} from '../core/dialogue/EmotionExpression.mjs';

const ACCOUNT='a'.repeat(64), MEMBER_A='b'.repeat(64), MEMBER_B='c'.repeat(64);
const CHAT_A='wechat:private:99100101', CHAT_B='wechat:group:99100102';
const source=n=>String(n).repeat(64).slice(0,64);
const signal=(label,intensity=.9,confidence=.9)=>({label,intensity,confidence});
function create(){let now=1_800_000_000_000;return {tone:createEmotionExpression({now:()=>now,ttlMs:120*60_000,halfLifeMs:30*60_000}),advance(ms){now+=ms;},now:()=>now};}
function observed(f,{chatKey=CHAT_A,member=MEMBER_A,sourceId=source('1'),affect,transition}={}){
 return f.tone.observe({accountScope:ACCOUNT,chatKey,subjectId:member,sourceId,
  observedAt:f.now(),userAffect:affect,transition});
}

test('distinct user emotional reports transition the separate role-response state',()=>{
 const f=create();
 const baseline=f.tone.render({accountScope:ACCOUNT,chatKey:CHAT_A,subjectId:MEMBER_A,intent:'emotional_disclosure'});
 assert.equal(baseline.text,'');
 const first=observed(f,{affect:signal('excited')});
 assert.equal(first.accepted,true);assert.equal(first.state.stance,'delight');assert.equal(first.majorTransition,false);
 const bright=f.tone.render({accountScope:ACCOUNT,chatKey:CHAT_A,subjectId:MEMBER_A,intent:'emotional_disclosure'});
 assert.match(bright.text,/轻快|高兴|喜悦|欣喜/);
 const nextSource=source('2');
 const shift=observed(f,{sourceId:nextSource,affect:signal('sad')});
 assert.equal(shift.accepted,true);assert.equal(shift.majorTransition,true);
 assert.equal(shift.previousStance,'delight');assert.equal(shift.state.stance,'concern');
 const concern=f.tone.render({accountScope:ACCOUNT,chatKey:CHAT_A,subjectId:MEMBER_A,intent:'emotional_disclosure'});
 assert.match(concern.text,/关切|困难|关怀/);
 assert.doesNotMatch(concern.text,/我也曾经|我以前也|我上次遇到/);
 const eased=observed(f,{sourceId:source('3'),affect:signal('relieved')});
 assert.equal(eased.accepted,true);assert.equal(eased.majorTransition,true);
 assert.equal(eased.previousStance,'concern');assert.equal(eased.state.stance,'relief');
});

test('small mood changes and repeated same-state reports decay without forced surge',()=>{
 const f=create();
 observed(f,{affect:signal('grateful',.55)});
 const next=observed(f,{sourceId:source('2'),affect:signal('relieved',.58)});
 assert.equal(next.majorTransition,false);
 const before=f.tone.read({accountScope:ACCOUNT,chatKey:CHAT_A,subjectId:MEMBER_A}).intensity;
 f.advance(30*60_000);
 const after=f.tone.read({accountScope:ACCOUNT,chatKey:CHAT_A,subjectId:MEMBER_A}).intensity;
 assert.ok(after<before);assert.ok(after>=0);
 f.advance(50*60_000);
 assert.equal(f.tone.read({accountScope:ACCOUNT,chatKey:CHAT_A,subjectId:MEMBER_A}),null);
 assert.equal(f.tone.size,0);
});

test('same-source retries are idempotent and restoring prior role state does not surge',()=>{
 const f=create(),input={affect:signal('excited')};
 const first=observed(f,input);assert.equal(first.accepted,true);
 const checkpoint=f.tone.checkpoint({accountScope:ACCOUNT,chatKey:CHAT_A,subjectId:MEMBER_A});
 const retry=observed(f,input);assert.equal(retry.accepted,false);assert.equal(retry.reason,'duplicate_source');
 const other=create();const restored=other.tone.restore({accountScope:ACCOUNT,chatKey:CHAT_A,subjectId:MEMBER_A,state:checkpoint});
 assert.equal(restored.accepted,true);assert.equal(restored.majorTransition,false);
 assert.equal(restored.state.majorTransition,false);assert.equal(restored.state.stance,'delight');
});

test('mood never crosses account, chat or group-member scope',()=>{
 const f=create();observed(f,{affect:signal('angry')});
 assert.equal(f.tone.read({accountScope:ACCOUNT,chatKey:CHAT_A,subjectId:MEMBER_B}),null);
 assert.equal(f.tone.read({accountScope:ACCOUNT,chatKey:CHAT_B,subjectId:MEMBER_A}),null);
 assert.equal(f.tone.read({accountScope:'d'.repeat(64),chatKey:CHAT_A,subjectId:MEMBER_A}),null);
});

test('technical, direct-factual, identity, quote and closing turns do not receive theatrical affect',()=>{
 const f=create();observed(f,{affect:signal('excited')});
 for(const intent of ['technical_task','continuation','direct_question','identity','repair','short_ack','closing','literal','source']){
  const plan=f.tone.render({accountScope:ACCOUNT,chatKey:CHAT_A,subjectId:MEMBER_A,intent});
  assert.equal(plan.text,'',intent);assert.equal(plan.state,null,intent);
 }
 const task=f.tone.render({accountScope:ACCOUNT,chatKey:CHAT_A,subjectId:MEMBER_A,intent:'technical_task',workMode:'assistant'});
 assert.equal(task.text,'');
});

test('recalled emotional context adds only subdued reflective color and cannot update state',()=>{
 const f=create();
 const state=f.tone.render({accountScope:ACCOUNT,chatKey:CHAT_A,subjectId:MEMBER_A,intent:'emotional_disclosure',
   recalledAffect:{label:'sad',intensity:1,confidence:.95}});
 assert.match(state.text,/关切/);assert.ok(state.state.intensity<=.25);assert.equal(state.state.majorTransition,false);
 assert.equal(f.tone.read({accountScope:ACCOUNT,chatKey:CHAT_A,subjectId:MEMBER_A}),null);
});

test('explicit large event transition is bounded, source-deduped and not an offline-life claim',()=>{
 const f=create();
 const result=observed(f,{transition:'milestone'});
 assert.equal(result.accepted,true);assert.equal(result.state.stance,'delight');
 const rendered=f.tone.render({accountScope:ACCOUNT,chatKey:CHAT_A,subjectId:MEMBER_A,intent:'emotional_disclosure'});
 assert.match(rendered.text,/具体好消息|轻快|分享/);
 assert.match(rendered.text,/不添用户没说的经历/);
});

test('input validation rejects invalid scope, stale signals and unsupported transitions',()=>{
 const f=create();
 assert.equal(f.tone.observe({accountScope:'bad',chatKey:CHAT_A,subjectId:MEMBER_A,sourceId:source('3'),observedAt:f.now(),userAffect:signal('sad')}).accepted,false);
 assert.equal(f.tone.observe({accountScope:ACCOUNT,chatKey:CHAT_A,subjectId:MEMBER_A,sourceId:source('3'),observedAt:f.now()-3*60*60_000,userAffect:signal('sad')}).accepted,false);
 assert.equal(f.tone.observe({accountScope:ACCOUNT,chatKey:CHAT_A,subjectId:MEMBER_A,sourceId:source('3'),observedAt:f.now(),transition:'diagnosis',userAffect:signal('sad')}).accepted,false);
});
