import test from 'node:test';
import assert from 'node:assert/strict';
import {createAffectState,detectExplicitEmotion} from '../core/dialogue/AffectState.mjs';

const A='a'.repeat(64),B='b'.repeat(64),S='c'.repeat(64),T='d'.repeat(64),C1='wechat:private:49001',C2='wechat:group:49002';

test('affect is isolated by account, chat and member with no raw-text exposure',()=>{
 let clock=1000;const state=createAffectState({now:()=>clock});
 const result=state.observe({accountScope:A,chatKey:C1,subjectId:S,sourceId:T,text:'我很开心。'});
 assert.equal(result.accepted,true);assert.ok(result.state.valence>0);
 assert.equal(state.read({accountScope:A,chatKey:C1,subjectId:S}).label,'happy');
 assert.equal(state.read({accountScope:A,chatKey:C2,subjectId:S}),null);
 assert.equal(state.read({accountScope:B,chatKey:C1,subjectId:S}),null);
 assert.equal(state.read({accountScope:A,chatKey:C1,subjectId:T}),null);
 assert.equal(JSON.stringify(result).includes('我很开心'),false);
});

test('duplicate event source is idempotent while distinct explicit updates change affect',()=>{
 let clock=1000;const s=createAffectState({now:()=>clock});const common={accountScope:A,chatKey:C1,subjectId:S};
 const happy=s.observe({...common,sourceId:T,text:'我挺开心的。'});assert.equal(happy.accepted,true);
 const duplicate=s.observe({...common,sourceId:T,text:'我很难过。'});assert.equal(duplicate.accepted,false);assert.equal(duplicate.reason,'duplicate_source');
 clock+=5000;
 const fear=s.observe({...common,sourceId:'e'.repeat(64),text:'我特别害怕。'});
 assert.equal(fear.accepted,true);assert.ok(fear.state.valence<0);assert.equal(fear.state.label,'afraid');
 assert.notEqual(fear.state.velocity.valence,0);
});

test('explicit affect input must agree with a source-grounded first-person emotion',()=>{
 let clock=1000;const s=createAffectState({now:()=>clock});
 const id='e'.repeat(64),common={accountScope:A,chatKey:C1,subjectId:S,sourceId:id};
 assert.equal(s.observe({...common,text:'我很难过。',affect:{label:'happy',valence:.9,arousal:.8,dominance:.7}}).accepted,false);
 assert.equal(s.observe({...common,sourceId:'f'.repeat(64),text:'朋友很焦虑。',affect:{label:'anxious',valence:-.6,arousal:.8,dominance:.2}}).accepted,false);
 assert.equal(s.observe({...common,sourceId:'0'.repeat(64),text:'我妈妈很焦虑。',affect:{label:'anxious',valence:-.6,arousal:.8,dominance:.2}}).accepted,false);
 assert.equal(s.observe({...common,sourceId:'1'.repeat(64),text:'我不难过。',affect:{label:'sad',valence:-.6,arousal:.7,dominance:.2}}).accepted,false);
 const code=String.fromCharCode(96);
 assert.equal(s.observe({...common,sourceId:'2'.repeat(64),text:code+'我很焦虑'+code,affect:{label:'anxious',valence:-.6,arousal:.8,dominance:.2}}).accepted,false);
 assert.equal(s.size,0);
});

test('literal emotion detection returns the latest direct self phrase with original evidence text only',()=>{
 const parsed=detectExplicitEmotion('我先很难过，后来我特别开心。');
 assert.equal(parsed.label,'happy');assert.equal(parsed.current,true);
 assert.equal('我先很难过，后来我特别开心。'.includes(parsed.evidenceText),true);
 assert.match(parsed.evidenceText,/我特别开心/);
 for(const text of ['我很开心吗？','朋友说我很焦虑。','我很难过还是挺开心？','我去年很焦虑。','我以后会很焦虑。','“我很开心。”','> 我很开心'])assert.equal(detectExplicitEmotion(text),null,text);
 const remembered=detectExplicitEmotion('那次项目失败时，我很难过。',{includeHistorical:true});
 assert.equal(remembered.current,false);assert.equal(remembered.evidenceText,'我很难过');
 assert.equal(detectExplicitEmotion('那次项目失败时，我很难过。'),null);
 assert.equal(detectExplicitEmotion('I am unhappy.').label,'sad');
 assert.equal(detectExplicitEmotion('I am unhappy.').valence<0,true);
 assert.equal(detectExplicitEmotion('I am happy.').label,'happy');
});

