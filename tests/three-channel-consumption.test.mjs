// Ordinary offline consumption only: actual bridges/WM, synthetic RAM transport.
// No SDK, model, file database, listener, B4, identity or R3 tests.
import test from 'node:test';
import assert from 'node:assert/strict';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
import {createWorkingMemory} from '../core/memory/WorkingMemory.mjs';
import {consumeMemoryChannels} from '../core/memory/MemoryChannels.mjs';
import {createMemoryCandidateRequest} from '../core/memory/MemoryCandidates.mjs';
import {markResidentResult,physicalScopeBinding} from '../core/memory/ResidentBinding.mjs';
import {createMemoryBridge as baselineBridge} from './fixtures/memory-three-channel-baseline/core/memory/MemoryRecall.mjs';

const ACCOUNT='a'.repeat(64),SUBJECT='b'.repeat(64),CHAT='wechat:private:501';
const AT=Date.UTC(2026,9,31,8),EVENT_AT=Date.UTC(2026,9,1,8);
const identifier=n=>Number(n).toString(16).padStart(64,'0');
const clock=()=>{let value=AT;return {now:()=>value,advance:ms=>value+=ms};};
const config=({maxChars=1800,maxItems=5}={})=>({memory:{enabled:true,chats:{[CHAT]:true},
  minCharsToExtract:100,maxContextChars:maxChars,timeZone:'UTC',
  emotion:{enabled:false},journal:{enabled:false},arbiter:{enabled:false},growth:{enabled:false},
  wormhole:{enabled:false,limit:2},retrieval:{enabled:true,candidateLimit:12,implicitLimit:2,
    explicitLimit:5,contextLimit:maxItems,evidenceLimit:0,evidenceChars:0}},
  wechat:{whitelist:{private:['501'],groups:[]}}});
const fact=(id='hobby-1',extra={})=>({id,subjectId:SUBJECT,subject:'合成用户',kind:'preference',
  memoryType:'profile',slot:'hobby',topicKey:'hobby',content:'我喜欢游泳',status:'current',
  claimState:'current',hasEvidence:true,sourceIds:[identifier(700)],observedAt:EVENT_AT,...extra});
const event=(id='event-1',extra={})=>fact(id,{kind:'event',memoryType:'event',slot:'project_event',
  topicKey:'星河项目',content:'我在星河项目提交了复审申请',
  temporal:{eventStart:'2026-10-01',eventEnd:'2026-10-01',precision:'day',status:'current'},...extra});
const historicalEmotion=()=>({label:'disappointed',observedAt:EVENT_AT,current:false,
  valence:-.6,arousal:.3,dominance:.2,intensity:.65,confidence:.95});
const observations=(text,source=1,at=AT,extra={})=>[{subjectId:SUBJECT,subject:'合成用户',
  sourceId:identifier(source),role:'user',text,sourceText:text,at,...extra}];
const result=(items,extra={})=>({ok:true,generation:7,items:structuredClone(items),
  plan:{action:'recall',intent:'ordinary',includeSuperseded:false,includeArchived:false},...extra});

function fixture(t,{factory=createMemoryBridge,items=[fact()],cfg=config(),enabled=true,
  halfLifeMs=1000,fadeThreshold=.1,option='enabled'}={}){
  const time=clock(),calls=[],traces=[];let corpus=structuredClone(items),responseExtra={};
  const channelConsumption=option==='omitted'?{}:{channelConsumption:{enabled:option==='disabled'?false:enabled,
    now:time.now,halfLifeMs,fadeThreshold}};
  const bridge=factory({accountScope:ACCOUNT,config:cfg,isAllowed:()=>true,log:{debug(){}},
    ...channelConsumption,onMemoryRequestTrace:trace=>traces.push(trace),
    authorityTransport:async(route,body)=>{calls.push({route,body:structuredClone(body)});
      assert.equal(route,'/recall','channel consumption must not add another API or shortcut');
      return result(corpus,responseExtra);}});
  t.after(()=>bridge.dispose());
  return {bridge,time,calls,traces,cfg,ask:(text,source=1)=>bridge.recallTurn(CHAT,observations(text,source,time.now()),identifier(1000+source)),
    setItems:rows=>corpus=structuredClone(rows),setExtra:extra=>responseExtra=structuredClone(extra)};
}
function channelStep(trace,stage,channel){
  const step=trace.steps.find(row=>row.stage===stage&&row.origin==='channel_'+channel);
  assert.ok(step,`actual ${stage} must record ${channel}`);return step;
}
function ids(step){return step.references.map(row=>row.memoryId);}
function wmFixture(){
  const time=clock(),wm=createWorkingMemory({accountScope:ACCOUNT,now:time.now,
    channels:{enabled:true,now:time.now,halfLifeMs:1000,fadeThreshold:.01}});
  const accept=(text,source,rows=[fact()],extra={})=>wm.accept({chatKey:CHAT,
    observations:observations(text,source,time.now()),requestId:'request-'+source,
    result:{generation:7,query:text,items:rows},residencySource:'retrieval',shadowUserOrigin:true,
    shadowBudget:{maxItems:5,maxContentChars:1800},...extra});
  return {wm,time,accept,snapshot:()=>wm.shadowSnapshot({chatKey:CHAT,observations:observations('peek')})};
}

