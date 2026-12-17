(function (root) {
  'use strict';

  const MAX_BYTES = 2 * 1024 * 1024;
  const MAX_SCOPES = 64;
  const MAX_SCENARIOS = 128;
  const MAX_NODES = 2000;
  const MAX_EDGES = 4000;
  const MAX_NOTES = 24;
  const MAX_TEXT = 12000;
  const HEX64 = /^[a-f0-9]{64}$/i;
  const ISO = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$/;
  const CHAT = /^wechat:(?:private|group):[1-9]\d{0,15}$/;
  const NODE_TYPES = new Set(['query', 'memory', 'source', 'topic', 'tombstone', 'growth', 'channel']);
  const EDGE_TYPES = new Set(['supports', 'topic_member', 'supersedes', 'association_raw', 'association_adopted', 'retrieval', 'injected', 'derived_from', 'channel_member']);
  const NODE_FIELDS = new Set(['id','scopeId','type','label','recordType','status','content','topicKey','memoryId','sourceId','hasEvidence','confidence','observedAt','createdAt','updatedAt','eventStart','eventEnd','supersedes','supersededBy','sourceStart','sourceLength','truncated','sourceText','tombstoneAt','generation','sourceRole','channel']);
  const EDGE_FIELDS = new Set(['id','scopeId','from','to','type','label','basis','evidenceIds','accepted']);
  const SCOPE_FIELDS = new Set(['id','account','chat','subject','label']);
  const SCENARIO_FIELDS = new Set(['id','label','state','scopeId','snapshotAt','query','notes','nodes','edges','trace']);
  const TRACE_FIELDS = new Set(['queryNodeId','retrievedIds','rawAssociationIds','adoptedIds','injectedIds','steps']);
  const STEP_FIELDS = new Set(['name','count','elapsedMs']);
  const TOP_FIELDS = new Set(['schemaVersion','synthetic','snapshotAt','scopes','scenarios']);
  const NODE_NULLABLE = ['recordType','status','content','topicKey','memoryId','sourceId','hasEvidence','confidence','observedAt','createdAt','updatedAt','eventStart','eventEnd','supersedes','supersededBy','sourceStart','sourceLength','truncated','sourceText','tombstoneAt','generation','sourceRole','channel'];

  function fail(message) { throw new Error('MemoryGraphModel: ' + message); }
  function isPlain(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
    const proto = Object.getPrototypeOf(value);
    return proto === null || (Object.prototype.toString.call(value) === '[object Object]' &&
      Object.getPrototypeOf(proto) === null && Object.prototype.hasOwnProperty.call(proto, 'constructor') &&
      typeof proto.constructor === 'function' && proto.constructor.name === 'Object');
  }
  function fields(value, allowed, where) {
    if (!isPlain(value)) fail(where + ' must be a plain object');
    for (const key of Reflect.ownKeys(value)) {
      if (typeof key !== 'string') fail(where + ' has an unsupported field');
      if (!allowed.has(key) || key === '__proto__' || key === 'constructor' || key === 'prototype') fail(where + ' has an unsupported field');
    }
  }
  function text(value, where, max, nullable) {
    if (value === undefined || value === null) {
      if (nullable) return null;
      fail(where + ' is required');
    }
    if (typeof value !== 'string' || value.length > max || /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/u.test(value)) fail(where + ' must be bounded plain text');
    return value;
  }
  function iso(value, where, nullable) {
    if (value === undefined || value === null || value === '') {
      if (nullable) return null;
      fail(where + ' is required');
    }
    if (typeof value !== 'string' || !ISO.test(value) || Number.isNaN(Date.parse(value)) || !validDate(value.slice(0, 10))) fail(where + ' must be an ISO timestamp');
    return value;
  }
  function validDate(value) {
    if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
    const parsed = new Date(value + 'T00:00:00Z');
    return !Number.isNaN(parsed.valueOf()) && parsed.toISOString().slice(0, 10) === value;
  }
  function intOrNull(value, where, min, max) {
    if (value === undefined || value === null) return null;
    if (!Number.isSafeInteger(value) || value < min || value > max) fail(where + ' must be a bounded integer or null');
    return value;
  }
  function numberOrNull(value, where, min, max) {
    if (value === undefined || value === null) return null;
    if (typeof value !== 'number' || !Number.isFinite(value) || value < min || value > max) fail(where + ' must be a bounded number or null');
    return value;
  }
  function boolOrNull(value, where) {
    if (value === undefined || value === null) return null;
    if (typeof value !== 'boolean') fail(where + ' must be boolean or null');
    return value;
  }
  function id(value, where) {
    const out = text(value, where, 256, false);
    if (!out || out.trim() !== out || /\s/u.test(out)) fail(where + ' must be a non-empty identifier');
    return out;
  }
  function array(value, where, max) {
    if (!Array.isArray(value) || value.length > max) fail(where + ' must be a bounded array');
    return value;
  }
  function normalizeScope(raw, live) {
    fields(raw, SCOPE_FIELDS, 'scope');
    const out = {
      id: id(raw.id, 'scope.id'), account: text(raw.account, 'scope.account', live ? 256 : 64, false),
      chat: text(raw.chat, 'scope.chat', live ? 256 : 64, false), subject: text(raw.subject, 'scope.subject', live ? 256 : 64, false),
      label: text(raw.label, 'scope.label', 160, false)
    };
    if (!live) {
      out.account = out.account.toLowerCase(); out.subject = out.subject.toLowerCase();
      if (!HEX64.test(out.account) || !HEX64.test(out.subject) || !CHAT.test(out.chat)) fail('scope identity is invalid');
    } else if (!out.account || !out.chat || !out.subject) fail('scope identity is invalid');
    return out;
  }
  function normalizeNode(raw, scenarioScope) {
    fields(raw, NODE_FIELDS, 'node');
    const out = {
      id: id(raw.id, 'node.id'), scopeId: id(raw.scopeId, 'node.scopeId'),
      type: text(raw.type, 'node.type', 24, false), label: text(raw.label, 'node.label', 512, false)
    };
    if (!NODE_TYPES.has(out.type)) fail('node.type is unsupported');
    if (out.scopeId !== scenarioScope) fail('node scope differs from scenario scope');
    for (const key of NODE_NULLABLE) out[key] = raw[key] === undefined ? null : raw[key];
    out.recordType = out.recordType === null ? null : text(out.recordType, 'node.recordType', 64, false);
    out.status = out.status === null ? null : text(out.status, 'node.status', 48, false);
    for (const key of ['sourceRole', 'channel']) if (out[key] !== null) out[key] = text(out[key], 'node.' + key, 64, false);
    for (const key of ['content','topicKey','memoryId','sourceId','supersedes','supersededBy','sourceText']) if (out[key] !== null) out[key] = text(out[key], 'node.' + key, key === 'sourceText' ? MAX_TEXT : 2048, false);
    for (const key of ['observedAt','createdAt','updatedAt','tombstoneAt']) if (out[key] !== null) out[key] = iso(out[key], 'node.' + key, false);
    for (const key of ['eventStart','eventEnd']) if (out[key] !== null) {
      if (!validDate(out[key])) fail('node.' + key + ' must be an ISO date or null');
    }
    if (out.eventStart !== null && out.eventEnd !== null && out.eventStart > out.eventEnd) fail('node event interval is reversed');
    out.hasEvidence = boolOrNull(out.hasEvidence, 'node.hasEvidence');
    out.confidence = numberOrNull(out.confidence, 'node.confidence', 0, 1);
    out.sourceStart = intOrNull(out.sourceStart, 'node.sourceStart', 0, 1e9);
    out.sourceLength = intOrNull(out.sourceLength, 'node.sourceLength', 0, 1e9);
    out.truncated = boolOrNull(out.truncated, 'node.truncated');
    out.generation = intOrNull(out.generation, 'node.generation', 0, Number.MAX_SAFE_INTEGER);
    if (out.sourceText !== null && out.sourceStart !== null && out.sourceLength !== null && out.sourceStart + Array.from(out.sourceText).length > out.sourceLength) fail('node source range exceeds source length');
    if (out.type === 'tombstone' && (out.content !== null || out.sourceText !== null)) fail('tombstone must not contain original text');
    if (out.type === 'memory' && out.memoryId !== null && out.id !== 'memory:' + out.memoryId) fail('memory node id must identify its actual memory');
    if (out.type === 'source' && out.sourceId !== null && out.id !== 'source:' + out.sourceId) fail('source node id must identify its actual source');
    if (out.type === 'tombstone' && out.memoryId !== null && out.id !== 'memory:' + out.memoryId) fail('tombstone id must preserve the memory identity');
    return out;
  }
  function normalizeEdge(raw, scenarioScope, nodesById) {
    fields(raw, EDGE_FIELDS, 'edge');
    const out = {
      id: id(raw.id, 'edge.id'), scopeId: id(raw.scopeId, 'edge.scopeId'), from: id(raw.from, 'edge.from'),
      to: id(raw.to, 'edge.to'), type: text(raw.type, 'edge.type', 32, false), label: text(raw.label, 'edge.label', 256, false),
      basis: raw.basis === undefined ? null : raw.basis, evidenceIds: raw.evidenceIds === undefined ? [] : array(raw.evidenceIds, 'edge.evidenceIds', 32),
      accepted: raw.accepted === undefined ? null : raw.accepted
    };
    if (!EDGE_TYPES.has(out.type)) fail('edge.type is unsupported');
    if (out.scopeId !== scenarioScope) fail('edge scope differs from scenario scope');
    const from = nodesById.get(out.from), to = nodesById.get(out.to);
    if (!from || !to || from.scopeId !== out.scopeId || to.scopeId !== out.scopeId) fail('edge endpoint is missing or cross-scope');
    if (out.basis !== null) out.basis = text(out.basis, 'edge.basis', 48, false);
    if (out.accepted !== null && typeof out.accepted !== 'boolean') fail('edge.accepted must be boolean or null');
    out.evidenceIds = out.evidenceIds.map((value, index) => {
      const evidenceId = id(value, 'edge.evidenceIds[' + index + ']');
      const evidence = nodesById.get(evidenceId);
      if (!evidence || evidence.scopeId !== out.scopeId || evidence.type !== 'source') fail('edge evidence must reference a same-scope source node');
      return evidenceId;
    });
    return out;
  }
  function normalizeTrace(raw, scenarioScope, nodesById) {
    fields(raw, TRACE_FIELDS, 'trace');
    const queryNodeId = raw.queryNodeId === undefined || raw.queryNodeId === null ? null : id(raw.queryNodeId, 'trace.queryNodeId');
    if (queryNodeId !== null && nodesById.get(queryNodeId)?.type !== 'query') fail('trace queryNodeId must reference a query node');
    const ids = {};
    for (const key of ['retrievedIds','rawAssociationIds','adoptedIds','injectedIds']) {
      ids[key] = array(raw[key] === undefined ? [] : raw[key], 'trace.' + key, MAX_NODES).map((value, index) => {
        const nodeId = id(value, 'trace.' + key + '[' + index + ']');
        const node = nodesById.get(nodeId);
        if (!node || node.scopeId !== scenarioScope || node.type !== 'memory') fail('trace IDs must reference real same-scope memory nodes');
        return nodeId;
      });
      ids[key] = Array.from(new Set(ids[key]));
    }
    const steps = array(raw.steps === undefined ? [] : raw.steps, 'trace.steps', 64).map((step, index) => {
      fields(step, STEP_FIELDS, 'trace.steps[' + index + ']');
      return {name: text(step.name, 'trace step name', 80, false), count: intOrNull(step.count, 'trace step count', 0, MAX_NODES), elapsedMs: numberOrNull(step.elapsedMs, 'trace step elapsedMs', 0, 1e9)};
    });
    return {queryNodeId, ...ids, steps};
  }
  function normalizeScenario(raw, scopeIds) {
    fields(raw, SCENARIO_FIELDS, 'scenario');
    const scenario = {
      id: id(raw.id, 'scenario.id'), label: text(raw.label, 'scenario.label', 160, false),
      state: text(raw.state, 'scenario.state', 48, false), scopeId: id(raw.scopeId, 'scenario.scopeId'),
      snapshotAt: iso(raw.snapshotAt, 'scenario.snapshotAt', false), query: text(raw.query, 'scenario.query', 2048, false),
      notes: array(raw.notes, 'scenario.notes', MAX_NOTES).map((note, index) => text(note, 'scenario.notes[' + index + ']', 512, false))
    };
    if (!scopeIds.has(scenario.scopeId)) fail('scenario references unknown scope');
    const rawNodes = array(raw.nodes, 'scenario.nodes', MAX_NODES);
    const nodeIds = new Set();
    const nodes = rawNodes.map(node => {
      const normalized = normalizeNode(node, scenario.scopeId);
      if (nodeIds.has(normalized.id)) fail('duplicate node id in scenario');
      nodeIds.add(normalized.id);
      return normalized;
    });
    const nodesById = new Map(nodes.map(node => [node.id, node]));
    const rawEdges = array(raw.edges, 'scenario.edges', MAX_EDGES);
    const edgeIds = new Set();
    const edges = rawEdges.map(edge => {
      const normalized = normalizeEdge(edge, scenario.scopeId, nodesById);
      if (edgeIds.has(normalized.id)) fail('duplicate edge id in scenario');
      edgeIds.add(normalized.id);
      return normalized;
    });
    scenario.nodes = nodes;
    scenario.edges = edges;
    scenario.trace = normalizeTrace(raw.trace, scenario.scopeId, nodesById);
    return scenario;
  }
  function normalize(payload) {
    fields(payload, TOP_FIELDS, 'payload');
    const live = payload.schemaVersion === 2 && payload.synthetic === false;
    if (!live && (payload.schemaVersion !== 1 || payload.synthetic !== true)) fail('unsupported schema or non-synthetic payload');
    const snapshotAt = iso(payload.snapshotAt, 'snapshotAt', false);
    const rawScopes = array(payload.scopes, 'scopes', MAX_SCOPES);
    const scopes = rawScopes.map(scope => normalizeScope(scope, live));
    const scopeIds = new Set();
    const scopeTriples = new Set();
    for (const scope of scopes) {
      if (scopeIds.has(scope.id)) fail('duplicate scope id');
      const triple = scope.account + '\u001f' + scope.chat + '\u001f' + scope.subject;
      if (scopeTriples.has(triple)) fail('duplicate scope identity');
      scopeIds.add(scope.id); scopeTriples.add(triple);
    }
    const rawScenarios = array(payload.scenarios, 'scenarios', MAX_SCENARIOS);
    const scenarioIds = new Set();
    const scenarios = rawScenarios.map(raw => {
      const scenario = normalizeScenario(raw, scopeIds);
      if (scenarioIds.has(scenario.id)) fail('duplicate scenario id');
      scenarioIds.add(scenario.id);
      return scenario;
    });
    return {schemaVersion: live ? 2 : 1, synthetic: !live, snapshotAt, scopes, scenarios};
  }
  function utf8Length(value) {
    let bytes = 0;
    for (let i = 0; i < value.length; i++) {
      const code = value.charCodeAt(i);
      if (code < 0x80) bytes++;
      else if (code < 0x800) bytes += 2;
      else if (code >= 0xd800 && code <= 0xdbff && i + 1 < value.length && value.charCodeAt(i + 1) >= 0xdc00 && value.charCodeAt(i + 1) <= 0xdfff) { bytes += 4; i++; }
      else bytes += 3;
      if (bytes > MAX_BYTES) return bytes;
    }
    return bytes;
  }
  function parse(raw) {
    if (typeof raw !== 'string') fail('input must be JSON text');
    if (utf8Length(raw) > MAX_BYTES) fail('JSON exceeds byte limit');
    let parsed;
    try { parsed = JSON.parse(raw); } catch (_) { fail('invalid JSON'); }
    return normalize(parsed);
  }
  function scopes(model) { return model.scopes.map(scope => ({...scope})); }
  function scenarios(model, scopeId) {
    if (!model.scopes.some(scope => scope.id === scopeId)) return [];
    return model.scenarios.filter(scenario => scenario.scopeId === scopeId).map(scenario => ({...scenario, nodes: scenario.nodes.slice(), edges: scenario.edges.slice()}));
  }
  function isRetired(node) {
    if (node.type === 'growth' || node.type === 'channel') return false;
    return node.type === 'tombstone' || ['superseded','archived','deleted','forgotten','retired','corrected','historical','revoked','inactive','retracted'].includes(String(node.status || '').toLowerCase());
  }
  function view(model, options) {
    options = options || {};
    const scope = model.scopes.find(item => item.id === options.scopeId);
    if (!scope) return {scope: null, scenario: null, nodes: [], edges: [], list: [], selectedNode: null, trace: {queryNodeId: null, retrievedIds: [], rawAssociationIds: [], adoptedIds: [], injectedIds: [], steps: []}, topics: [], stats: {nodes: 0, edges: 0, candidates: 0, injected: 0}, rejected: 0};
    const scenario = model.scenarios.find(item => item.scopeId === scope.id && item.id === options.scenarioId);
    if (!scenario) return {scope: {...scope}, scenario: null, nodes: [], edges: [], list: [], selectedNode: null, trace: {queryNodeId: null, retrievedIds: [], rawAssociationIds: [], adoptedIds: [], injectedIds: [], steps: []}, topics: [], stats: {nodes: 0, edges: 0, candidates: 0, injected: 0}, rejected: 0};
    const allowed = new Map(scenario.nodes.filter(node => node.scopeId === scope.id && (options.showRetired === true || !isRetired(node))).map(node => [node.id, node]));
    const allEdges = scenario.edges.filter(edge => edge.scopeId === scope.id && allowed.has(edge.from) && allowed.has(edge.to));
    const traceIds = ['retrievedIds','rawAssociationIds','adoptedIds','injectedIds'];
    const trace = {queryNodeId: allowed.has(scenario.trace.queryNodeId) ? scenario.trace.queryNodeId : null, steps: scenario.trace.steps.map(step => ({...step}))};
    let rejected = 0;
    for (const key of traceIds) {
      trace[key] = scenario.trace[key].filter(nodeId => {
        const keep = allowed.has(nodeId) && allowed.get(nodeId).type === 'memory';
        if (!keep) rejected++;
        return keep;
      });
    }
    let seedIds = [];
    const selectedId = typeof options.seedId === 'string' && allowed.has(options.seedId) ? options.seedId : null;
    if (options.seedId && !selectedId) rejected++;
    if (selectedId) seedIds = [selectedId];
    else if (typeof options.topicKey === 'string' && options.topicKey) {
      seedIds = [...allowed.values()].filter(node => node.type === 'memory' && node.topicKey === options.topicKey || node.type === 'topic' && node.label === options.topicKey).map(node => node.id);
      if (!seedIds.length) rejected++;
    } else {
      const local = new Set([...(trace.queryNodeId ? [trace.queryNodeId] : []), ...trace.retrievedIds, ...trace.rawAssociationIds, ...trace.adoptedIds, ...trace.injectedIds]);
      const hasMemoryTrace = traceIds.some(key => trace[key].length > 0);
      seedIds = hasMemoryTrace ? [...local] : [...allowed.keys()];
    }
    const hops = options.hops === 2 ? 2 : 1;
    const visible = new Set(seedIds);
    if (seedIds.length) {
      const adjacency = new Map();
      for (const edge of allEdges) {
        if (!adjacency.has(edge.from)) adjacency.set(edge.from, []);
        if (!adjacency.has(edge.to)) adjacency.set(edge.to, []);
        adjacency.get(edge.from).push(edge.to); adjacency.get(edge.to).push(edge.from);
      }
      let frontier = [...seedIds];
      for (let depth = 0; depth < hops; depth++) {
        const next = [];
        for (const nodeId of frontier) for (const neighbour of adjacency.get(nodeId) || []) if (!visible.has(neighbour)) { visible.add(neighbour); next.push(neighbour); }
        frontier = next;
      }
    }
    const nodes = [...visible].map(nodeId => allowed.get(nodeId)).filter(Boolean);
    const nodeIds = new Set(nodes.map(node => node.id));
    const edges = allEdges.filter(edge => nodeIds.has(edge.from) && nodeIds.has(edge.to));
    const list = nodes.slice();
    const selectedNode = selectedId ? allowed.get(selectedId) || null : null;
    const visibleMemoryIds = new Set(nodes.filter(node => node.type === 'memory').map(node => node.id));
    for (const key of traceIds) trace[key] = trace[key].filter(nodeId => visibleMemoryIds.has(nodeId));
    if (trace.queryNodeId && !nodeIds.has(trace.queryNodeId)) trace.queryNodeId = null;
    const topics = [...new Set([...allowed.values()].map(node => node.type === 'memory' ? node.topicKey : node.type === 'topic' ? node.label : null).filter(Boolean))].sort();
    return {scope: {...scope}, scenario: {id: scenario.id, label: scenario.label, state: scenario.state, snapshotAt: scenario.snapshotAt, query: scenario.query, notes: scenario.notes.slice()}, nodes, edges, list, selectedNode: selectedNode ? {...selectedNode} : null, trace,
      topics, stats: {nodes: nodes.length, edges: edges.length, candidates: trace.rawAssociationIds.length, injected: trace.injectedIds.length}, rejected};
  }
  function select(viewModel, nodeId) {
    if (!viewModel || !Array.isArray(viewModel.nodes) || typeof nodeId !== 'string') return null;
    const selected = viewModel.nodes.find(node => node.id === nodeId && node.scopeId === viewModel.scope?.id);
    return selected ? {...selected} : null;
  }

  // --- display geometry -----------------------------------------------------
  // Fixed focal length, camera distance and target compose a rigid transform:
  // rotating never changes distances between points, and zooming is a dolly of
  // the camera, not a rescale of an already projected image.
  function cameraSpace(point, camera) {
    const c = camera || {}, t = c.target || {x: 0, y: 0, z: 0};
    const az = Number.isFinite(c.azimuth) ? c.azimuth : -0.36;
    const po = Number.isFinite(c.polar) ? c.polar : -0.22;
    const tx = point.x - (t.x || 0), ty = point.y - (t.y || 0), tz = point.z - (t.z || 0);
    const ca = Math.cos(az), sa = Math.sin(az);
    const x1 = tx * ca - tz * sa, z1 = tx * sa + tz * ca;
    const cp = Math.cos(po), sp = Math.sin(po);
    return {x: x1, y: ty * cp - z1 * sp, z: ty * sp + z1 * cp};
  }
  function projectCamera(point, camera, width, height) {
    const c = camera || {};
    const focal = Number.isFinite(c.focal) ? c.focal : 720;
    const distance = Number.isFinite(c.distance) ? c.distance : 720;
    const depth = Math.max(1, distance + point.z), scale = focal / depth;
    return {x: (width || 0) / 2 + point.x * scale + (c.panX || 0),
      y: (height || 0) / 2 + point.y * scale + (c.panY || 0), scale, depth};
  }
  function edgeOffsets(edges) {
    const groups = new Map(), out = new Map();
    for (const edge of edges || []) {
      const key = edge.from < edge.to ? edge.from + '\u0000' + edge.to : edge.to + '\u0000' + edge.from;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(edge);
    }
    for (const group of groups.values()) {
      const n = group.length;
      group.forEach((edge, index) => out.set(edge.id, n === 1 ? 0 : (index - (n - 1) / 2) * 5));
    }
    return out;
  }
  function rolesForNode(viewModel, nodeId) {
    const trace = (viewModel && viewModel.trace) || {}, roles = [];
    if (trace.queryNodeId === nodeId) roles.push('query');
    for (const [key, role] of [['retrievedIds', 'retrieved'], ['rawAssociationIds', 'association_raw'],
      ['adoptedIds', 'adopted'], ['injectedIds', 'injected']]) {
      if (Array.isArray(trace[key]) && trace[key].includes(nodeId)) roles.push(role);
    }
    return roles;
  }
  function truncateLabel(value, max) {
    const chars = Array.from(String(value == null ? '' : value).replace(/\s+/gu, ' ').trim());
    const limit = Math.max(1, Math.floor(Number.isFinite(max) ? max : 34));
    return chars.length > limit ? chars.slice(0, limit - 1).join('') + '\u2026' : chars.join('');
  }
  function pickCandidates(projected, x, y, slack) {
    const out = [];
    for (const item of projected || []) {
      if (!item || !item.node) continue;
      const reach = (item.radius || 0) + (Number.isFinite(slack) ? slack : 0);
      const distance = Math.hypot(item.x - x, item.y - y);
      if (distance <= reach) out.push({node: item.node, x: item.x, y: item.y, depth: item.depth, distance});
    }
    out.sort((a, b) => (a.depth - b.depth) || (a.distance - b.distance));
    return out;
  }
  function layout(nodes, edges) {
    const positions = new Map(), byId = new Map();
    for (const n of nodes) byId.set(n.id, n);
    const topics = [...new Set(nodes.map(n => n.topicKey).filter(Boolean))].sort();
    const topicIndex = new Map(topics.map((t, i) => [t, i]));
    const centerFor = topic => {
      const i = topicIndex.get(topic) ?? 0, count = Math.max(1, topics.length);
      const angle = -Math.PI / 2 + i * Math.PI * 2 / count;
      const radius = count === 1 ? 0 : Math.min(160, 65 + count * 10);
      return {x: Math.cos(angle) * radius, y: Math.sin(angle) * radius * 0.56, z: 0};
    };
    nodes.filter(n => n.type === 'topic').forEach((n, i) => positions.set(n.id, centerFor(n.topicKey || topics[i] || '')));
    const byTopic = new Map();
    for (const n of nodes) if (n.type === 'memory') {
      const key = n.topicKey || '';
      if (!byTopic.has(key)) byTopic.set(key, []);
      byTopic.get(key).push(n);
    }
    for (const [topic, items] of byTopic) {
      const c = centerFor(topic);
      items.forEach((n, i) => {
        const a = -Math.PI / 2 + i * 2 * Math.PI / Math.max(items.length, 1);
        const r = items.length === 1 ? 18 : 52 + Math.min(items.length, 7) * 3;
        positions.set(n.id, {x: c.x + Math.cos(a) * r, y: c.y + Math.sin(a) * r * 0.7, z: ((i % 3) - 1) * 28});
      });
    }
    const sourceParent = new Map(), sourceOrder = new Map();
    for (const e of edges || []) if (e.type === 'supports') {
      const from = byId.get(e.from), to = byId.get(e.to);
      const source = from?.type === 'source' ? from : to?.type === 'source' ? to : null;
      const memory = from?.type === 'memory' ? from : to?.type === 'memory' ? to : null;
      if (source && memory && !sourceParent.has(source.id)) {
        sourceParent.set(source.id, memory.id);
        sourceOrder.set(source.id, sourceOrder.size);
      }
    }
    nodes.forEach((n, i) => {
      if (positions.has(n.id)) return;
      if (n.type === 'query') { positions.set(n.id, {x: 0, y: 0, z: -105}); return; }
      if (n.type === 'source') {
        const parent = positions.get(sourceParent.get(n.id));
        const j = sourceOrder.get(n.id) ?? 0;
        positions.set(n.id, parent
          ? {x: parent.x + ((j % 3) - 1) * 35, y: parent.y + 45, z: parent.z + 76}
          : {x: -90 + (i % 6) * 36, y: 100, z: 55 + (i % 3) * 22});
        return;
      }
      if (n.type === 'tombstone') { positions.set(n.id, {x: -120 + (i % 5) * 52, y: 130, z: 25}); return; }
      positions.set(n.id, {x: -150 + (i % 6) * 60, y: -120 + Math.floor(i / 6) * 52, z: (i % 4) * 20});
    });
    return positions;
  }

  function planLabels(entries, options) {
    const opts = options || {}, gap = Number.isFinite(opts.gap) ? opts.gap : 2;
    const keepPriority = Number.isFinite(opts.keepPriority) ? opts.keepPriority : 160;
    const cell = 64, grid = new Map(), kept = new Set();
    const ordered = (entries || []).slice().sort((a, b) =>
      ((b.priority || 0) - (a.priority || 0)) || ((b.scale || 0) - (a.scale || 0)) ||
      String(a.id).localeCompare(String(b.id)));
    const cellsFor = box => [Math.floor(box.left / cell) - 1, Math.floor(box.right / cell) + 1,
      Math.floor(box.top / cell) - 1, Math.floor(box.bottom / cell) + 1];
    for (const entry of ordered) {
      if (!entry || typeof entry.id !== 'string') continue;
      const width = Number.isFinite(entry.width) ? entry.width : 0;
      const height = Number.isFinite(entry.height) ? entry.height : 12;
      const box = {left: entry.x, top: entry.y - height / 2, right: entry.x + width, bottom: entry.y + height / 2};
      const [x0, x1, y0, y1] = cellsFor(box);
      let collides = false;
      for (let x = x0; x <= x1 && !collides; x++) for (let y = y0; y <= y1 && !collides; y++) {
        const bucket = grid.get(x + ':' + y);
        if (!bucket) continue;
        for (const other of bucket) {
          if (box.left < other.right + gap && box.right > other.left - gap &&
            box.top < other.bottom + gap && box.bottom > other.top - gap) { collides = true; break; }
        }
      }
      if (collides && (entry.priority || 0) < keepPriority) continue;
      for (let x = x0; x <= x1; x++) for (let y = y0; y <= y1; y++) {
        const key = x + ':' + y;
        if (!grid.has(key)) grid.set(key, []);
        grid.get(key).push(box);
      }
      kept.add(entry.id);
    }
    return kept;
  }

  root.MemoryGraphModel = Object.freeze({parse, normalize, scopes, scenarios, view, select,
    cameraSpace, projectCamera, edgeOffsets, rolesForNode, truncateLabel, pickCandidates, layout, planLabels,
    limits: Object.freeze({MAX_BYTES, MAX_SCOPES, MAX_SCENARIOS, MAX_NODES, MAX_EDGES})});
})(typeof globalThis !== 'undefined' ? globalThis : this);
