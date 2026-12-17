import test from 'node:test';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {createConversationDirector} from '../core/dialogue/ResponsePlanner.mjs';

const H=s=>createHash('sha256').update(s).digest('hex');
const account=H('reply-intent-account'),member=H('reply-intent-member'),source=H('reply-intent-source');
const chat='wechat:private:99000077';let serial=0;
const make=()=>createConversationDirector({accountScope:account,now:()=>1800000000000});
const turn=(d,text)=>d.beginTurn({chatKey:chat,batchId:`reply-intent-${++serial}`,observations:[{subjectId:member,sourceId:source,subject:'测试成员',text,at:1800000000000}]});

test('compound Chinese acknowledgements are a receipt act, not an invitation to ask again',()=>{
 const d=make();
 for(const text of ['嗯，谢谢。','好，收到！','谢谢你，懂了。','Thanks, got it.']){
  const t=turn(d,text);assert.equal(t.plan.intent,'short_ack',text);assert.equal(t.plan.responseAct,'acknowledge');assert.equal(t.plan.followUp,'none');assert.equal(t.plan.questionPolicy,'none');assert.match(t.text,/简短自然的承接/);
 }
 d.dispose();
});

test('direct factual questions call for an answer, with clarification only for a blocking ambiguity',()=>{
 const d=make();
 const t=turn(d,'我现在喜欢辣味吗？');
 assert.equal(t.plan.intent,'direct_question');assert.equal(t.plan.responseAct,'answer');assert.equal(t.plan.questionPolicy,'blockers_only');assert.equal(t.plan.followUp,'essential_only');
 assert.match(t.text,/先回答用户这次实际问的内容/);assert.match(t.text,/只有对象或条件确实无法/);assert.match(t.text,/不再加一个/);
 d.dispose();
});

test('a repeated question streak remains available for adaptation without blocking a user-requested question',()=>{
 const d=make();
 for(let i=0;i<2;i++){
  const t=turn(d,i===0?'今天有点累':'刚坐下');
  d.finishTurn({chatKey:chat,batchId:`reply-intent-${serial}`,token:t.token,output:'RESPOND: 先歇歇？'});
 }
 const ask=turn(d,'我现在吃辣吗？');assert.equal(ask.plan.questionStreak,2);assert.equal(ask.plan.responseAct,'answer');assert.match(ask.text,/近期生成的回复连续以问题收尾/);
 const explicit=turn(d,'这次考考我，来个小测问题。');assert.equal(explicit.plan.responseAct,'elicit');assert.equal(explicit.plan.questionPolicy,'requested');assert.equal(explicit.plan.followUp,'essential_only');assert.match(explicit.text,/用户明确邀请你向他提问或出题/);
 d.dispose();
});

test('an explicit question request takes priority over a stored preference to avoid questions',()=>{
 const d=make();const pref=turn(d,'以后闲聊别每句都问我问题');
 d.finishTurn({chatKey:chat,batchId:`reply-intent-${serial}`,token:pref.token,output:'RESPOND: 好。'});
 const requested=turn(d,'这次考考我，来个小测问题。');
 assert.equal(requested.plan.questionPolicy,'requested');assert.equal(requested.plan.followUp,'essential_only');
 assert.match(requested.text,/用户明确邀请你向他提问或出题/);assert.doesNotMatch(requested.text,/用户明确不喜欢反问/);
 d.dispose();
});

test('successful grammatical confirmation and wh-questions count even when closed by a full stop',()=>{
 for(const output of ['RESPOND: 喜欢啊，你不是爱吃辣吗。','RESPOND: 学到哪了。','RESPOND: 你回来了么！']){
  const d=make();const first=turn(d,'收到');
  assert.equal(d.finishTurn({chatKey:chat,batchId:`reply-intent-${serial}`,token:first.token,output}),true);
  const next=turn(d,'嗯');assert.equal(next.plan.questionStreak,1,output);d.dispose();
 }
});

test('rhetorical emphatic 呢 and questions inside quotes or code are not counted as follow-up questions',()=>{
 for(const output of ['RESPOND: 我知道呢。','RESPOND: 你是不是很喜欢辣味呢。','RESPOND: 原句是“你喜欢辣味吗？”','RESPOND: `你喜欢辣味吗？`']){
  const d=make();const first=turn(d,'收到');
  assert.equal(d.finishTurn({chatKey:chat,batchId:`reply-intent-${serial}`,token:first.token,output}),true);
  const next=turn(d,'嗯');assert.equal(next.plan.questionStreak,0,output);d.dispose();
 }
});

test('the director still permits one useful follow-up in general conversation, not a fixed reply template',()=>{
 const d=make();const t=turn(d,'周末我去了海边');assert.equal(t.plan.responseAct,'respond');assert.equal(t.plan.questionPolicy,'only_if_materially_helpful');assert.equal(t.plan.followUp,'optional');assert.match(t.text,/顺着对方这句话的语境自然回应/);assert.doesNotMatch(t.text,/必须只回陈述句/);d.dispose();
});