test('changes blend smoothly, large explicit opposite swing transitions decisively, then decay is deterministic',()=>{
 let clock=1000;const s=createAffectState({now:()=>clock,coreHalfLifeMs:1000,moodHalfLifeMs:10000,momentumHalfLifeMs:1000});
 const common={accountScope:A,chatKey:C1,subjectId:S};
 const first=s.observe({...common,sourceId:'1'.repeat(64),text:'我有点开心。'});
 assert.ok(first.state.valence>0&&first.state.valence<.7);
 clock+=1000;const second=s.observe({...common,sourceId:'2'.repeat(64),text:'我特别难过。'});
 assert.ok(second.state.valence<0,'large, explicit polarity swing should not get clipped to neutral');
 const atUpdate=second.state.valence;
 clock+=1000;const after=s.read(common);assert.equal(after.valence,Number((atUpdate*.5).toFixed(5)));
 assert.ok(Number.isFinite(after.mood.valence));
 assert.equal(s.observe({...common,sourceId:'3'.repeat(64),text:'我先很难过，后来我特别开心。'}).state.label,'happy');
});

test('state expires and clear can retire one scope or all state',()=>{
 let clock=1000;const s=createAffectState({now:()=>clock,ttlMs:2000});
 const row={accountScope:A,chatKey:C1,subjectId:S,sourceId:T,text:'我最近很焦虑。',at:clock};
 assert.equal(s.observe(row).accepted,true);assert.equal(s.size,1);
 assert.equal(s.clear({accountScope:A,chatKey:C2,subjectId:S}),false);
 clock+=2100;assert.equal(s.read({...row,sourceId:undefined}),null);assert.equal(s.size,0);
 assert.equal(s.observe(row).accepted,false,'expired old observations do not resurrect mood');
 s.clear();assert.equal(s.size,0);
});

test('restore rehydrates only current persisted tags at original time without a fresh surge',()=>{
 let clock=100_000;const s=createAffectState({now:()=>clock,coreHalfLifeMs:10_000});
 const scope={accountScope:A,chatKey:C1,subjectId:S};
 const historical={label:'sad',valence:-.7,arousal:.36,dominance:.28,intensity:.72,confidence:.9,
   observedAt:clock-20_000,current:false,sourceId:T};
 assert.equal(s.restore(scope,historical).accepted,false);
 const tag={...historical,current:true,observedAt:clock-5_000};
 const restored=s.restore(scope,tag);
 assert.equal(restored.accepted,true);assert.equal(restored.transition.major,false);
 assert.equal(restored.state.observedAt,tag.observedAt);assert.equal(restored.state.updatedAt,clock);
 assert.ok(restored.state.valence<0&&restored.state.valence>-.7,'persisted affect must decay from its observation timestamp');
 const duplicate=s.restore(scope,tag);assert.equal(duplicate.accepted,false);assert.equal(duplicate.reason,'duplicate_restore');
});

test('major transition is reported for an initial explicit high-arousal state',()=>{
 const s=createAffectState({now:()=>1000});
 const major=s.observe({accountScope:A,chatKey:C1,subjectId:S,sourceId:T,text:'我非常害怕。'});
 assert.equal(major.accepted,true);assert.equal(major.transition.major,true);
 assert.ok(major.transition.magnitude>0);
});

test('late historical affect is inserted at its source time and cannot surge current mood',()=>{
 let clock=100_000;const s=createAffectState({now:()=>clock});
 const common={accountScope:A,chatKey:C1,subjectId:S};
 const first=s.observe({...common,sourceId:'1'.repeat(64),text:'我很开心。',at:clock});
 assert.equal(first.accepted,true);
 clock+=10_000;
 const recent=s.observe({...common,sourceId:'2'.repeat(64),text:'我特别难过。',at:clock});
 assert.equal(recent.accepted,true);assert.ok(recent.state.valence<0);
 const before=recent.state.valence;
 clock+=100;
 const late=s.observe({...common,sourceId:'3'.repeat(64),text:'我很开心。',at:clock-9_000});
 assert.equal(late.accepted,true);assert.equal(late.transition.late,true);assert.equal(late.transition.major,false);
 assert.equal(late.state.observedAt,clock-100);
 assert.ok(late.state.valence<0,'the newer sad episode remains dominant after replaying the older positive episode');
 assert.ok(Math.abs(late.state.valence-before)<.1,'the old affect is aged from its source time rather than replayed as a new surge');
});

test('invalid identity, out-of-window observation and bounded state are fail closed',()=>{
 let clock=1000;const s=createAffectState({now:()=>clock,maxScopes:1});
 const one={accountScope:A,chatKey:C1,subjectId:S,sourceId:T,text:'我今天很开心。'};
 assert.equal(s.observe({...one,chatKey:'qq:group:7'}).accepted,false);
 assert.equal(s.observe({...one,sourceId:'bad'}).accepted,false);
 assert.equal(s.observe({...one,at:clock+120000}).accepted,false);
 assert.equal(s.observe(one).accepted,true);
 assert.equal(s.observe({...one,chatKey:C2,sourceId:'e'.repeat(64),text:'我很难过。'}).accepted,true);
 assert.equal(s.size,1);
 assert.equal(s.read({...one,chatKey:C1}),null,'LRU bound evicts an old scope');
});
