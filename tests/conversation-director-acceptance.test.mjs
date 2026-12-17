import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { createConversationDirector } from '../platform/packages/dsh-social-bridge-plugin/conversation-director.mjs';

const id = value => createHash('sha256').update(value).digest('hex');
const A = id('member-A'), B = id('member-B'), SRC = id('source');
let seq = 0;
function make(now = 1_800_000_000_000, options = {}) {
  let time = now;
  const director = createConversationDirector({ accountScope: id('test-account'), now: () => time, ...options });
  return { director, setTime: value => { time = value; } };
}
function turn(director, { chat = 'wechat:group:101', member = A, text = '', mode = 'social', batch = `b-${++seq}`, observations } = {}) {
  return director.beginTurn({ chatKey: chat, batchId: batch, workMode: mode, observations: observations ?? [{ subjectId: member, sourceId: SRC, subject: '测试成员', text, at: 1_800_000_000_000 }] });
}
function planOf(result) {
  assert.ok(result && typeof result.text === 'string' && result.text.length <= 1200, 'directing text must be bounded');
  const p = result.plan;
  assert.ok(p && typeof p === 'object', 'plan must be an inspectable object, not a prompt-only slogan');
  assert.ok(['technical_task','continuation','emotional_disclosure','banter','greeting','short_ack','closing','repair','identity','direct_question','general_chat'].includes(p.intent));
  assert.ok(['social','task'].includes(p.responseMode));
  assert.ok(['brief','normal','detailed','task_complete'].includes(p.length));
  assert.ok(['none','optional','essential_only'].includes(p.followUp));
  assert.equal(typeof p.allowBanter, 'boolean');
  assert.equal(typeof p.avoidAddressOwner, 'boolean');
  assert.equal(typeof p.suppressRepeatedOpener, 'boolean');
  assert.ok(Number.isInteger(p.questionStreak));
  return p;
}

test('Chinese contrast cases classify social signals separately from tasks', () => {
  const { director } = make();
  assert.equal(planOf(turn(director, { text: '在吗' })).intent, 'greeting');
  const task = planOf(turn(director, { text: '在吗？帮我定位这个 TypeError 并给出修复步骤' }));
  assert.equal(task.intent, 'technical_task');
  assert.equal(task.responseMode, 'task');
  assert.equal(task.length, 'task_complete');
  assert.equal(task.followUp, 'essential_only');
  assert.equal(planOf(turn(director, { text: '今天心里很难受，想找人聊聊' })).intent, 'emotional_disclosure');
  assert.equal(planOf(turn(director, { text: '哈哈笑死，这 bug 成精了' })).intent, 'banter');
  assert.equal(planOf(turn(director, { text: '谢谢，先这样' })).intent, 'closing');
  assert.equal(planOf(turn(director, { text: '你是真人吗？' })).intent, 'identity');
  assert.equal(planOf(turn(director, { text: '好，继续把剩下的代码写完' })).intent, 'continuation');
  assert.equal(planOf(turn(director, { text: '请修复这个接口的鉴权绕过问题，并给出测试步骤' })).intent, 'technical_task', 'technical use of 修复 must not trigger interpersonal repair intent');
  assert.equal(planOf(turn(director, { text: '我最近买了把新键盘，声音挺清脆，打字手感也不错' })).intent, 'general_chat', 'non-ack social sharing must not collapse into short acknowledgement');
  assert.equal(planOf(turn(director, { text: '你怎么又叫我主人？我说了别这样' })).intent, 'repair');
  director.dispose();
});

