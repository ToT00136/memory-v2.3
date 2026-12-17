import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const source = fs.readFileSync(path.join(ROOT, 'visualization/memory-graph/graph-model.js'), 'utf8');
function loadModel() {
  const context = vm.createContext({});
  vm.runInContext(source, context, {filename: 'graph-model.js', timeout: 1000});
  return context.MemoryGraphModel;
}
const A = 'a'.repeat(64), P = 'c'.repeat(64), CHAT = 'wechat:private:99123401';
function node(id, type, extra = {}) {
  return {id, scopeId: 'scope-a', type, label: '<img src=x onerror=alert(1)>', recordType: null, status: type === 'tombstone' ? 'deleted' : 'current', content: null, topicKey: null, memoryId: null, sourceId: null, hasEvidence: null, confidence: null, observedAt: null, createdAt: null, updatedAt: null, eventStart: null, eventEnd: null, supersedes: null, supersededBy: null, sourceStart: null, sourceLength: null, truncated: null, sourceText: null, tombstoneAt: null, generation: 1, ...extra};
}
function payload() {
  const scopes = [{id: 'scope-a', account: A, chat: CHAT, subject: P, label: 'private member'},
    {id: 'scope-b', account: 'b'.repeat(64), chat: CHAT, subject: 'd'.repeat(64), label: 'other account'}];
  const nodes = [
    node('query:case-a', 'query', {label: '星河项目后续？'}),
    node('memory:m1', 'memory', {memoryId: 'm1', topicKey: '星河项目', content: '启动开发', hasEvidence: true, confidence: .8, eventStart: '2026-10-20'}),
    node('source:' + '1'.repeat(64), 'source', {sourceId: '1'.repeat(64), sourceText: '星河项目启动开发。', sourceLength: 10, hasEvidence: true}),
    node('topic:scope-a:星河项目', 'topic', {label: '星河项目', topicKey: '星河项目'}),
    node('memory:m2', 'memory', {memoryId: 'm2', topicKey: '星河项目', content: '后来完成', hasEvidence: true, confidence: null, eventStart: null}),
    node('memory:old', 'tombstone', {memoryId: 'old', label: 'deleted record', status: 'deleted', content: null, sourceText: null, tombstoneAt: '2026-10-28T00:00:00Z'}),
    node('topic:scope-a:月光计划', 'topic', {label: '月光计划', topicKey: '月光计划'}),
    node('memory:m3', 'memory', {memoryId: 'm3', topicKey: '月光计划', content: '月光计划启动', hasEvidence: null, confidence: null}),
    node('query:case-b', 'query', {scopeId: 'scope-b', label: 'foreign query'})
  ];
  const edges = [
    {id: 'e1', scopeId: 'scope-a', from: 'source:' + '1'.repeat(64), to: 'memory:m1', type: 'supports', label: '原始来源', basis: null, evidenceIds: ['source:' + '1'.repeat(64)], accepted: true},
    {id: 'e2', scopeId: 'scope-a', from: 'memory:m1', to: 'topic:scope-a:星河项目', type: 'topic_member', label: '主题', basis: null, evidenceIds: [], accepted: true},
    {id: 'e3', scopeId: 'scope-a', from: 'query:case-a', to: 'memory:m1', type: 'retrieval', label: 'retrieved', basis: 'fts', evidenceIds: [], accepted: true},
    {id: 'e4', scopeId: 'scope-a', from: 'memory:m1', to: 'memory:m2', type: 'association_adopted', label: 'adopted', basis: 'same_topic', evidenceIds: [], accepted: true},
    {id: 'e5', scopeId: 'scope-b', from: 'query:case-b', to: 'memory:m1', type: 'retrieval', label: 'cross scope', basis: null, evidenceIds: [], accepted: true},
    {id: 'e6', scopeId: 'scope-a', from: 'memory:m2', to: 'memory:old', type: 'supersedes', label: 'deleted lineage', basis: null, evidenceIds: [], accepted: true}
  ];
  return {schemaVersion: 1, synthetic: true, snapshotAt: '2026-10-28T12:00:00Z', scopes, scenarios: [
    {id: 'case-a', label: 'on', state: 'complete', scopeId: 'scope-a', snapshotAt: '2026-10-28T12:00:00Z', query: '星河项目后续？', notes: [], nodes: nodes.slice(0, 8), edges: edges.slice(0, 4).concat(edges[5]), trace: {queryNodeId: 'query:case-a', retrievedIds: ['memory:m1'], rawAssociationIds: ['memory:m2'], adoptedIds: ['memory:m2'], injectedIds: ['memory:m2'], steps: [{name: 'recall', count: 2, elapsedMs: 1.25}]}},
    {id: 'case-b', label: 'other scope baseline', state: 'baseline', scopeId: 'scope-b', snapshotAt: '2026-10-28T12:00:00Z', query: 'foreign query', notes: [], nodes: [nodes[8]], edges: [], trace: {queryNodeId: 'query:case-b', retrievedIds: [], rawAssociationIds: [], adoptedIds: [], injectedIds: [], steps: []}}
  ]};
}

