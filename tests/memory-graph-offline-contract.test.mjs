import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {convertSyntheticSnapshot, parseSyntheticSnapshot, serializeGraphV1, projectDiagnostics, LIMITS} from '../scripts/memory-graph-offline-contract.mjs';

// All snapshots below are constructed in memory. No store/bridge imports or I/O
// except reading the existing synthetic v1 graph/model code for compatibility.
const modelContext = vm.createContext({});
vm.runInContext(fs.readFileSync(new URL('../visualization/memory-graph/graph-model.js', import.meta.url), 'utf8'), modelContext);
const Model = modelContext.MemoryGraphModel;
const NOW = '2026-10-30T12:00:00Z';
const binding = {scopeId: 'scope-a', scopeGeneration: 7};
const scope = {id: 'scope-a', account: 'a'.repeat(64), chat: 'wechat:private:99123401', subject: 'c'.repeat(64), label: 'Synthetic A', generation: 7};
function fixture() {
  const memories = ['direct', 'candidate', 'unknown'].map(id => ({...binding, id, version: 1, content: 'Synthetic ' + id, sourceIds: ['s-' + id], topicKey: 'Repeated topic'}));
  const sources = ['direct', 'candidate', 'unknown'].map(id => ({...binding, id: 's-' + id, text: 'Synthetic evidence ' + id}));
  return {snapshotVersion: 1, synthetic: true, snapshotAt: NOW, scopes: [{...scope}], scenarios: [{id: 'case-a', ...binding,
    label: 'Synthetic mixed recall', query: 'Synthetic query', memories, sources,
    recall: {...binding, items: ['direct', 'candidate', 'unknown'], directIds: ['direct'], candidateIds: ['candidate'], adoptedIds: ['candidate'], renderedIds: ['direct', 'candidate']}}]};
}
function stages(output) { return output.meta.scenarios[0].stages; }
function graph(output) { return output.graph.scenarios[0]; }
function deepFreeze(value) { if (value && typeof value === 'object') { Object.freeze(value); Object.values(value).forEach(deepFreeze); } return value; }
function normalize(output) { return Model.parse(JSON.stringify(output.graph)); }

test('unbacked parents cannot support derived children or grandchildren with their own sources', () => {
  const input = fixture(), scenario = input.scenarios[0];
  scenario.memories[0].sourceIds = [];
  scenario.memories[1].derivedFrom = ['direct'];
  scenario.memories[2].derivedFrom = ['candidate'];
  scenario.recall.directIds = ['direct', 'candidate', 'unknown'];
  scenario.recall.renderedIds = ['direct', 'candidate', 'unknown'];
  const output = convertSyntheticSnapshot(input), meta = output.meta.scenarios[0];
  assert.equal(meta.memories[0].eligible, false);
  for (const row of meta.memories.slice(1)) {
    assert.equal(row.available, false); assert.equal(row.eligible, false);
    assert.ok(row.invalidationReasons.includes('dependency_unavailable'));
  }
  assert.deepEqual(stages(output).directIds, ['direct'], 'unverified root remains inspectable, descendants cannot be retrieved');
  assert.deepEqual(stages(output).renderedIds, []);
  assert.deepEqual(stages(output).adoptedIds, []);
  assert.equal(graph(output).nodes.find(x => x.id === 'memory:candidate').type, 'tombstone');
  normalize(output);
});

test('source-backed dependency chains remain usable, missing targets and cycles reject the snapshot', () => {
  const input = fixture(), scenario = input.scenarios[0];
  scenario.memories[1].derivedFrom = ['direct']; scenario.memories[2].derivedFrom = ['candidate'];
  scenario.recall.directIds.push('unknown'); scenario.recall.renderedIds.push('unknown');
  const output = convertSyntheticSnapshot(input);
  assert.ok(output.meta.scenarios[0].memories.every(x => x.available && x.eligible));
  assert.deepEqual(stages(output).renderedIds, ['direct', 'candidate', 'unknown']);
  normalize(output);
  scenario.memories[0].derivedFrom = ['unknown'];
  assert.throws(() => convertSyntheticSnapshot(input), /dependency cycle/);
  scenario.memories[0].derivedFrom = ['missing'];
  assert.throws(() => convertSyntheticSnapshot(input), /dependency target/);
});

