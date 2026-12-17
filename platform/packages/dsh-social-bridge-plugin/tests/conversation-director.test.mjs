import test from 'node:test';
import assert from 'node:assert/strict';
import { createConversationDirector } from '../conversation-director.mjs';

const id = c => c.repeat(64);
const obs = (text, who = 'a', at = 1000, source = 'b') => ({ subjectId: id(who), subject: who, sourceId: id(source), text, at });
const scope = id('f');
const group = n => `wechat:group:${n}`;

test('continued work is not classified as an ending or a pure acknowledgment', () => {
  const d = createConversationDirector({ accountScope: scope });
  assert.equal(d.beginTurn({ chatKey: group(1), batchId: '1', observations: [obs('好，继续写代码')] }).plan.intent, 'continuation');
  const continued = d.beginTurn({ chatKey: group(1), batchId: '2', observations: [obs('继续实现余下部分')] }).plan;
  assert.equal(continued.intent, 'continuation');
  assert.equal(continued.responseMode, 'task');
  assert.equal(continued.length, 'task_complete');
  assert.equal(continued.followUp, 'essential_only');
  assert.equal(d.beginTurn({ chatKey: group(1), batchId: '3', observations: [obs('好，继续把剩下的代码写完')] }).plan.intent, 'continuation');
  assert.equal(d.beginTurn({ chatKey: group(1), batchId: '4', observations: [obs('继续')] }).plan.intent, 'continuation');
  d.dispose();
});

test('repair catches unwanted form of address rather than treating it as a technical task', () => {
  const d = createConversationDirector({ accountScope: scope });
  const r = d.beginTurn({ chatKey: group(2), batchId: '1', observations: [obs('你怎么又叫我主人？我说了别这样')] });
  assert.equal(r.plan.intent, 'repair');
  assert.equal(r.plan.avoidAddressOwner, true);
  assert.match(r.text, /简短承认偏差/);
  assert.equal(d.beginTurn({ chatKey: group(2), batchId: '2', observations: [obs('解释这个常见误解')] }).plan.intent, 'technical_task');
  d.dispose();
});

test('same batch is idempotent and tool-step/failed/silent output does not affect feedback', () => {
  const d = createConversationDirector({ accountScope: scope });
  const args = { chatKey: group(3), batchId: 'batch', observations: [obs('在吗')] };
  const a = d.beginTurn(args), b = d.beginTurn(args);
  assert.deepEqual(a, b);
  assert.equal(d.finishTurn({ ...args, token: a.token, output: 'RESPOND: <tool_call>{"x":1}</tool_call>' }), false);
  assert.equal(d.finishTurn({ ...args, token: a.token, output: 'RESPOND: SILENT' }), false);
  assert.equal(d.finishTurn({ ...args, token: a.token, output: 'RESPOND: 嗨。', success: false }), false);
  assert.equal(d.finishTurn({ ...args, token: a.token, output: 'Respond: 嗨。' }), true);
  assert.equal(d.finishTurn({ ...args, token: a.token, output: '重复提交。' }), false);
  d.dispose();
});

test('per-member explicit preferences stay isolated within a chat and across chats', () => {
  const d = createConversationDirector({ accountScope: scope });
  const p = d.beginTurn({ chatKey: group(4), batchId: '1', observations: [obs('以后闲聊短一点，别反问，也别叫我主人')] });
  assert.match(p.text, /明确偏好简短/);
  assert.equal(p.plan.length, 'brief');
  assert.match(p.text, /明确不喜欢反问/);
  assert.match(p.text, /明确禁止某些亲昵称呼/);
  const other = d.beginTurn({ chatKey: group(4), batchId: '2', observations: [obs('你觉得呢？', 'c')] });
  assert.doesNotMatch(other.text, /明确偏好简短/);
  assert.doesNotMatch(other.text, /明确不喜欢反问/);
  const separateChat = d.beginTurn({ chatKey: 'wechat:private:44', batchId: '1', observations: [obs('你觉得呢？')] });
  assert.doesNotMatch(separateChat.text, /明确偏好简短/);
  d.dispose();
});

