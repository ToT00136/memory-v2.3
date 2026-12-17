import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';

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
// Execute the native host creation entry without loading the SDK or opening its
// listener. Only the memory service transport is replaced; recall/WM are real.
const nativeSource=fs.readFileSync(new URL('../platform/packages/dsh-social-bridge-plugin/native-context.mjs',import.meta.url),'utf8');
const nativeCreation=nativeSource.match(/const memoryBridge=createMemoryBridge\([^\n]+/u)?.[0];
assert.ok(nativeCreation,'native-context memory host creation entry exists');
function nativeFactory(hostConfig={}){
  return options=>vm.runInNewContext(nativeCreation+'\nmemoryBridge;',{
    root:undefined,loadedAccount:{id:ACCOUNT},ctx:{},provider:'',model:'',
    createUserMessage:undefined,BlockAssembler:undefined,accountReady:()=>true,
    pending:new Map(),log:{debug(){}},config:hostConfig,
    createMemoryBridge:nativeOptions=>createMemoryBridge({...options,...nativeOptions}),
  });
}

test('native-context host consumes channels and delivers request traces',async t=>{
  const traces=[];
  const f=fixture(t,{factory:nativeFactory({onMemoryRequestTrace:trace=>traces.push(trace)}),
    items:[event()],option:'omitted'});
  const recalled=await f.ask('星河项目的大概情况');
  assert.match(recalled.text,/事件概况：/u);
  assert.equal(traces.length,1);
  const selected=channelStep(traces[0],'channel_selected','gist');
  assert.deepEqual(ids(selected),['event-1']);
  assert.equal(f.calls.length,1);
  assert.equal(f.calls[0].route,'/recall');
});

test('native-context host safely handles absent or invalid tracing and explicit channel opt-out',async t=>{
  for(const hostConfig of [{},{onMemoryRequestTrace:'unavailable'},{channelConsumption:{enabled:false}}]){
    const f=fixture(t,{factory:nativeFactory(hostConfig),
      items:[event()],option:'omitted'});
    const recalled=await f.ask('星河项目的大概情况');
    assert.ok(recalled.text);
    if(hostConfig.channelConsumption?.enabled===false){
      assert.doesNotMatch(recalled.text,/事件概况：/u);
      assert.equal(f.traces.length,0);
    }
  }
});
