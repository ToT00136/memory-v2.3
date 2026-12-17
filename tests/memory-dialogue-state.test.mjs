import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
import {createEmotionExpression} from '../core/dialogue/EmotionExpression.mjs';

const ROOT=path.resolve(import.meta.dirname,'..'),A='a'.repeat(64),P='b'.repeat(64),CHAT='wechat:private:99110004';
const cfg={memory:{enabled:true,emotion:{enabled:true},retrieval:{enabled:true},journal:{enabled:false},arbiter:{enabled:false}},wechat:{whitelist:{private:[99110004,99110005],groups:[]}}};
const hash=x=>crypto.createHash('sha256').update(x).digest('hex');
const cue=r=>/\[角色回应状态：/u.test(r.replyBoundary);
async function fixture(t){
 let clock=Date.now(),serial=0,generation=0;t.mock.method(Date,'now',()=>clock);
 const root=await fs.mkdtemp(path.join(ROOT,'runtime/test-data/dialogue-state-'));await fs.mkdir(path.join(root,'state'));await fs.writeFile(path.join(root,'state/memory-token.txt'),'synthetic-token');
 const bridge=createMemoryBridge({root,accountScope:A,config:cfg,isAllowed:()=>true,log:{debug(){}},fetchImpl:async()=>new Response(JSON.stringify({ok:true,generation,items:[],plan:{action:'recall',intent:'ordinary'}}))});
 return {advance(ms){clock+=ms;},generation(value){generation=value;},async turn(text,{subject=P,chat=CHAT}={}){clock+=1;const id=hash(String(++serial));return bridge.recallTurn(chat,[{subjectId:subject,subject:'测试成员',sourceId:id,text,sourceText:text,at:clock}],id);},async close(){bridge.dispose();await fs.rm(root,{recursive:true,force:true});t.mock.restoreAll();}};
}

test('negated event endings and negated conversation closing preserve a real ongoing lease',async t=>{
 for(const text of ['这事还没完，我一直放不下','这事还没结束，我一直放不下','这事没有结束，我一直放不下','这事尚未结束，我一直放不下','不要结束这个话题，我一直放不下','我不想结束这个话题，我一直放不下','我不愿意结束这个话题，我一直放不下','现在还不能结束这个话题，我一直放不下','这事还没结束，不要换个话题，我一直放不下'])await t.test(text,async sub=>{
  const fx=await fixture(sub);try{const first=await fx.turn('星河项目复审没有通过，我非常失望。');const next=await fx.turn(text);assert.equal(cue(next),true);assert.equal(next.roleResponse?.stance,'concern');assert.ok(next.roleResponse.intensity<=.25);assert.equal(next.emotionTransition,null);assert.equal(next.userAffect.observedAt,first.userAffect.observedAt);assert.equal(cue(await fx.turn('我还是一直想着这件事。')),true);assert.equal((await fx.turn('我还是一直想着这件事。')).roleResponse,null);}finally{await fx.close();}
 });
});

test('affirmative close, switch, solve, technical and literal turns still end the continuation lease',async t=>{
 for(const text of ['不聊了。','结束这个话题吧。','结束吧。','换个话题，聊聊电影。','这事还没结束，不过今天先这样。','接下来怎么准备复审材料？','帮我改代码。','星河项目的原话是什么？'])await t.test(text,async sub=>{
  const fx=await fixture(sub);try{await fx.turn('星河项目复审没有通过，我非常失望。');const exit=await fx.turn(text);assert.equal(exit.roleResponse,null);assert.equal(cue(exit),false);assert.equal(exit.emotionTransition,null);assert.equal((await fx.turn('我一直放不下这事。')).roleResponse,null);}finally{await fx.close();}
 });
});

test('a silent intervening turn does not erase independent unleased role state or expose it',async t=>{
 for(const text of ['好的','帮我改代码。','接下来怎么准备材料？','换个话题，聊聊电影。','月光项目的情绪氛围','请核对原话。'])await t.test(text,async sub=>{
  const fx=await fixture(sub);try{const first=await fx.turn('我很失望。');assert.equal(first.roleResponse?.stance,'concern');const middle=await fx.turn(text);assert.equal(middle.roleResponse,null);assert.equal(cue(middle),false);assert.equal(middle.emotionTransition,null);assert.equal(middle.userAffect.observedAt,first.userAffect.observedAt);const last=await fx.turn('我很开心。');assert.equal(last.roleResponse?.stance,'delight');assert.equal(last.emotionTransition?.role?.from,'concern');assert.equal(last.emotionTransition?.role?.to,'delight');}finally{await fx.close();}
 });
});

test('unleased state retains ordinary generation, expiry and scope fences',async t=>{
 const fx=await fixture(t);try{
  await fx.turn('我很失望。');assert.equal((await fx.turn('我很开心。',{subject:'c'.repeat(64)})).emotionTransition.role.from,'neutral');assert.equal((await fx.turn('我很开心。',{chat:'wechat:private:99110005'})).emotionTransition.role.from,'neutral');
  fx.generation(1);assert.equal((await fx.turn('我很开心。')).emotionTransition.role.from,'neutral');
  fx.advance(2*60*60_000+1);assert.equal((await fx.turn('我很失望。')).emotionTransition.role.from,'neutral');
 }finally{await fx.close();}
});

test('suppressing a stored expression is a projection decision, not a state deletion or refresh',()=>{
 const at=1790000000000,scope={accountScope:A,chatKey:CHAT,subjectId:P};const expression=createEmotionExpression({now:()=>at});
 expression.observe({...scope,sourceId:'e'.repeat(64),observedAt:at,userAffect:{label:'disappointed',intensity:.72,confidence:.9}});
 const before=expression.checkpoint(scope),muted=expression.render({...scope,intent:'general_chat',suppressStoredState:true});assert.equal(muted.state,null);assert.equal(muted.text,'');assert.deepEqual(expression.checkpoint(scope),before);
 assert.equal(expression.render({...scope,intent:'general_chat'}).state?.stance,'concern');
});