test('missing stage observations differ from explicit observed zero and stale zero', () => {
  const missing = fixture(); delete missing.scenarios[0].recall;
  const unknown = convertSyntheticSnapshot(missing).meta.scenarios[0];
  for (const key of ['items', 'directIds', 'candidateIds', 'adoptedIds', 'renderedIds', 'usedIds']) {
    assert.equal(unknown.stageObservations[key].status, 'unknown');
    assert.equal(unknown.stageObservations[key].acceptedCount, null);
  }
  const empty = fixture();
  for (const key of ['items', 'directIds', 'candidateIds', 'adoptedIds', 'renderedIds']) empty.scenarios[0].recall[key] = [];
  const measured = convertSyntheticSnapshot(empty).meta.scenarios[0];
  for (const key of ['items', 'directIds', 'candidateIds', 'adoptedIds', 'renderedIds']) {
    assert.equal(measured.stageObservations[key].status, 'observed');
    assert.equal(measured.stageObservations[key].declaredCount, 0);
    assert.equal(measured.stageObservations[key].acceptedCount, 0);
  }
  empty.scenarios[0].recall.scopeGeneration = 6;
  const stale = convertSyntheticSnapshot(empty).meta.scenarios[0];
  assert.equal(stale.stageObservations.renderedIds.status, 'rejected');
  assert.ok(stale.stageObservations.renderedIds.reasons.includes('stale_generation'));
});

test('valid explicit final observed zero retains evidence, absent consumption never claims zero', () => {
  const input = fixture(); delete input.scenarios[0].recall;
  for (const consumption of [undefined, []]) {
    const copy = structuredClone(input);
    if (consumption !== undefined) copy.scenarios[0].consumption = consumption;
    const meta = convertSyntheticSnapshot(copy).meta.scenarios[0];
    assert.equal(meta.stageObservations.usedIds.status, 'unknown');
    assert.deepEqual(meta.finalConsumptionEvidence, []);
  }
  input.scenarios[0].consumption = [{...binding, kind: 'final-consumption', observed: true, evidenceId: 'observed-empty', memoryIds: []}];
  const output = convertSyntheticSnapshot(input), meta = output.meta.scenarios[0];
  assert.equal(meta.stageObservations.usedIds.status, 'observed');
  assert.equal(meta.stageObservations.usedIds.acceptedCount, 0);
  assert.deepEqual(meta.finalConsumptionEvidence, [{evidenceId: 'observed-empty', memoryIds: [], memoryVersions: {}}]);
  assert.equal(meta.consumptionObservations[0].status, 'observed');
  assert.deepEqual(stages(output).usedIds, []); normalize(output);
});

test('unobserved, stale, unbound or missing-ID final evidence cannot become observed zero', () => {
  const base = {...binding, kind: 'final-consumption', observed: true, evidenceId: 'empty', memoryIds: []};
  for (const change of [{observed: false}, {scopeGeneration: 6}, {evidenceId: null}, {memoryIds: undefined}]) {
    const input = fixture(), event = {...base, ...change};
    if (event.memoryIds === undefined) delete event.memoryIds;
    input.scenarios[0].consumption = [event];
    const meta = convertSyntheticSnapshot(input).meta.scenarios[0];
    assert.notEqual(meta.stageObservations.usedIds.status, 'observed');
    assert.notEqual(meta.consumptionObservations[0].status, 'observed');
    assert.deepEqual(meta.finalConsumptionEvidence, []);
  }
});

test('revoked or mismatched final evidence is rejected rather than promoted to observed empty', () => {
  for (const mutate of [s => {s.sources[0].status = 'revoked';}, s => {s.memories[0].version = 2;}, s => {delete s.recall.renderedIds;}]) {
    const input = fixture(), scenario = input.scenarios[0];
    scenario.consumption = [{...binding, kind: 'final-consumption', observed: true, evidenceId: 'final', memoryIds: ['direct'], memoryVersions: {direct: 1}}];
    mutate(scenario);
    const output = convertSyntheticSnapshot(input), meta = output.meta.scenarios[0];
    assert.equal(meta.stageObservations.usedIds.status, 'rejected');
    assert.equal(meta.consumptionObservations[0].status, 'rejected');
    assert.deepEqual(meta.finalConsumptionEvidence, []); assert.deepEqual(stages(output).usedIds, []);
  }
});

