import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
import {composeMemoryContext} from '../core/dialogue/MemoryContext.mjs';
import {render} from './memory-context-fixtures.mjs';

const HERE=path.dirname(fileURLToPath(import.meta.url));
const SUBJECT='a'.repeat(64);
const fact=(id,content,extra={})=>({id,subjectId:SUBJECT,subject:'测试用户',content,status:'current',...extra});
const link=(seedId,memoryId,anchor='星河项目')=>({seedId,memoryId,subjectId:SUBJECT,anchor,linkType:'shared_topic',relation:'after',timeBasis:'event'});

test('four baseline facts are reserved before two association extras under item limit five',()=>{
 const base=[fact('base-1','基础事实一'),fact('base-2','基础事实二'),fact('base-3','基础事实三'),fact('base-4','基础事实四')];
 const extras=[fact('extra-1','关联候选一',{retrievalSource:'association'}),fact('extra-2','关联候选二',{retrievalSource:'association'})];
 const result=composeMemoryContext({items:[...base,...extras],links:[link('base-1','extra-1'),link('base-2','extra-2')],
  query:'星河项目后续如何？',plan:{},maxItems:5,associationLimit:2,maxChars:1800,preserveBaseFacts:true});
 assert.equal(result.baseIds.length,4);assert.deepEqual(new Set(result.baseIds),new Set(base.map(x=>x.id)));
 assert.equal(result.associationIds.length,1);assert.equal(result.renderedIds.length,5);
 assert.ok(result.associationIds.every(id=>extras.some(x=>x.id===id)));
});

test('long association text cannot crowd out in-budget baseline facts',()=>{
 const base=[fact('base-a','基础事实甲'.repeat(8)),fact('base-b','基础事实乙'.repeat(8)),fact('base-c','基础事实丙'.repeat(8)),fact('base-d','基础事实丁'.repeat(8))];
 const extra=fact('extra-long','关联长文本'.repeat(180),{retrievalSource:'association'});
 const result=composeMemoryContext({items:[...base,extra],links:[link('base-a','extra-long')],query:'星河项目后续如何？',
  plan:{},maxItems:5,associationLimit:2,maxChars:520,preserveBaseFacts:true});
 assert.deepEqual(new Set(result.baseIds),new Set(base.map(x=>x.id)));
 assert.ok(result.renderedIds.includes('base-a'));assert.ok(result.renderedIds.includes('base-b'));
 assert.ok(result.renderedIds.includes('base-c'));assert.ok(result.renderedIds.includes('base-d'));
 assert.equal(result.associationIds.length,0);assert.ok(result.text.length<=520);
});

test('a target already present as a base item remains a base item, not an association extra',()=>{
 const seed=fact('base-seed','基础种子内容');
 const targetAsBase=fact('shared-target','原本的基础事实');
 const targetAsExtra=fact('shared-target','关联版本不覆盖base', {retrievalSource:'association'});
 const result=composeMemoryContext({items:[seed,targetAsBase,targetAsExtra],links:[link('base-seed','shared-target')],
  query:'星河项目后续如何？',plan:{},maxItems:5,associationLimit:2,maxChars:1800,preserveBaseFacts:true});
 assert.ok(result.baseIds.includes('shared-target'));
 assert.equal(result.associationIds.includes('shared-target'),false);
 assert.equal(result.selectedItems.find(x=>x.id==='shared-target').content,'原本的基础事实');
});

test('default rendering remains byte-identical to the frozen B1 fixtures',async()=>{
 const fixtureDir=path.join(HERE,'fixtures','memory-context');
 for(const name of ['f1','f2','f3']){
  const expected=await fs.readFile(path.join(fixtureDir,name+'.txt'));
  assert.deepEqual(Buffer.from(render(name).text,'utf8'),expected,`${name} default rendering changed`);
 }
});


test('actual bridge reserves marked primary facts without changing the API response or final budget',async()=>{
 const account='b'.repeat(64),chat='wechat:private:99234102';
 const parent=path.join(HERE,'../runtime/test-data');await fs.mkdir(parent,{recursive:true});
 const root=await fs.mkdtemp(path.join(parent,'base-reservation-'));await fs.mkdir(path.join(root,'state'));await fs.writeFile(path.join(root,'state/memory-token.txt'),'test-token');
 const base=Array.from({length:4},(_,i)=>({...fact('b'+i,'星河项目基础事实'+i),kind:'event',claimState:'current',hasEvidence:true,src:'fts'}));
 const extra=Array.from({length:2},(_,i)=>({...fact('x'+i,'星河项目追加事实'+i,{retrievalSource:'association'}),kind:'event',claimState:'current',hasEvidence:true,src:'association'}));
 const response={ok:true,generation:1,items:[...base,...extra],associationLinks:[link('b0','x0'),link('b0','x1')],plan:{action:'recall',intent:'ordinary'}};
 const original=JSON.stringify(response),config={memory:{enabled:true,maxContextChars:1800,emotion:{enabled:false},wormhole:{enabled:true,limit:2},retrieval:{enabled:true,contextLimit:5}},wechat:{whitelist:{private:['99234102'],groups:[]}}};
 const bridge=createMemoryBridge({root,accountScope:account,config,isAllowed:()=>true,log:{debug(){}},fetchImpl:async()=>new Response(JSON.stringify(response))});
 try{
  const q='星河项目后续如何？',state=await bridge.recallTurn(chat,[{subjectId:SUBJECT,subject:'测试用户',sourceId:'c'.repeat(64),text:q,sourceText:q,at:Date.now()}],'reserved');
  assert.ok(base.every(x=>state.contextItemIds.includes(x.id)));assert.equal(state.contextItemIds.length,5);assert.equal(state.associationItemIds.length,1);
  assert.equal(state.items.filter(x=>x.retrievalSource==='association').length,1);assert.ok(state.text.length<=1800);assert.equal(JSON.stringify(response),original);
 }finally{bridge.dispose();await fs.rm(root,{recursive:true,force:true});}
});
