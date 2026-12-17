import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import vm from 'node:vm';
import { pathToFileURL } from 'node:url';

const BASE = path.resolve(import.meta.dirname, '..');
const PLUGIN = path.join(BASE, 'platform/packages/dsh-social-bridge-plugin');
const source = await fs.readFile(path.join(PLUGIN, 'native-context.mjs'), 'utf8');
const { createConversationDirector } = await import(pathToFileURL(path.join(PLUGIN, 'conversation-director.mjs')));
const { nativeReplyEnvelope } = await import(pathToFileURL(path.join(PLUGIN, 'native-reply-envelope.mjs')));
const ACCOUNT = 'a'.repeat(64), MEMBER = 'b'.repeat(64), SOURCE = 'c'.repeat(64);
const OTHER = 'd'.repeat(64), OTHER_SOURCE = 'e'.repeat(64);

// Extract and execute the actual native-context callbacks without importing the
// native plugin, opening its server, or loading DSH/WeChat. Template literal
// bodies are intentionally opaque to the brace counter; all code braces remain
// balanced outside them.
function bodyEnd(text, open) {
  let depth = 0, quote = '', lineComment = false, blockComment = false, escape = false, template = false;
  for (let i = open; i < text.length; i++) {
    const c = text[i], n = text[i + 1];
    if (lineComment) { if (c === '\n') lineComment = false; continue; }
    if (blockComment) { if (c === '*' && n === '/') { blockComment = false; i++; } continue; }
    if (quote) {
      if (escape) { escape = false; continue; }
      if (c === '\\') { escape = true; continue; }
      if (c === quote) quote = '';
      continue;
    }
    if (template) { if (c === '\\') { i++; continue; } if (c === '`') template = false; continue; }
    if (c === '/' && n === '/') { lineComment = true; i++; continue; }
    if (c === '/' && n === '*') { blockComment = true; i++; continue; }
    if (c === '`') { template = true; continue; }
    if (c === '"' || c === "'") { quote = c; continue; }
    if (c === '{') depth++;
    else if (c === '}' && --depth === 0) return i + 1;
  }
  throw new Error('Unbalanced source while extracting native callback');
}
function extractFunction(name) {
  const marker = `async function ${name}(`, start = source.indexOf(marker);
  assert.notEqual(start, -1, `native-context has ${name}`);
  const open = source.indexOf('{', start);
  return source.slice(start, bodyEnd(source, open));
}
function extractArrow(marker) {
  const start = source.indexOf(marker);
  assert.notEqual(start, -1, `native-context has callback ${marker}`);
  const callbackStart = source.indexOf(',', start) + 1;
  const arrow = source.indexOf('=>', callbackStart), open = source.indexOf('{', arrow);
  const end = bodyEnd(source, open);
  return source.slice(callbackStart, end).trim();
}