test('omitted and explicitly disabled mode preserve complete packaged376-baseline responses and calls',async t=>{
  for(const rows of [[fact()],[event()],[event('historical',{emotion:historicalEmotion()})]]){
    const old=fixture(t,{factory:baselineBridge,items:rows,option:'omitted'}),
      omitted=fixture(t,{items:rows,option:'omitted'}),disabled=fixture(t,{items:rows,option:'disabled'});
    for(const [index,query]of ['我的爱好是什么？','星河项目的大概情况'].entries()){
      const expected=await old.ask(query,index+1);
      assert.deepEqual(await omitted.ask(query,index+1),expected);
      assert.deepEqual(await disabled.ask(query,index+1),expected);
    }
    assert.deepEqual(omitted.calls,old.calls);assert.deepEqual(disabled.calls,old.calls);
    assert.deepEqual(omitted.traces,old.traces);assert.deepEqual(disabled.traces,old.traces);
  }
});

test('channel-only WM observes all three ordinary event views without enabling a resident shortcut',()=>{
  const f=wmFixture(),row=event('event-observed',{emotion:historicalEmotion()}),before=structuredClone(row);
  f.accept(row.content,1,[row]);const snapshot=f.snapshot();
  assert.equal(snapshot.mode,'shadow_only');assert.equal(snapshot.rendered,false);
  for(const channel of ['fact','gist','affect'])assert.deepEqual(snapshot.channels[channel].map(e=>e.memoryId),[row.id]);
  assert.equal(snapshot.channels.affect[0].current,false);
  assert.equal(snapshot.channels.affect[0].emotionObservedAt,EVENT_AT);
  assert.deepEqual(row,before);assert.equal('residentPlan'in f.wm,false);
});

test('duplicate sources and assistant outputs do not reinforce; a new literal user rehearsal can',()=>{
  const f=wmFixture(),row=fact();f.accept(row.content,1,[row]);f.time.advance(200);
  const before=f.snapshot();f.accept(row.content,1,[row]);const duplicate=f.snapshot();
  assert.equal(duplicate.channels.fact[0].strength,before.channels.fact[0].strength);
  assert.equal(duplicate.channels.fact[0].userCount,before.channels.fact[0].userCount);
  assert.equal(duplicate.channels.fact[0].activity,before.channels.fact[0].activity);
  f.wm.observeReply({chatKey:CHAT,observations:observations(row.content),replyId:'same-reply',
    text:row.content,generatedNotDelivered:true});
  f.wm.observeReply({chatKey:CHAT,observations:observations(row.content),replyId:'same-reply',
    text:row.content,generatedNotDelivered:true});
  const assistant=f.snapshot();assert.deepEqual(assistant.channels,duplicate.channels);
  assert.equal(assistant.events.assistant_output,1);
  f.accept(row.content,2,[row]);const fresh=f.snapshot();
  assert.ok(fresh.channels.fact[0].strength>before.channels.fact[0].strength);
  assert.equal(fresh.channels.fact[0].userCount,before.channels.fact[0].userCount+1);
  assert.equal(fresh.channels.fact[0].observedAt,row.observedAt);
});

