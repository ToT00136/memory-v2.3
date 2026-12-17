import test from 'node:test';
import assert from 'node:assert/strict';
import {replyGroundingScope,reviewReplyGrounding} from '../core/dialogue/ReplyGrounding.mjs';

const A='a'.repeat(64),B='b'.repeat(64);
const obs=(text,subjectId=A)=>({subjectId,text,sourceText:text});
const fact=(content,subjectId=A,more={})=>({id:'f1',subjectId,content,kind:'preference',slot:'diet_preference',status:'current',archived:false,claimState:'current',hasEvidence:true,...more});
const contract={mode:'answer',facet:'preference',anchors:[{kind:'preference',predicate:'不太喜欢'}]};
const inspect=(text,{query='我不太喜欢辣味吗？',observations=[obs('我不太喜欢辣味。')],items=[fact('用户不太喜欢辣味')],...more}={})=>reviewReplyGrounding({text,query,observations,items,contract,...more});

test('flags consumption/frequency/ability claims inferred from a preference and preserves draft bytes',()=>{
 for(const draft of ['不太喜欢，辣味你吃得少。','你很少吃辣。','你不常吃辣。','辣你吃不太来。','你不吃辣。','你以后点菜避开辣的。']){
  const result=inspect(draft);assert.equal(result.eligible,true,draft);assert.equal(result.needsRepair,true,draft);assert.equal(result.findings[0].code,'preference_to_behavior',draft);assert.ok(draft.includes(result.findings[0].span.text),draft);
 }
});

test('coffee usage inference is caught without relying on the chili example',()=>{
 const result=inspect('你很喜欢咖啡，每天都喝。',{query:'我喜欢咖啡吗？',observations:[obs('我喜欢咖啡。')],items:[fact('用户喜欢咖啡')]});
 assert.equal(result.needsRepair,true);assert.equal(result.findings[0].topic,'咖啡');
});

test('the same behavior is allowed when that subject supplied scoped behavioral evidence',()=>{
 const result=inspect('你喜欢辣，而且平常确实很少吃辣。',{items:[fact('用户喜欢辣味，平常很少吃辣')]});
 assert.equal(result.eligible,true);assert.equal(result.needsRepair,false);
 const sourceBacked=inspect('你喜欢辣，不过确实不吃辣。',{observations:[obs('我喜欢辣味，但我不吃辣。')]});
 assert.equal(sourceBacked.needsRepair,false);
});

test('does not combine other members or unrelated preference topics into support',()=>{
 const foreign=[fact('用户喜欢咖啡，常喝咖啡',B)];
 const result=inspect('你喜欢辣，每天都吃辣。',{items:[fact('用户不太喜欢辣味'),...foreign]});
 assert.equal(result.eligible,false,'mixed speaker identities fail closed instead of merging facts');
 const unrelated=inspect('你喜欢辣，咖啡每天都喝。',{items:[fact('用户喜欢辣味，咖啡每天都喝')]});
 assert.equal(unrelated.needsRepair,false,'unsupported behavior about another object is not proof of chili intake');
});

test('catches user-preference reassigned as the assistant’s personal taste, but skips explicit quotes',()=>{
 const self=inspect('辣味我一般般。');assert.equal(self.needsRepair,true);assert.equal(self.findings[0].code,'assistant_self_attribution');
 assert.equal(inspect('“我不太喜欢辣味。”').needsRepair,false);
 assert.equal(inspect('我不太喜欢辣味，这不代表你不喜欢。').eligible,true);
 assert.equal(inspect('不确定你会不会吃辣。').needsRepair,false);
});

test('an uncertain clause does not mask a separate unsupported factual clause',()=>{
 const answer='辣味你每天都吃。不过具体吃不吃，我不确定。';
 const result=inspect(answer);
 assert.equal(result.needsRepair,true);assert.equal(result.findings[0].span.text,'每天都吃');
 const hedge='喜欢辣不代表你一定吃辣。';
 assert.equal(inspect(hedge).needsRepair,false);
});

