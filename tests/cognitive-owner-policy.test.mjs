import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';
import {MEMORY_DEFAULTS, validateMemorySettings} from '../core/memory/MemoryPolicy.mjs';
import {MEMORY_DEFAULTS as HOST_DEFAULTS} from '../platform/packages/dsh-social-bridge-plugin/memory-policy.mjs';

const A = 'a'.repeat(64), S = 'b'.repeat(64), SOURCE = 'c'.repeat(64);
const DONOR_SOURCE = 'd'.repeat(64), BASIS = 'e'.repeat(64), C = 'wechat:private:600009';
const CONFIGS = new URL('./fixtures/cognitive-owner-policy/', import.meta.url);
const loadConfig = name => JSON.parse(fs.readFileSync(new URL(name + '.json', CONFIGS), 'utf8'));
const freeze = value => {
  if (value && typeof value === 'object') {
    for (const child of Object.values(value)) freeze(child);
    Object.freeze(value);
  }
  return value;
};

function fixture(t, config, gestaltPatch = {}) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'cognitive-owner-node-'));
  const stateDir = path.join(root, 'state');
  fs.mkdirSync(stateDir);
  // Each bridge gets its own runtime config copy and temporary state directory.
  const configFile = path.join(root, 'test-config.json');
  fs.writeFileSync(configFile, JSON.stringify(config));
  const runtimeConfig = JSON.parse(fs.readFileSync(configFile, 'utf8'));
  runtimeConfig.wechat = {whitelist: {private: ['600009']}};
  const canonical = freeze([
    {id: 'seed', subjectId: S, subject: 'fixture', kind: 'event',
      content: 'synthetic mountain walk', slot: null, confidence: .42,
      status: 'current', claimState: 'current', hasEvidence: true},
    {id: 'donor', subjectId: S, subject: 'fixture', kind: 'event',
      content: 'synthetic mountain walk with companions', slot: 'mountain_trip',
      confidence: .7, status: 'current', claimState: 'current', hasEvidence: true},
  ]);
  const before = structuredClone(canonical), calls = [];
  const hypothesis = {
    id: 'repair', basis: BASIS, derived: true, evidence: false,
    status: 'hypothesis', generation: 0, perspective: 'self', subjectId: S,
    seedMemoryId: 'seed',
    completions: [{field: 'slot', value: 'mountain_trip', basis: 'carried_over_field',
      status: 'hypothesis', derived: true, evidence: false,
      sourceMemoryIds: ['donor'], sourceIds: [DONOR_SOURCE]}],
    provenance: {seedMemoryId: 'seed', dependencies: [
      {memoryId: 'seed', basis: BASIS, sourceIds: [SOURCE],
        sources: [{sourceId: SOURCE, role: 'user'}]},
      {memoryId: 'donor', basis: BASIS, sourceIds: [DONOR_SOURCE],
        sources: [{sourceId: DONOR_SOURCE, role: 'user'}]},
    ]},
    ...gestaltPatch,
  };
  const bridge = createMemoryBridge({root, accountScope: A, config: runtimeConfig,
    log: {debug() {}},
    fetchImpl: () => {throw Error('network is forbidden in owner-policy tests');},
    authorityTransport: async (route, body) => {
      calls.push({route, body: structuredClone(body)});
      if (route === '/recall') return {ok: true, generation: 0, items: canonical};
      if (route === '/gestalt/complete') return {ok: true, enabled: true,
        gestalt: body.memoryId === 'seed' ? hypothesis : null};
      if (route === '/inertia/admit') return {ok: true, enabled: true,
        generation: 0, stale: false, items: body.memoryIds.map(memoryId => ({
          memoryId, allowed: true, generation: 0, evidence: false,
          memoryBasis: BASIS, sourceIds: [memoryId === 'seed' ? SOURCE : DONOR_SOURCE],
        }))};
      if (route === '/inertia/record') return {ok: true, enabled: true, recorded: 1};
      throw Error('unexpected synthetic route ' + route);
    },
  });
  t.after(() => {bridge.dispose(); fs.rmSync(root, {recursive: true, force: true});});
  const ask = () => bridge.recallTurn(C, [{subjectId: S, subject: 'fixture',
    sourceId: SOURCE, text: 'synthetic mountain walk', sourceText: 'synthetic mountain walk',
    at: 1800000000000, role: 'user'}], 'owner-policy-turn');
  return {ask, calls, canonical, before, runtimeConfig, root};
}