const noop = () => {};
function harness({ workMode = 'social', observations, chatKey = 'wechat:group:301' } = {}) {
  const sid = 'fake-session-1';
  const session = { id: sid, surface: { nodes: [] }, append() {} };
  const agent = { session, ctx: {}, status: 'running' };
  const planCalls = [], finishCalls = [], slotCalls = [];
  const director = createConversationDirector({ accountScope: ACCOUNT, now: () => 1_800_000_000_000 });
  const item = { batchId: 'batch-1', memoryObservations: observations ?? [
    { subjectId: MEMBER, sourceId: SOURCE, text: '帮我解释我最近学习的 Rust 编程', at: 1_800_000_000_000 },
  ], memoryRecall: { text: '' }, extensionContext: '[既有扩展上下文]', timer: null,
    resolve: () => {}, webReaderTurn: { urls: new Set(), controller: { abort: noop } }, conversationPlanDone: false };
  const pending = new Map([[sid, item]]), turns = new Map(), staged = new Set();
  const profiles = { [chatKey]: { workMode } };
  const bindings = new Map([[sid, { instructions: () => '[member memory evidence]', context: () => '[member evidence retained]' }]]);
  const slots = [];
  const syncInstructionSlot = (s, make, name, text, messages) => {
    slots.push({ name, text, messages });
    slotCalls.push({ name, text });
    // Emulate the real disposable slot: replace only the matching named slot;
    // leave unrelated slot content intact.
    const sourceTag = `test-slot:${name}`;
    const existing = s.messages ??= [];
    const ix = existing.findIndex(m => m.source?.kind === sourceTag);
    if (ix >= 0) existing.splice(ix, 1);
    if (text) existing.push({ content: [{ type: 'text', text }], source: { kind: sourceTag } });
  };
  const ctx = {
    on(name, handler) { if (name === 'agent/pre-step') ctx.preStep = handler; if (name === 'session/event') ctx.sessionEvent = handler; },
  };
  const env = {
    config: {},
    pending, profiles, turns, staged, ctx, director, nativeReplyEnvelope, conversationDirector: director, root: 'fake-root',
    dshBindings: bindings, fileBindings: new Map(), memeBindings: new Map(), memberMemoryBindings: bindings,
    webReaderInstructions: () => '', modelSearchInstructions: () => '',
    createUserMessage: value => value,
    syncInstructionSlot,
    retireInstructionSlot: (session, make, name, messages) => syncInstructionSlot(session, make, name, '', messages),
    conversationPlanCalls: planCalls, finishCalls,
    log: { warn: noop },
    keyFor: id => id === sid ? chatKey : undefined,
    reconcilePersona: noop,
    contextState: () => ({ initialized: true, compactSeq: 0 }),
    retireSocialToolMetadata: noop, refreshSearchToolBaseline: noop,
    dedupePreviousReply: (_s, m) => m,
    assistantReplyText: message => Array.isArray(message?.content) ? message.content.filter(b => b.type === 'text').map(b => b.text).join('') : '',
    clearTimeout: noop,
    memoryBridge: { recallTurn: async () => ({ text: '' }), scheduleExtract: noop },
    saveQuietly: noop,
  };
  const context = vm.createContext(env);
  const syncFn = vm.runInContext(`(${extractFunction('syncExtensions')})`, context);
  env.syncExtensions = syncFn;
  const preStepFn = vm.runInContext(`(${extractArrow("ctx.on('agent/pre-step'")})`, context);
  const requestFn = vm.runInContext(`(${extractArrow("ctx.on('agent/request'")})`, context);
  const eventFn = vm.runInContext(`(${extractArrow("ctx.on('session/event'")})`, context);
  ctx.preStep = preStepFn; ctx.request = requestFn; ctx.sessionEvent = eventFn;
  return { agent, session, sid, chatKey, item, pending, turns, staged, profiles, director, ctx, slots, slotCalls, syncFn, preStepFn, requestFn, eventFn, env };
}

test('actual pre-step wiring uses attributed pending memory observations and preserves independent context slots', async () => {
  const h = harness();
  // Existing slot contents stand in for durable member evidence and other extension context.
  h.session.messages = [
    { content: [{ type: 'text', text: 'old member evidence' }], source: { kind: 'test-slot:member' } },
    { content: [{ type: 'text', text: 'old extension context' }], source: { kind: 'test-slot:extensions' } },
  ];
  const decision = { kind: 'enter', messages: [{ content: [{ type: 'text', text: '我在学什么来着？' }] }] };
  const next = async () => decision;
  const result = await h.preStepFn({ agent: h.agent }, next);
  assert.equal(result.kind, 'enter');
  assert.equal(h.item.conversationPlan.plan.primarySubjectId, MEMBER);
  assert.equal(h.item.conversationPlan.plan.intent, 'technical_task');
  const turnSlot = h.slotCalls.find(x => x.name === 'turn');
  assert.match(turnSlot.text, /当前意图=technical_task/);
  assert.match(turnSlot.text, /既有/);
  assert.equal(h.item.conversationPlanDone, true);
  assert.match(turnSlot.text, /member evidence retained/);
  assert.match(turnSlot.text, /既有扩展上下文/);
  assert.match(h.slotCalls.find(x => x.name === 'extensions').text, /member memory evidence/);
});

test('tool-step sync and request/compaction retry reuse one plan for the same native batch', async () => {
  const h = harness();
  await h.preStepFn({ agent: h.agent }, async () => ({ kind: 'enter', messages: [] }));
  const first = h.item.conversationPlan;
  // A second tool step invokes the real native pre-step callback again.
  await h.preStepFn({ agent: h.agent }, async () => ({ kind: 'enter', messages: [] }));
  assert.equal(h.item.conversationPlan, first);
  assert.equal(h.item.conversationPlanDone, true);
  // Execute the real native request/compaction-retry callback; it restores and
  // resynchronizes extensions/turn slots against the same pending admission.
  await h.requestFn({ agent: h.agent }, async () => ({ retry: true }));
  assert.equal(h.item.conversationPlan.token, first.token);
  assert.equal(h.director.diagnostics().pendingOrRecentBatches, 1);
});