test('same-second multi-member observations prefer the later array member without mixing preferences', () => {
  const d = createConversationDirector({ accountScope: scope });
  const r = d.beginTurn({ chatKey: group(13), batchId: '1', observations: [
    obs('短点', 'a', 5000, 'c'),
    obs('详细点，别反问', 'b', 5000, 'd'),
  ] });
  assert.equal(r.plan.primarySubjectId, id('b'));
  assert.equal(r.plan.length, 'detailed');
  assert.equal(r.plan.followUp, 'none');
  assert.match(r.text, /明确偏好展开说明/);
  assert.match(r.text, new RegExp(`焦点主体ID=${id('b')}`));
  assert.match(r.text, /本提示仅适用于此成员/);
  assert.match(r.text, /实际回应对象仍依据@、引用及本轮任务确定/);
  const aOnly = d.beginTurn({ chatKey: group(13), batchId: '2', observations: [obs('你好', 'a', 5001, 'e')] });
  assert.equal(aOnly.plan.length, 'brief');
  const bOnly = d.beginTurn({ chatKey: group(13), batchId: '3', observations: [obs('你好', 'b', 5002, 'f')] });
  assert.equal(bOnly.plan.length, 'detailed');
  d.dispose();
});

test('short chat preference never downgrades a later complete task response', () => {
  const d = createConversationDirector({ accountScope: scope });
  const first = d.beginTurn({ chatKey: group(15), batchId: '1', observations: [obs('以后闲聊短一点')] });
  assert.equal(first.plan.length, 'brief');
  const task = d.beginTurn({ chatKey: group(15), batchId: '2', observations: [obs('帮我写代码，实现一个完整可运行版本')] });
  assert.equal(task.plan.responseMode, 'task');
  assert.equal(task.plan.length, 'task_complete');
  assert.match(task.text, /关键步骤仍需完整/);
  d.dispose();
});

test('recognizes direct question, emotional disclosure, closing, and identity honestly', () => {
  const d = createConversationDirector({ accountScope: scope });
  const p = (text, i) => d.beginTurn({ chatKey: group(5), batchId: String(i), observations: [obs(text)] }).plan.intent;
  assert.equal(p('为什么天空是蓝色的？', 1), 'direct_question');
  assert.equal(p('我最近特别难受，想找人聊聊', 2), 'emotional_disclosure');
  assert.equal(p('我先去睡了，晚安', 3), 'closing');
  assert.equal(p('你是真人吗？', 4), 'identity');
  assert.equal(p('今天遇到件挺有意思的事', 5), 'general_chat');
  assert.equal(p('今天很累', 6), 'emotional_disclosure');
  assert.equal(p('有点烦', 7), 'emotional_disclosure');
  assert.equal(p('考过啦', 8), 'emotional_disclosure');
  assert.equal(p('内存压力和错误处理怎么设计？', 9), 'direct_question');
  assert.equal(p('今天刚下班，有点累，不想听建议，随便陪我说两句。', 10), 'emotional_disclosure');
  assert.equal(p('最近有点孤独，想找人聊两句', 11), 'emotional_disclosure');
  assert.equal(p('帮我优化这个Python函数，减少重复计算', 12), 'technical_task');
  d.dispose();
});

test('recognizes conversational no-question preference and adds factual execution guidance to task plans', () => {
  const d = createConversationDirector({ accountScope: scope });
  const social = d.beginTurn({ chatKey: group(16), batchId: '1', observations: [obs('不用每句都反问我，短一点就好。')] });
  assert.equal(social.plan.length, 'brief');
  assert.equal(social.plan.followUp, 'none');
  assert.match(social.text, /明确不喜欢反问/);
  const task = d.beginTurn({ chatKey: group(16), batchId: '2', observations: [obs('帮我写一段Python代码并给测试')] });
  assert.equal(task.plan.intent, 'technical_task');
  assert.match(task.text, /只有在本轮确实执行并拿到成功结果/);
  d.dispose();
});

test('uses successful final-output feedback to stop serial questions and repeated openings', () => {
  const d = createConversationDirector({ accountScope: scope });
  const turn = (n, text, output) => {
    const args = { chatKey: group(6), batchId: String(n), observations: [obs(text, 'a', n)] };
    const r = d.beginTurn(args);
    if (output) assert.equal(d.finishTurn({ ...args, token: r.token, output: `RESPOND: ${output}` }), true);
    return r;
  };
  turn(1, '早上好', '早上好！今天过得怎么样？');
  turn(2, '还可以', '那挺好。晚饭吃了吗？');
  const afterQuestions = turn(3, '刚下班', null);
  assert.equal(afterQuestions.plan.questionStreak, 2);
  assert.equal(afterQuestions.plan.followUp, 'none');
  assert.match(afterQuestions.text, /连续以问题收尾/);

  turn(4, '你好', '当然可以，我来看看。');
  turn(5, '帮我看看这个', '当然可以，我先检查一下。');
  turn(6, '谢谢', '当然可以，已经处理好了。');
  const afterOpeners = turn(7, '好的', null);
  assert.equal(afterOpeners.plan.suppressRepeatedOpener, true);
  assert.match(afterOpeners.text, /开头有重复/);
  d.dispose();
});

