import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {fileURLToPath} from 'node:url';
import {spawnPythonSync} from './python-runtime.mjs';

const VIEW = new URL('../visualization/memory-graph/', import.meta.url);
function load(environment = {}) {
  const context = vm.createContext({TextEncoder, ...environment});
  for (const file of ['graph-model.js', 'data.js']) vm.runInContext(fs.readFileSync(new URL(file, VIEW), 'utf8'), context, {filename: file});
  return {M: context.MemoryGraphModel, L: context.MemoryGraphLoader, demo: context.MEMORY_GRAPH_DATA};
}
const NOW = '2026-11-03T12:00:00Z';
const scope = {accountScope: 'local-account', chatKey: 'cli:conversation', subjectId: 'resident-1'};
function fixture() {
  return {format: 'memory-graph-live', version: 1, readOnly: true, snapshotAt: NOW,
    facts: [{...scope, id: 'fact-user', content: 'User prefers quiet mornings', kind: 'preference', status: 'current',
      confidence: 0.9, hasEvidence: true, sourceIds: ['user-source'], observedAt: NOW},
    {...scope, id: 'fact-assistant', content: 'Assistant committed to concise replies', kind: 'commitment', status: 'current',
      confidence: 0.7, hasEvidence: true, sourceIds: ['assistant-source'], observedAt: NOW}],
    sources: [{...scope, sourceId: 'user-source', role: 'user', text: 'Quiet mornings please', observedAt: NOW,
      sourceStart: 0, sourceLength: 21, truncated: false, memoryIds: ['fact-user']},
    {...scope, sourceId: 'assistant-source', role: 'assistant', text: 'I will keep replies concise', observedAt: NOW,
      sourceStart: 0, sourceLength: 27, truncated: false, memoryIds: ['fact-assistant']}],
    growth: [{...scope, id: 'claim-1', version: 2, family: 'commitment', predicate: 'concise_replies', state: 'inactive',
      score: 0.8, updatedAt: NOW, derived: true, memoryIds: ['fact-assistant'], sourceIds: ['assistant-source']}],
    channels: [{...scope, channel: 'fact', derived: true, mode: 'derived_membership', memoryIds: ['fact-user', 'fact-assistant']},
      {...scope, channel: 'gist', derived: true, mode: 'derived_membership', memoryIds: []},
      {...scope, channel: 'affect', derived: true, mode: 'derived_membership', memoryIds: []}],
    availability: {growth: true, channels: 'derived_membership', channelActivity: false}, warnings: []};
}

test('live adapter preserves native scopes, source roles, derived growth and channel membership', () => {
  const {M, L} = load(), input = fixture(), model = L.adapt(input);
  assert.equal(model.synthetic, false); assert.equal(model.schemaVersion, 2);
  assert.equal(model.scopes[0].account, scope.accountScope);
  assert.equal(model.scopes[0].chat, scope.chatKey);
  const s = model.scenarios[0], view = M.view(model, {scopeId: s.scopeId, scenarioId: s.id});
  assert.equal(view.nodes.filter(n => n.type === 'memory').length, 2);
  assert.deepEqual([...view.nodes.filter(n => n.type === 'source').map(n => n.sourceRole)], ['user', 'assistant']);
  assert.equal(view.nodes.find(n => n.type === 'growth').status, 'inactive', 'a current growth head remains inspectable in every state');
  assert.match(view.nodes.find(n => n.type === 'growth').content, /"version":2/);
  assert.equal(view.nodes.filter(n => n.type === 'channel').length, 3);
  assert.equal(view.edges.filter(e => e.type === 'channel_member').length, 2);
  assert.equal(view.edges.filter(e => e.type === 'derived_from').length, 1);
  assert.equal(view.trace.injectedIds.length, 0, 'a store snapshot cannot claim retrieval or context injection');
  assert.match(view.scenario.notes.join(' '), /不表示当前工作记忆活动/);
  assert.equal(JSON.stringify(input), JSON.stringify(fixture()), 'adapting must not mutate API records');
});

test('same source IDs and channel names in different native scopes never cross-link', () => {
  const {L} = load(), input = fixture(), other = {...scope, subjectId: 'resident-2'};
  input.facts.push({...input.facts[0], ...other}); input.sources.push({...input.sources[0], ...other});
  input.channels.push({...input.channels[0], ...other});
  const model = L.adapt(input);
  assert.equal(model.scopes.length, 2);
  for (const s of model.scenarios) {
    assert.ok(s.nodes.every(n => n.scopeId === s.scopeId));
    assert.ok(s.edges.every(e => e.scopeId === s.scopeId));
    assert.ok(s.edges.every(e => s.nodes.some(n => n.id === e.from) && s.nodes.some(n => n.id === e.to)));
  }
});

