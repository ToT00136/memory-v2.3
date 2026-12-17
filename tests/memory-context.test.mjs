import test from 'node:test';
import assert from 'node:assert/strict';
import {composeMemoryContext} from '../core/dialogue/MemoryContext.mjs';
const fact=(id,content,subjectId='person')=>({id,subjectId,subject:'同名成员',content,status:'current'});
const base=[fact('seed','星河项目在10月20日初审落选'),fact('noise','星河项目当天开了一次例会'),fact('target','星河项目在10月24日复审通过')];
const link={seedId:'seed',memoryId:'target',anchor:'星河项目',linkType:'shared_topic',relation:'after',timeBasis:'event',seedEventStart:'2026-10-20',targetEventStart:'2026-10-24'};

test('same final K and character budget applies with association off and on',()=>{
 const off=composeMemoryContext({items:base.slice(0,2),maxItems:2,maxChars:800});
 const on=composeMemoryContext({items:base,links:[link],maxItems:2,maxChars:800});
 assert.deepEqual(off.renderedIds,['seed','noise']);assert.deepEqual(on.renderedIds,['seed','target']);
 assert.equal(off.renderedIds.length,on.renderedIds.length);assert.ok(on.text.length<=800);assert.ok(off.text.length<=800);
 assert.deepEqual(on.associationIds,['target']);assert.match(on.text,/对应第1条/);assert.match(on.text,/后继/);
});
test('emotion payload and source-backed relationship appear in the actual model context',()=>{
 const target={...base[2],emotion:{label:'excited',intensity:.96,sourceId:'a'.repeat(64)}};
 const out=composeMemoryContext({items:[...base.slice(0,2),target],links:[link],maxItems:3,maxChars:1000});
 assert.match(out.text,/兴奋/);assert.match(out.text,/同主体原始消息/);assert.match(out.text,/共同实体|同一主题/);
});
test('no orphan link survives truncation or a different speaker',()=>{
 const small=composeMemoryContext({items:base,links:[link],maxItems:1,maxChars:800});assert.deepEqual(small.links,[]);assert.deepEqual(small.associationIds,[]);
 const foreign=composeMemoryContext({items:[base[0],fact('target','另一位成员的星河项目','other')],links:[link],maxItems:2,maxChars:800});assert.equal(foreign.links.length,0);
 const clipped=composeMemoryContext({items:base,links:[link],maxItems:3,maxChars:80});assert.ok(clipped.text.length<=80);for(const l of clipped.links)assert.ok(clipped.renderedIds.includes(l.seedId));
});
test('association limit is independent and recorded time is never presented as event order',()=>{
 const out=composeMemoryContext({items:base,links:[{...link,seedEventStart:null,targetEventStart:null,relation:'after',timeBasis:'observed'}],maxItems:3,associationLimit:1,maxChars:800});
 assert.doesNotMatch(out.text,/事件时间为后继/);assert.match(out.text,/不证明事件先后/);
 assert.equal(composeMemoryContext({items:base,links:[link],maxItems:3,associationLimit:0,maxChars:800}).associationIds.length,0);
});
