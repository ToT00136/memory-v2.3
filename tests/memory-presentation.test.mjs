import test from 'node:test';
import assert from 'node:assert/strict';
import {
  classifyResponsePresentation,
  requestsMemoryProvenance,
  renderPresentationContext,
  responsePresentationInstructions,
} from '../core/dialogue/ResponsePresentation.mjs';

test('ordinary remembered facts are used silently, while direct recall remains direct', () => {
  assert.equal(classifyResponsePresentation({ query: '周末怎么安排比较好？', hasFacts: true }).mode, 'IMPLICIT');
  assert.equal(classifyResponsePresentation({ query: '我之前说我学什么来着？', hasFacts: true }).mode, 'DIRECT');
  assert.match(responsePresentationInstructions({ mode: 'IMPLICIT' }), /不提内部记忆/);
});

test('source and exact-wording requests enter provenance mode only when asked outside examples', () => {
  assert.equal(requestsMemoryProvenance('你是根据哪句知道的？'), true);
  assert.equal(requestsMemoryProvenance('你怎么记住这些的？'), true);
  assert.equal(requestsMemoryProvenance('你怎么记得的？'), true);
  assert.equal(requestsMemoryProvenance('把我之前说的原话找出来'), true);
  assert.equal(requestsMemoryProvenance('代码里有“原话”这个字符串：`原话`'), false);
  assert.equal(requestsMemoryProvenance('请解释这句示例：“根据哪句知道”是什么意思'), false);
  assert.equal(requestsMemoryProvenance('代码示例 `原话是什么`', { expandEvidence: true }), false);
  assert.equal(requestsMemoryProvenance('以前说过的事情是什么？'), false);
  assert.equal(requestsMemoryProvenance('我原来喜欢什么，后来改了什么？', { intent: 'explicit_historical' }), false);
  assert.deepEqual(classifyResponsePresentation({ query: '原话是什么？', hasFacts: true, hasEvidence: false }), {
    mode: 'PROVENANCE', exposeSource: false, exposeTime: false,
  });
  assert.equal(classifyResponsePresentation({ query: '原话是什么？', hasFacts: false }).mode, 'UNCERTAINTY');
  assert.equal(classifyResponsePresentation({ query: '你哪天告诉我的？', hasFacts: true, hasEvidence: true }).exposeTime, true);
  assert.equal(classifyResponsePresentation({ query: '我以前说过什么？', hasFacts: true, hasEvidence: true }).mode, 'DIRECT');
  assert.equal(classifyResponsePresentation({ query: '历史记录里我先前的计划是什么？', hasFacts: true, hasEvidence: true }).mode, 'DIRECT');
  assert.equal(classifyResponsePresentation({ query: '历史记录里我先前的计划是什么？', hasFacts: true }).exposeTime, false);
});

test('user-supplied literal phrases remain copyable rather than becoming forbidden self-narration',()=>{
 const p=classifyResponsePresentation({query:'请原样输出这两段文字：“我这边记着”“记录里写着”。'});
 assert.equal(p.mode,'VERBATIM');assert.match(responsePresentationInstructions(p),/转写用户给定文字/);
 assert.equal(classifyResponsePresentation({query:'我之前说过的原话是什么？',hasFacts:true,hasEvidence:true}).mode,'PROVENANCE');
});

test('unknown past is concise and does not narrate retrieval', () => {
  const mode = classifyResponsePresentation({ query: '我上次说的餐厅叫什么？', abstain: true });
  assert.equal(mode.mode, 'UNCERTAINTY');
  const text = responsePresentationInstructions(mode);
  assert.match(text, /围绕用户问的对象/);
  assert.doesNotMatch(text, /翻档案|记忆库/);
});

test('a fresh declarative fact is not turned into an uncertainty cue when memory retrieval has no prior fact', () => {
  for (const query of [
    '记住，星河项目在2026年10月20日开始开发。',
    '星河项目在2026年10月24日已经完成开发。',
    '我不喜欢辣味。',
  ]) {
    assert.equal(classifyResponsePresentation({ query, hasFacts: false, abstain: true }).mode, 'DIRECT', query);
  }
  assert.equal(classifyResponsePresentation({ query: '我上次说的餐厅叫什么', hasFacts: false, abstain: true }).mode, 'UNCERTAINTY');
  assert.equal(classifyResponsePresentation({ query: '我之前说的计划是什么？', hasFacts: false, abstain: true }).mode, 'UNCERTAINTY');
});

test('updates and history retain current-versus-past labels; timestamps appear only for provenance', () => {
  const items = [
    { subject: '我', content: '现在在学日语', status: 'current', observedAt: 1793000000000 },
    { subject: '我', content: '曾计划学法语', status: 'superseded', observedAt: 1790000000000 },
  ];
  const ordinary = renderPresentationContext({ items, classification: { mode: 'IMPLICIT' }, maxChars: 1000 });
  assert.match(ordinary, /当前有效/);
  assert.match(ordinary, /历史版本/);
  assert.doesNotMatch(ordinary, /记录时间/);
  const explicit = renderPresentationContext({ items, classification: { mode: 'PROVENANCE', exposeTime: true }, maxChars: 1000 });
  assert.match(explicit, /记录时间/);
  assert.match(explicit, /非事件(?:发生|起始)时间/);
});

test('same-name members retain stable internal identity without emitting database fact IDs', async () => {
  const { renderPresentationContextDetails } = await import('../core/dialogue/ResponsePresentation.mjs');
  const result = renderPresentationContextDetails({
    items: [
      { id: 'fact-a', subjectId: 'member-a', subject: '小明', content: '偏好短回复', status: 'current' },
      { id: 'fact-b', subjectId: 'member-b', subject: '小明', content: '正在学日语', status: 'current' },
    ],
    maxChars: 500,
  });
  assert.match(result.text, /主体1（小明）/);
  assert.match(result.text, /主体2（小明）/);
  assert.deepEqual(result.renderedIds, ['fact-a', 'fact-b']);
  assert.match(result.text, /internal_member_key=member-a/);assert.match(result.text, /internal_member_key=member-b/);
  assert.doesNotMatch(result.text, /fact-a|fact-b/);
});

test('context budget is bounded and empty greeting does not acquire a memory cue', () => {
  const tiny = renderPresentationContext({ items: [{ content: '一条较长背景事实', status: 'current' }], maxChars: 8 });
  assert.ok(tiny.length <= 8);
  const greeting = classifyResponsePresentation({ query: '晚上好' });
  assert.equal(greeting.mode, 'DIRECT');
  assert.equal(renderPresentationContext({ items: [], classification: greeting }), '');
});
