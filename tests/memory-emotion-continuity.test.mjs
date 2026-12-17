import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';

const ROOT=path.resolve(import.meta.dirname,'..'),ACCOUNT='a'.repeat(64),SUBJECT='b'.repeat(64),CHAT='wechat:private:99110004';
const hash=x=>crypto.createHash('sha256').update(x).digest('hex');
const config={memory:{enabled:true,emotion:{enabled:true},journal:{enabled:false},retrieval:{enabled:true},arbiter:{enabled:false}},wechat:{whitelist:{private:[99110004,99110005],groups:[]}}};
const onset='星河项目复审申请没通过。我非常失望。',follow='我反复想着这件事，今晚都睡不着。';
async function fixture(t,memory={},items=[]){
 let clock=Date.now(),index=0;t.mock.method(Date,'now',()=>clock);
 const root=await fs.mkdtemp(path.join(ROOT,'runtime/test-data/emotion-continuity-'));await fs.mkdir(path.join(root,'state'));await fs.writeFile(path.join(root,'state/memory-token.txt'),'synthetic-token');
 const bridge=createMemoryBridge({root,accountScope:ACCOUNT,config:{...config,memory:{...config.memory,...memory}},isAllowed:()=>true,log:{debug(){}},fetchImpl:async()=>new Response(JSON.stringify({ok:true,generation:0,items,plan:{action:'recall',intent:'ordinary'}}))});
 const turn=async(text,{chat=CHAT,subject=SUBJECT,source,key,extra={},workMode='social'}={})=>bridge.recallTurn(chat,[{subjectId:subject,subject:'测试成员',sourceId:source??hash(String(++index)),text,sourceText:text,at:clock,...extra}],key??String(index),{workMode});
 return {turn,advance(ms){clock+=ms;},async close(){bridge.dispose();await fs.rm(root,{recursive:true,force:true});t.mock.restoreAll();}};
}
const hasCue=r=>/\[角色回应状态：/u.test(r.replyBoundary);

test('same-event vent continuation is mild and does not create a fresh emotional observation',async t=>{
 const fx=await fixture(t);try{
  const first=await fx.turn(onset);assert.equal(first.roleResponse?.stance,'concern');assert.equal(hasCue(first),true);fx.advance(10000);
  const next=await fx.turn(follow);assert.equal(hasCue(next),true);assert.equal(next.roleResponse?.stance,'concern');assert.ok(next.roleResponse.intensity<=.25);assert.equal(next.roleResponse.majorTransition,false);
  assert.equal(next.userAffect.observedAt,first.userAffect.observedAt);assert.equal(next.roleResponse.observedAt,first.roleResponse.observedAt);assert.equal(next.emotionTransition,null);
  assert.doesNotMatch(next.replyBoundary,/sourceId|valence|arousal|dominance|affectContinuations|remaining|lease|generation/);
 }finally{await fx.close();}
});

test('continuation lasts at most two fresh followups without renewing its deadline',async t=>{
 const fx=await fixture(t);try{await fx.turn(onset);assert.equal(hasCue(await fx.turn(follow)),true);assert.equal(hasCue(await fx.turn('星河项目这件事我还是放不下。')),true);const third=await fx.turn('我还是一直想着这事。');assert.equal(third.roleResponse,null);assert.equal(hasCue(third),false);assert.equal(third.emotionTransition,null);}finally{await fx.close();}
});

test('expired same-event stance is not carried by the longer user-affect lifetime',async t=>{
 const fx=await fixture(t);try{const first=await fx.turn(onset);fx.advance(120001);const expired=await fx.turn(follow);assert.equal(expired.roleResponse,null);assert.equal(hasCue(expired),false);assert.equal(expired.userAffect.observedAt,first.userAffect.observedAt);}finally{await fx.close();}
});

test('the exact two-minute deadline is expired rather than an extra active instant',async t=>{
 const fx=await fixture(t);try{await fx.turn(onset);fx.advance(120000);assert.equal((await fx.turn(follow)).roleResponse,null);}finally{await fx.close();}
});

test('a new explicit emotion after old lease expiry is not cleared as stale presentation',async t=>{
 const fx=await fixture(t);try{await fx.turn(onset);fx.advance(120000);const fresh=await fx.turn('星河项目复审通过了。我非常兴奋。');assert.equal(fresh.roleResponse?.stance,'delight');assert.equal(hasCue(fresh),true);assert.equal(fresh.userAffect.label,'excited');}finally{await fx.close();}
});

test('a continuation cue cannot enlarge an exhausted memory context budget',async t=>{
 const fx=await fixture(t,{maxContextChars:100},[{id:'m-context',subjectId:SUBJECT,subject:'测试成员',kind:'fact',status:'current',content:'复审材料需要先检查原始记录并确认申请条件。'}]);try{await fx.turn(onset);const next=await fx.turn(follow);assert.equal(next.roleResponse,null);assert.equal(hasCue(next),false);assert.ok(next.text.length<=100);}finally{await fx.close();}
});

test('unpunctuated emotion-history wording is a question, not a fresh vent continuation',async t=>{
 const fx=await fixture(t);try{const first=await fx.turn(onset);const next=await fx.turn('星河项目我反复想着是什么心情');assert.equal(next.roleResponse,null);assert.equal(next.emotionTransition,null);assert.equal(next.userAffect.observedAt,first.userAffect.observedAt);}finally{await fx.close();}
});

test('a fresh explicit feeling on an exit turn is preserved as evidence but cannot keep the role stance open',async t=>{
 for(const tail of ['先不聊了。','接下来怎么准备复审材料？','帮我写接口代码。','星河项目什么时候复审？'])await t.test(tail,async sub=>{
  const fx=await fixture(sub);try{const first=await fx.turn(onset);fx.advance(1000);const exit=await fx.turn('我非常失望。'+tail);assert.equal(exit.roleResponse,null);assert.equal(hasCue(exit),false);assert.ok(exit.userAffect.observedAt>first.userAffect.observedAt);assert.equal((await fx.turn(follow)).roleResponse,null);}finally{await fx.close();}
 });
});

test('retrying the initiating source neither destroys nor refreshes its active lease',async t=>{
 const fx=await fixture(t);try{const source=hash('onset-retry'),first=await fx.turn(onset,{source,key:'onset'});fx.advance(10000);const repeat=await fx.turn(onset,{source,key:'onset'});assert.equal(repeat.emotionTransition,null);assert.equal(repeat.userAffect.observedAt,first.userAffect.observedAt);assert.equal(hasCue(await fx.turn(follow)),true);fx.advance(110000);assert.equal((await fx.turn(follow)).roleResponse,null);}finally{await fx.close();}
});

test('problem solving, fact checks, closing and topic changes exit continuity immediately',async t=>{
 for(const [name,text] of [
  ['solve','接下来怎么准备复审材料？'],['technical','帮我写一段接口代码。'],['fact','星河项目什么时候复审？'],['literal','星河项目的原话是什么？'],['closing','先不聊这件事了。'],['topic','月光项目这事我反复想着。'],['emotion-topic','月光项目当时的心情是什么？'],['ordinary-topic','今天想聊聊电影。'],['progress','星河项目复审通过了。'],
 ])await t.test(name,async sub=>{const fx=await fixture(sub);try{
   const first=await fx.turn(onset);const exit=await fx.turn(text);assert.equal(exit.roleResponse,null);assert.equal(hasCue(exit),false);assert.equal(exit.emotionTransition,null);assert.equal(exit.userAffect.observedAt,first.userAffect.observedAt);
   const resumed=await fx.turn(follow);assert.equal(resumed.roleResponse,null);assert.equal(hasCue(resumed),false,'a topic switch cannot silently reopen the old lease');
  }finally{await fx.close();}});
});

test('quoted, forwarded, assistant and multi-event input cannot establish or continue a stance lease',async t=>{
 for(const [name,extra] of [['quoted',{quoted:true}],['forwarded',{forwarded:true}],['assistant',{role:'assistant'}]])await t.test(name,async sub=>{const fx=await fixture(sub);try{await fx.turn(onset);const next=await fx.turn(follow,{extra});assert.equal(hasCue(next),false);assert.equal(next.roleResponse,null);}finally{await fx.close();}});
 const fx=await fixture(t);try{await fx.turn('星河项目没通过。我很失望。月光项目通过了。我很兴奋。');const next=await fx.turn(follow);assert.equal(next.roleResponse,null);}finally{await fx.close();}
});

test('same-topic presentation cannot cross member, chat or assistant work mode',async t=>{
 const fx=await fixture(t);try{await fx.turn(onset);for(const options of [{subject:'c'.repeat(64)},{chat:'wechat:private:99110005'},{workMode:'assistant'}]){const next=await fx.turn(follow,options);assert.equal(next.roleResponse,null);assert.equal(hasCue(next),false);}}finally{await fx.close();}
});

test('retries neither create observations nor extend a lease beyond its original expiry',async t=>{
 const fx=await fixture(t);try{const first=await fx.turn(onset);const source=hash('same-followup');await fx.turn(follow,{source,key:'retry'});fx.advance(119000);const retry=await fx.turn(follow,{source,key:'retry'});assert.equal(retry.userAffect.observedAt,first.userAffect.observedAt);assert.equal(retry.emotionTransition,null);fx.advance(1001);assert.equal((await fx.turn(follow,{source,key:'retry'})).roleResponse,null);}finally{await fx.close();}
});

test('bare or ambiguous event descriptions do not invent event identity',async t=>{
 const fx=await fixture(t);try{await fx.turn('申请没通过。我非常失望。');const next=await fx.turn(follow);assert.equal(next.roleResponse,null);assert.equal(next.emotionTransition,null);}finally{await fx.close();}
});