test('loader issues only an uncached same-origin GET and normalizes the live response', async () => {
  const {L} = load(), calls = [];
  const result = await L.load({fetch: async (...args) => { calls.push(args); return {ok: true, text: async () => JSON.stringify(fixture())}; }});
  assert.equal(result.mode, 'live'); assert.equal(result.error, null);
  assert.equal(calls.length, 1); assert.equal(calls[0][0], '/memory/graph');
  const options = calls[0][1];
  assert.equal(options.method, 'GET'); assert.equal(options.cache, 'no-store');
  assert.equal(options.credentials, 'same-origin'); assert.equal(options.redirect, 'error');
  assert.equal(Object.hasOwn(options, 'body'), false);
});

test('unavailable or malformed endpoints fall back explicitly; failed refresh retains last live data', async () => {
  const {L} = load();
  for (const fetch of [async () => { throw new Error('offline'); }, async () => ({ok: false, status: 503}),
    async () => ({ok: true, text: async () => '<html>not JSON</html>'}),
    async () => ({ok: true, text: async () => JSON.stringify({facts: []})})]) {
    const result = await L.load({fetch});
    assert.equal(result.mode, 'demo'); assert.equal(result.model.synthetic, true); assert.ok(result.error);
  }
  const previous = L.adapt(fixture());
  const stale = await L.load({previous, fetch: async () => { throw new Error('temporarily unavailable'); }});
  assert.equal(stale.mode, 'stale'); assert.equal(stale.model, previous); assert.match(stale.error, /temporarily/);
});

test('an empty live store is shown as empty rather than replaced by sample facts', async () => {
  const {L} = load(), input = fixture();
  input.facts = []; input.sources = []; input.growth = []; input.channels = [];
  const result = await L.load({fetch: async () => ({ok: true, text: async () => JSON.stringify(input)})});
  assert.equal(result.mode, 'live'); assert.equal(result.model.scenarios.length, 0);
});

test('a stalled GET aborts after the bounded timeout and falls back without network', async () => {
  let scheduledMs, cleared = false;
  const {L} = load({AbortController,
    setTimeout(callback, ms) { scheduledMs = ms; queueMicrotask(callback); return 1; },
    clearTimeout(id) { assert.equal(id, 1); cleared = true; }});
  const result = await L.load({fetch: (_url, options) => new Promise((_resolve, reject) => {
    options.signal.addEventListener('abort', () => reject(new Error('aborted')), {once: true});
  })});
  assert.equal(scheduledMs, 5000); assert.equal(cleared, true);
  assert.equal(result.mode, 'demo'); assert.match(result.error, /超时/);
});

test('legacy source roles stay unknown and control characters become display replacements', () => {
  const {L} = load(), input = fixture();
  delete input.sources[0].role; input.sources[0].text = 'Quiet\u0000mornings please';
  const source = L.adapt(input).scenarios[0].nodes.find(n => n.sourceId === 'user-source');
  assert.equal(source.sourceRole, 'unknown'); assert.equal(source.sourceText, 'Quiet\ufffdmornings please');
});

test('actual Python temp-store endpoint feeds the Node loader without a server or network', async () => {
  const script = `
import json, sys
from pathlib import Path
root = Path('.').resolve()
sys.path.insert(0, str(root))
sys.path.insert(0, str(root / 'tests'))
from test_memory_graph_export import MemoryGraphExportTests
from services.MemoryGraphService import MemoryGraphApplication
fixture = MemoryGraphExportTests()
fixture.setUp()
try:
    fixture.enable_growth()
    fixture.remember(1)
    fixture.remember(2, role='assistant', kind='event', content='Synthetic assistant event', text='Synthetic assistant event.', slot=None)
    fixture.remember(3, kind='event', content='Synthetic affect', text='我很难过。', slot=None, emotion=True)
    status, headers, raw = MemoryGraphApplication(fixture.path).response('GET', '/memory/graph', {'Host': '127.0.0.1:5033'}, '127.0.0.1:5033')
    assert status == 200
    print(raw.decode('utf-8'))
finally:
    fixture.tearDown()
`;
  const root = fileURLToPath(new URL('../', import.meta.url));
  const run = spawnPythonSync(['-c', script], {
    cwd: root,
    encoding: 'utf8',
    timeout: 15000,
    env: {...process.env, PYTHONPATH: root + (process.env.PYTHONPATH ? (process.platform==='win32' ? ';' : ':') + process.env.PYTHONPATH : '')},
  });
  assert.equal(run.status, 0, run.stderr);
  const {L} = load();
  const result = await L.load({fetch: async () => ({ok: true, text: async () => run.stdout})});
  assert.equal(result.mode, 'live', result.error);
  const nodes = result.model.scenarios.flatMap(s => [...s.nodes]);
  assert.equal(nodes.filter(n => n.type === 'memory').length, 3);
  assert.deepEqual(new Set(nodes.filter(n => n.type === 'source').map(n => n.sourceRole)), new Set(['user', 'assistant']));
  assert.ok(nodes.some(n => n.type === 'growth'));
  assert.deepEqual(new Set(nodes.filter(n => n.type === 'channel').map(n => n.channel)), new Set(['fact', 'gist', 'affect']));
});
