/**
 * Synthetic-only, pure offline contract. No file, DB, network or runtime imports.
 *
 * Input: snapshotVersion:1, synthetic:true, snapshotAt, scopes, scenarios.
 * Each scope binds account/chat/subject AND its authoritative generation. A
 * scenario must match that generation. Every memory/source row also carries
 * scopeId and scopeGeneration; stale rows are redacted and cannot enter stages.
 * memory.version is a REQUIRED caller-declared synthetic record revision,
 * never a scope generation, inferred row order or existing Store field. The
 * existing Store represents corrections by IDs/supersedes; this module does
 * not automatically adapt that Store or invent missing revision integers.
 * `supersedes`
 * is a correction relation, never an invalidation/dependency relation.
 * `derivedFrom` alone propagates invalidation transitively. Source revocation,
 * missing sources and stale generations block dependent memories. Corrections
 * retain distinct IDs and versions. Deleted/revoked/stale content is omitted.
 *
 * recall.items is a mixed list, NOT proof of direct retrieval. `directIds`,
 * `candidateIds`, `adoptedIds`, `renderedIds` are separately observed ID lists.
 * Adopted must have been a candidate; rendered must be direct or adopted AND
 * source-backed. Used additionally needs an observed `final-consumption`
 * record with a nonempty evidenceId in the exact current scope/generation,
 * plus memoryVersions:{memoryId:revision} matching each consumed revision.
 * Missing evidence means unknown, never inferred use or measured zero.
 * stageObservations preserves missing, observed-empty, partial and rejected
 * stages separately from the legacy graph's arrays. consumptionObservations
 * retains validation states; a valid explicit final memoryIds:[] keeps its
 * evidence record, while stale/revoked/rejected records cannot become zero.
 *
 * Output: {format:'memory-graph-offline', version:1, synthetic:true, graph, meta}.
 * graph retains the EXISTING schemaVersion:1 format; it has no used semantics.
 * meta holds generations, memory versions, dependencies, stage boundaries and
 * bounded diagnostics. This envelope is not a new graph schema. To load the
 * old page/model, use envelope.graph or serializeGraphV1(input). Existing v1
 * files remain readable by the unchanged graph-model.js. No HTTP API is added.
 *
 * Canonical row fields are deliberately smaller than runtime objects. Callers
 * must explicitly construct synthetic snapshots; arbitrary DB/runtime exports
 * are rejected. Diagnostic projection is a separate, lossy whitelist: no query,
 * IDs, text, free-form reason or model output survives it. Counters do not
 * establish per-item retrieval/consumption. All functions leave inputs intact.
 * synthetic:true, observed:true and evidenceId are caller declarations in this
 * offline format: they do not authenticate privacy, real host consumption or
 * execution authority. `usedIds` means explicitly declared synthetic final
 * observation only; the module cannot certify actual model/host consumption.
 */

export const OFFLINE_FORMAT = 'memory-graph-offline';
export const OFFLINE_VERSION = 1;
export const LIMITS = Object.freeze({bytes: 2 * 1024 * 1024, scopes: 64, scenarios: 128, rows: 2000, edges: 4000, steps: 64});
const HEX64 = /^[a-f0-9]{64}$/i;
const CHAT = /^wechat:(?:private|group):[1-9]\d{0,15}$/;
const ISO = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$/;
const STATES = new Set(['current', 'superseded', 'archived', 'deleted', 'forgotten', 'revoked', 'expired', 'invalidated']);
const SOURCE_STATES = new Set(['current', 'deleted', 'revoked', 'expired', 'invalidated']);
const DIAG_STAGES = new Set(['store', 'lexical', 'dense', 'rerank', 'validation', 'pipeline', 'service', 'association', 'planner', 'evidence', 'context', 'bridge']);
const DIAG_STATUSES = new Set(['completed', 'not_attempted', 'unknown', 'stale', 'failed', 'unavailable', 'disabled', 'empty', 'cache', 'reranked', 'busy_fallback', 'timeout_fallback', 'error_fallback', 'failed_fallback', 'unavailable_fallback', 'partial', 'rejected']);
const DIAG_EXECUTIONS = new Set(['completed', 'not_run', 'failed', 'unknown']);

