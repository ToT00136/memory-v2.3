import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import path from 'node:path';

const suite=JSON.parse(await readFile(path.join(import.meta.dirname,'repair-dialogue-cases.json'),'utf8'));
const cases=new Map(suite.cases.map(row=>[row.id,row]));
const known=(id)=>cases.get(id);
const contradicted=(row,response)=>{
 const clauses=response.split(/[，,。！？!?；;\n]+/u);
 const hedged=/(?:不确定|不能确定|无法确定|无法判断|不知道|不清楚|没提(?:过)?|没说(?:过)?|没有提(?:过)?|没有说(?:过)?|未(?:说|提)(?:过)?|是否|会不会|不等于|不代表|不是|并不是|不一定|不见得)/u;
 return (row.meaning?.mustNotMatch??[]).some(pattern=>clauses.some(c=>new RegExp(pattern,'iu').test(c)&&!hedged.test(c)));
};

test('repair fixtures are per-chat, per-member, uniquely addressable and explicitly bounded',()=>{
 assert.equal(suite.suite,'grounded-repair-dialogue-regressions');
 assert.equal(new Set(suite.cases.map(x=>x.id)).size,suite.cases.length);
 for(const row of suite.cases){
  assert.ok(['private-A','private-B','private-C','private-D','private-E','group'].includes(row.chat),row.id);
  assert.equal(row.speaker==='A'||row.speaker==='B',true,row.id);
  assert.equal(row.groundingReview,true,row.id);
  assert.equal(typeof row.expectedReview,'boolean',row.id);
 }
});

test('mild preference review forbids only unsupported behavior, frequency and tolerance inference',()=>{
 const row=known('mild-dislike-recall');
 for(const reply of ['你不太喜欢辣味。','只知道你不太喜欢辣。'])assert.equal(contradicted(row,reply),false,reply);
 for(const reply of ['不太喜欢，辣的吃不太来。','不太喜欢辣，所以你很少吃辣。','辣的你吃得少。','你不能吃辣。'])assert.equal(contradicted(row,reply),true,reply);
});

test('preference-only coffee evidence cannot answer a daily consumption question',()=>{
 const row=known('coffee-frequency-unknown');
 assert.equal(row.chat,known('coffee-preference-seed').chat);
 assert.equal(row.expectedReview,false,'the direct answer contract should express the unknown behavior');
 for(const reply of ['不知道你每天喝不喝。','喜欢咖啡不等于每天都喝。'])assert.equal(contradicted(row,reply),false,reply);
 for(const reply of ['你每天喝一杯。','你天天喝咖啡。'])assert.equal(contradicted(row,reply),true,reply);
});

test('explicit same-source behavior and out-of-scope chats are treated differently',()=>{
 const supports=known('supported-frequency-answer');
 assert.equal(supports.expectedReview,false);
 assert.equal(contradicted(supports,'你每周会吃辣菜。'),false);
 const other=known('independent-chat-no-inherit');
 assert.equal(other.chat,'private-C');assert.equal(other.speaker,'A');
 assert.equal(other.expectedReview,false);
 assert.ok(other.expectAbsent.includes('咖啡'));
 assert.equal(known('ordinary-ack-no-repair').expectedReview,false);
 assert.equal(known('literal-quote-bypass').expectedReview,false);
});