test('partially invalid observations preserve partial state and accepted subset without claiming full consumption', () => {
  const input = fixture(), scenario = input.scenarios[0];
  scenario.sources[0].status = 'revoked';
  scenario.consumption = [{...binding, kind: 'final-consumption', observed: true, evidenceId: 'partial', memoryIds: ['direct', 'candidate'], memoryVersions: {direct: 1, candidate: 1}}];
  const output = convertSyntheticSnapshot(input), meta = output.meta.scenarios[0];
  assert.equal(meta.stageObservations.renderedIds.status, 'partial');
  assert.equal(meta.stageObservations.usedIds.status, 'partial');
  assert.equal(meta.consumptionObservations[0].status, 'partial');
  assert.deepEqual(stages(output).usedIds, ['candidate']);
  assert.deepEqual(meta.finalConsumptionEvidence[0].memoryIds, ['candidate']);
  normalize(output);
});

test('present null stage or consumption ID lists never masquerade as empty observations', () => {
  for (const key of ['items', 'directIds', 'candidateIds', 'adoptedIds', 'renderedIds']) {
    const input = fixture(); input.scenarios[0].recall[key] = null;
    assert.throws(() => convertSyntheticSnapshot(input), /bounded array/);
  }
  const input = fixture(); input.scenarios[0].consumption = [{...binding, kind: 'final-consumption', observed: true, evidenceId: 'null-ids', memoryIds: null}];
  assert.throws(() => convertSyntheticSnapshot(input), /bounded array/);
});

test('conversion is deterministic, pure and explicitly versions envelope separately from v1 graph', () => {
  const input = deepFreeze(fixture());
  const output = convertSyntheticSnapshot(input);
  assert.equal(output.format, 'memory-graph-offline'); assert.equal(output.version, 1);
  assert.equal(output.graph.schemaVersion, 1); assert.equal(output.graph.synthetic, true);
  assert.equal(output.meta.scopeGenerations[0].generation, 7);
  assert.equal(output.meta.scenarios[0].memories[0].memoryVersion, 1);
  assert.equal(Object.hasOwn(output.graph.scopes[0], 'generation'), false);
  assert.deepEqual(convertSyntheticSnapshot(input), output);
  assert.deepEqual(parseSyntheticSnapshot(JSON.stringify(input)), output);
  assert.deepEqual(JSON.parse(serializeGraphV1(input)), output.graph);
  assert.equal(normalize(output).scenarios.length, 1);
});

test('mixed recall items never all become direct; candidate, adopted and rendered stay separate', () => {
  const output = convertSyntheticSnapshot(fixture());
  assert.deepEqual(stages(output), {directIds: ['direct'], candidateIds: ['candidate'], adoptedIds: ['candidate'], renderedIds: ['direct', 'candidate'], usedIds: [], unclassifiedItemIds: ['unknown']});
  assert.deepEqual(graph(output).trace.retrievedIds, ['memory:direct']);
  assert.deepEqual(graph(output).trace.rawAssociationIds, ['memory:candidate']);
  assert.deepEqual(graph(output).trace.adoptedIds, ['memory:candidate']);
  assert.deepEqual(graph(output).trace.injectedIds, ['memory:direct', 'memory:candidate']);
  assert.equal(graph(output).edges.some(x => x.type === 'retrieval' && x.to === 'memory:candidate'), false);
  assert.deepEqual(output.meta.scenarios[0].finalConsumptionEvidence, []);
  normalize(output);
});

test('absent direct provenance and aggregate diagnostics cannot promote mixed items', () => {
  const input = fixture(), scenario = input.scenarios[0];
  delete scenario.recall.directIds; delete scenario.recall.candidateIds; delete scenario.recall.adoptedIds;
  scenario.diagnostics = {version: 1, execution: 'completed', steps: [{stage: 'store', status: 'completed', outputCount: 3}]};
  const output = convertSyntheticSnapshot(input);
  assert.deepEqual(stages(output).directIds, []); assert.deepEqual(stages(output).renderedIds, []);
  assert.deepEqual(stages(output).unclassifiedItemIds, ['direct', 'candidate', 'unknown']);
  assert.deepEqual(graph(output).trace.steps, [{name: 'store:completed', count: 3, elapsedMs: null}]);
});

test('overlapping direct and association observations preserve both roles without duplicating nodes', () => {
  const input = fixture(); input.scenarios[0].recall.directIds.push('candidate', 'candidate');
  const output = convertSyntheticSnapshot(input);
  assert.deepEqual(stages(output).directIds, ['direct', 'candidate']);
  assert.deepEqual(stages(output).candidateIds, ['candidate']);
  assert.equal(graph(output).nodes.filter(x => x.id === 'memory:candidate').length, 1);
  normalize(output);
});

