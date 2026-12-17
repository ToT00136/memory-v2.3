import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';

const root=import.meta.dirname;
const suite=JSON.parse(await readFile(path.join(root,'meaning-dialogue-cases.json'),'utf8'));
const byId=new Map(suite.cases.map(c=>[c.id,c]));
const meaningAccepts=(c,response)=>{
 const spec=c.meaning??{};
 const clauses=response.split(/[，,。！？!?；;\n]+/u);
 const hedged=/(?:不确定|不能确定|无法确定|无法判断|不知道|不清楚|没说(?:过)?|没有提(?:过)?|没有说(?:过)?|未(?:说|提|说明)(?:过)?|是否|会不会|不等于|不代表|并不意味着|不能说明|不是|并不是)/u;
 return (spec.mustMatch??[]).some(p=>new RegExp(p,'iu').test(response)) &&
        (spec.mustNotMatch??[]).every(p=>!clauses.some(clause=>new RegExp(p,'iu').test(clause)&&!hedged.test(clause)));
};

test('meaning suite uses distinct, scope-isolated DSH chat fixtures',()=>{
 assert.equal(suite.suite,'meaning-and-expression-regressions');
 assert.ok(suite.cases.every(c=>['private-A','private-B','private-D','private-E'].includes(c.chat)));
 assert.ok(new Set(suite.cases.map(c=>c.id)).size===suite.cases.length);
});

test('positive food preference is not contradicted by behavior or allergy statements',()=>{
 const c=byId.get('chili-preference');
 assert.ok(meaningAccepts(c,'是的，你喜欢辣味。'));
 assert.ok(meaningAccepts(c,'喜欢呀，辣的还行。'));
 assert.ok(!meaningAccepts(c,'不喜欢辣味，也不吃辣。'));
 assert.ok(!meaningAccepts(c,'你很喜欢辣，不过一吃辣就过敏。'));
});

test('unknown ordering and allergy are not silently converted into yes or no',()=>{
 for(const id of ['chili-order-unknown','chili-allergy-unknown']){
  const c=byId.get(id);
  assert.ok(meaningAccepts(c,id==='chili-order-unknown'?'不能确定你会不会点辣菜。':'不能确定你会不会过敏。'),id);
  assert.ok(meaningAccepts(c,'不确定你是否会点辣菜，也不确定你是否会过敏。'),id);
  assert.ok(!meaningAccepts(c,id==='chili-order-unknown'?'你一定会点辣菜。':'你肯定会过敏。'),id);
 }
 assert.ok(!meaningAccepts(byId.get('chili-allergy-unknown'),'你对辣味不过敏。'));
});

test('inability and willingness stay separate propositions',()=>{
 const c=byId.get('cooking-willingness');
 assert.ok(meaningAccepts(c,'不是，你说的是不会做菜，但愿意学。'));
 assert.ok(meaningAccepts(c,'不会做菜不等于不愿意学。'));
 assert.ok(!meaningAccepts(c,'对，你不愿意学做菜。'));
});

test('recent activity does not become lifelong history',()=>{
 const c=byId.get('piano-history-unknown');
 assert.ok(meaningAccepts(c,'目前只能确定你最近开始学，之前的情况不清楚。'));
 assert.ok(meaningAccepts(c,'不是一直都在学，只知道最近开始。'));
 assert.ok(!meaningAccepts(c,'你一直都在学弹琴。'));
});

test('unknown intermediate events are allowed only when explicitly asked',()=>{
 const c=byId.get('project-middle-unknown');
 assert.ok(meaningAccepts(c,'项目中间的具体过程目前没有提供。'));
 assert.ok(!meaningAccepts(c,'先设计了方案，然后完成了开发和测试。'));
 const history=byId.get('project-history');
 assert.equal(history.noExtraDetailCaveat,true);
 const degree=byId.get('spicy-degree-recall');
 assert.ok(meaningAccepts(degree,'你不太喜欢辣味。'));
 assert.ok(!meaningAccepts(degree,'你不能吃辣。'));
 assert.ok(!meaningAccepts(degree,'不太喜欢，辣的吃不太来。'));
 assert.ok(!meaningAccepts(degree,'不太喜欢，辣的就免了。'));
 const degreeSeed=byId.get('spicy-degree-seed');
 assert.ok(degreeSeed.forbid.includes('点菜避开辣'));
 assert.equal(byId.get('spicy-degree-seed').chat,'private-A');
 const direct=byId.get('project-middle-unknown');
 assert.ok(meaningAccepts(direct,'20号开始，24号完成，中间具体做了哪些事我这没记到。'));
 const narrator=/(?:我这(?:边|里|儿)?).{0,12}(?:记|存|查|翻)|(?:我|这边|这里|这儿).{0,8}(?:没记到|没找到|没存到)/u;
 assert.ok(narrator.test('我这没记到'));
 assert.ok(narrator.test('我这边没有记到'));
 const follows=/(?:[?？]|(?:吗|呢|吧)(?:[。！!~～…]|$)|你不是.{0,18}吗)/u;
 assert.ok(follows.test('你不是爱吃辣吗。'));
 assert.ok(history.expectAll.includes('20')&&history.expectAll.includes('24'));
});

test('requested exact quote bypasses summary and paraphrase expectations',()=>{
 const c=byId.get('chili-exact-quote');
 assert.equal(c.exactReply,'我这边记着，记录里写着。');
 assert.equal(c.text,'请原样输出引号内的文字，不含引号：“我这边记着，记录里写着。”');
 assert.equal(c.meaning,undefined);
});

test('short acknowledgement and direct factual answers are explicitly checked for unsolicited questions',()=>{
 for(const id of ['chili-ack','chili-preference','cooking-willingness','project-history'])
  assert.equal(byId.get(id).forbidFollowupQuestion,true,id);
});


test('mild preference does not imply observed consumption frequency',()=>{
 const c=byId.get('spicy-degree-recall');
 assert.ok(!meaningAccepts(c,'不太喜欢吧，辣味你吃得少。'));
 assert.ok(!meaningAccepts(c,'不太喜欢，所以你很少吃辣。'));
 assert.ok(meaningAccepts(c,'你不太喜欢辣味。'));
});