test('feedback feature extraction ignores valid sticker metadata and pure sticker control replies', () => {
  const d = createConversationDirector({ accountScope: scope });
  const a = { chatKey: group(14), batchId: '1', observations: [obs('你好', 'a', 1)] };
  const r = d.beginTurn(a);
  assert.equal(d.finishTurn({ ...a, token: r.token, output: 'RESPOND: 你吃了吗？\nSTICKER_LABELS:[{"label":"S1"}]' }), true);
  const next = d.beginTurn({ ...a, batchId: '2', observations: [obs('刚吃完', 'a', 2)] });
  assert.equal(next.plan.questionStreak, 1);
  const control = { chatKey: group(14), batchId: '3', observations: [obs('在吗', 'a', 3)] };
  const rc = d.beginTurn(control);
  assert.equal(d.finishTurn({ ...control, token: rc.token, output: 'RESPOND: [STICKER:S1]' }), false);
  const afterControl = d.beginTurn({ ...control, batchId: '4', observations: [obs('嗯', 'a', 4)] });
  assert.equal(afterControl.plan.questionStreak, 1);
  assert.doesNotMatch(next.text, /STICKER_LABELS|\[STICKER:/);
  d.dispose();
});

test('steering slot remains bounded, private, and ordinary request does not throw', () => {
  const d = createConversationDirector({ accountScope: scope });
  const r = d.beginTurn({ chatKey: group(7), batchId: '1', observations: [obs('帮我实现一份完整代码')] });
  assert.ok(r.text.length <= 1200);
  assert.doesNotMatch(r.text, /帮我实现一份完整代码/);
  assert.equal(r.plan.intent, 'technical_task');
  assert.match(r.text, /最终回复必须以英文 RESPOND: 开头；需要沉默时仅输出 SILENT/);
  assert.match(r.text, /本提示本身不展示/);
  d.dispose();
  const disposed = d.beginTurn({ chatKey: group(7), batchId: '2' });
  assert.equal(disposed.text, '');
  assert.equal(typeof disposed.plan, 'object');
});

test('final-output protocol reminder is guidance only and leaves role-card files outside the director', async () => {
  const { readFile } = await import('node:fs/promises');
  const { resolve } = await import('node:path');
  const roleCard = resolve(import.meta.dirname, '../../../roles/大肥鱼.md');
  const before = await readFile(roleCard);
  const d = createConversationDirector({ accountScope: scope });
  const plan = d.beginTurn({ chatKey: group(17), batchId: '1', observations: [obs('你好')] });
  assert.match(plan.text, /RESPOND:.*SILENT/);
  assert.doesNotMatch(plan.text, /大肥鱼\.md/);
  d.dispose();
  const after = await readFile(roleCard);
  assert.deepEqual(after, before);
});

test('LRU and TTL keep process-local state bounded', () => {
  let t = 0;
  const d = createConversationDirector({ accountScope: scope, now: () => t, maxChats: 2, maxMembers: 1, maxAgeMs: 100 });
  d.beginTurn({ chatKey: group(8), batchId: '1', observations: [obs('短点')] });
  d.beginTurn({ chatKey: group(8), batchId: '2', observations: [obs('你好', 'c')] });
  assert.equal(d.diagnostics().members, 1);
  d.beginTurn({ chatKey: group(9), batchId: '1', observations: [obs('你好')] });
  d.beginTurn({ chatKey: group(10), batchId: '1', observations: [obs('你好')] });
  assert.equal(d.diagnostics().chats, 2);
  t = 101;
  d.beginTurn({ chatKey: group(11), batchId: '1', observations: [obs('你好')] });
  assert.ok(d.diagnostics().chats <= 1);
  d.dispose();
});

test('invalid account scope or non-WeChat chat key returns a stable no-op result', () => {
  const invalidScope = createConversationDirector({ accountScope: 'not-a-hash' });
  const noAccount = invalidScope.beginTurn({ chatKey: group(12), batchId: '1', observations: [obs('你好')] });
  assert.equal(noAccount.text, '');
  assert.equal(noAccount.token, '');
  assert.equal(typeof noAccount.plan, 'object');
  assert.equal(noAccount.plan.suppressRoleMotifs, false);
  const valid = createConversationDirector({ accountScope: scope });
  const noChat = valid.beginTurn({ chatKey: 'room-a', batchId: '1', observations: [obs('你好')] });
  assert.equal(noChat.text, '');
  assert.equal(noChat.token, '');
  assert.equal(noChat.plan.intent, 'general_chat');
  assert.equal(noChat.plan.suppressRoleMotifs, false);
  valid.dispose();
  assert.equal(typeof valid.beginTurn({ chatKey: group(12), batchId: '2' }).plan, 'object');
});



test('rolling role-motif feedback suppresses catchphrases after genuine outputs and clears after plain replies', () => {
  const d = createConversationDirector({ accountScope: scope });
  const turn = (n, incoming, output, member = 'a', chat = 31) => {
    const args = { chatKey: group(chat), batchId: `motif-${n}`, observations: [obs(incoming, member, n)] };
    const r = d.beginTurn(args);
    if (output !== null) assert.equal(d.finishTurn({ ...args, token: r.token, output: `RESPOND: ${output}` }), true);
    return r;
  };
  turn(1, '今天真热闹', '本鲸先给你倒杯水，尾巴也摇起来了。');
  turn(2, '哈哈', '人家也觉得好笑，本鲸都笑了。');
  const suppressed = turn(3, '然后呢？', null);
  assert.equal(suppressed.plan.suppressRoleMotifs, true);
  assert.match(suppressed.text, /回应具体内容|自称或口癖/);
  turn(4, '继续聊', '嗯，刚刚那段确实挺有意思。');
  turn(5, '还有呢', '我记得你提到那家店了。');
  turn(6, '嗯', '那就先记到这儿。');
  const recovered = turn(7, '好', null);
  assert.equal(recovered.plan.suppressRoleMotifs, false);
  assert.doesNotMatch(recovered.text, /近期最终回复里本鲸/);
  d.dispose();
});

test('explicit request to use a role motif is honored for that turn without disabling later naturalness', () => {
  const d = createConversationDirector({ accountScope: scope });
  const args = { chatKey: group(32), batchId: 'role-request', observations: [obs('这次用本鲸自称说一句俏皮话')] };
  const r = d.beginTurn(args);
  assert.equal(r.plan.suppressRoleMotifs, false);
  assert.doesNotMatch(r.text, /近期最终回复里本鲸/);
  const next = d.beginTurn({ chatKey: group(32), batchId: 'role-next', observations: [obs('换个话题')] });
  assert.equal(next.plan.suppressRoleMotifs, false);
  d.dispose();
});

test('explicit preference to reduce role catchphrases persists only for that member and respects a specific request', () => {
  const d = createConversationDirector({ accountScope: scope });
  const p = d.beginTurn({ chatKey: group(33), batchId: 'pref', observations: [obs('以后少用本鲸、尾巴、人家这些口癖，正常说话就好')] });
  assert.equal(p.plan.suppressRoleMotifs, true);
  assert.match(p.text, /用户明确希望减少/);
  const specific = d.beginTurn({ chatKey: group(33), batchId: 'ask', observations: [obs('这次说说你的尾巴吧')] });
  assert.equal(specific.plan.suppressRoleMotifs, false);
  const quotedMotif = d.beginTurn({ chatKey: group(33), batchId: 'quoted-ask', observations: [obs('哈哈，那给我一句带“本鲸”的玩笑，不要长。')] });
  assert.equal(quotedMotif.plan.suppressRoleMotifs, false);
  const topicalQuestion = d.beginTurn({ chatKey: group(33), batchId: 'tail-question', observations: [obs('你那条尾巴要是去挤地铁，会不会被门夹住？')] });
  assert.equal(topicalQuestion.plan.suppressRoleMotifs, false);
  const otherMember = d.beginTurn({ chatKey: group(33), batchId: 'other', observations: [obs('随便聊聊', 'c')] });
  assert.equal(otherMember.plan.suppressRoleMotifs, false);
  const otherChat = d.beginTurn({ chatKey: group(34), batchId: 'other-chat', observations: [obs('随便聊聊')] });
  assert.equal(otherChat.plan.suppressRoleMotifs, false);
  const otherAccount = createConversationDirector({ accountScope: id('e') });
  const other = otherAccount.beginTurn({ chatKey: group(33), batchId: 'other-account', observations: [obs('随便聊聊')] });
  assert.equal(other.plan.suppressRoleMotifs, false);
  d.dispose(); otherAccount.dispose();
});

test('quoted, code, and explicitly negated tokens do not count as persona catchphrase use', () => {
  const d = createConversationDirector({ accountScope: scope });
  const turn = (n, output) => {
    const args = { chatKey: group(35), batchId: `negative-${n}`, observations: [obs('聊聊别的', 'a', n)] };
    const r = d.beginTurn(args);
    assert.equal(d.finishTurn({ ...args, token: r.token, output: `RESPOND: ${output}` }), true);
    return r;
  };
  turn(1, '你刚才说“本鲸”，我记住了。');
  turn(2, '代码里的 `尾巴` 只是变量名；人家这个词也只是举例。');
  turn(3, '我不会再说本鲸，也别用尾巴当口头禅。');
  const next = d.beginTurn({ chatKey: group(35), batchId: 'negative-4', observations: [obs('嗯', 'a', 4)] });
  assert.equal(next.plan.suppressRoleMotifs, false);
  const quotedPreference = d.beginTurn({ chatKey: group(36), batchId: 'quoted-preference', observations: [obs('帮我检查代码：`以后少用本鲸口癖`', 'a', 5)] });
  assert.equal(quotedPreference.plan.suppressRoleMotifs, false);
  const quotedNegativePreference = d.beginTurn({ chatKey: group(37), batchId: 'quoted-negative-pref', observations: [obs('以后少用“本鲸”“尾巴”“人家”这些机械口癖，正常说话。', 'a', 6)] });
  assert.equal(quotedNegativePreference.plan.suppressRoleMotifs, true);
  assert.match(quotedNegativePreference.text, /用户明确希望减少/);
  d.dispose();
});


test('ordinary turn cue can establish preference to leave role setting and talk normally', () => {
  const d = createConversationDirector({ accountScope: scope });
  const first = d.beginTurn({ chatKey: group(38), batchId: 'plain-pref', observations: [obs('别念设定了，正常聊。')] });
  assert.equal(first.plan.suppressRoleMotifs, true);
  assert.match(first.text, /用户明确希望减少/);
  d.dispose();
});

test('quoted role text alone is not a role request override when recent outputs triggered suppression', () => {
  const d = createConversationDirector({ accountScope: scope });
  for (const [n, output] of [[1, '本鲸来啦。'], [2, '人家也在呢。']]) {
    const args = { chatKey: group(39), batchId: `quoted-alone-${n}`, observations: [obs('你好', 'a', n)] };
    const r = d.beginTurn(args);
    assert.equal(d.finishTurn({ ...args, token: r.token, output: `RESPOND: ${output}` }), true);
  }
  const r = d.beginTurn({ chatKey: group(39), batchId: 'quoted-only', observations: [obs('我在文档里看到“这次用本鲸自称”，这句话什么意思？', 'a', 3)] });
  assert.equal(r.plan.suppressRoleMotifs, true);
  assert.match(r.text, /近期最终回复里/);
  d.dispose();
});


test('technical and continuation plans preserve runnable code and distinguish body fences from outer markdown wrappers', () => {
  const d = createConversationDirector({ accountScope: scope });
  const technical = d.beginTurn({ chatKey: group(40), batchId: 'code-task', observations: [obs('给我一个完整可运行代码片段')] });
  assert.equal(technical.plan.intent, 'technical_task');
  assert.match(technical.text, /保留可用语法、换行和缩进/);
  assert.match(technical.text, /用 fenced code block 包住正文/);
  assert.match(technical.text, /RESPOND: 前缀放在代码围栏外/);
  assert.match(technical.text, /禁止外层 Markdown 包装不等于禁止代码块/);
  assert.match(technical.text, /不伪造工具调用标签/);

  const continuation = d.beginTurn({ chatKey: group(41), batchId: 'code-seed', observations: [obs('帮我实现代码')] });
  assert.equal(continuation.plan.intent, 'technical_task');
  const next = d.beginTurn({ chatKey: group(41), batchId: 'code-continue', observations: [obs('继续写剩下的代码')] });
  assert.equal(next.plan.intent, 'continuation');
  assert.match(next.text, /保留可用语法、换行和缩进/);
  assert.match(next.text, /RESPOND: 前缀放在代码围栏外/);
  d.dispose();
});
