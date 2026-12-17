import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';

const ROOT=path.resolve(import.meta.dirname,'..');
const ACCOUNT='a'.repeat(64),SUBJECT='c'.repeat(64),CHAT='wechat:private:99110004';
const hash=value=>crypto.createHash('sha256').update(value).digest('hex');
const config={memory:{enabled:true,emotion:{enabled:true},journal:{enabled:false},retrieval:{enabled:true},arbiter:{enabled:false}},wechat:{whitelist:{private:[99110004],groups:[]}}};
const proposal=(claim,topic)=>({subjectId:SUBJECT,subject:'测试成员',kind:'event',content:claim,claimText:claim,topicKey:topic,slot:'project_stage',importance:.8,confidence:.95});

async function extract(text,claims){
 const root=await fs.mkdtemp(path.join(ROOT,'runtime','test-data','emotion-binding-'));
 await fs.mkdir(path.join(root,'state'));await fs.writeFile(path.join(root,'state','memory-token.txt'),'synthetic-token');
 const sourceId=hash(text),obs=[{subjectId:SUBJECT,subject:'测试成员',sourceId,text,sourceText:text,at:Date.now()}];
 let written;
 const bridge=createMemoryBridge({root,accountScope:ACCOUNT,config,isAllowed:()=>true,log:{debug(){}},
  fetchImpl:async(url,init)=>{const route=new URL(url).pathname,body=JSON.parse(init.body);if(route==='/remember')written=body;return new Response(JSON.stringify({ok:true,generation:0,items:[],facts:[],stored:claims.length}));},
  extractImpl:async()=>({items:claims.map(x=>({...x,sourceIds:[sourceId]}))})});
 // Exercise the binder even for an injected extractor proposal which the normal
 // write gate would reject (quotes/questions). This is not an admission test.
 // Snapshot the observed message state before teardown: disposal now erases
 // retained context, while these tests inspect affect binding during the turn.
 try{const state=await bridge.recallTurn(CHAT,obs,hash('batch:'+text));const extractionState={...state,writePolicy:{write:true,observations:obs},sourceRecords:[{subjectId:SUBJECT,sourceId,text,observedAt:obs[0].at}]};assert.equal(bridge.scheduleExtract(CHAT,obs,'RESPOND: 收到。',hash('batch:'+text),extractionState),true);assert.equal(await bridge.drain(),true);assert.ok(written,'accepted extraction must reach the real bridge remember projection');return {items:written.items,source:written.sourceRecords[0],state:structuredClone(state)};}
 finally{bridge.dispose();await fs.rm(root,{recursive:true,force:true});}
}

test('two events sharing one source keep their own literal emotion evidence',async()=>{
 const text='星河项目复审申请没通过。我非常失望。月光项目申请通过了。我非常兴奋。';
 const r=await extract(text,[proposal('星河项目复审申请没通过','星河项目复审申请'),proposal('月光项目申请通过了','月光项目申请')]);
 assert.deepEqual(r.items.map(x=>x.emotion?.label),['disappointed','excited']);
 assert.deepEqual(r.items.map(x=>x.emotion?.evidenceText),['我非常失望','我非常兴奋']);
 assert.equal(r.items[0].emotion.sourceId,r.items[1].emotion.sourceId);
 assert.ok(r.items.every(x=>r.source.text.includes(x.claimText)&&r.source.text.includes(x.emotion.evidenceText)));
 assert.equal(r.state.userAffect.label,'excited','message-level latest explicit self-observation remains separate');
});

test('same-sentence clauses bind by event position rather than last message emotion',async()=>{
 const r=await extract('星河项目没通过，我很失望；月光项目通过了，我很兴奋。',[proposal('星河项目没通过','星河项目'),proposal('月光项目通过了','月光项目')]);
 assert.deepEqual(r.items.map(x=>x.emotion?.label),['disappointed','excited']);
});

test('joint event statement with one unattached feeling stays message-level only',async()=>{
 const r=await extract('星河项目没通过，月光项目通过了。对此我非常失望。',[proposal('星河项目没通过','星河项目'),proposal('月光项目通过了','月光项目')]);
 assert.ok(r.items.every(x=>x.emotion===undefined));assert.equal(r.state.userAffect.label,'disappointed');
});

test('unextracted intervening event cannot donate its feeling to an earlier claim',async()=>{
 const r=await extract('星河项目没通过。月光项目通过了。我很兴奋。',[proposal('星河项目没通过','星河项目')]);
 assert.equal(r.items[0].emotion,undefined);
});

test('a feeling naming another event cannot bind to an adjacent earlier claim',async()=>{
 const r=await extract('星河项目没通过。我为月光项目很兴奋。',[proposal('星河项目没通过','星河项目')]);
 assert.equal(r.items[0].emotion,undefined);
});

test('historical event affect remains historical and never opens current response state',async()=>{
 const r=await extract('星河项目当时没通过。那时我非常失望。',[proposal('星河项目当时没通过','星河项目')]);
 assert.equal(r.items[0].emotion?.label,'disappointed');assert.equal(r.items[0].emotion?.current,false);
 assert.equal(r.state.userAffect,null);assert.equal(r.state.roleResponse,null);assert.equal(r.state.emotionTransition,null);
});

test('negated, quoted, third-party and uncertain feelings never become event tags',async t=>{
 for(const [name,tail] of [['denial','我并不失望。'],['quote','他说“我非常失望”。'],['third-party','他非常失望。'],['reported','朋友说我非常失望。'],['uncertain','我是不是很失望？'],['future','以后我会很兴奋。']])await t.test(name,async()=>{
  const r=await extract('星河项目没通过。'+tail,[proposal('星河项目没通过','星河项目')]);assert.equal(r.items[0].emotion,undefined);assert.equal(r.state.userAffect,null);
 });
});

test('absent, repeated, quoted or entity-inconsistent claims are not silently matched',async t=>{
 for(const [name,text,claim,topic] of [
  ['absent','星河项目没通过。我很失望。','月光项目没通过','月光项目'],
  ['repeated','星河项目没通过。我很失望。星河项目没通过。我很兴奋。','星河项目没通过','星河项目'],
  ['quoted','“星河项目没通过”。我很失望。','星河项目没通过','星河项目'],
  ['wrong-entity','星河项目没通过。我很失望。','星河项目没通过','月光项目'],
 ])await t.test(name,async()=>{const r=await extract(text,[proposal(claim,topic)]);assert.equal(r.items[0].emotion,undefined);});
});

test('opposed feelings for the same claim are not collapsed into an event-level last label',async()=>{
 const r=await extract('星河项目没通过。我很失望，也很兴奋。',[proposal('星河项目没通过','星河项目')]);assert.equal(r.items[0].emotion,undefined);
});