test('fact activity changes actual bridge selection/text while every turn still fully recalls',async t=>{
  const f=fixture(t,{fadeThreshold:.5}),old=fixture(t,{factory:baselineBridge,option:'omitted'}),row=fact();
  await f.ask(row.content,1);await old.ask(row.content,1);
  const active=await f.ask('我的爱好是什么？',2);await old.ask('我的爱好是什么？',2);
  assert.match(active.text,/游泳/);assert.deepEqual(active.contextItemIds,[row.id]);
  assert.deepEqual(ids(channelStep(f.traces.at(-1),'channel_rendered','fact')),[row.id]);
  f.time.advance(20000);old.time.advance(20000);
  const faded=await f.ask('我的爱好是什么？',3),ordinary=await old.ask('我的爱好是什么？',3);
  assert.doesNotMatch(faded.text,/游泳/);assert.deepEqual(faded.contextItemIds,[]);
  assert.match(ordinary.text,/游泳/);assert.notEqual(faded.text,ordinary.text);
  assert.equal(f.calls.length,3);assert.equal(old.calls.length,3);
});

test('gist actually changes rendered text but canonical content and original event date stay intact',async t=>{
  const row=event(),before=structuredClone(row),f=fixture(t,{items:[row]}),
    old=fixture(t,{factory:baselineBridge,items:[row],option:'omitted'});
  const actual=await f.ask('星河项目的大概情况'),ordinary=await old.ask('星河项目的大概情况');
  assert.notEqual(actual.text,ordinary.text);assert.match(actual.text,/事件概况/);
  assert.ok(actual.text.includes(row.content));assert.deepEqual(actual.contextItemIds,[row.id]);
  assert.equal(actual.items[0].content,row.content);assert.equal(actual.items[0].temporal.eventStart,'2026-10-01');
  assert.deepEqual(ids(channelStep(f.traces.at(-1),'channel_selected','gist')),[row.id]);
  assert.deepEqual(ids(channelStep(f.traces.at(-1),'channel_rendered','gist')),[row.id]);
  assert.deepEqual(row,before);assert.deepEqual(f.calls,old.calls);
});

test('affect actually renders the event observation without inventing current mood or role stance',async t=>{
  const row=event('event-affect',{emotion:historicalEmotion()}),f=fixture(t,{items:[row]}),
    old=fixture(t,{factory:baselineBridge,items:[row],option:'omitted'});
  const actual=await f.ask('星河项目当时什么心情？'),ordinary=await old.ask('星河项目当时什么心情？');
  assert.notEqual(actual.text,ordinary.text);assert.match(actual.text,/事件情绪/);
  assert.match(actual.text,/不代表当前心情/);assert.match(actual.text,/失望/);
  assert.equal(actual.text.split('失望').length-1,1,'the explicit affect view must not duplicate the renderer emotion label');
  assert.equal(actual.userAffect,null);assert.equal(actual.roleResponse,null);
  assert.equal(actual.items[0].emotion.current,false);assert.equal(actual.items[0].emotion.observedAt,EVENT_AT);
  assert.deepEqual(actual.items[0].emotion,row.emotion,'the canonical event emotion remains complete despite the temporary presentation view');
  assert.equal(actual.items[0].content,row.content);
  assert.deepEqual(ids(channelStep(f.traces.at(-1),'channel_rendered','affect')),[row.id]);
});

test('fact/gist/affect use the same configured item and character budgets as ordinary context',async t=>{
  for(const [query,rows]of [
    ['我的爱好是什么？',Array.from({length:4},(_,i)=>fact('fact-'+i,{content:'我喜欢合成爱好项目'+i}))],
    ['星河项目的大概情况',Array.from({length:4},(_,i)=>event('gist-'+i,{content:'我在星河项目完成合成步骤'+i}))],
    ['星河项目当时什么心情？',Array.from({length:4},(_,i)=>event('affect-'+i,{content:'我在星河项目完成合成事项'+i,emotion:historicalEmotion()}))],
  ]){
    const cfg=config({maxChars:360,maxItems:2}),f=fixture(t,{items:rows,cfg}),
      old=fixture(t,{factory:baselineBridge,items:rows,cfg,option:'omitted'});
    const actual=await f.ask(query),ordinary=await old.ask(query);
    assert.ok(actual.text.length<=cfg.memory.maxContextChars);assert.ok(ordinary.text.length<=cfg.memory.maxContextChars);
    assert.ok(actual.contextItemIds.length<=cfg.memory.retrieval.contextLimit);
    assert.equal(new Set(actual.contextItemIds).size,actual.contextItemIds.length);
    assert.deepEqual(f.calls,old.calls);assert.equal(f.calls[0].body.limit,old.calls[0].body.limit);
    assert.equal('channelConsumption'in f.calls[0].body,false);
  }
});

