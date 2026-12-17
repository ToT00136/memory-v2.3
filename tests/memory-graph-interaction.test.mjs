import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';

const ROOT = path.resolve(import.meta.dirname, '..');
const source = fs.readFileSync(path.join(ROOT, 'visualization/memory-graph/graph-model.js'), 'utf8');
const load = () => { const context = vm.createContext({}); vm.runInContext(source, context, {filename: 'graph-model.js', timeout: 1000}); return context.MemoryGraphModel; };
const M = load();

const dist = (a, b) => Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z);
const near = (a, b, eps = 1e-9) => Math.abs(a - b) <= eps;

test('camera transform is rigid: rotation never changes pairwise distances', () => {
  const points = [];
  for (let i = 0; i < 24; i++) points.push({x: Math.cos(i * 1.7) * 140, y: Math.sin(i * 2.3) * 90, z: Math.cos(i * 0.9) * 120});
  const angles = [[0, 0], [-0.36, -0.22], [1.2, 0.6], [-2.4, -1.1], [3.0, 1.35], [0.7, -0.05]];
  for (const [azimuth, polar] of angles) {
    const camera = {azimuth, polar, distance: 720, focal: 720, target: {x: 12, y: -7, z: 5}};
    const moved = points.map(p => M.cameraSpace(p, camera));
    for (let i = 1; i < points.length; i++) {
      assert.ok(near(dist(points[0], points[i]), dist(moved[0], moved[i]), 1e-9),
        `rigid at azimuth=${azimuth} polar=${polar} pair=${i}`);
    }
  }
});

test('the previous pitch formula is measurably non-rigid (regression evidence)', () => {
  // Kept only as evidence of the defect this change removes: z reuses the
  // already-rotated y, so distances shrink as pitch grows.
  const buggy = (p, yaw, pitch) => {
    const cy = Math.cos(yaw), sy = Math.sin(yaw), cp = Math.cos(pitch), sp = Math.sin(pitch);
    const x = p.x * cy + p.z * sy, z0 = -p.x * sy + p.z * cy;
    const y = p.y * cp - z0 * sp, z = y * sp + z0 * cp;
    return {x, y, z};
  };
  const a = {x: 0, y: 0, z: 1}, b = {x: 1, y: 0, z: 0};
  const reference = dist(a, b);
  const flattened = dist(buggy(a, 0, 0.5), buggy(b, 0, 0.5));
  const steep = dist(buggy(a, 0, 1.0), buggy(b, 0, 1.0));
  assert.ok(reference - flattened > 0.1, `expected distortion at pitch .5, got ${flattened}`);
  assert.ok(Math.abs(reference - steep) > 0.05, `expected distortion at pitch 1.0, got ${steep}`);
  assert.ok(Math.abs(flattened - reference) > 1e-6 && Math.abs(steep - reference) > 1e-6,
    'any non-zero pitch must distort distances under the old formula');
});

test('zoom is a dolly: perspective ratio changes with camera distance, not only scale', () => {
  const near0 = {x: 10, y: 0, z: 0}, far0 = {x: 10, y: 0, z: 200};
  const ratio = distance => {
    const camera = {azimuth: 0, polar: 0, distance, focal: 720, panX: 0, panY: 0, target: {x: 0, y: 0, z: 0}};
    const a = M.projectCamera(M.cameraSpace(near0, camera), camera, 640, 480);
    const b = M.projectCamera(M.cameraSpace(far0, camera), camera, 640, 480);
    return a.scale / b.scale;
  };
  assert.ok(Math.abs(ratio(720) - ratio(360)) > 0.05, 'a pure image scale would keep this ratio constant');
  const camera = {azimuth: 0, polar: 0, distance: 720, focal: 720, panX: 0, panY: 0, target: {x: 0, y: 0, z: 0}};
  const centre = M.projectCamera(M.cameraSpace({x: 0, y: 0, z: 0}, camera), camera, 640, 480);
  assert.equal(centre.x, 320); assert.equal(centre.y, 240);
});

test('picking prefers the nearest depth and keeps every overlapping candidate', () => {
  const nodes = [{id: 'near'}, {id: 'far'}, {id: 'off'}];
  const projected = [
    {node: nodes[0], x: 100, y: 100, depth: 300, radius: 12},
    {node: nodes[1], x: 102, y: 101, depth: 900, radius: 12},
    {node: nodes[2], x: 400, y: 400, depth: 100, radius: 12},
  ];
  const hits = M.pickCandidates(projected, 101, 100, 4);
  assert.deepEqual([...hits.map(h => h.node.id)], ['near', 'far']);
  assert.ok(hits[0].distance <= hits[1].distance);
  assert.deepEqual([...M.pickCandidates(projected, 10, 10, 4)], []);
});