test('successful consecutive question-ending turns change the next plan; failed sends do not', () => {
  const { director } = make();
  const first = turn(director, { text: '我刚下班，有点累', batch:'q-1' });
  planOf(first);
  assert.equal(director.finishTurn({ chatKey:'wechat:group:101', batchId:'q-1', token:first.token, output:'RESPOND: 今天够辛苦的，先歇一会儿？', success:true }), true);
  const second = turn(director, { text:'刚坐下来', batch:'q-2' });
  const p2 = planOf(second);
  assert.equal(director.finishTurn({ chatKey:'wechat:group:101', batchId:'q-2', token:second.token, output:'RESPOND: 刚坐下就好，先缓缓？', success:true }), true);
  assert.ok(p2.questionStreak >= 1);
  const third = turn(director, { text:'嗯', batch:'q-3' });
  const p3 = planOf(third);
  assert.ok(p3.questionStreak >= 2, 'plan must expose observed question streak');
  assert.equal(p3.followUp, 'none', 'after repeated question endings, social acknowledgement should stop hard follow-up');
  director.finishTurn({ chatKey:'wechat:group:101', batchId:'q-3', token:third.token, output:'明白。', success:true });
  const failed = turn(director, { text:'这周有点忙', batch:'failed-batch' });
  const before = planOf(failed).questionStreak;
  assert.equal(director.finishTurn({ chatKey:'wechat:group:101', batchId:'failed-batch', token:failed.token, output:'RESPOND: 你忙什么？', success:false }), false);
  const after = planOf(turn(director, { text:'知道了', batch:'after-failure' }));
  assert.equal(after.questionStreak, before, 'a failed send must not count as a delivered question');
  director.dispose();
});

test('member preferences affect plans only within the same chat/member scope', () => {
  const { director } = make();
  const pref = turn(director, { text:'以后闲聊短一点，别每句都问我问题', batch:'pref-1' });
  planOf(pref);
  assert.equal(director.finishTurn({ chatKey:'wechat:group:101', batchId:'pref-1', token:pref.token, output:'RESPOND: 明白。', success:true }), true);
  const same = planOf(turn(director, { text:'今天下雨了' }));
  assert.equal(same.length, 'brief');
  assert.equal(same.followUp, 'none');
  const otherMemberSameName = planOf(turn(director, { chat:'wechat:group:101', member:B, text:'帮我解释 Git rebase' }));
  assert.notEqual(otherMemberSameName.length, 'brief', 'a different member must not inherit the short preference');
  const sameMemberOtherChat = planOf(turn(director, { chat:'wechat:private:301', member:A, text:'今天下雨了' }));
  assert.notEqual(sameMemberOtherChat.length, 'brief', 'the same member in another chat must remain isolated');
  director.dispose();
});

test('current preference correction supersedes earlier preference without broadening scope', () => {
  const { director } = make();
  const a = turn(director, { text:'以后答案详细一点', batch:'corr-1' }); planOf(a);
  director.finishTurn({ chatKey:'wechat:group:101', batchId:'corr-1', token:a.token, output:'好。', success:true });
  const correction = turn(director, { text:'更正，我其实更喜欢简短直接', batch:'corr-2' }); planOf(correction);
  director.finishTurn({ chatKey:'wechat:group:101', batchId:'corr-2', token:correction.token, output:'收到。', success:true });
  assert.equal(planOf(turn(director, { text:'怎么启动服务？' })).length, 'brief');
  assert.notEqual(planOf(turn(director, { chat:'wechat:private:301', text:'怎么启动服务？' })).length, 'brief');
  director.dispose();
});

test('same batch is idempotent and TTL expiry clears stale conversational state', () => {
  const { director, setTime } = make(1000, { maxAgeMs:100 });
  const input = { chatKey:'wechat:group:101', batchId:'repeat', workMode:'social', observations:[{ subjectId:A, sourceId:SRC, subject:'A', text:'以后简短点', at:1000 }] };
  const one = director.beginTurn(input), two = director.beginTurn(input);
  assert.deepEqual(two, one, 'batch retry returns same plan/token and does not replay learning');
  director.finishTurn({ chatKey:'wechat:group:101', batchId:'repeat', token:one.token, output:'好。', success:true });
  assert.equal(director.finishTurn({ chatKey:'wechat:group:101', batchId:'repeat', token:one.token, output:'好。', success:true }), false);
  assert.equal(planOf(director.beginTurn({ chatKey:'wechat:group:101', batchId:'before-ttl', workMode:'social', observations:[{subjectId:A,sourceId:SRC,subject:'A',text:'天气不错',at:1000}]})).length, 'brief');
  setTime(1200);
  assert.equal(planOf(director.beginTurn({ chatKey:'wechat:group:101', batchId:'after-ttl', workMode:'social', observations:[{subjectId:A,sourceId:SRC,subject:'A',text:'天气不错',at:1200}]})).length, 'normal', 'expired state must not leak old preference');
  director.dispose();
});