test('exact original-words/time request bypasses overview choice and uses the ordinary fresh fact view',async t=>{
  const row=event('exact-event',{emotion:historicalEmotion()}),f=fixture(t,{items:[row]}),
    old=fixture(t,{factory:baselineBridge,items:[row],option:'omitted'}),query='星河项目大概情况，准确原话和时间是什么？';
  const actual=await f.ask(query),ordinary=await old.ask(query);
  assert.equal(actual.text,ordinary.text);assert.deepEqual(actual.contextItemIds,ordinary.contextItemIds);
  assert.deepEqual(actual.items,ordinary.items);assert.deepEqual(f.calls,old.calls);
  assert.doesNotMatch(actual.text,/事件概况：/);
  assert.deepEqual(ids(channelStep(f.traces.at(-1),'channel_selected','fact')),[row.id]);
});

test('an empty fresh corpus cannot render old cached fact, gist or affect text',async t=>{
  const row=event('cached-event',{emotion:historicalEmotion()}),f=fixture(t,{items:[row]});
  assert.match((await f.ask('星河项目的大概情况',1)).text,/复审申请/);
  f.setItems([]);
  for(const [index,query]of ['星河项目的大概情况','星河项目当时什么心情？','星河项目的准确原话'].entries()){
    const actual=await f.ask(query,index+2);
    assert.doesNotMatch(actual.text,/复审申请|失望/);assert.deepEqual(actual.contextItemIds,[]);
    assert.deepEqual(actual.diagnostics.injectedIds,[]);
  }
  assert.equal(f.calls.length,4);
});

test('same-ID correction resets prior rehearsal activity rather than carrying it into new content/time',()=>{
  const f=wmFixture(),row=fact();
  for(let i=1;i<=4;i++)f.accept(row.content,i,[row]);
  const previous=f.snapshot().channels.fact[0];assert.ok(previous.strength>1.5);
  const corrected=fact(row.id,{content:'我喜欢阅读',observedAt:EVENT_AT+60000});
  f.accept('我的爱好是什么？',10,[corrected]);const current=f.snapshot().channels.fact[0];
  assert.equal(current.memoryId,row.id);assert.equal(current.strength,1);assert.equal(current.userCount,0);
  assert.notEqual(current.referenceRevision,previous.referenceRevision);assert.equal(current.observedAt,corrected.observedAt);
  assert.equal(row.content,'我喜欢游泳');
});

test('same-ID correction appears in actual fresh bridge context and never revives the old wording',async t=>{
  const f=fixture(t),row=fact();await f.ask(row.content,1);
  f.setItems([fact(row.id,{content:'我喜欢阅读',observedAt:EVENT_AT+60000})]);
  const actual=await f.ask('我的爱好是什么？',2);
  assert.match(actual.text,/阅读/);assert.doesNotMatch(actual.text,/游泳/);
  assert.equal(actual.items[0].content,'我喜欢阅读');assert.equal(actual.items[0].observedAt,EVENT_AT+60000);
});

test('ordinary continuation has one rendered reference and one occurrence, not duplicate channel copies',async t=>{
  const row=event('continue-event',{emotion:historicalEmotion()}),f=fixture(t,{items:[row]});
  for(const [index,query]of ['星河项目的大概情况','后来呢？','星河项目的大概情况'].entries()){
    const actual=await f.ask(query,index+1);
    assert.deepEqual(actual.contextItemIds,[row.id]);assert.deepEqual(actual.diagnostics.injectedIds,[row.id]);
    assert.equal(actual.text.split(row.content).length-1,1);
    const rendered=f.traces.at(-1).steps.filter(step=>step.stage==='channel_rendered');
    assert.equal(rendered.length,1);assert.deepEqual(ids(rendered[0]),[row.id]);
  }
});