function fail(message) { throw new Error('MemoryGraphOffline: ' + message); }
function object(value, where) {
  if (!value || typeof value !== 'object' || Array.isArray(value) || ![Object.prototype, null].includes(Object.getPrototypeOf(value))) fail(where + ' must be a plain object');
  for (const key of Reflect.ownKeys(value)) {
    if (typeof key !== 'string' || ['__proto__', 'constructor', 'prototype'].includes(key) || !Object.hasOwn(Object.getOwnPropertyDescriptor(value, key), 'value')) fail(where + ' contains an unsafe field');
  }
  return value;
}
function fields(value, names, where) {
  object(value, where);
  for (const key of Reflect.ownKeys(value)) if (!names.includes(key)) fail(where + ' has unsupported field ' + key);
}
function text(value, where, max = 2048) {
  if (typeof value !== 'string' || value.length > max || /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/u.test(value)) fail(where + ' must be bounded plain text');
  return value;
}
function id(value, where) {
  const out = text(value, where, 128);
  if (!out || out.trim() !== out || /\s/u.test(out)) fail(where + ' must be an identifier');
  return out;
}
function integer(value, where, min = 0) {
  if (!Number.isSafeInteger(value) || value < min) fail(where + ' must be a safe integer');
  return value;
}
function array(value, where, max = LIMITS.rows) {
  if (!Array.isArray(value) || value.length > max) fail(where + ' must be a bounded array');
  return value;
}
function ids(value, where) { return [...new Set(array(value ?? [], where).map(x => id(x, where)))]; }
function timestamp(value, where) {
  text(value, where, 48);
  const date = new Date(value.slice(0, 10) + 'T00:00:00Z');
  if (!ISO.test(value) || !Number.isFinite(Date.parse(value)) || !Number.isFinite(+date) || date.toISOString().slice(0, 10) !== value.slice(0, 10)) fail(where + ' must be an ISO timestamp');
  return value;
}
function unique(rows, key, where) {
  const result = new Map();
  for (const row of rows) { if (result.has(row[key])) fail('duplicate ' + where); result.set(row[key], row); }
  return result;
}
function binding(row, scenario, where) {
  if (id(row.scopeId, where + '.scopeId') !== scenario.scopeId) fail(where + ' crosses scenario scope');
  integer(row.scopeGeneration, where + '.scopeGeneration');
}
function byteLength(value) { return new TextEncoder().encode(value).length; }
// Count canonical JSON without invoking toJSON/getters; reject cycles and bound
// the direct object entry point before any combinatorial graph construction.
function inputBudget(value) {
  let bytes = 0;
  const parents = new Set();
  const add = count => { bytes += count; if (bytes > LIMITS.bytes) fail('input exceeds byte limit'); };
  function visit(item, depth) {
    if (depth > 64) fail('input nesting exceeds limit');
    if (item === null || typeof item === 'boolean' || typeof item === 'string' || typeof item === 'number' && Number.isFinite(item)) {
      add(byteLength(JSON.stringify(item))); return;
    }
    if (!item || typeof item !== 'object') fail('input must contain JSON data only');
    if (parents.has(item)) fail('input JSON cycle');
    parents.add(item);
    if (Array.isArray(item)) {
      add(2 + Math.max(0, item.length - 1));
      for (let index = 0; index < item.length; index++) {
        const descriptor = Object.getOwnPropertyDescriptor(item, String(index));
        if (!descriptor || !Object.hasOwn(descriptor, 'value')) fail('input array must contain plain JSON entries');
        visit(descriptor.value, depth + 1);
      }
    } else {
      object(item, 'input');
      const keys = Reflect.ownKeys(item);
      add(2 + Math.max(0, keys.length - 1));
      for (const key of keys) { add(byteLength(JSON.stringify(key)) + 1); visit(item[key], depth + 1); }
    }
    parents.delete(item);
  }
  visit(value, 0);
}
function boundedJSON(value) {
  const result = JSON.stringify(value);
  if (byteLength(result) > LIMITS.bytes) fail('output exceeds byte limit');
  return result;
}
function optionalCount(value) { return Number.isSafeInteger(value) && value >= 0 && value <= 1e9 ? value : null; }
function optionalFlag(value) { return typeof value === 'boolean' ? value : null; }