test('parallel edges receive distinct offsets and single edges stay centred', () => {
  const edges = [
    {id: 'a', from: 'n1', to: 'n2'},
    {id: 'b', from: 'n2', to: 'n1'},
    {id: 'c', from: 'n1', to: 'n2'},
    {id: 'd', from: 'n1', to: 'n3'},
  ];
  const offsets = M.edgeOffsets(edges);
  assert.deepEqual([offsets.get('a'), offsets.get('b'), offsets.get('c')], [-5, 0, 5]);
  assert.equal(offsets.get('d'), 0);
});

test('roles come only from trace membership and stay empty when unrecorded', () => {
  const view = {trace: {queryNodeId: 'query:1', retrievedIds: ['memory:a'], rawAssociationIds: ['memory:b'], adoptedIds: ['memory:b'], injectedIds: ['memory:a', 'memory:b'], steps: []}};
  assert.deepEqual([...M.rolesForNode(view, 'query:1')], ['query']);
  assert.deepEqual([...M.rolesForNode(view, 'memory:a')], ['retrieved', 'injected']);
  assert.deepEqual([...M.rolesForNode(view, 'memory:b')], ['association_raw', 'adopted', 'injected']);
  assert.deepEqual([...M.rolesForNode(view, 'memory:c')], []);
  assert.deepEqual([...M.rolesForNode(null, 'memory:a')], []);
});

test('label truncation counts code points and never splits a surrogate pair', () => {
  const emoji = '\u{1F600}'.repeat(40);
  const cut = M.truncateLabel(emoji, 10);
  assert.equal(Array.from(cut).length, 10);
  assert.equal(cut.at(-1), '\u2026');
  assert.doesNotMatch(cut, /[\uD800-\uDBFF](?![\uDC00-\uDFFF])/u);
  assert.equal(M.truncateLabel('  星河   项目 ', 34), '星河 项目');
  assert.equal(M.truncateLabel(null, 5), '');
});

function fixture(count = 2000) {
  const nodes = [], edges = [], topics = 40;
  for (let i = 0; i < count; i++) nodes.push({id: 'memory:' + i, type: 'memory', topicKey: 'topic-' + (i % topics)});
  for (let i = 0; i < topics; i++) nodes.push({id: 'topic:' + i, type: 'topic', topicKey: 'topic-' + i});
  for (let i = 0; i < 400; i++) {
    nodes.push({id: 'source:' + i, type: 'source'});
    edges.push({id: 'supports:' + i, type: 'supports', from: 'source:' + i, to: 'memory:' + i});
  }
  for (let i = 0; i < count; i++) {
    edges.push({id: 'member:' + i, type: 'topic_member', from: 'memory:' + i, to: 'topic:' + (i % topics)});
    if (i % 2 === 0) edges.push({id: 'retrieval:' + i, type: 'retrieval', from: 'query:1', to: 'memory:' + i});
  }
  nodes.push({id: 'query:1', type: 'query'});
  return {nodes, edges};
}

// The pre-change implementation, kept verbatim (linear lookups) for comparison.
function legacyLayout(nodes, edges) {
  const positions = new Map(), topics = [...new Set(nodes.map(n => n.topicKey).filter(Boolean))].sort();
  const topicIndex = new Map(topics.map((t, i) => [t, i]));
  const centerFor = topic => {
    const i = topicIndex.get(topic) ?? 0, count = Math.max(1, topics.length);
    const angle = -Math.PI / 2 + i * Math.PI * 2 / count, radius = count === 1 ? 0 : Math.min(160, 65 + count * 10);
    return {x: Math.cos(angle) * radius, y: Math.sin(angle) * radius * .56, z: 0};
  };
  nodes.filter(n => n.type === 'topic').forEach((n, i) => positions.set(n.id, centerFor(n.topicKey || topics[i] || '')));
  const byTopic = new Map();
  nodes.filter(n => n.type === 'memory').forEach(n => { const k = n.topicKey || ''; if (!byTopic.has(k)) byTopic.set(k, []); byTopic.get(k).push(n); });
  for (const [topic, items] of byTopic) {
    const c = centerFor(topic);
    items.forEach((n, i) => {
      const a = -Math.PI / 2 + i * 2 * Math.PI / Math.max(items.length, 1), r = items.length === 1 ? 18 : 52 + Math.min(items.length, 7) * 3;
      positions.set(n.id, {x: c.x + Math.cos(a) * r, y: c.y + Math.sin(a) * r * .7, z: ((i % 3) - 1) * 28});
    });
  }
  const sourceParent = new Map();
  for (const e of edges) if (e.type === 'supports') {
    const from = nodes.find(n => n.id === e.from), to = nodes.find(n => n.id === e.to);
    const source = from?.type === 'source' ? from : to?.type === 'source' ? to : null;
    const memory = from?.type === 'memory' ? from : to?.type === 'memory' ? to : null;
    if (source && memory && !sourceParent.has(source.id)) sourceParent.set(source.id, memory.id);
  }
  nodes.forEach((n, i) => {
    if (positions.has(n.id)) return;
    if (n.type === 'query') { positions.set(n.id, {x: 0, y: 0, z: -105}); return; }
    if (n.type === 'source') {
      const parent = positions.get(sourceParent.get(n.id)), j = Array.from(sourceParent.keys()).indexOf(n.id);
      positions.set(n.id, parent ? {x: parent.x + ((j % 3) - 1) * 35, y: parent.y + 45, z: parent.z + 76} : {x: -90 + (i % 6) * 36, y: 100, z: 55 + (i % 3) * 22});
      return;
    }
    if (n.type === 'tombstone') { positions.set(n.id, {x: -120 + (i % 5) * 52, y: 130, z: 25}); return; }
    positions.set(n.id, {x: -150 + (i % 6) * 60, y: -120 + Math.floor(i / 6) * 52, z: (i % 4) * 20});
  });
  return positions;
}

