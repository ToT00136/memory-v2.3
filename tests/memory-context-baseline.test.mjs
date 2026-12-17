import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import os from 'node:os';
import {fileURLToPath, pathToFileURL} from 'node:url';
import {FACTS, LINKS, SUBJECT, render} from './memory-context-fixtures.mjs';
import {createMemoryBridge} from '../core/memory/MemoryRecall.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const FIXTURES = path.join(HERE, 'fixtures', 'memory-context');

test('B1 frozen prompt text matches the three byte-exact fixtures', async () => {
  for (const name of ['f1', 'f2', 'f3']) {
    const expected = await fs.readFile(path.join(FIXTURES, name + '.txt'));
    const actual = Buffer.from(render(name).text, 'utf8');
    assert.deepEqual(actual, expected, name + ' prompt bytes changed; inspect the diff before updating');
  }
});

test('B2 context cap is exact at five and expands to available candidates at eight', async () => {
  const five = render('f2', 5);
  const eight = render('f2', 8);
  assert.equal(five.renderedIds.length, 5);
  assert.ok(eight.renderedIds.length >= 6);
  assert.ok(five.selectedItems.length <= 5);
  assert.ok(eight.selectedItems.length <= 8);
  const recallSource = await fs.readFile(path.join(HERE, '..', 'core', 'memory', 'MemoryRecall.mjs'), 'utf8');
  assert.doesNotMatch(recallSource, /wormholeLinks\?\.length\s*\?\s*8\s*:\s*5/);
});

async function loadRelationNote() {
  const file = path.resolve(HERE, '../core/dialogue/MemoryContext.mjs');
  let source = await fs.readFile(file, 'utf8');
  source = source.replace(/from\s+(['"])((?:\.\.?\/)[^'"]+)\1/g,
    (_match, _quote, relative) => 'from ' + JSON.stringify(pathToFileURL(path.resolve(path.dirname(file), relative)).href));
  assert.match(source, /function relationNote\(/);
  const module = await import('data:text/javascript;base64,' + Buffer.from(source + '\nexport {relationNote};').toString('base64'));
  return module.relationNote;
}

test('B3 relation notes use the implementation output and obey adjacency/link rules', async () => {
  const note = await loadRelationNote();
  const result = render('f3');
  const seed = FACTS[0], target = FACTS[2];
  const expected = note(LINKS[0], seed, target, 1);
  assert.ok(result.text.includes(expected), 'rendered annotation must match relationNote output');
  assert.ok(result.associationIds.every(id => result.renderedIds.includes(id)));
  const seedAt = result.text.indexOf('[1]');
  const targetAt = result.text.indexOf('[2]');
  assert.ok(seedAt >= 0 && targetAt > seedAt);
  assert.ok(result.text.indexOf(expected) > targetAt);
  const withoutLinks = render('f2');
  assert.deepEqual(withoutLinks.links, []);
  assert.deepEqual(withoutLinks.associationIds, []);
  assert.ok(!withoutLinks.text.includes('关联补入：'));
});

test('B4 API diagnostics remain separate from the prompt-facing text', async () => {
  const parent=os.tmpdir();
  await fs.mkdir(parent, {recursive: true});
  const root = await fs.mkdtemp(path.join(parent, 'baseline-b4-'));
  await fs.mkdir(path.join(root, 'state'), {recursive: true});
  await fs.writeFile(path.join(root, 'state', 'memory-token.txt'), 'test-token');
  const config = {memory: {enabled: true, maxContextChars: 1800, emotion: {enabled: false},
    wormhole: {enabled: true, limit: 2}, retrieval: {enabled: true, candidateLimit: 12,
      implicitLimit: 2, explicitLimit: 5, contextLimit: 5, evidenceLimit: 0, evidenceChars: 0,
      minRerankScore: .05, explicitMinRerankScore: .005}, port: 5032, timeZone: 'Europe/London'},
    wechat: {whitelist: {private: ['99234102'], groups: []}}};
  const response = {ok: true, generation: 1, plan: {action: 'recall', intent: 'direct_recall'},
    items: FACTS.slice(0, 3).map(item => ({...item, src: ['dense', 'fts']}))};
  const bridge = createMemoryBridge({root,
    accountScope: 'b'.repeat(64), config, isAllowed: () => true, log: {debug() {}},
    fetchImpl: async (url, init) => {
      assert.match(String(url), /\/recall$/);
      assert.equal(init.headers.Authorization, 'Bearer test-token');
      return new Response(JSON.stringify(response), {status: 200, headers: {'Content-Type': 'application/json'}});
    }});
  try {
    const state = await bridge.recallTurn('wechat:private:99234102',
      [{subjectId: SUBJECT, sourceId: 'c'.repeat(64), subject: '测试用户',
        text: '星河项目进展如何？', sourceText: '星河项目进展如何？', at: Date.now()}], 'baseline-b4');
    assert.equal(typeof state.text, 'string');
    assert.ok(state.diagnostics && state.diagnostics !== state.text);
    assert.equal(state.diagnostics.contextChars, state.text.length);
    assert.deepEqual(state.diagnostics.injectedIds, state.contextItemIds);
    assert.ok(state.diagnostics.injectedIds.length > 0, 'fixture must exercise actual context injection');
    for (const marker of ['diagnostics', 'countMode', 'injectedIds', 'returnedIds'])
      assert.ok(!state.text.includes(marker), 'prompt leaked ' + marker);
    assert.equal(state.replyBoundary.includes('diagnostics'), false);
  } finally { bridge.dispose(); await fs.rm(root, {recursive: true, force: true}); }
});