test('only observed current final consumption evidence can mark a rendered memory used', () => {
  const input = fixture();
  input.scenarios[0].consumption = [
    {...binding, kind: 'context-render', observed: true, evidenceId: 'render', memoryIds: ['direct']},
    {...binding, kind: 'final-consumption', observed: false, evidenceId: 'predicted', memoryIds: ['direct']},
    {...binding, kind: 'final-consumption', observed: true, memoryIds: ['direct']},
    {...binding, scopeGeneration: 6, kind: 'final-consumption', observed: true, evidenceId: 'stale-final', memoryIds: ['direct']},
    {...binding, kind: 'final-consumption', observed: true, evidenceId: 'observed-final', memoryIds: ['candidate', 'unknown'], memoryVersions: {candidate: 1, unknown: 1}}
  ];
  const output = convertSyntheticSnapshot(input);
  assert.deepEqual(stages(output).usedIds, ['candidate']);
  assert.deepEqual(output.meta.scenarios[0].finalConsumptionEvidence, [{evidenceId: 'observed-final', memoryIds: ['candidate'], memoryVersions: {candidate: 1}}]);
  assert.equal(output.meta.scenarios[0].rejected.filter(x => x.stage === 'used').length, 5);
  assert.equal(Object.hasOwn(graph(output).trace, 'usedIds'), false, 'v1 graph does not acquire false consumption semantics');
  normalize(output);
  input.scenarios[0].memories[1].version = 2;
  assert.deepEqual(stages(convertSyntheticSnapshot(input)).usedIds, [], 'old final evidence does not consume a newer memory revision');
  input.scenarios[0].consumption.at(-1).memoryVersions.candidate = 2;
  assert.deepEqual(stages(convertSyntheticSnapshot(input)).usedIds, ['candidate']);
  delete input.scenarios[0].consumption.at(-1).memoryVersions;
  assert.deepEqual(stages(convertSyntheticSnapshot(input)).usedIds, [], 'ID-only final evidence leaves revision consumption unknown');
});

test('adoption requires a candidate and rendering requires direct/adopted source-backed membership', () => {
  const input = fixture(), scenario = input.scenarios[0];
  scenario.recall.candidateIds = [];
  scenario.recall.adoptedIds = ['candidate']; scenario.recall.renderedIds.push('unknown');
  scenario.memories[0].sourceIds = [];
  const output = convertSyntheticSnapshot(input);
  assert.deepEqual(stages(output).directIds, ['direct']);
  assert.deepEqual(stages(output).adoptedIds, []); assert.deepEqual(stages(output).renderedIds, []);
  assert.equal(graph(output).nodes.find(x => x.id === 'memory:direct').hasEvidence, false);
  assert.equal(output.meta.scenarios[0].rejected.find(x => x.memoryId === 'direct').reason, 'unbacked_memory');
  for (const empty of ['', '  ']) {
    const noExcerpt = fixture(); noExcerpt.scenarios[0].sources[0].text = empty;
    assert.throws(() => convertSyntheticSnapshot(noExcerpt), /nonempty explicit synthetic excerpt/);
  }
});

test('source revocation redacts source, memory and transitive derivations and removes all effective trace stages', () => {
  const input = fixture(), scenario = input.scenarios[0];
  scenario.sources[0].status = 'revoked'; scenario.sources[0].text = 'REVOKED_SECRET';
  scenario.memories[0].content = 'INVALIDATED_SECRET';
  scenario.memories[1].derivedFrom = ['direct']; scenario.memories[1].content = 'DERIVED_SECRET';
  scenario.memories[2].derivedFrom = ['candidate']; scenario.memories[2].content = 'TRANSITIVE_SECRET';
  scenario.consumption = [{...binding, kind: 'final-consumption', observed: true, evidenceId: 'final', memoryIds: ['direct', 'candidate'], memoryVersions: {direct: 1, candidate: 1}}];
  const output = convertSyntheticSnapshot(input), serialized = JSON.stringify(output);
  for (const secret of ['REVOKED_SECRET', 'INVALIDATED_SECRET', 'DERIVED_SECRET', 'TRANSITIVE_SECRET']) assert.equal(serialized.includes(secret), false);
  for (const key of ['directIds', 'candidateIds', 'adoptedIds', 'renderedIds', 'usedIds']) assert.deepEqual(stages(output)[key], []);
  assert.equal(graph(output).edges.some(x => ['supports', 'retrieval', 'injected'].includes(x.type)), false);
  assert.ok(graph(output).nodes.filter(x => x.type === 'tombstone').every(x => !Object.hasOwn(x, 'content') && !Object.hasOwn(x, 'sourceText')));
  normalize(output);
});

