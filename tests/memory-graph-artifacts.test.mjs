import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';
const ROOT=path.resolve(import.meta.dirname,'..'),VIEW=path.join(ROOT,'visualization/memory-graph');
function load(){const c=vm.createContext({});vm.runInContext(fs.readFileSync(path.join(VIEW,'graph-model.js'),'utf8'),c,{timeout:1000});vm.runInContext(fs.readFileSync(path.join(VIEW,'data.js'),'utf8'),c,{timeout:1000});return {M:c.MemoryGraphModel,raw:c.MEMORY_GRAPH_DATA,model:c.MemoryGraphModel.normalize(c.MEMORY_GRAPH_DATA)};}

test('viewer permits only a same-origin read-only loader and has a restrictive browser policy',()=>{
 const html=fs.readFileSync(path.join(VIEW,'index.html'),'utf8'),app=fs.readFileSync(path.join(VIEW,'app.js'),'utf8'),data=fs.readFileSync(path.join(VIEW,'data.js'),'utf8'),css=fs.readFileSync(path.join(VIEW,'styles.css'),'utf8');
 assert.match(html,/connect-src 'self'/);assert.match(html,/script-src 'self'/);assert.match(html,/form-action 'none'/);
 for(const name of ['data.js','graph-model.js','app.js'])assert.ok(html.includes(`src="${name}"`));
 assert.doesNotMatch(html,/(?:src|href)=["']https?:|type=["']module|\bonclick=/i);
 assert.doesNotMatch(app,/\bfetch\s*\(|XMLHttpRequest|WebSocket|EventSource|sendBeacon|innerHTML|outerHTML|\beval\s*\(|new Function|document\.write|localStorage|indexedDB/);
 assert.match(data,/const ENDPOINT = '\/memory\/graph'/);assert.match(data,/method: 'GET'/);assert.match(data,/cache: 'no-store'/);
 assert.doesNotMatch(data,/method:\s*['"](?:POST|PUT|PATCH|DELETE)|XMLHttpRequest|WebSocket|sendBeacon|localStorage|indexedDB/);
 assert.match(app,/\.textContent\s*=/);
 assert.doesNotMatch(html,/src=["']offline-memory\.js/);
 assert.doesNotMatch(app,/MEMORY_GRAPH_OFFLINE/);
 assert.doesNotMatch(css,/@import\s+url|https?:\/\//);
 assert.doesNotMatch(app,/text\('fact-event-time'[^\n]*observedAt/,'recorded time must not masquerade as event time');
});

test('exported dataset contains only fixed synthetic scopes and all required lifecycle examples',()=>{
 const {raw,model}=load();assert.equal(raw.synthetic,true);assert.equal(model.scopes.length,4);assert.equal(model.scenarios.length,9);
 assert.ok(model.scopes.every(s=>['a'.repeat(64),'b'.repeat(64)].includes(s.account)));
 assert.ok(model.scopes.every(s=>['c'.repeat(64),'d'.repeat(64)].includes(s.subject)));
 assert.equal(new Set(model.scopes.map(s=>[s.account,s.chat,s.subject].join('|'))).size,4);
 const states=new Set(model.scenarios.map(s=>s.state));for(const s of ['baseline','corrected','deleted','revoked','empty','unbacked'])assert.ok(states.has(s));
 for(const scenario of model.scenarios){const ids=new Set(scenario.nodes.map(n=>n.id));for(const e of scenario.edges){assert.notEqual(e.from,e.to,'a tombstone must not create a fictitious self-supersession');assert.ok(ids.has(e.from)&&ids.has(e.to));assert.equal(e.scopeId,scenario.scopeId);}}
});

test('graph and list use the same scoped nodes; no scenario selection crosses account/chat/member',()=>{
 const {M,model}=load();
 for(const scenario of model.scenarios){const view=M.view(model,{scopeId:scenario.scopeId,scenarioId:scenario.id,hops:2,showRetired:true});assert.deepEqual(new Set(view.nodes.map(n=>n.id)),new Set(view.list.map(n=>n.id)));assert.ok(view.nodes.every(n=>n.scopeId===scenario.scopeId));for(const other of model.scopes.filter(s=>s.id!==scenario.scopeId)){const denied=M.view(model,{scopeId:other.id,scenarioId:scenario.id});assert.equal(denied.nodes.length,0);assert.equal(denied.edges.length,0);assert.equal(denied.list.length,0);assert.equal(denied.selectedNode,null);assert.equal(denied.trace.injectedIds.length,0);}}
});

test('baseline path distinguishes primary retrieval, association adoption, and actual context injection',()=>{
 const {model}=load(),s=model.scenarios.find(s=>s.id==='baseline-ap');
 assert.equal(s.trace.retrievedIds.length,1,'final API union must not be mislabeled as primary retrieval');assert.equal(s.trace.rawAssociationIds.length,1);assert.equal(s.trace.adoptedIds.length,1);assert.equal(s.trace.injectedIds.length,2);
 const raw=s.trace.rawAssociationIds[0];assert.ok(!s.trace.retrievedIds.includes(raw));assert.ok(s.trace.injectedIds.includes(raw));
 assert.deepEqual(new Set(s.edges.filter(e=>e.type==='retrieval').map(e=>e.to)),new Set(s.trace.retrievedIds));
 assert.deepEqual(new Set(s.edges.filter(e=>e.type==='injected').map(e=>e.to)),new Set(s.trace.injectedIds));
 for(const n of s.nodes.filter(n=>s.trace.injectedIds.includes(n.id))){assert.equal(n.hasEvidence,true);assert.ok(s.edges.some(e=>e.type==='supports'&&(e.from===n.id||e.to===n.id)));}
});

test('deletion and revocation do not restore excerpts; source-less legacy injection is shown as a gap',()=>{
 const {model}=load(),deleted=model.scenarios.find(s=>s.state==='deleted'),revoked=model.scenarios.find(s=>s.state==='revoked'),unbacked=model.scenarios.find(s=>s.state==='unbacked'),empty=model.scenarios.find(s=>s.state==='empty');
 assert.equal(deleted.nodes.filter(n=>n.type==='memory').length,0);for(const n of deleted.nodes.filter(n=>n.type==='tombstone')){assert.equal(n.content,null);assert.equal(n.sourceText,null);}assert.equal(deleted.trace.injectedIds.length,0);
 assert.equal(revoked.nodes.filter(n=>n.type==='source').length,0);assert.equal(revoked.trace.injectedIds.length,0);
 const unavailable=unbacked.nodes.filter(n=>n.type==='memory');assert.equal(unavailable.length,1);assert.equal(unavailable[0].hasEvidence,false);assert.equal(unavailable[0].confidence,null);assert.equal(unbacked.nodes.filter(n=>n.type==='source').length,0);
 assert.ok(unbacked.trace.injectedIds.includes(unavailable[0].id),'record the existing legacy behavior instead of fabricating an evidence gate');assert.match(unbacked.notes.join(' '),/兼容|legacy/i);
 assert.equal(empty.nodes.length,0);assert.equal(empty.trace.queryNodeId,null);assert.equal(empty.trace.injectedIds.length,0);
});


test('loader enforces response bytes before JSON parsing instead of testing removed file-input syntax',async()=>{
 const context=vm.createContext({TextEncoder});
 for(const file of ['graph-model.js','data.js'])vm.runInContext(fs.readFileSync(path.join(VIEW,file),'utf8'),context);
 const result=await context.MemoryGraphLoader.load({fetch:async()=>({ok:true,text:async()=> 'x'.repeat(context.MemoryGraphModel.limits.MAX_BYTES+1)})});
 assert.equal(result.mode,'demo');assert.match(result.error,/大小/);
});
