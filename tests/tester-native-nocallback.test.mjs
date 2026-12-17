import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
const ACCOUNT='a'.repeat(64),SUBJECT='b'.repeat(64),CHAT='wechat:private:501',AT=Date.UTC(2026,9,31,8);
const id=n=>Number(n).toString(16).padStart(64,'0');
const cfg={memory:{enabled:true,chats:{[CHAT]:true},minCharsToExtract:100,maxContextChars:1800,timeZone:'UTC',
  emotion:{enabled:false},journal:{enabled:false},arbiter:{enabled:false},growth:{enabled:false},wormhole:{enabled:false,limit:2},
  retrieval:{enabled:true,candidateLimit:12,implicitLimit:2,explicitLimit:5,contextLimit:5,evidenceLimit:0,evidenceChars:0}},
  wechat:{whitelist:{private:['501'],groups:[]}}};
const item={id:'event-1',subjectId:SUBJECT,subject:'合成用户',kind:'event',memoryType:'event',slot:'project_event',topicKey:'星河项目',
  content:'我在星河项目提交了复审申请',status:'current',claimState:'current',hasEvidence:true,sourceIds:[id(700)],observedAt:AT,
  temporal:{eventStart:'2026-10-01',eventEnd:'2026-10-01',precision:'day',status:'current'}};
const src=fs.readFileSync(new URL('../platform/packages/dsh-social-bridge-plugin/native-context.mjs',import.meta.url),'utf8');
const creation=src.match(/const memoryBridge=createMemoryBridge\([^\n]+/u)[0];
for(const hostConfig of [{},{onMemoryRequestTrace:null},{onMemoryRequestTrace:undefined},{onMemoryRequestTrace:42},{channelConsumption:undefined}]){
  test('native host without callback works: '+JSON.stringify(hostConfig),async t=>{
    let calls=0,bridge;
    assert.doesNotThrow(()=>{bridge=vm.runInNewContext(creation+'\nmemoryBridge;',{root:undefined,loadedAccount:{id:ACCOUNT},ctx:{},
      provider:'',model:'',createUserMessage:undefined,BlockAssembler:undefined,accountReady:()=>true,pending:new Map(),log:{debug(){}},
      config:hostConfig,createMemoryBridge:o=>createMemoryBridge({accountScope:ACCOUNT,config:cfg,isAllowed:()=>true,log:{debug(){}},
        authorityTransport:async()=>{calls++;return {ok:true,generation:7,items:[structuredClone(item)],
          plan:{action:'recall',intent:'ordinary',includeSuperseded:false,includeArchived:false}};},...o})});});
    t.after(()=>bridge.dispose());
    const obs=(n)=>[{subjectId:SUBJECT,subject:'合成用户',sourceId:id(n),role:'user',text:'星河项目的大概情况',sourceText:'星河项目的大概情况',at:AT}];
    const rs=[];for(const n of [1,2,3])rs.push(await bridge.recallTurn(CHAT,obs(n),id(1000+n)));
    for(const r of rs)assert.ok(r&&typeof r.text==='string'&&r.text.length>0,'recall completes');
    assert.ok(calls>=1);
  });
}