test('uncertainty, conflicting claims, third-person and unclear-topic cases fail open',()=>{
 for(const draft of ['是否不吃辣，我不清楚。','不确定你会不会吃辣。'])assert.equal(inspect(draft).needsRepair,false,draft);
 assert.equal(inspect('不喜欢辣。',{observations:[obs('我不太喜欢辣味吗？')],items:[fact('用户不太喜欢辣味',A,{claimState:'disputed'})]}).eligible,false);
 assert.equal(inspect('你不太喜欢辣。',{query:'他喜欢辣吗？'}).eligible,false);
 assert.equal(inspect('你不太喜欢这个。',{query:'我喜欢吗？',items:[fact('用户偏好各种东西')]}).eligible,false);
});

test('pre-stream scope exposes a unique same-subject preference object before seeing a draft',()=>{
 const scope=replyGroundingScope({contract,query:'我不太喜欢辣味吗？',observations:[obs('我不太喜欢辣味。')],items:[fact('用户不太喜欢辣味')]});
 assert.equal(scope.eligible,true);assert.equal(scope.topic,'辣');assert.equal(scope.subjectId,A);
 assert.deepEqual(replyGroundingScope({contract,query:'我喜欢辣还是甜？',observations:[obs('我喜欢辣味')],items:[fact('用户喜欢辣味')]}).eligible,false);
});

test('pre-stream scope follows the asked object, not the longest unrelated memory value',()=>{
 const chili=fact('用户喜欢辣味');const coffee={id:'coffee',subjectId:A,content:'用户每天喝咖啡',kind:'fact',slot:'consumption',status:'current',hasEvidence:true};
 const scope=replyGroundingScope({contract,query:'我喜欢辣味吗？',observations:[obs('我喜欢辣味')],items:[chili,coffee]});
 assert.equal(scope.eligible,true);assert.equal(scope.topic,'辣');
 const result=reviewReplyGrounding({text:'喜欢辣，你每天都吃辣。',contract,query:'我喜欢辣味吗？',observations:[obs('我喜欢辣味')],items:[chili,coffee]});
 assert.equal(result.needsRepair,true,'coffee behavior must not support chili intake');
});

test('all item kinds can support a same-topic behavior claim; unrelated behaviors cannot',()=>{
 const chili=fact('用户喜欢辣味');const coffee={id:'coffee-behavior',subjectId:A,content:'用户每天喝咖啡',kind:'fact',status:'current',hasEvidence:true};
 assert.equal(inspect('你平常会吃辣。',{items:[chili,{...fact('用户平常会吃辣。'),kind:'fact'}]}).needsRepair,false);
 assert.equal(inspect('你喜欢辣，而且每天都吃辣。',{items:[chili,coffee]}).needsRepair,true);
});

test('topic aliases resolve辣、辣味、辣椒 and embedded code/quotes keep draft spans aligned',()=>{
 assert.equal(inspect('你很少吃辣椒。',{query:'我喜欢辣吗？',observations:[obs('我喜欢辣味。')],items:[fact('用户喜欢辣味')]}).needsRepair,true);
 const draft='🙂示例 `你每天吃辣`；辣味你每天都吃。';const result=inspect(draft);
 assert.equal(result.needsRepair,true);
 const finding=result.findings[0].span;assert.equal(draft.slice(finding.start,finding.end),finding.text);
});

test('task, source, literal, unknown and acknowledgement-only contexts are not rewritten candidates',()=>{
 for(const mode of ['task','source','literal','answer_unknown','clarify','resolve_conflict','summarize_events','none']){
  assert.equal(inspect('你不吃辣。',{contract:{mode,facet:'preference'}}).eligible,false,mode);
 }
 assert.equal(inspect('你不吃辣。',{contract:{mode:'acknowledge',facet:'preference'},query:'请记住，我不太喜欢辣味。',observations:[obs('请记住，我不太喜欢辣味。')],items:[]}).needsRepair,true);
});
