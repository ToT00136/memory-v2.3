import test from 'node:test';
import assert from 'node:assert/strict';
import {buildAnswerContract,predicateAnchors} from '../core/dialogue/AnswerContract.mjs';
const sid='a'.repeat(64),other='b'.repeat(64);
const fact=(content,more={})=>({id:'f',subjectId:sid,content,status:'current',...more});
const build=(query,items=[],more={})=>buildAnswerContract({query,items,observations:[{subjectId:sid,text:query}],...more});

test('source predicates retain preference degree rather than deriving behavior or allergy',()=>{
 const c=build('我喜欢辣味吗？',[fact('用户不太喜欢辣味')]);
 assert.equal(c.mode,'answer');assert.equal(c.closedFact,true);assert.match(c.text,/用户原话里的我指发言人/);assert.deepEqual(c.anchors,[{kind:'preference',predicate:'不太喜欢'}]);assert.match(c.text,/不替换成别种属性/);
 assert.equal(build('我是不是不吃辣？',[fact('用户不喜欢辣味')]).mode,'answer_unknown');
 assert.equal(build('那我会点辣菜吗？',[fact('用户喜欢辣味')]).mode,'answer_unknown');
 assert.equal(build('我对辣椒过敏吗？',[fact('用户不喜欢辣味')]).mode,'answer_unknown');
 assert.equal(build('我吃不吃辣？',[fact('用户不吃辣')]).mode,'answer');
});
test('ability and willingness remain different and query premises do not become facts',()=>{
 const c=build('我是不愿意游泳吗？',[fact('用户不会游泳')]);
 assert.equal(c.mode,'answer_unknown');assert.deepEqual(c.anchors,[{kind:'ability',predicate:'不会'}]);
 assert.equal(build('我会不会游泳？',[fact('用户不愿意游泳')]).mode,'answer_unknown');
});
test('known chronology and explicitly missing detail have different answer scope',()=>{
 const events=[fact('星河项目10月20日开始开发'),fact('星河项目10月24日已经完成开发')];
 assert.equal(build('星河项目先做了什么，后来进展怎样？',events).mode,'summarize_events');
 const details=build('星河项目中间具体做了哪些步骤？',events);
 assert.equal(details.facet,'details');assert.equal(details.mode,'answer_unknown');assert.match(details.text,/只谈所问方面/);
 assert.equal(build('我学多久了？',[fact('现在在学吉他',{observedAt:100})]).mode,'answer_unknown');
});
test('new assertions take precedence for expression without treating old memory or questions as new facts',()=>{
 const c=build('我不太喜欢辣味。',[fact('用户很喜欢辣味')]);
 assert.equal(c.mode,'acknowledge');assert.deepEqual(c.anchors,[{kind:'preference',predicate:'不太喜欢'}]);
 assert.deepEqual(build('我很喜欢辣味吗？',[]).anchors,[]);
});
test('quoted examples are not semantic instructions; requested copying bypasses contract',()=>{
 assert.deepEqual(predicateAnchors('代码示例：`我不会游泳`，引语：“我不喜欢辣味”。'),[]);
 assert.equal(build('请原样输出：“我这边记着”“记录里写着”。').text,'');
 assert.equal(build('你根据哪句原话知道的？',[fact('用户不喜欢辣味')],{plan:{expandEvidence:true}}).mode,'source');
});
test('contract remains bounded and scoped, preserving ambiguity and conflict handling',()=>{
 const c=build('现在呢？',[fact('用户喜欢咖啡'),fact('其他人不会游泳',{subjectId:other})],{plan:{contextResolved:true}});
 assert.equal(c.mode,'answer');assert.ok(c.text.length<=1100);assert.equal(c.anchors.some(x=>x.kind==='ability'),false);
 assert.equal(build('他呢？',[],{needsClarification:true}).mode,'clarify');
 assert.equal(build('我喜欢辣吗？',[fact('用户喜欢辣味',{claimState:'disputed'})]).mode,'resolve_conflict');
});


test('calendar mentions do not imply duration and explicit new corrections do not ask again',()=>{
 assert.equal(build('学多久了？',[fact('2026年10月记录时正在学吉他')]).mode,'answer_unknown');
 assert.equal(build('我会不会点辣菜？',[fact('用户喜欢辣味')]).facet,'behavior');
 assert.equal(build('更正，我不太喜欢辣味。',[fact('用户很喜欢辣味',{claimState:'disputed'})],{writeEligible:true}).mode,'acknowledge');
 assert.equal(build('学多久了？',[fact('学习吉他已经两个月了')]).mode,'answer');
});


test('past observation and future plan intervals are not elapsed learning durations',()=>{
 assert.equal(build('学多久了？',[fact('两个月前记录时正在学吉他')]).mode,'answer_unknown');
 assert.equal(build('学多久了？',[fact('计划学习吉他两个月')]).mode,'answer_unknown');
 assert.equal(build('我计划学多久？',[fact('计划学习吉他两个月')]).mode,'answer');
 const c=build('我喜不喜欢辣，也愿不愿意学做饭？',[fact('用户不太喜欢辣味，但愿意学做饭')]);assert.equal(c.closedFact,false);
});


test('tasks using a remembered preference still execute and multi-question turns are not capped to one answer',()=>{
 for(const query of ['我喜欢简洁代码，帮我把这个脚本优化一下。','请解释Rust的生命周期与所有权关系。','解释下Rust所有权']){const c=build(query,[fact('用户喜欢简洁代码')]);assert.equal(c.mode,'task');assert.equal(c.text,'');}
 assert.equal(build('我喜欢辣还是甜？我对牛奶过敏吗？',[fact('用户喜欢辣味')]).closedFact,false);
 assert.equal(build('我喜不喜欢辣，喜不喜欢甜？',[fact('用户喜欢辣味')]).closedFact,false);
});