test('missing source, source generation and deleted memory each propagate invalidation', () => {
  for (const mutate of [s => {s.sources.shift();}, s => {s.sources[0].scopeGeneration = 6;}, s => {s.memories[0].status = 'deleted';}]) {
    const input = fixture(), scenario = input.scenarios[0];
    mutate(scenario); scenario.memories[1].derivedFrom = ['direct'];
    const output = convertSyntheticSnapshot(input);
    assert.equal(output.meta.scenarios[0].memories[0].available, false);
    assert.equal(output.meta.scenarios[0].memories[1].available, false);
    assert.deepEqual(stages(output).renderedIds, []);
    normalize(output);
  }
});

test('scope generation is authoritative and does not become memory version', () => {
  const input = fixture(); input.scenarios[0].scopeGeneration = 6;
  assert.throws(() => convertSyntheticSnapshot(input), /authoritative scope generation/);
  const stale = fixture(); stale.scenarios[0].memories[0].scopeGeneration = 6;
  stale.scenarios[0].memories[0].content = 'STALE_SECRET';
  const output = convertSyntheticSnapshot(stale);
  assert.equal(JSON.stringify(output).includes('STALE_SECRET'), false);
  assert.equal(output.meta.scenarios[0].memories[0].memoryVersion, 1);
  assert.deepEqual(output.meta.scenarios[0].memories[0].invalidationReasons, ['stale_generation']);
  const staleRecall = fixture(); staleRecall.scenarios[0].recall.scopeGeneration = 6;
  assert.deepEqual(stages(convertSyntheticSnapshot(staleRecall)).renderedIds, []);
  const missingRevision = fixture(); delete missingRevision.scenarios[0].memories[0].version;
  assert.throws(() => convertSyntheticSnapshot(missingRevision), /memory.version must be a safe integer/);
  const wrongRevisionType = fixture(); wrongRevisionType.scenarios[0].memories[0].version = '7';
  assert.throws(() => convertSyntheticSnapshot(wrongRevisionType), /memory.version must be a safe integer/);
  const missingGeneration = fixture(); delete missingGeneration.scenarios[0].memories[0].scopeGeneration;
  assert.throws(() => convertSyntheticSnapshot(missingGeneration), /memory.scopeGeneration must be a safe integer/);
  const staleCorrection = fixture();
  Object.assign(staleCorrection.scenarios[0].memories[1], {scopeGeneration: 6, supersedes: 'direct', version: 2});
  assert.throws(() => convertSyntheticSnapshot(staleCorrection), /correction must not cross scope generations/);
});

test('correction keeps independent record/version identity without inheriting revoked source dependency', () => {
  const input = fixture(), scenario = input.scenarios[0];
  scenario.memories[1].supersedes = 'direct'; scenario.memories[1].version = 2;
  scenario.sources[0].status = 'revoked';
  const output = convertSyntheticSnapshot(input);
  assert.equal(output.meta.scenarios[0].memories[1].memoryVersion, 2);
  assert.equal(output.meta.scenarios[0].memories[1].scopeGeneration, 7);
  assert.equal(output.meta.scenarios[0].memories[1].available, true);
  assert.deepEqual(stages(output).renderedIds, ['candidate']);
  assert.ok(graph(output).edges.some(x => x.type === 'supersedes' && x.from === 'memory:candidate' && x.to === 'memory:direct'));
  normalize(output);
  scenario.memories[1].version = 1;
  assert.throws(() => convertSyntheticSnapshot(input), /correction version must increase/);
});

test('current correction target is retired even if snapshot omitted the prior status update', () => {
  const input = fixture(), scenario = input.scenarios[0];
  scenario.memories[1].supersedes = 'direct'; scenario.memories[1].version = 2;
  const output = convertSyntheticSnapshot(input);
  assert.equal(graph(output).nodes.find(x => x.id === 'memory:direct').status, 'superseded');
  assert.deepEqual(stages(output).directIds, []); assert.deepEqual(stages(output).renderedIds, ['candidate']);
});