test('normalizes plain schema and keeps view/list/trace in the exact scenario scope', () => {
  const M = loadModel(), model = M.normalize(payload());
  const view = M.view(model, {scopeId: 'scope-a', scenarioId: 'case-a', hops: 2});
  assert.ok(view.nodes.length > 0);
  assert.deepEqual(new Set(view.list.map(x => x.id)), new Set(view.nodes.map(x => x.id)));
  assert.ok(view.nodes.every(x => x.scopeId === 'scope-a'));
  assert.ok(view.edges.every(x => x.scopeId === 'scope-a' && view.nodes.some(n => n.id === x.from) && view.nodes.some(n => n.id === x.to)));
  assert.ok(view.trace.injectedIds.every(x => view.nodes.some(n => n.id === x && n.type === 'memory')));
  assert.equal(view.stats.candidates, 1); assert.equal(view.stats.injected, 1);
  assert.equal(M.scenarios(model, 'scope-b').length, 1);
  assert.equal(M.scenarios(model, 'unknown').length, 0);
  const emptyTrace = M.view(model, {scopeId: 'scope-b', scenarioId: 'case-b'});
  assert.equal(emptyTrace.nodes.length, 1, 'an empty trace may show the bounded current scope subgraph');
});

test('labels remain inert text; missing evidence, confidence, and event time remain null', () => {
  const M = loadModel(), model = M.parse(JSON.stringify(payload()));
  const v = M.view(model, {scopeId: 'scope-a', scenarioId: 'case-a', seedId: 'memory:m2', hops: 2});
  assert.equal(v.nodes.find(x => x.id === 'memory:m2').confidence, null);
  assert.equal(v.nodes.find(x => x.id === 'memory:m2').eventStart, null);
  assert.equal(v.nodes.find(x => x.id === 'memory:m2').hasEvidence, true);
  assert.equal(v.nodes.find(x => x.type === 'topic').label, '星河项目');
  assert.equal(M.select(v, 'memory:m2').id, 'memory:m2');
  assert.equal(M.select(v, 'query:case-b'), null);
  assert.ok(v.topics.includes('月光计划'), 'topic picker sees allowed topics outside the local graph expansion');
  assert.equal(v.nodes.some(x => x.topicKey === '月光计划'), false, 'topic picker availability does not widen the current graph view');
  const html = model.scenarios[0].nodes.find(x => x.type === 'query');
  html.label = '<img src=x onerror=alert(1)>';
  const again = M.view(model, {scopeId: 'scope-a', scenarioId: 'case-a'});
  assert.equal(again.nodes.find(x => x.type === 'query').label, '<img src=x onerror=alert(1)>');
});

test('retired/tombstone rows stay hidden by default and can be explicitly included without original text', () => {
  const M = loadModel(), model = M.normalize(payload());
  const ordinary = M.view(model, {scopeId: 'scope-a', scenarioId: 'case-a', hops: 2});
  assert.equal(ordinary.nodes.some(x => x.type === 'tombstone'), false);
  const withRetired = M.view(model, {scopeId: 'scope-a', scenarioId: 'case-a', hops: 2, showRetired: true});
  const tombstone = withRetired.nodes.find(x => x.type === 'tombstone');
  assert.equal(tombstone.content, null); assert.equal(tombstone.sourceText, null);
});

test('topic and seed expansion are local and hop bounded', () => {
  const M = loadModel(), model = M.normalize(payload());
  const byTopic = M.view(model, {scopeId: 'scope-a', scenarioId: 'case-a', topicKey: '星河项目', hops: 1});
  assert.ok(byTopic.nodes.length > 0);
  assert.ok(byTopic.nodes.every(n => n.scopeId === 'scope-a'));
  const absent = M.view(model, {scopeId: 'scope-a', scenarioId: 'case-a', topicKey: '不存在的主题'});
  assert.equal(absent.nodes.length, 0);
  assert.equal(absent.rejected, 1);
});

test('normalization rejects cross-scope edges, dangling trace IDs, unknown fields, and unsafe tombstone payload', () => {
  const M = loadModel();
  const cross = payload(); cross.scenarios[0].edges.push({id:'bad',scopeId:'scope-a',from:'query:case-a',to:'query:case-b',type:'retrieval',label:'bad',basis:null,evidenceIds:[],accepted:true});
  assert.throws(() => M.normalize(cross), /endpoint is missing or cross-scope/);
  const trace = payload(); trace.scenarios[0].trace.injectedIds.push('memory:foreign');
  assert.throws(() => M.normalize(trace), /trace IDs must reference real same-scope memory nodes/);
  const unknown = payload(); unknown.scenarios[0].nodes[1].html = '<script>';
  assert.throws(() => M.normalize(unknown), /unsupported field/);
  const tomb = payload(); tomb.scenarios[0].nodes[5].content = 'secret deleted text';
  assert.throws(() => M.normalize(tomb), /tombstone must not contain original text/);
});

test('event dates reject calendar normalization and reversed intervals', () => {
  const M = loadModel();
  const impossible = payload(); impossible.scenarios[0].nodes[1].eventStart = '2026-02-30';
  assert.throws(() => M.normalize(impossible), /eventStart must be an ISO date or null/);
  const reversed = payload(); reversed.scenarios[0].nodes[1].eventStart = '2026-10-25'; reversed.scenarios[0].nodes[1].eventEnd = '2026-10-20';
  assert.throws(() => M.normalize(reversed), /event interval is reversed/);
});

test('malformed JSON and payloads above the byte limit fail closed', () => {
  const M = loadModel();
  assert.throws(() => M.parse('{'), /invalid JSON/);
  assert.throws(() => M.parse(' '.repeat(M.limits.MAX_BYTES + 1)), /byte limit/);
  assert.throws(() => M.parse(JSON.stringify({...payload(), synthetic: false})), /unsupported schema/);
});