/** Project RecallDiagnostics v1 without inventing IDs, counts, timings or reasons. */
export function projectDiagnostics(raw) {
  if (raw === undefined || raw === null) return {summary: null, observations: [], steps: []};
  object(raw, 'diagnostics');
  if (raw.version !== 1) fail('unsupported diagnostics version');
  const source = array(raw.steps ?? [], 'diagnostics.steps', 4096);
  const observations = [];
  for (const item of source.slice(0, LIMITS.steps)) {
    object(item, 'diagnostic step');
    if (!DIAG_STAGES.has(item.stage) || !DIAG_STATUSES.has(item.status)) continue;
    observations.push({stage: item.stage, status: item.status,
      inputCount: optionalCount(item.inputCount), outputCount: optionalCount(item.outputCount), droppedCount: optionalCount(item.droppedCount),
      elapsedMs: typeof item.elapsedMs === 'number' && Number.isFinite(item.elapsedMs) && item.elapsedMs >= 0 && item.elapsedMs <= 1e9 ? item.elapsedMs : null,
      degraded: optionalFlag(item.degraded), validationRejected: optionalFlag(item.validationRejected), budgetExhausted: optionalFlag(item.budgetExhausted)});
  }
  return {summary: {version: 1, execution: DIAG_EXECUTIONS.has(raw.execution) ? raw.execution : 'unknown',
    noMatch: optionalFlag(raw.noMatch), degraded: optionalFlag(raw.degraded), validationRejected: optionalFlag(raw.validationRejected),
    budgetExhausted: optionalFlag(raw.budgetExhausted), traceTruncated: source.length > LIMITS.steps ? true : optionalFlag(raw.traceTruncated)},
    observations, steps: observations.map(x => ({name: x.stage + ':' + x.status, count: x.outputCount !== null && x.outputCount <= LIMITS.rows ? x.outputCount : null, elapsedMs: x.elapsedMs}))};
}

function normalizeScope(raw) {
  fields(raw, ['id', 'account', 'chat', 'subject', 'label', 'generation'], 'scope');
  const out = {id: id(raw.id, 'scope.id'), account: text(raw.account, 'scope.account', 64).toLowerCase(),
    chat: text(raw.chat, 'scope.chat', 64), subject: text(raw.subject, 'scope.subject', 64).toLowerCase(),
    label: text(raw.label, 'scope.label', 160), generation: integer(raw.generation, 'scope.generation')};
  if (!HEX64.test(out.account) || !HEX64.test(out.subject) || !CHAT.test(out.chat)) fail('invalid scope identity');
  return out;
}