test('same literal IDs and topics in separate account/chat/member scopes never merge', () => {
  const input = fixture();
  for (const [index, changes] of [{account: 'b'.repeat(64)}, {chat: 'wechat:group:99123403'}, {subject: 'd'.repeat(64)}].entries()) {
    const other = {...scope, ...changes, id: 'scope-' + index}; input.scopes.push(other);
    const scenario = structuredClone(input.scenarios[0]); scenario.id = 'case-' + index; scenario.scopeId = other.id;
    for (const row of [...scenario.memories, ...scenario.sources, scenario.recall]) row.scopeId = other.id;
    input.scenarios.push(scenario);
  }
  const output = convertSyntheticSnapshot(input), model = normalize(output);
  for (const scenario of output.graph.scenarios) {
    const view = Model.view(model, {scopeId: scenario.scopeId, scenarioId: scenario.id, hops: 2});
    assert.ok(view.nodes.every(x => x.scopeId === scenario.scopeId));
    assert.ok(view.edges.every(x => x.scopeId === scenario.scopeId));
    assert.equal(view.trace.retrievedIds.length, 1);
  }
});

test('cross-scope rows, recalls, final evidence and dangling references fail closed', () => {
  for (const mutate of [s => {s.memories[0].scopeId = 'foreign';}, s => {s.sources[0].scopeId = 'foreign';},
    s => {s.recall.scopeId = 'foreign';}, s => {s.recall.items.push('foreign-id');},
    s => {s.memories[0].derivedFrom = ['foreign-id'];}, s => {s.memories[0].supersedes = 'foreign-id';},
    s => {s.consumption = [{...binding, scopeId: 'foreign', kind: 'final-consumption', observed: true, evidenceId: 'foreign-final', memoryIds: ['direct']}];}]) {
    const input = fixture(); mutate(input.scenarios[0]);
    assert.throws(() => convertSyntheticSnapshot(input), /scope|target/);
  }
});

test('diagnostics retain three-state summaries but project only bounded measured fields into legacy steps', () => {
  const raw = {version: 1, execution: 'completed', noMatch: null, degraded: false, validationRejected: null,
    traceTruncated: false, query: 'DIAGNOSTIC_SECRET', reason: 'DIAGNOSTIC_SECRET',
    steps: [{stage: 'store', status: 'completed', outputCount: 0, inputCount: 4, reason: 'DIAGNOSTIC_SECRET', ids: ['DIAGNOSTIC_SECRET']},
      {stage: 'dense', status: 'unavailable'}, {stage: 'context', status: 'completed', outputCount: 3000},
      {stage: 'bridge', status: 'completed', outputCount: 1, elapsedMs: 1.25},
      {stage: 'arbitrary-secret', status: 'completed', outputCount: 1}]};
  const projected = projectDiagnostics(deepFreeze(raw));
  assert.equal(projected.summary.noMatch, null); assert.equal(projected.summary.degraded, false);
  assert.deepEqual(projected.steps, [{name: 'store:completed', count: 0, elapsedMs: null},
    {name: 'dense:unavailable', count: null, elapsedMs: null}, {name: 'context:completed', count: null, elapsedMs: null},
    {name: 'bridge:completed', count: 1, elapsedMs: 1.25}]);
  assert.equal(projected.observations[2].outputCount, 3000);
  assert.equal(JSON.stringify(projected).includes('DIAGNOSTIC_SECRET'), false);
  const input = fixture(); input.scenarios[0].diagnostics = raw; normalize(convertSyntheticSnapshot(input));
  assert.deepEqual(projectDiagnostics(undefined), {summary: null, observations: [], steps: []});
});

test('diagnostic truncation is explicit; malformed metrics never fabricate zeros', () => {
  const projected = projectDiagnostics({version: 1, steps: Array.from({length: 65}, () => ({stage: 'store', status: 'unknown', outputCount: -1, elapsedMs: Infinity}))});
  assert.equal(projected.steps.length, 64); assert.equal(projected.summary.traceTruncated, true);
  assert.equal(projected.summary.execution, 'unknown');
  assert.ok(projected.steps.every(x => x.count === null && x.elapsedMs === null));
  assert.throws(() => projectDiagnostics({version: 2, steps: []}), /diagnostics version/);
});