test('social and assistant-task modes select the appropriate complete-response plan', async () => {
  const social = harness({ observations: [{ subjectId: MEMBER, sourceId: SOURCE, text: '哈哈你这也太会了', at: 1_800_000_000_000 }] });
  await social.syncFn(social.agent, social.chatKey, []);
  assert.equal(social.item.conversationPlan.plan.responseMode, 'social');
  assert.equal(social.item.conversationPlan.plan.intent, 'banter');
  const assistant = harness({ workMode: 'assistant', observations: [{ subjectId: MEMBER, sourceId: SOURCE, text: '帮我写一个完整的迁移脚本', at: 1_800_000_000_000 }] });
  await assistant.syncFn(assistant.agent, assistant.chatKey, []);
  assert.equal(assistant.item.conversationPlan.plan.responseMode, 'task');
  assert.equal(assistant.item.conversationPlan.plan.length, 'task_complete');
});

test('native turn/end feedback learns only successful RESPOND and is isolated by chat/member', async () => {
  const h = harness();
  await h.syncFn(h.agent, h.chatKey, []);
  const token = h.item.conversationPlan.token;
  h.turns.set(h.sid, { id: 'turn-1', text: 'RESPOND: 我记得你在学 Rust。' });
  await h.eventFn(h.session, { type: 'turn/end', data: { turn: 'turn-1', reason: { kind: 'completed' } } });
  assert.equal(h.pending.has(h.sid), false);
  assert.equal(h.director.diagnostics().pendingOrRecentBatches, 1); // retained batch ledger, finalized
  const otherChat = 'wechat:private:777';
  const foreign = h.director.beginTurn({ chatKey: otherChat, batchId: 'foreign', observations: [{ subjectId: OTHER, sourceId: OTHER_SOURCE, text: '你好', at: 1_800_000_000_000 }] });
  assert.equal(foreign.plan.questionStreak, 0);
  const ownSameMemberElsewhere = h.director.beginTurn({ chatKey: 'wechat:group:888', batchId: 'foreign-2', observations: [{ subjectId: MEMBER, sourceId: OTHER_SOURCE, text: '你好', at: 1_800_000_000_000 }] });
  assert.equal(ownSameMemberElsewhere.plan.questionStreak, 0);

  for (const [output, reason] of [['SILENT', { kind: 'completed' }], ['RESPOND: failed partial', { kind: 'error' }]]) {
    const bad = harness(); await bad.syncFn(bad.agent, bad.chatKey, []);
    const btoken = bad.item.conversationPlan.token;
    bad.turns.set(bad.sid, { id: 'bad-turn', text: output });
    await bad.eventFn(bad.session, { type: 'turn/end', data: { turn: 'bad-turn', reason } });
    assert.equal(bad.director.finishTurn({ chatKey: bad.chatKey, batchId: 'batch-1', token: btoken, output, success: reason.kind === 'completed' }), false);
  }
  // Ensure the actual native event handler passes the plan token/output/success into the director.
  assert.match(source, /conversationDirector\.finishTurn\(\{chatKey:key,batchId:item\.batchId,token:item\.conversationPlan\?\.token,output:output\.text\?\?'',success:!output\.error\}\)/);
});

test('actual completed native callback serializes only the typed final answer',async()=>{
 const h=harness();await h.syncFn(h.agent,h.chatKey,[]);let resolved;
 h.item.resolve=value=>{resolved=value;};
 await h.eventFn(h.session,{type:'turn/start',seq:1,data:{turn:'native-typed'}});
 await h.eventFn(h.session,{type:'assistant/message',seq:2,data:{turn:'native-typed',message:{content:[{type:'reasoning',text:'not visible'},{type:'text',text:'现在是 Go，明白了。'}]}}});
 assert.equal(resolved,undefined);
 await h.eventFn(h.session,{type:'turn/end',seq:3,data:{turn:'native-typed',reason:{kind:'completed'}}});
 assert.equal(resolved.text,'RESPOND: 现在是 Go，明白了。');assert.equal(resolved.replyEnvelope.added,true);assert.doesNotMatch(resolved.text,/not visible/);
});
