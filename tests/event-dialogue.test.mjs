import test from 'node:test';
import assert from 'node:assert/strict';
import { naturalConversationInstructions } from '../core/dialogue/ResponseStyle.mjs';

test('event progression is not presumed to be a correction, and no unsupported follow-up promise is made', () => {
  const prompt = naturalConversationInstructions();
  assert.match(prompt, /新日期、后来进展或“已经完成”通常是同一事项的新时间节点/);
  assert.match(prompt, /只有明确撤回、纠正或互斥事实才按更正处理/);
  assert.match(prompt, /只有当前确实具备并已安排相应功能/);
  assert.match(prompt, /陈述过去\/现在的事实不等于授权或设立未来承诺/);
});

test('event guidance preserves natural, non-template responses and the existing persona', () => {
  const prompt = naturalConversationInstructions();
  assert.match(prompt, /保留现有角色的身份、性格、关系和幽默/);
  assert.match(prompt, /不必用撒娇和动作旁白替代内容/);
  assert.match(prompt, /别固定以“好的\/当然\/我理解你的感受”开头/);
  assert.doesNotMatch(prompt, /每次回复必须/);
});
