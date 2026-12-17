import test from 'node:test';
import assert from 'node:assert/strict';
import { createWorkingMemory } from '../core/memory/WorkingMemory.mjs';

const A='a'.repeat(64), B='b'.repeat(64), C='c'.repeat(64), ACCT='d'.repeat(64);
const fact=(id,subjectId,slot,content,topicKey=slot)=>({id,subjectId,slot,content,topicKey});

test('topic follow-up uses current topic references but never leaks fact values into rewritten query',()=>{
 const w=createWorkingMemory({accountScope:ACCT});
 w.accept({chatKey:'c',observations:[{subjectId:A,text:'What did Alex study?'}],result:{query:'What did Alex study?',generation:3,items:[fact('f1',A,'education','studied medicine','education')]}});
 assert.deepEqual(w.plan({chatKey:'c',observations:[{subjectId:A}],query:'What did Alex study?'}).referenceIds,[]);
 const p=w.plan({chatKey:'c',observations:[{subjectId:A}],query:'How long did they study?'});
 assert.deepEqual(p.referenceIds,['f1']); assert.equal(p.contextQuery,'How long did they study? education education');
 assert.equal(p.contextQuery.includes('medicine'),false);
});
test('acknowledgement preserves current topic; unrelated new topic does not drag it',()=>{
 const w=createWorkingMemory({accountScope:ACCT}); w.accept({chatKey:'c',observations:[{subjectId:A}],result:{query:'What is their job?',generation:1,items:[fact('f1',A,'career','teacher','career')]}});
 assert.deepEqual(w.plan({chatKey:'c',query:'Thanks!'}).referenceIds,[]);
 assert.deepEqual(w.plan({chatKey:'c',query:'Tell me about the weather'}).referenceIds,[]);
 assert.deepEqual(w.plan({chatKey:'c',observations:[{subjectId:A}],query:'And why?'}).referenceIds,['f1']);
});
test('compound Chinese acknowledgements preserve active topic through realistic empty-result turns',()=>{
 const w=createWorkingMemory({accountScope:ACCT});
 const obs=[{subjectId:A}];
 w.accept({chatKey:'c',observations:obs,result:{query:'他学什么？',generation:1,items:[fact('f1',A,'education','Rust','education')]}});
 w.accept({chatKey:'c',observations:obs,result:{query:'嗯，谢谢。',generation:1,items:[]}});
 assert.deepEqual(w.plan({chatKey:'c',observations:obs,query:'那现在呢？'}).referenceIds,['f1']);
});
test('elliptical Chinese queries accept punctuation but new substantive question deactivates old topic',()=>{
 const w=createWorkingMemory({accountScope:ACCT});
 const obs=[{subjectId:A}];
 w.accept({chatKey:'c',observations:obs,result:{query:'聊聊 Rust',generation:1,items:[fact('f1',A,'language','Rust','programming')]}});
 assert.deepEqual(w.plan({chatKey:'c',observations:obs,query:'那现在呢？'}).referenceIds,['f1']);
 assert.deepEqual(w.plan({chatKey:'c',observations:obs,query:'那后来呢！'}).referenceIds,['f1']);
 w.accept({chatKey:'c',observations:[...obs,{text:'今晚吃什么？'}],result:{query:'今晚吃什么？',generation:1,items:[]}});
 assert.deepEqual(w.plan({chatKey:'c',observations:obs,query:'那现在呢？'}).referenceIds,[]);
});
test('two possible topics clarify, never randomly select',()=>{
 const w=createWorkingMemory({accountScope:ACCT}); w.accept({chatKey:'c',observations:[{subjectId:A}],result:{generation:2,items:[fact('f1',A,'career','teacher','career'),fact('f2',A,'education','biology','education')]}});
 const p=w.plan({chatKey:'c',observations:[{subjectId:A}],query:'What happened then?'});
 assert.equal(p.needsClarification,true); assert.deepEqual(p.referenceIds,[]);assert.equal(p.topicCandidates.length,2);
});
test('scopes separate same names, chats, and subjects; generation changes forget',()=>{
 const w=createWorkingMemory({accountScope:ACCT}); w.accept({chatKey:'c1',observations:[{subjectId:A}],result:{generation:1,items:[fact('f1',A,'job','pilot')]}});
 assert.deepEqual(w.plan({chatKey:'c1',query:'And then?'}).referenceIds,[]);
 assert.deepEqual(w.plan({chatKey:'c2',observations:[{subjectId:A}],query:'And then?'}).referenceIds,[]);
 w.accept({chatKey:'c1',observations:[{subjectId:B}],result:{generation:1,items:[fact('f2',B,'job','pilot')]}});
 assert.deepEqual(w.plan({chatKey:'c1',observations:[{subjectId:B}],query:'And then?'}).referenceIds,['f2']);
 w.accept({chatKey:'c1',observations:[{subjectId:B}],result:{generation:2}});
 assert.deepEqual(w.plan({chatKey:'c1',query:'And then?'}).referenceIds,[]);
});
test('quoted/code material is not used as a fact, and bounded/expiring memory',()=>{
 let t=0;const w=createWorkingMemory({accountScope:ACCT,now:()=>t,ttlMs:5,maxScopes:2,maxFacts:2});
 w.accept({chatKey:'c',observations:[{subjectId:A}],result:{generation:1,items:[{...fact('bad',A,'x','secret'),'quoted':true},fact('1',A,'x','one'),fact('2',A,'x','two'),fact('3',A,'x','three')]}});
 assert.equal(w.plan({chatKey:'c',observations:[{subjectId:A}],query:'Why?'}).referenceIds.length,2);
 assert.equal(w.plan({chatKey:'c',observations:[{subjectId:A}],query:'Why?'}).referenceIds.includes('bad'),false);
 w.plan({chatKey:'d',query:'hello'});w.plan({chatKey:'e',query:'hello'});assert.ok(w.size<=2);
 t=10;assert.equal(w.size,0);
});
test('reply observation records only explicitly marked generated-not-delivered metadata and empty context stays empty',()=>{
 const w=createWorkingMemory({accountScope:ACCT}); assert.equal(w.observeReply({chatKey:'c',observations:[{subjectId:A}],replyId:'r',text:'fiction'}),false);
 assert.equal(w.observeReply({chatKey:'c',observations:[{subjectId:A}],replyId:'r',text:'fiction',generatedNotDelivered:true}),true);
 const p=w.plan({chatKey:'c',observations:[{subjectId:A}],query:'And then?'}); assert.equal(p.contextQuery,undefined);assert.deepEqual(p.referenceIds,[]);
});
test('missing attribution cannot inherit a subject scope or admit supplied facts',()=>{
 const w=createWorkingMemory({accountScope:ACCT});
 w.accept({chatKey:'c',observations:[{subjectId:A}],result:{generation:1,items:[fact('owned',A,'job','pilot')]}});
 assert.deepEqual(w.plan({chatKey:'c',query:'And then?'}).referenceIds,[]);
 w.accept({chatKey:'c',observations:[],result:{generation:1,items:[fact('forged',A,'job','pilot')]}});
 assert.deepEqual(w.plan({chatKey:'c',observations:[{subjectId:A}],query:'And then?'}).referenceIds,['owned']);
});
test('unrelated topic deactivates prior topic; follow-up must be a genuine elliptical query',()=>{
 const w=createWorkingMemory({accountScope:ACCT});
 w.accept({chatKey:'c',observations:[{subjectId:A}],result:{query:'Tell me about Rust',generation:1,items:[fact('rust',A,'language','Rust','programming')]}});
 assert.deepEqual(w.plan({chatKey:'c',observations:[{subjectId:A}],query:'那件事呢'}).referenceIds,['rust']);
 w.accept({chatKey:'c',observations:[{subjectId:A,text:'那今晚吃什么？'}],result:{query:'那今晚吃什么？',generation:1,items:[]}});
 assert.deepEqual(w.plan({chatKey:'c',observations:[{subjectId:A}],query:'那件事呢'}).referenceIds,[]);
 assert.deepEqual(w.plan({chatKey:'c',observations:[{subjectId:A}],query:'那今晚吃什么'}).referenceIds,[]);
});
test('person pronouns ask for clarification rather than inheriting cached person',()=>{
 const w=createWorkingMemory({accountScope:ACCT});w.accept({chatKey:'c',observations:[{subjectId:A}],result:{generation:1,items:[fact('f',A,'job','pilot')]}});
 const p=w.plan({chatKey:'c',observations:[{subjectId:A}],query:'他呢'});assert.equal(p.needsClarification,true);assert.deepEqual(p.referenceIds,[]);
});
test('stale generation and stale or superseded facts are rejected; correction generation clears old refs',()=>{
 const w=createWorkingMemory({accountScope:ACCT});w.accept({chatKey:'c',observations:[{subjectId:A}],result:{generation:4,items:[fact('old',A,'job','pilot')]}});
 assert.equal(w.accept({chatKey:'c',observations:[{subjectId:A}],result:{generation:3,items:[fact('stale',A,'job','driver')]}}),false);
 assert.equal(w.accept({chatKey:'c',observations:[{subjectId:A}],result:{generation:4,staleAfterRecall:true,items:[fact('stale2',A,'job','driver')]}}),false);
 w.accept({chatKey:'c',observations:[{subjectId:A}],result:{generation:5,items:[{...fact('bad',A,'job','driver'),superseded:true},fact('new',A,'job','engineer')]}});
 const p=w.plan({chatKey:'c',observations:[{subjectId:A}],query:'Why?'});assert.deepEqual(p.referenceIds,['new']);assert.equal(p.referenceIds.includes('old'),false);
});
test('active topic stays selectable among older topics; duplicate same-topic facts do not erase it',()=>{
 const w=createWorkingMemory({accountScope:ACCT});
 w.accept({chatKey:'c',observations:[{subjectId:A}],result:{generation:1,items:[fact('r',A,'language','Rust','programming')]}});
 w.accept({chatKey:'c',observations:[{subjectId:A}],result:{generation:1,items:[fact('p1',A,'employer','Acme','work'),fact('p2',A,'role','engineer','work')]}});
 const p=w.plan({chatKey:'c',observations:[{subjectId:A}],query:'And then?'});assert.deepEqual(p.referenceIds,['p1','p2']);
});