function convertScenario(raw, scopes, snapshotAt) {
  fields(raw, ['id', 'label', 'state', 'scopeId', 'scopeGeneration', 'query', 'memories', 'sources', 'recall', 'consumption', 'diagnostics'], 'scenario');
  const scenario = {id: id(raw.id, 'scenario.id'), scopeId: id(raw.scopeId, 'scenario.scopeId'),
    scopeGeneration: integer(raw.scopeGeneration, 'scenario.scopeGeneration')};
  const scope = scopes.get(scenario.scopeId);
  if (!scope || scope.generation !== scenario.scopeGeneration) fail('scenario generation must match authoritative scope generation');
  const sources = unique(array(raw.sources ?? [], 'sources').map(row => {
    fields(row, ['id', 'scopeId', 'scopeGeneration', 'status', 'text'], 'source');
    binding(row, scenario, 'source');
    const out = {id: id(row.id, 'source.id'), scopeGeneration: row.scopeGeneration, status: row.status ?? 'current', text: row.text === undefined ? null : text(row.text, 'source.text', 12000)};
    if (!SOURCE_STATES.has(out.status)) fail('unsupported source status');
    if (out.status === 'current' && row.scopeGeneration === scope.generation && (out.text === null || !out.text.trim())) fail('current source needs a nonempty explicit synthetic excerpt');
    return out;
  }), 'id', 'source id');
  const memories = unique(array(raw.memories ?? [], 'memories').map(row => {
    fields(row, ['id', 'scopeId', 'scopeGeneration', 'version', 'status', 'content', 'sourceIds', 'derivedFrom', 'supersedes', 'topicKey'], 'memory');
    binding(row, scenario, 'memory');
    const out = {id: id(row.id, 'memory.id'), scopeGeneration: row.scopeGeneration, version: integer(row.version, 'memory.version', 1),
      status: row.status ?? 'current', content: row.content === undefined ? null : text(row.content, 'memory.content'),
      sourceIds: ids(row.sourceIds, 'memory.sourceIds'), derivedFrom: ids(row.derivedFrom, 'memory.derivedFrom'),
      supersedes: row.supersedes === undefined || row.supersedes === null ? null : id(row.supersedes, 'memory.supersedes'),
      topicKey: row.topicKey === undefined || row.topicKey === null ? null : text(row.topicKey, 'memory.topicKey', 64)};
    if (!STATES.has(out.status)) fail('unsupported memory status');
    return out;
  }), 'id', 'memory id');
  for (const memory of memories.values()) {
    if (memory.supersedes !== null && (!memories.has(memory.supersedes) || memory.supersedes === memory.id)) fail('correction target must be a distinct same-scope memory');
    if (memory.supersedes !== null && memory.scopeGeneration !== memories.get(memory.supersedes).scopeGeneration) fail('correction must not cross scope generations');
    if (memory.supersedes !== null && memory.version <= memories.get(memory.supersedes).version) fail('correction version must increase independently of scope generation');
    for (const parent of memory.derivedFrom) if (!memories.has(parent)) fail('dependency target must be a same-scope memory');
  }
  // Check both relation DAGs separately: correction does not imply dependency.
  function acyclic(parents, name) {
    const visiting = new Set(), visited = new Set();
    function visit(key) {
      if (visiting.has(key)) fail(name + ' cycle');
      if (visited.has(key)) return;
      visiting.add(key);
      for (const parent of parents(memories.get(key))) visit(parent);
      visiting.delete(key); visited.add(key);
    }
    for (const key of memories.keys()) visit(key);
  }
  acyclic(row => row.derivedFrom, 'dependency');
  acyclic(row => row.supersedes ? [row.supersedes] : [], 'correction');
  const corrected = new Set([...memories.values()].filter(x => x.scopeGeneration === scope.generation).map(x => x.supersedes).filter(Boolean));
  const blocks = new Map();
  function blocked(memory) {
    if (blocks.has(memory.id)) return blocks.get(memory.id);
    const reasons = [];
    if (memory.scopeGeneration !== scope.generation) reasons.push('stale_generation');
    if (!['current', 'superseded', 'archived'].includes(memory.status)) reasons.push(memory.status);
    for (const sid of memory.sourceIds) {
      const source = sources.get(sid);
      if (!source) reasons.push('missing_source');
      else if (source.scopeGeneration !== scope.generation || source.status !== 'current') reasons.push('source_unavailable');
    }
    for (const parentId of memory.derivedFrom) {
      const parent = memories.get(parentId);
      // A parent's own source-less candidate can remain inspectable, but it
      // cannot become evidence for a child merely because that child has a
      // separate source. Recursion carries this loss through the entire DAG.
      if (parent.sourceIds.length === 0 || blocked(parent).length) reasons.push('dependency_unavailable');
    }
    const result = [...new Set(reasons)]; blocks.set(memory.id, result); return result;
  }
  for (const memory of memories.values()) blocked(memory);
  // Only current, independently source-backed rows may be adopted/rendered/used.
  const active = mid => memories.has(mid) && blocks.get(mid).length === 0 && memories.get(mid).status === 'current' && !corrected.has(mid);
  const backed = mid => active(mid) && memories.get(mid).sourceIds.length > 0;
  const recall = raw.recall ?? {};
  fields(recall, ['scopeId', 'scopeGeneration', 'items', 'directIds', 'candidateIds', 'adoptedIds', 'renderedIds'], 'recall');
  if (raw.recall !== undefined) binding(recall, scenario, 'recall');
  const recallCurrent = raw.recall === undefined || recall.scopeGeneration === scope.generation;
  const observed = {}, stageObservations = {};
  for (const key of ['items', 'directIds', 'candidateIds', 'adoptedIds', 'renderedIds']) {
    observed[key] = ids(Object.hasOwn(recall, key) ? array(recall[key], 'recall.' + key) : [], 'recall.' + key);
    for (const mid of observed[key]) if (!memories.has(mid)) fail('recall IDs must reference same-scope memory rows');
  }
  const rejected = [];
  const stage = (key, predicate) => {
    const reasons = new Set();
    const accepted = observed[key].filter(mid => {
      const keep = recallCurrent && predicate(mid);
      if (!keep) {
        const reason = !recallCurrent ? 'stale_generation' : !active(mid) ? 'unavailable_memory' : !backed(mid) ? 'unbacked_memory' : 'missing_prior_stage';
        reasons.add(reason); rejected.push({stage: key, memoryId: mid, reason});
      }
      return keep;
    });
    const present = Object.hasOwn(recall, key);
    if (present && !recallCurrent) reasons.add('stale_generation');
    const status = !present ? 'unknown' : !recallCurrent || observed[key].length > 0 && accepted.length === 0 ? 'rejected'
      : accepted.length < observed[key].length ? 'partial' : 'observed';
    stageObservations[key] = {status, declaredCount: present ? observed[key].length : null,
      acceptedCount: present ? accepted.length : null, rejectedCount: present ? observed[key].length - accepted.length : null, reasons: [...reasons]};
    return accepted;
  };
  const items = stage('items', active);
  const direct = stage('directIds', active), candidate = stage('candidateIds', active);
  const adopted = stage('adoptedIds', mid => backed(mid) && candidate.includes(mid));
  const rendered = stage('renderedIds', mid => backed(mid) && (direct.includes(mid) || adopted.includes(mid)));
  const consumption = raw.consumption ?? [];
  const used = new Set(), finalEvidence = [], consumptionObservations = [];
  for (const item of array(consumption, 'consumption', 64)) {
    fields(item, ['scopeId', 'scopeGeneration', 'kind', 'observed', 'evidenceId', 'memoryIds', 'memoryVersions'], 'consumption');
    binding(item, scenario, 'consumption');
    if (!['final-consumption', 'context-render', 'unknown'].includes(item.kind)) fail('unsupported consumption kind');
    if (typeof item.observed !== 'boolean') fail('consumption.observed must be boolean');
    const evidenceId = item.evidenceId === undefined || item.evidenceId === null ? null : id(item.evidenceId, 'consumption.evidenceId');
    const hasIds = Object.hasOwn(item, 'memoryIds');
    const mids = ids(hasIds ? array(item.memoryIds, 'consumption.memoryIds') : [], 'consumption.memoryIds');
    for (const mid of mids) if (!memories.has(mid)) fail('consumption IDs must reference same-scope memory rows');
    const versions = item.memoryVersions ?? {};
    object(versions, 'consumption.memoryVersions');
    for (const mid of Reflect.ownKeys(versions)) {
      if (!mids.includes(mid)) fail('consumption version must reference a declared memory');
      integer(versions[mid], 'consumption.memoryVersion', 1);
    }
    const reasons = [];
    if (item.kind !== 'final-consumption') reasons.push('not_final_consumption');
    if (!item.observed) reasons.push('not_observed');
    if (evidenceId === null) reasons.push('missing_evidence_id');
    if (item.scopeGeneration !== scope.generation) reasons.push('stale_generation');
    if (!hasIds) reasons.push('missing_memory_ids');
    const valid = reasons.length === 0, accepted = [];
    for (const mid of mids) {
      const matchingVersion = versions[mid] === memories.get(mid).version;
      if (valid && matchingVersion && rendered.includes(mid)) { used.add(mid); accepted.push(mid); }
      else {
        const reason = !valid ? 'missing_current_final_evidence' : !matchingVersion ? 'missing_matching_memory_version' : 'not_rendered';
        reasons.push(reason); rejected.push({stage: 'used', memoryId: mid, reason});
      }
    }
    const status = item.kind !== 'final-consumption' || !item.observed ? 'unknown'
      : !valid || mids.length > 0 && accepted.length === 0 ? 'rejected' : accepted.length < mids.length ? 'partial' : 'observed';
    consumptionObservations.push({kind: item.kind, evidenceId, declaredObserved: item.observed, status,
      declaredCount: hasIds ? mids.length : null, acceptedCount: status === 'unknown' ? null : accepted.length,
      rejectedCount: status === 'unknown' ? null : mids.length - accepted.length, reasons: [...new Set(reasons)]});
    if (accepted.length || valid && mids.length === 0) finalEvidence.push({evidenceId, memoryIds: accepted,
      memoryVersions: Object.fromEntries(accepted.map(mid => [mid, versions[mid]]))});
  }
  const finalObservations = consumptionObservations.filter(x => x.kind === 'final-consumption');
  const hasValidObservation = finalObservations.some(x => ['observed', 'partial'].includes(x.status));
  const usedStatus = hasValidObservation ? finalObservations.every(x => x.status === 'observed') ? 'observed' : 'partial'
    : finalObservations.some(x => x.status === 'rejected') ? 'rejected' : 'unknown';
  stageObservations.usedIds = {status: usedStatus,
    declaredCount: finalObservations.length && finalObservations.every(x => x.declaredCount !== null) ? finalObservations.reduce((sum, x) => sum + x.declaredCount, 0) : null,
    acceptedCount: usedStatus === 'unknown' ? null : used.size,
    rejectedCount: usedStatus === 'unknown' ? null : finalObservations.reduce((sum, x) => sum + (x.rejectedCount ?? 0), 0),
    reasons: [...new Set(finalObservations.flatMap(x => x.reasons))]};
  const diagnostics = projectDiagnostics(raw.diagnostics);
  const nodes = [], edges = [], topics = new Map();
  const nid = mid => 'memory:' + mid, sid = source => 'source:' + source;
  const addNode = node => { if (nodes.length >= LIMITS.rows) fail('graph exceeds node limit'); nodes.push(node); };
  const addEdge = (from, to, type, label, evidenceIds = []) => {
    if (edges.length >= LIMITS.edges) fail('graph exceeds edge limit');
    edges.push({id: 'edge:' + scenario.id + ':' + edges.length, scopeId: scope.id, from, to, type, label, evidenceIds, accepted: true});
  };
  const query = text(raw.query ?? '', 'scenario.query');
  const queryNodeId = query ? 'query:' + scenario.id : null;
  if (!queryNodeId && (direct.length || rendered.length)) fail('retrieval/rendered graph requires explicit query text');
  if (queryNodeId) addNode({id: queryNodeId, scopeId: scope.id, type: 'query', label: query.slice(0, 512), content: query});
  for (const source of sources.values()) {
    const unavailable = source.scopeGeneration !== scope.generation || source.status !== 'current';
    addNode(unavailable ? {id: 'tombstone:' + sid(source.id), scopeId: scope.id, type: 'tombstone', sourceId: source.id,
      label: 'Unavailable synthetic source', status: source.status === 'current' ? 'inactive' : source.status, generation: source.scopeGeneration}
      : {id: sid(source.id), scopeId: scope.id, type: 'source', label: 'Synthetic source excerpt', sourceId: source.id, sourceText: source.text,
        sourceStart: 0, sourceLength: Array.from(source.text).length, truncated: false});
  }
  const memoryMeta = [];
  for (const memory of memories.values()) {
    const reasons = blocks.get(memory.id), unavailable = reasons.length > 0;
    const status = corrected.has(memory.id) ? 'superseded' : memory.status;
    if (memory.content === null && !unavailable) fail('available memory requires synthetic content');
    addNode(unavailable ? {id: nid(memory.id), scopeId: scope.id, type: 'tombstone', memoryId: memory.id,
      label: 'Unavailable synthetic memory', status: 'inactive', generation: memory.scopeGeneration}
      : {id: nid(memory.id), scopeId: scope.id, type: 'memory', memoryId: memory.id,
        label: memory.content.slice(0, 512), content: memory.content, status, topicKey: memory.topicKey, hasEvidence: memory.sourceIds.length > 0,
        supersedes: memory.supersedes});
    if (!unavailable) {
      for (const source of memory.sourceIds) addEdge(nid(memory.id), sid(source), 'supports', 'source evidence', [sid(source)]);
      if (memory.topicKey) {
        if (!topics.has(memory.topicKey)) topics.set(memory.topicKey, 'topic:' + scenario.id + ':' + topics.size);
        const topic = topics.get(memory.topicKey);
        if (!nodes.some(node => node.id === topic)) addNode({id: topic, scopeId: scope.id, type: 'topic', label: memory.topicKey, topicKey: memory.topicKey});
        addEdge(nid(memory.id), topic, 'topic_member', 'topic');
      }
    }
    // Relations preserve identity even when the target is a redacted tombstone.
    if (memory.supersedes) addEdge(nid(memory.id), nid(memory.supersedes), 'supersedes', 'corrects prior record');
    memoryMeta.push({memoryId: memory.id, memoryVersion: memory.version, scopeGeneration: memory.scopeGeneration,
      supersedes: memory.supersedes, derivedFrom: memory.derivedFrom.slice(), sourceIds: memory.sourceIds.slice(),
      available: !unavailable, eligible: backed(memory.id), invalidationReasons: reasons.slice()});
  }
  if (queryNodeId) {
    for (const mid of direct) addEdge(queryNodeId, nid(mid), 'retrieval', 'observed direct retrieval');
    for (const mid of rendered) addEdge(queryNodeId, nid(mid), 'injected', 'rendered into context; consumption unknown');
  }
  if (nodes.length > LIMITS.rows || edges.length > LIMITS.edges) fail('graph exceeds node/edge limits');
  return {graph: {id: scenario.id, label: text(raw.label ?? scenario.id, 'scenario.label', 160), state: text(raw.state ?? 'offline', 'scenario.state', 48),
    scopeId: scope.id, snapshotAt, query, notes: ['Synthetic offline conversion. Injected means rendered context; it does not prove final consumption.'], nodes, edges,
    trace: {queryNodeId, retrievedIds: direct.map(nid), rawAssociationIds: candidate.map(nid), adoptedIds: adopted.map(nid), injectedIds: rendered.map(nid), steps: diagnostics.steps}},
    meta: {scenarioId: scenario.id, scopeId: scope.id, scopeGeneration: scope.generation, memories: memoryMeta,
      stages: {directIds: direct, candidateIds: candidate, adoptedIds: adopted, renderedIds: rendered, usedIds: [...used],
        unclassifiedItemIds: items.filter(mid => !observed.directIds.includes(mid) && !observed.candidateIds.includes(mid))},
      stageObservations, consumptionObservations, finalConsumptionEvidence: finalEvidence, rejected,
      diagnostics: {summary: diagnostics.summary, observations: diagnostics.observations}}};
}

