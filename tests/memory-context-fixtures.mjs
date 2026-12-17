import {composeMemoryContext} from '../core/dialogue/MemoryContext.mjs';

export const SUBJECT = 'a'.repeat(64);
export const FACTS = [
  ['m1', '星河项目开始准备', '2026-10-20'],
  ['m2', '星河项目开始设计', '2026-10-21'],
  ['m3', '星河项目完成初审', '2026-10-22'],
  ['m4', '星河项目进入开发', '2026-10-23'],
  ['m5', '星河项目完成联调', '2026-10-24'],
  ['m6', '星河项目完成复审', '2026-10-25'],
].map(([id, content, date]) => ({
  id, subjectId: SUBJECT, subject: '测试用户', topicKey: '星河项目',
  content, status: 'current',
  temporal: {text: date, eventStart: date, eventEnd: date, precision: 'day'},
}));
export const LINKS = [
  {seedId: 'm1', memoryId: 'm3', subjectId: SUBJECT, anchor: '星河项目',
   linkType: 'shared_topic', relation: 'after', timeBasis: 'event',
   seedEventStart: '2026-10-20', eventStart: '2026-10-22'},
  {seedId: 'm2', memoryId: 'm6', subjectId: SUBJECT, anchor: '星河项目',
   linkType: 'shared_topic', relation: 'after', timeBasis: 'event',
   seedEventStart: '2026-10-21', eventStart: '2026-10-25'},
];
export function input(name, cap = 5) {
  const count = name === 'f1' ? 3 : 6;
  return {items: FACTS.slice(0, count), links: name === 'f3' ? LINKS : [],
    maxItems: cap, associationLimit: 2, maxChars: 1800, query: '星河项目进展如何？'};
}
export function render(name, cap = 5) { return composeMemoryContext(input(name, cap)); }