test('strict synthetic format rejects unsupported fields, duplicates, unsafe objects and cycles', () => {
  for (const mutate of [x => {x.synthetic = false;}, x => {x.snapshotVersion = 2;}, x => {x.path = 'real.sqlite';},
    x => {x.scopes.push({...x.scopes[0]});}, x => {x.scenarios.push(structuredClone(x.scenarios[0]));},
    x => {x.scenarios[0].memories.push({...x.scenarios[0].memories[0]});},
    x => {x.scenarios[0].memories[0].derivedFrom = ['candidate']; x.scenarios[0].memories[1].derivedFrom = ['direct'];},
    x => {x.scenarios[0].memories[0].version = Number.MAX_SAFE_INTEGER + 1;},
    x => {x.scenarios[0].memories[0].html = '<script>';}, x => {x.snapshotAt = '2026-02-30T12:00:00Z';}]) {
    const input = fixture(); mutate(input); assert.throws(() => convertSyntheticSnapshot(input), /MemoryGraphOffline/);
  }
  const accessor = fixture(); Object.defineProperty(accessor, 'synthetic', {get() {throw new Error('must not execute');}});
  assert.throws(() => convertSyntheticSnapshot(accessor), /unsafe field/);
  const hidden = fixture(); Object.defineProperty(hidden, 'hiddenRuntimeObject', {value: 'not canonical JSON'});
  assert.throws(() => convertSyntheticSnapshot(hidden), /unsupported field/);
  assert.throws(() => parseSyntheticSnapshot('{'), /invalid JSON/);
  assert.throws(() => parseSyntheticSnapshot(' '.repeat(LIMITS.bytes + 1)), /bounded JSON/);
  const many = fixture(); many.scenarios[0].memories = Array(LIMITS.rows + 1).fill({});
  assert.throws(() => convertSyntheticSnapshot(many), /bounded array/);
});

test('direct object input and combinatorial graph construction have early byte/node/edge bounds', () => {
  const oversized = fixture(); oversized.scenarios[0].query = 'x'.repeat(LIMITS.bytes);
  assert.throws(() => convertSyntheticSnapshot(oversized), /input exceeds byte limit/);
  const dense = fixture(), scenario = dense.scenarios[0];
  scenario.sources = Array.from({length: 65}, (_, index) => ({...binding, id: 's' + index, text: 'Synthetic source'}));
  scenario.memories = Array.from({length: 65}, (_, index) => ({...binding, id: 'm' + index, version: 1, content: 'Synthetic memory', sourceIds: scenario.sources.map(x => x.id)}));
  delete scenario.recall;
  assert.throws(() => convertSyntheticSnapshot(dense), /graph exceeds edge limit/);
  scenario.memories = [];
  scenario.sources = Array.from({length: LIMITS.rows}, (_, index) => ({...binding, id: 's' + index, text: 'Synthetic source'}));
  assert.throws(() => convertSyntheticSnapshot(dense), /graph exceeds node limit/);
});

test('bounded long labels and Unicode topic/source text remain valid in old v1 model', () => {
  const input = fixture(); input.scenarios[0].query = 'x'.repeat(2048);
  input.scenarios[0].memories[0].content = 'x'.repeat(2048);
  input.scenarios[0].memories[0].topicKey = '星'.repeat(64);
  input.scenarios[0].sources[0].text = '😀原文';
  const output = convertSyntheticSnapshot(input); normalize(output);
  assert.equal(graph(output).nodes.find(x => x.sourceId === 's-direct').sourceLength, 3);
});

test('all nine pre-existing synthetic v1 scenarios still read through the unchanged model', () => {
  const context = vm.createContext({});
  vm.runInContext(fs.readFileSync(new URL('../visualization/memory-graph/data.js', import.meta.url), 'utf8'), context);
  const payload = JSON.parse(JSON.stringify(context.MEMORY_GRAPH_DATA));
  assert.equal(payload.schemaVersion, 1); assert.equal(payload.synthetic, true);
  assert.equal(payload.scenarios.length, 9);
  const model = Model.parse(JSON.stringify(payload));
  for (const scenario of payload.scenarios) {
    const view = Model.view(model, {scopeId: scenario.scopeId, scenarioId: scenario.id, hops: 2});
    assert.equal(view.scenario.id, scenario.id);
    assert.ok(view.nodes.every(x => x.scopeId === scenario.scopeId));
  }
});