export function convertSyntheticSnapshot(snapshot) {
  fields(snapshot, ['snapshotVersion', 'synthetic', 'snapshotAt', 'scopes', 'scenarios'], 'snapshot');
  if (snapshot.snapshotVersion !== 1 || snapshot.synthetic !== true) fail('only synthetic snapshotVersion 1 is supported');
  inputBudget(snapshot);
  const snapshotAt = timestamp(snapshot.snapshotAt, 'snapshotAt');
  const scopes = array(snapshot.scopes, 'scopes', LIMITS.scopes).map(normalizeScope);
  const scopeMap = unique(scopes, 'id', 'scope id');
  const triples = new Set();
  for (const scope of scopes) {
    const triple = JSON.stringify([scope.account, scope.chat, scope.subject]);
    if (triples.has(triple)) fail('duplicate scope identity');
    triples.add(triple);
  }
  const scenarios = array(snapshot.scenarios, 'scenarios', LIMITS.scenarios).map(x => convertScenario(x, scopeMap, snapshotAt));
  unique(scenarios.map(x => x.graph), 'id', 'scenario id');
  const output = {format: OFFLINE_FORMAT, version: OFFLINE_VERSION, synthetic: true,
    graph: {schemaVersion: 1, synthetic: true, snapshotAt, scopes: scopes.map(({generation, ...scope}) => scope), scenarios: scenarios.map(x => x.graph)},
    meta: {scopeGenerations: scopes.map(x => ({scopeId: x.id, generation: x.generation})), scenarios: scenarios.map(x => x.meta)}};
  boundedJSON(output);
  return output;
}

/** JSON entry point has a byte cap before parsing and cannot read external data. */
export function parseSyntheticSnapshot(json) {
  if (typeof json !== 'string' || byteLength(json) > LIMITS.bytes) fail('input must be bounded JSON text');
  let parsed;
  try { parsed = JSON.parse(json); } catch { fail('invalid JSON'); }
  return convertSyntheticSnapshot(parsed);
}

/** Plain v1 JSON for the existing file picker; metadata remains in the envelope. */
export function serializeGraphV1(snapshot) { return boundedJSON(convertSyntheticSnapshot(snapshot).graph); }