test('consumer without applicable channel metadata falls back to present canonical references only',()=>{
  const row=fact(),entry=createMemoryCandidateRequest(),original=structuredClone(row);
  const consumed=consumeMemoryChannels({items:[row],snapshot:null,query:'我的爱好是什么？',
    plan:{action:'recall'},generation:7,select:entry.select,maxItems:5});
  assert.equal(consumed.items[0],row);assert.deepEqual(row,original);entry.finish();
  const empty=createMemoryCandidateRequest();
  const none=consumeMemoryChannels({items:[],snapshot:{channels:{fact:[{memoryId:row.id}]}},
    query:'我的爱好是什么？',plan:{action:'recall'},generation:7,select:empty.select});
  assert.deepEqual(none.items,[]);empty.finish();
});

test('channel regression: evicted metadata replay does not reactivate an old source/request',()=>{
  const time=clock(),wm=createWorkingMemory({accountScope:ACCOUNT,now:time.now,maxFacts:1,
    channels:{enabled:true,halfLifeMs:1000,fadeThreshold:.1}}),query='我的爱好是什么？';
  const rows=Array.from({length:4},(_,i)=>fact('eviction-'+i,{content:'我喜欢合成爱好'+i}));
  const accept=(row,source)=>wm.accept({chatKey:CHAT,observations:observations(query,source,time.now()),
    result:{generation:7,query,items:[row]},requestId:'eviction-request-'+source,
    residencySource:'retrieval',shadowUserOrigin:true,shadowBudget:{maxItems:5,maxContentChars:1800}});
  const snapshot=()=>wm.shadowSnapshot({chatKey:CHAT,observations:observations(query)});
  for(let i=0;i<rows.length;i++)accept(rows[i],i+1);
  assert.equal(snapshot().channels.fact.some(entry=>entry.memoryId===rows[0].id),false,
    'fixture must actually evict the oldest channel metadata while retaining its dedup receipt');
  time.advance(20000);accept(rows[0],1);
  const replayed=snapshot(),old=replayed.channels.fact.find(entry=>entry.memoryId===rows[0].id);
  assert.equal(old?.eligibleByActivity??false,false,
    'replaying a known source/request after metadata eviction must not create fresh access activity');
  const repeated=createMemoryCandidateRequest(),consumed=consumeMemoryChannels({items:[rows[0]],
    snapshot:replayed,query,plan:{action:'recall'},generation:7,select:repeated.select});
  assert.deepEqual(consumed.items,[]);repeated.finish();
  accept(rows[0],5);const newlyAccessed=snapshot(),fresh=newlyAccessed.channels.fact.find(entry=>entry.memoryId===rows[0].id);
  assert.equal(fresh?.eligibleByActivity,true,'a genuinely new user request may still give short retrieval activation');
  const newRequest=createMemoryCandidateRequest(),active=consumeMemoryChannels({items:[rows[0]],
    snapshot:newlyAccessed,query,plan:{action:'recall'},generation:7,select:newRequest.select});
  assert.deepEqual(active.items.map(row=>row.id),[rows[0].id]);newRequest.finish();
});

test('channel regression: channel decay options do not change simultaneous resident plan or snapshot',()=>{
  const time=clock(),residency={enabled:true,halfLifeMs:120000,fadeThreshold:.05,
    leaseMs:600000,leaseTurns:20},single=createWorkingMemory({accountScope:ACCOUNT,now:time.now,residency}),
    combined=createWorkingMemory({accountScope:ACCOUNT,now:time.now,residency,
      channels:{enabled:true,halfLifeMs:500,fadeThreshold:.8}}),row=fact('combined-options'),query='我的爱好是什么？';
  // Same ordinary trusted admission shape used by the existing RAM resident fixtures.
  // This is a decay-combination test, not an authority/identity boundary test.
  const binding={version:2,needKey:'hobby',managed:false,
    physicalScopeBinding:physicalScopeBinding(ACCOUNT,CHAT,[SUBJECT],'hobby'),
    identityBinding:identifier(801),storeEpoch:identifier(802),revision:identifier(803)};
  const admitted=markResidentResult({generation:7,query,items:[row],readIdentity:binding.identityBinding,
    residentBindings:{hobby:binding}}),obs=observations(query,1,time.now());
  for(const wm of [single,combined])assert.ok(wm.accept({chatKey:CHAT,observations:obs,
    result:admitted,requestId:'combined-options-admission',residencySource:'retrieval'}));
  const view=wm=>wm.residentSnapshot({chatKey:CHAT,observations:obs});
  const plan=wm=>wm.residentPlan({chatKey:CHAT,observations:observations(query,2,time.now()),
    query,requestId:'combined-options-next'});
  assert.deepEqual(view(combined),view(single));assert.equal(plan(single).eligible,true);
  assert.deepEqual(plan(combined),plan(single));
  time.advance(5000);
  assert.equal(plan(single).eligible,true,'the existing resident half-life/lease must still allow this ordinary query');
  assert.deepEqual(view(combined),view(single),'channel half-life must not alter resident activity');
  assert.deepEqual(plan(combined),plan(single),'channel fade threshold must not suppress a valid resident plan');
});