test('exported defaults and omitted/partial settings leave gestalt and inertia off', () => {
  for (const settings of [MEMORY_DEFAULTS, HOST_DEFAULTS, validateMemorySettings(),
    validateMemorySettings({}), validateMemorySettings({enabled: true}),
    validateMemorySettings({inertia: {}, gestalt: {}})]) {
    assert.equal(settings.inertia.enabled, false);
    assert.equal(settings.gestalt.enabled, false);
  }
  assert.ok(Object.isFrozen(MEMORY_DEFAULTS.inertia));
  assert.ok(Object.isFrozen(MEMORY_DEFAULTS.gestalt));
});

test('memory enabled with cognitive settings omitted sends no cognitive requests', async t => {
  const f = fixture(t, {memory: {enabled: true, growth: {enabled: false},
    retrieval: {enabled: true}, journal: {enabled: false}}});
  const state = await f.ask();
  assert.match(state.text, /synthetic mountain walk/);
  assert.equal(state.cognition, undefined);
  assert.ok(!f.calls.some(({route}) => /^\/(inertia|gestalt)\//.test(route)));
  assert.deepEqual(f.canonical, f.before);
});

for (const [name, inertia, gestalt] of [
  ['gestalt-only', false, true], ['inertia-only', true, false], ['joint', true, true],
]) test(name + ' test config opts in only its selected features in a temporary copy', async t => {
  const originalConfig = loadConfig(name), f = fixture(t, originalConfig);
  const normalized = validateMemorySettings(f.runtimeConfig.memory, f.runtimeConfig);
  assert.equal(normalized.inertia.enabled, inertia);
  assert.equal(normalized.gestalt.enabled, gestalt);
  const state = await f.ask();
  // Flush the bridge's background recall-ledger microtask without scheduling extraction.
  await Promise.resolve();
  assert.match(state.text, /synthetic mountain walk/);
  assert.equal(f.calls.some(({route}) => route === '/inertia/admit'), inertia);
  assert.equal(f.calls.some(({route}) => route === '/inertia/record'), inertia);
  assert.equal(f.calls.some(({route}) => route === '/gestalt/complete'), gestalt);
  assert.deepEqual(f.canonical, f.before, 'cognitive processing never rewrites original records');
  assert.deepEqual(loadConfig(name), originalConfig, 'checked-in config is unchanged');
  assert.equal(state.items.find(item => item.id === 'seed').slot, undefined,
    'a completion is not merged into the canonical fact view');
  if (gestalt) {
    assert.match(state.text, /derived \/ hypothesis/);
    assert.match(state.text, /推测/);
    assert.equal(state.cognition.gestalts.length, 1);
    assert.equal(state.cognition.gestalts[0].derived, true);
    assert.equal(state.cognition.gestalts[0].evidence, false);
    assert.equal(state.cognition.gestalts[0].status, 'hypothesis');
    assert.ok(!state.items.some(item => item.id === 'repair'));
    assert.ok(!state.evidence.some(item => item.memoryId === 'repair'));
  } else {
    assert.deepEqual(state.cognition.gestalts, []);
    assert.doesNotMatch(state.text, /derived \/ hypothesis/);
  }
});

for (const patch of [{status: 'fact'}, {evidence: true}, {derived: false}]) {
  test('gestalt rendering rejects a completion without its speculative envelope: ' +
    JSON.stringify(patch), async t => {
    const f = fixture(t, loadConfig('gestalt-only'), patch), state = await f.ask();
    assert.match(state.text, /synthetic mountain walk/);
    assert.deepEqual(state.cognition.gestalts, []);
    assert.doesNotMatch(state.text, /derived \/ hypothesis/);
    assert.deepEqual(f.canonical, f.before);
  });
}