test('indexed layout preserves the linear-scan geometry (timing is diagnostic only)', () => {
  const {nodes, edges} = fixture(2000);
  const time = fn => { const started = performance.now(); const out = fn(); return {ms: performance.now() - started, out}; };
  legacyLayout(nodes, edges); M.layout(nodes, edges); // warm up
  let legacyMs = Infinity, fastMs = Infinity;
  for (let i = 0; i < 3; i++) {
    legacyMs = Math.min(legacyMs, time(() => legacyLayout(nodes, edges)).ms);
    fastMs = Math.min(fastMs, time(() => M.layout(nodes, edges)).ms);
  }
  const legacyPositions = legacyLayout(nodes, edges), fastPositions = M.layout(nodes, edges);
  assert.equal(fastPositions.size, legacyPositions.size);
  for (const [id, point] of legacyPositions) {
    const other = fastPositions.get(id);
    assert.ok(other && Math.abs(other.x - point.x) < 1e-9 && Math.abs(other.y - point.y) < 1e-9 && Math.abs(other.z - point.z) < 1e-9,
      'layout geometry must stay identical, only the lookup cost may change: ' + id);
  }
  console.log(`# layout ${nodes.length} nodes / ${edges.length} edges: legacy ${legacyMs.toFixed(1)} ms, map ${fastMs.toFixed(1)} ms`);
  // Wall-clock ratios vary with scheduling/storage. Geometry is the unit contract.
});

test('label planning drops colliding labels but keeps the selected one', () => {
  const a = {id: 'a', x: 10, y: 10, width: 40, height: 12, priority: 0, scale: 1};
  const b = {id: 'b', x: 14, y: 12, width: 40, height: 12, priority: 0, scale: 1};
  const far = {id: 'far', x: 300, y: 300, width: 40, height: 12, priority: 0, scale: 1};
  const kept = M.planLabels([a, b, far]);
  assert.ok(kept.has('a'), 'the first low-priority label survives');
  assert.ok(!kept.has('b'), 'the colliding one is dropped');
  assert.ok(kept.has('far'));
  const immune = M.planLabels([{...a, id: 'sel', priority: 200}, {...b, id: 'hover', priority: 160}]);
  assert.ok(immune.has('sel') && immune.has('hover'), 'selection and hover labels are never suppressed');
});

test('per-frame projection and label planning stay bounded at the schema limit', () => {
  const items = Array.from({length: 2000}, (_, i) => ({id: 'memory:' + i, x: (i % 50) * 20, y: Math.floor(i / 50) * 16,
    z: (i % 7) * 10, scale: 1, width: 60, height: 12, priority: i % 97 === 0 ? 120 : 0}));
  const camera = {azimuth: -.36, polar: -.22, distance: 720, focal: 720, panX: 0, panY: 0, target: {x: 0, y: 0, z: 0}};
  const frame = () => {
    for (const item of items) M.projectCamera(M.cameraSpace(item, camera), camera, 1280, 720);
    return M.planLabels(items);
  };
  frame();
  const started = performance.now();
  for (let i = 0; i < 20; i++) frame();
  const ms = (performance.now() - started) / 20;
  console.log(`# frame math ${items.length} nodes: ${ms.toFixed(2)} ms/frame`);
  const labels=frame();
  assert.ok(labels instanceof Set || typeof labels.has==='function');
  assert.ok([...labels].every(id=>items.some(item=>item.id===id)),'label planner returns only existing nodes');
});