test('channel language: current-language Chinese questions select the relevant fresh fact before an unrelated hobby',async t=>{
  const queries=[
    '我现在在学什么语言？',
    '我目前正在学习哪门语言？',
    '我最近在学习什么语言来着？',
    '我正在学哪种语言呢？',
    '我在学什么语言？',
    '我现在学习的语言是什么？',
    '我目前在学的是什么语言？',
    '我现在正在学习的是什么语言？',
  ];
  for(const query of queries)await t.test(query,async sub=>{
    const hobby=fact('language-hobby',{content:'我喜欢海边散步'}),language=fact('language-current',
      {kind:'fact',slot:'study_language',topicKey:'study_language',content:'我现在在学 Rust'}),
      rows=[hobby,language],cfg=config({maxChars:1800,maxItems:1}),f=fixture(sub,{items:rows,cfg}),
      old=fixture(sub,{factory:baselineBridge,items:rows,cfg,option:'omitted'}),
      disabled=fixture(sub,{items:rows,cfg,option:'disabled'});
    const actual=await f.ask(query),ordinary=await old.ask(query),off=await disabled.ask(query);
    assert.match(actual.text,/Rust/);assert.doesNotMatch(actual.text,/海边散步/);
    assert.deepEqual(actual.contextItemIds,[language.id]);
    assert.deepEqual(actual.items.map(row=>row.id),[language.id]);
    const selected=channelStep(f.traces.at(-1),'channel_selected','fact');
    assert.equal(selected.reason,'channel_activity_selection');assert.deepEqual(ids(selected),[language.id]);
    assert.deepEqual(ids(channelStep(f.traces.at(-1),'channel_rendered','fact')),[language.id]);
    assert.ok(actual.text.length<=cfg.memory.maxContextChars);
    assert.equal(actual.contextItemIds.length,cfg.memory.retrieval.contextLimit);
    assert.deepEqual(f.calls,old.calls);assert.deepEqual(disabled.calls,old.calls);
    assert.match(ordinary.text,/海边散步/,'the fixed ordinary baseline must retain original candidate order');
    assert.deepEqual(off,ordinary,'the new bounded language classifier must not change disabled behavior');
  });
});

test('channel language: history, negation, third-party, statement and ambiguous requests retain ordinary fallback',async t=>{
  const queries=[
    '我以前在学什么语言？',
    '我现在没有在学什么语言？',
    '他现在在学什么语言？',
    '我现在在学 Rust。',
    '我现在在学什么？',
    '我现在在学哪一类？',
  ];
  for(const query of queries)await t.test(query,async sub=>{
    const rows=[fact('language-hobby',{content:'我喜欢海边散步'}),fact('language-current',
      {kind:'fact',slot:'study_language',topicKey:'study_language',content:'我现在在学 Rust'})],
      cfg=config({maxChars:1800,maxItems:1}),f=fixture(sub,{items:rows,cfg}),
      old=fixture(sub,{factory:baselineBridge,items:rows,cfg,option:'omitted'}),
      disabled=fixture(sub,{items:rows,cfg,option:'disabled'});
    const actual=await f.ask(query),ordinary=await old.ask(query),off=await disabled.ask(query);
    assert.equal(actual.text,ordinary.text);assert.deepEqual(actual.contextItemIds,ordinary.contextItemIds);
    assert.deepEqual(actual.items,ordinary.items);assert.deepEqual(off,ordinary);
    assert.deepEqual(f.calls,old.calls);assert.deepEqual(disabled.calls,old.calls);
    const selected=channelStep(f.traces.at(-1),'channel_selected','fact');
    assert.notEqual(selected.reason,'channel_activity_selection',
      'this utterance does not prove a supported current self-language question');
    assert.ok(actual.text.length<=cfg.memory.maxContextChars);assert.ok(actual.contextItemIds.length<=1);
  });
});