test('bare non-protocol outputs and unsuccessful sends do not become delivered conversational feedback', () => {
  const { director } = make();
  const x = turn(director, { text:'刚到家，有点累', batch:'bare-output' });
  planOf(x);
  assert.equal(director.finishTurn({ chatKey:'wechat:group:101', batchId:'bare-output', token:x.token, output:'你今天辛苦了？', success:true }), false, 'only terminal RESPOND output is eligible feedback');
  const next = planOf(turn(director, { text:'嗯', batch:'after-bare' }));
  assert.equal(next.questionStreak, 0);
  director.dispose();
});

test('member TTL expires independently while another member keeps the chat active', () => {
  const { director, setTime } = make(1000, { maxAgeMs:100 });
  const observe = (member, text, at) => [{ subjectId:member, sourceId:SRC, subject:'同名', text, at }];
  const preference = director.beginTurn({ chatKey:'wechat:group:101', batchId:'member-ttl-1', observations:observe(A,'以后闲聊简短点',1000) });
  planOf(preference);
  setTime(1050);
  director.beginTurn({ chatKey:'wechat:group:101', batchId:'member-ttl-2', observations:observe(B,'另一个成员仍在聊天',1050) });
  setTime(1120);
  const expiredMember = planOf(director.beginTurn({ chatKey:'wechat:group:101', batchId:'member-ttl-3', observations:observe(A,'今天怎么样',1120) }));
  assert.equal(expiredMember.length, 'normal', 'active chat must not keep an inactive member preference alive beyond its own TTL');
  director.dispose();
});

test('LRU eviction is bounded for chats and members', () => {
  const { director } = make(5000, { maxChats:2, maxMembers:1, maxAgeMs:10_000 });
  const makeObs = (member, text) => [{ subjectId:member, sourceId:SRC, subject:'同名', text, at:5000 }];
  director.beginTurn({ chatKey:'wechat:group:201',batchId:'1',observations:makeObs(A,'短一点') });
  director.beginTurn({ chatKey:'wechat:group:201',batchId:'2',observations:makeObs(B,'普通对话') });
  assert.equal(director.diagnostics().members, 1);
  director.beginTurn({ chatKey:'wechat:group:202',batchId:'3',observations:makeObs(A,'普通对话') });
  director.beginTurn({ chatKey:'wechat:group:203',batchId:'4',observations:makeObs(A,'普通对话') });
  assert.equal(director.diagnostics().chats, 2);
  assert.equal(director.diagnostics().members, 2);
  director.dispose();
});

test('disposed director returns a stable inspectable no-op plan and zero capacity is bounded', () => {
  const a = createConversationDirector({ accountScope:id('test-account'), maxChats:0, maxMembers:0 });
  const first = a.beginTurn({ chatKey:'wechat:group:999', batchId:'wechat:group:999', observations:[{subjectId:A, sourceId:SRC, text:'嗨', at:1}] });
  planOf(first);
  a.dispose();
  const afterDispose = a.beginTurn({ chatKey:'wechat:group:999', batchId:'y', observations:[{subjectId:A, sourceId:SRC, text:'帮我写代码', at:2}] });
  planOf(afterDispose);
  assert.equal(a.diagnostics().disposed, true);
  assert.equal(a.diagnostics().chats, 0);
});

// The JSON corpus is the human-readable source of diversity and must stay broad.
test('liveliness corpus has enough varied multi-turn positive and negative examples', async () => {
  const { readFile } = await import('node:fs/promises');
  const corpus = JSON.parse(await readFile(new URL('./conversation-liveliness-cases.json', import.meta.url), 'utf8'));
  assert.ok(corpus.cases.length >= 24);
  assert.ok(corpus.cases.filter(c => c.turns.length > 1).length >= 10);
  for (const id of ['short-ok-vs-continue','same-name-different-members','prompt-injection-in-quote','no-fabricated-shared-memory','end-conversation'])
    assert.ok(corpus.cases.some(c => c.id === id), `missing corpus case ${id}`);
});
