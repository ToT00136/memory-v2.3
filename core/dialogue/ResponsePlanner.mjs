/**
 * Low-cost, ephemeral conversation steering. This module never rewrites model
 * output, persists chat text, calls a model, or changes the persona file.
 */
import {memoryGroundingCue} from './EvidenceUsage.mjs';
import {classifyResponsePresentation,responsePresentationInstructions} from './ResponsePresentation.mjs';
const DEFAULT_TTL = 6 * 60 * 60 * 1000;
const MAX_TEXT = 1200;
const INTENTS = new Set([
  'technical_task', 'continuation', 'emotional_disclosure', 'banter',
  'greeting', 'short_ack', 'closing', 'repair', 'identity', 'direct_question', 'general_chat',
]);
const EMPTY_PLAN = Object.freeze({ intent: 'general_chat', responseMode: 'social', length: 'normal', followUp: 'none', tone: 'contextual', allowBanter: false, avoidAddressOwner: false, suppressRepeatedOpener: false, suppressRoleMotifs: false, questionStreak: 0, primarySubjectId: null });

const str = (v, n = 4000) => typeof v === 'string' ? v.slice(0, n) : '';
const cleanId = v => typeof v === 'string' && /^[a-f\d]{64}$/i.test(v) ? v.toLowerCase() : '';
const norm = s => str(s).trim().replace(/\s+/g, ' ');

function intentOf(text, workMode, previousIntent = '') {
  const s = norm(text);
  if (!s) return workMode === 'assistant' ? 'technical_task' : 'general_chat';
  // Compound acknowledgements are common in natural chat ("嗯，谢谢。",
  // "好，收到"). Recognize only complete short turns, not a substring before
  // a new request.
  if (isCompoundAcknowledgement(s)) return 'short_ack';
  if (/(你怎么又|你又(叫我|把我|弄错|搞错|忘了|说)|我(刚)?说过|我说了.{0,16}(别这样|不要|别叫)|你(根本)?没听懂|你听错|你理解错|你弄错|不是我(说的|的意思)|别再(叫我|这样|用这个称呼)|怎么又叫我|别叫我.{0,12}(主人|宝贝|亲爱的|宝宝))/i.test(s)) return 'repair';
  if (/(你是(人|真人|机器人|AI)|你到底是谁|你有(没有)?真实经历|你真的经历过|你是真人吗)/i.test(s)) return 'identity';
  // Match a feeling even when the user gives a small amount of context first
  // (e.g. "刚下班，有点累"), without classifying ordinary task requests as
  // emotional disclosures.
  if (/(谢谢你听|想找人聊聊|(?:今天|刚才|刚刚|最近|这会儿|下班后|下班了)[^。！？!?]{0,24}(?:难受|累|烦|不开心|崩溃|焦虑|害怕|孤独|失落|难过|痛苦|撑不住|一个人|没人陪)|我(?:最近|今天|这会儿)?[^。！？!?]{0,16}(?:很|有点|特别)?(?:难受|累|烦|不开心|崩溃|焦虑|害怕|孤独|失落|难过|痛苦|撑不住|一个人)|有点烦|我不开心|考过啦|通过考试了|终于考过)/i.test(s)) return 'emotional_disclosure';
  if (/(哈哈|笑死|好耶|太逗了|成精了|梗|开个玩笑|你这也太)/i.test(s) && s.length < 240 && !/(帮我|请你|修复|实现|写代码|生成)/.test(s)) return 'banter';
  if (/^(早|早上好|晚上好|中午好|嗨|哈喽|你好|在吗)[！!。,.， ]*$/.test(s)) return 'greeting';
  if (/^(好|好的|嗯|嗯嗯|行|可以|收到|谢了|谢谢|懂了)([！!。,.， ]*)$/.test(s)) return 'short_ack';
  if (/(先这样|回头聊|晚安|拜拜|再见|我先去|不聊了|结束吧)([！!。,.， ]*)$/.test(s)) return 'closing';
  if (/^(好[，, ]*)?(继续|接着|往下)(写|做|说|讲|改|分析|跑|实现|写代码|把|剩下|余下|代码)|^(继续|接着)(吧|写|做|说|改|实现|把|剩下|余下)/.test(s)) return 'continuation';
  if (/^(继续|接着|往下)([！!。,.， ]*)$/.test(s)) return ['technical_task', 'continuation'].includes(previousIntent) ? 'continuation' : 'short_ack';
  if (workMode === 'assistant' || /(帮我|请你|定位|解释|分析|写代码|实现|修复|修改|生成|创建|运行|测试|排查|整理|总结|规划|步骤|TypeError|报错)/i.test(s)) return 'technical_task';
  if (/[?？]/.test(s) || /^(怎么|为什么|为啥|如何|什么|哪|能不能|可以吗|是不是|是否)/.test(s)) return 'direct_question';
  return 'general_chat';
}

const ACK_PARTS = new Set([
  '好', '好的', '嗯', '嗯嗯', '行', '可以', '收到', '谢了', '谢谢', '谢谢你', '懂了', '明白',
  'ok', 'okay', 'thanks', 'thanks a lot', 'thank you', 'got it', 'understood',
]);
function isCompoundAcknowledgement(text) {
  const parts = norm(text).toLowerCase().replace(/[\r\n]+/gu,'，').split(/[，,、;；]+/u).map(part=>part.trim()).filter(Boolean);
  return parts.length > 0 && parts.every(part => ACK_PARTS.has(part.replace(/[。！？!?.~～]+$/u, '')));
}

function explicitlyRequestsQuestion(text) {
  return /(?:问我(?:一个)?问题|问问我|考考我|给我出(?:个|一道)?题|来个小测|ask me (?:a question|something)|quiz me)/i.test(norm(text));
}

function preferenceOf(text, current) {
  const s = norm(stripCode(text));
  const p = { ...current };
  if (/(短点|简短点|简单点|别长篇|不要长篇|少说点|精简一点|短一点|简短直接|喜欢简短|偏好简短)/.test(s)) p.length = 'short';
  if (/(详细点|展开说|多解释|说具体点|讲清楚|完整一点|喜欢详细|偏好详细)/.test(s)) p.length = 'detailed';
  if (/(别反问|不要反问|别总问我|不要总问问题|少问问题|不用每句都反问|不用每句都问|别每句都问|不要每句都问|别每句话都问|不要每句话都问)/.test(s)) p.questions = 'avoid';
  if (/(别叫我|不要叫我|不许叫我).{0,12}(主人|宝贝|亲爱的|宝宝)/.test(s)) p.forbiddenAddress = true;
  if (/(怎么又叫我|你又叫我|别叫我|我说了).{0,16}(主人|宝贝|亲爱的|宝宝)|(主人|宝贝|亲爱的|宝宝).{0,16}(别这样|别叫我|不喜欢)/.test(s)) p.forbiddenAddress = true;
  if (/(别开玩笑|不要开玩笑|严肃点|正经点|别接梗)/.test(s)) p.humor = 'avoid';
  if (/(少用|少说|少講|少讲|减少|降下来|别再|不要再|别总|不要总|别老|不要老|一口一个|正常说话|自然一点).{0,24}(本鲸|本鯨|尾巴|人家|自称|口癖)|(别|不要|不喜欢|不想|希望.{0,4}(少|降低|减少)).{0,12}(?:老是|总是|频繁|反复|一口一个)?(?:说|用|提|加|重复).{0,12}(本鲸|本鯨|尾巴|人家|自称|口癖)|(本鲸|本鯨|尾巴|人家).{0,16}(太频繁|老是|总是|机械|重复|口癖)|(?:别|不要|不用).{0,8}(?:念|背|复述|重复)(?:角色)?设定|(?:别念|别背|别复述|不用复述)设定|正常聊|像正常聊天/.test(s)) p.roleMotifs = 'avoid';
  if (/(可以开玩笑|可以接梗|轻松点)/.test(s)) p.humor = 'allow';
  return p;
}

function explicitlyRequestsRoleMotif(text) {
  const full = norm(stripCode(text));
  const plain = norm(stripQuotedCode(text));
  if (/(不想|不喜欢|别|不要|不用|避免|少用|少说|减少|停止|不要再|别再).{0,20}(本鲸|本鯨|尾巴|人家|自称|口癖)/.test(full)) return false;
  // A quoted token is allowed only when unquoted surrounding text clearly asks
  // to use/include that token; quoted examples or pasted role instructions alone
  // never grant an exception to the rolling steering.
  const namedRequest = /(?:(?:这次|这句|这段|今天|就|请|给我|想听|想看|用|来点|加点).{0,18}(?:本鲸|本鯨|尾巴|人家|鲸鱼口吻|角色口吻|自称)|(?:本鲸|本鯨|尾巴|人家|鲸鱼口吻|角色口吻).{0,16}(?:说一句|说说|讲讲|自称|口吻|来一段|用一下|出现一次))/i.test(full);
  const quotedArgumentRequest = /(?:给我|来|写|说).{0,12}(?:一句|一段|一个).{0,10}(?:带|包含|用上).{0,8}(?:本鲸|本鯨|尾巴|人家)/i.test(full) && /(?:给我|来|写|说).{0,12}(?:一句|一段|一个).{0,10}(?:带|包含|用上)/i.test(plain);
  const topicalTailQuestion = /(?:你的|你那条|你这条|本鲸的).{0,10}尾巴|尾巴.{0,10}(?:你|本鲸)/.test(plain) && /[?？]|要是|如果|会不会|怎么/.test(plain);
  return (namedRequest && /(?:给我|想听|想看|请(?:你|给)|用|来点|加点|自称|口吻|说一句|说说|讲讲)/i.test(plain)) || quotedArgumentRequest || topicalTailQuestion;
}

function stripCode(text) {
  return str(text, 12000).replace(/```[\s\S]*?```/g, ' ').replace(/`[^`]*`/g, ' ');
}

function stripQuotedCode(text) {
  return stripCode(text)
    .replace(/[“「『][^”」』]*[”」』]/g, ' ')
    .replace(/"[^"]*"|‘[^’]*’/g, ' ');
}

function roleMotifCount(text) {
  // Examples, snippets, and reported user wording are not persona speech.
  const plain = stripQuotedCode(text);
  const usable = plain.replace(/(?:不再|不会再|不會再|别再|不要再|避免|不用|不说|不說|少用|少说|少說|减少|減少|别|不要).{0,10}(?:本鲸|本鯨|尾巴|人家)/gi, ' ');
  return (usable.match(/本鲸|本鯨|尾巴|人家/g) || []).length;
}

function isQuestionEnding(text) {
  // The final output may be a grammatical question even when the model uses a
  // full stop. Ignore code, quoted examples, and rhetorical standalone "呢".
  const plain = norm(stripQuotedCode(stripCode(text)));
  if (!plain) return false;
  if (/[?？]\s*["'”’）)]*\s*[。！!…~～]*\s*$/.test(plain)) return true;
  if (/(?:吗|么)\s*[。！!…~～]*\s*["'”’）)]*\s*$/.test(plain)) return true;
  return /(?:谁|什么|哪(?:里|儿|个|些|种|门)?|怎么|如何|为什么|为何|几点|几号|多久|多少|几岁)(?:.{0,5}(?:了|呢|来着|吗|么))?\s*[。！!…~～]*\s*["'”’）)]*\s*$/u.test(plain);
}

function observationList(input) {
  if (!Array.isArray(input)) return [];
  return input.map((o, index) => ({ o, index }))
    .filter(({ o }) => o && cleanId(o.subjectId ?? o.subjectId64hex) && cleanId(o.sourceId ?? o.sourceId64hex) && typeof o.text === 'string')
    .map(({ o, index }) => ({ subjectId: cleanId(o.subjectId ?? o.subjectId64hex), sourceId: cleanId(o.sourceId ?? o.sourceId64hex), text: str(o.text), at: Number.isFinite(o.at) ? o.at : 0, index }))
    .sort((a,b) => b.at - a.at || b.index - a.index)
    .map(({ index, ...o }) => o);
}

function buildText(intent, state, member, chatAgeMs, primarySubjectId = null, multiMember = false, suppressRoleMotifs = false, responseAct = 'respond') {
  const lines = ['[本轮表达提示：只作内部风格约束，不要复述或展示本段]', '最终回复必须以英文 RESPOND: 开头；需要沉默时仅输出 SILENT；本提示本身不展示。'];
  const prefs = member?.preferences || {};
  const rules = {
    technical_task: '把任务答完整并直接推进；需要时用结构和澄清，不为口语化牺牲信息。代码、命令或测试只有在本轮确实执行并拿到成功结果时才说“已运行/已通过/跑通”；只写出代码或测试步骤时要明确说尚未执行。',
    continuation: '沿当前上下文自然接着做，不把“继续”误当结束，不重讲已完成部分。',
    emotional_disclosure: '先回应对方刚说的具体处境；不诊断、不套鸡汤、不急着列清单。',
    banter: '可以顺着这个梗轻轻接一句；不强行玩梗，也不硬转成问答。',
    greeting: '自然问候即可；群聊里可以简短或安静，不做长自我介绍。',
    short_ack: '把它视为简短确认；用简短自然的承接即可，不为续聊再提问或追加服务邀请。若仍有进行中的工作，沿原任务继续。',
    closing: '友好收尾，不再抛新问题或服务邀请。',
    repair: '先准确改正刚才的问题，简短承认偏差即可；不要连环道歉，也不要重复触发不喜欢的称呼/做法。',
    identity: '如实说明身份和能力；不冒充真人，不编造现实经历。',
    direct_question: '先回答用户这次实际问的内容，所需解释说完就自然停住，不再加一个关于进度、偏好或下一步的新问题。只有对象或条件确实无法从当前消息和可用上下文确定、否则会答错时，才问一个最小澄清问题；能依据上下文回答就直接答。',
    general_chat: '顺着对方这句话的语境自然回应，不把闲聊强行改造成问答或任务。',
  };
  lines.push(`当前意图=${intent}；${rules[intent] || rules.direct_question}`);
  if (responseAct === 'elicit') lines.push('用户明确邀请你向他提问或出题；照此请求问一个贴题的问题，不额外叠加第二个问题。');
  if (intent === 'technical_task' || intent === 'continuation') lines.push('需要代码或配置时，保留可用语法、换行和缩进，并用 fenced code block 包住正文；RESPOND: 前缀放在代码围栏外。禁止外层 Markdown 包装不等于禁止代码块；没有实际工具时直接给代码，不伪造工具调用标签。');
  if (multiMember && primarySubjectId) lines.push(`焦点主体ID=${primarySubjectId}；本提示仅适用于此成员。实际回应对象仍依据@、引用及本轮任务确定，不因本提示改变；后来一句玩笑不能覆盖其他成员尚未完成的任务。`);
  if (prefs.length === 'short') lines.push('用户明确偏好简短，优先压缩；技术任务的关键步骤仍需完整。');
  if (prefs.length === 'detailed') lines.push('用户明确偏好展开说明，提供必要细节，不为短而短。');
  if (prefs.questions === 'avoid' && responseAct !== 'elicit' && intent !== 'technical_task' && intent !== 'continuation') lines.push('用户明确不喜欢反问；除真正阻塞任务外，不以问题结尾。');
  if (prefs.forbiddenAddress) lines.push('用户明确禁止某些亲昵称呼，不使用主人、宝贝等称呼。');
  if (prefs.humor === 'avoid') lines.push('用户明确偏好严肃表达，不开玩笑或接梗。');
  if (prefs.humor === 'allow' && intent === 'banter') lines.push('用户允许轻松接梗，但仍避免机械口头禅。');
  if (member?.recentQuestionEnds >= 2 && intent !== 'technical_task') lines.push('近期生成的回复连续以问题收尾；这只用于调整表达，不据此声称已送达、已经问过或对方已经回答。若本轮已有足够依据回答，就答完自然停住；只在关键对象不明、会造成事实错误时澄清，不为续聊添问题。');
  if (member?.repeatedOpenings >= 1) lines.push('近期回复开头有重复；换成直接回应内容，不使用固定开场。');
  if (suppressRoleMotifs) lines.push(prefs.roleMotifs === 'avoid' ? '用户明确希望减少本鲸、尾巴、人家一类自称或角色口癖；正常对话以回应具体内容为主，不主动重复这些说法，只有本轮明确点名要求相关角色表达时才顺着回应。' : '近期最终回复里本鲸、尾巴、人家一类角色自称或口癖出现偏密；本轮优先回应具体内容，少写自我旁白和舞台指示，不刻意补角色口头禅；若用户本轮明确点名要相关角色表达，可自然回应。');
  if (chatAgeMs > 30 * 60 * 1000) lines.push('这是较长间隔后的重逢；可自然承接已有相关上下文，不声称一直等待或持续关注。');
  return lines.join('\n').slice(0, MAX_TEXT);
}

export function createConversationDirector({ accountScope, now = Date.now, maxChats = 128, maxMembers = 32, maxAgeMs = DEFAULT_TTL } = {}) {
  const scope = cleanId(accountScope);
  const chatCap = clampInt(maxChats, 128, 1, 4096);
  const memberCap = clampInt(maxMembers, 32, 1, 512);
  const ttl = clampInt(maxAgeMs, DEFAULT_TTL, 1, 30 * 24 * 60 * 60 * 1000);
  const chats = new Map();
  const batches = new Map();
  let disposed = false;
  let serial = 0;
  const clock = () => { try { const n = Number(now()); return Number.isFinite(n) ? n : Date.now(); } catch { return Date.now(); } };
  const touch = (map, key, value) => { map.delete(key); map.set(key, value); };
  const prune = (at) => {
    for (const [key, c] of chats) {
      for (const [memberId, member] of c.members) if (at - member.lastAt > ttl) c.members.delete(memberId);
      if (at - c.lastAt > ttl || c.members.size === 0) chats.delete(key);
    }
    while (chats.size > chatCap) chats.delete(chats.keys().next().value);
    for (const [key, b] of batches) if (at - b.at > ttl) batches.delete(key);
    while (batches.size > chatCap * 4) batches.delete(batches.keys().next().value);
  };
  function beginTurn({ chatKey, batchId, observations = [], workMode = 'social' } = {}) {
    if (disposed) return { text: '', plan: { ...EMPTY_PLAN }, token: '' };
    const at = clock(); prune(at);
    const chat = str(chatKey, 512), batch = str(batchId, 256);
    if (!scope || !/^wechat:(?:group|private):[1-9]\d{0,15}$/.test(chat) || !batch) return { text: '', plan: { ...EMPTY_PLAN }, token: '' };
    const batchKey = `${scope}\0${chat}\0${batch}`;
    if (batches.has(batchKey)) { const prior = batches.get(batchKey); touch(batches, batchKey, prior); return prior.result; }
    let c = chats.get(chat);
    if (!c) c = { lastAt: at, members: new Map() };
    const obs = observationList(observations);
    const primary = obs[0] || null;
    let member = null;
    // Apply explicit preferences in chronological/input order for every member;
    // the final focus still follows the newest observation selected above.
    for (const observation of obs.slice().reverse()) {
      let observedMember = c.members.get(observation.subjectId);
      if (!observedMember) observedMember = { preferences: {}, recentQuestionEnds: 0, repeatedOpenings: 0, openings: [], outputs: [], lastAt: at, lastIntent: '' };
      observedMember.preferences = preferenceOf(observation.text, observedMember.preferences);
      observedMember.lastAt = at;
      touch(c.members, observation.subjectId, observedMember);
      while (c.members.size > memberCap) c.members.delete(c.members.keys().next().value);
    }
    member = primary ? c.members.get(primary.subjectId) : null;
    const sourceText = primary?.text || '';
    const intent = INTENTS.has(intentOf(sourceText, workMode, member?.lastIntent)) ? intentOf(sourceText, workMode, member?.lastIntent) : 'general_chat';
    const preferences = member?.preferences || {};
    const task = intent === 'technical_task' || intent === 'continuation' || workMode === 'assistant';
    const askedForQuestion = explicitlyRequestsQuestion(sourceText);
    const responseAct = askedForQuestion ? 'elicit' : intent === 'direct_question' ? 'answer' : intent === 'short_ack' ? 'acknowledge' : intent === 'technical_task' || intent === 'continuation' ? 'execute' : intent === 'closing' ? 'close' : 'respond';
    const questionPolicy = askedForQuestion ? 'requested' : preferences.questions === 'avoid' ? 'none' : task ? 'blocking_only' : intent === 'direct_question' ? 'blockers_only' : ['short_ack','greeting','closing'].includes(intent) ? 'none' : 'only_if_materially_helpful';
    const detailed = preferences.length === 'detailed';
    const plan = {
      intent,
      responseAct,
      questionPolicy,
      responseMode: task ? 'task' : 'social',
      length: task ? (detailed ? 'detailed' : 'task_complete') : preferences.length === 'short' ? 'brief' : detailed ? 'detailed' : 'normal',
      followUp: questionPolicy === 'requested' || questionPolicy === 'blocking_only' || questionPolicy === 'blockers_only' ? 'essential_only' : questionPolicy === 'only_if_materially_helpful' ? 'optional' : 'none',
      tone: intent === 'emotional_disclosure' ? 'warm_specific' : intent === 'repair' ? 'plain_corrective' : intent === 'banter' ? 'light_if_natural' : intent === 'identity' ? 'honest_plain' : 'contextual',
      allowBanter: preferences.humor !== 'avoid' && (intent === 'banter' || preferences.humor === 'allow'),
      avoidAddressOwner: preferences.forbiddenAddress === true,
      suppressRepeatedOpener: (member?.repeatedOpenings || 0) >= 1,
      suppressRoleMotifs: !!member && member.preferences.roleMotifs === 'avoid',
      questionStreak: member?.recentQuestionEnds || 0,
      primarySubjectId: primary?.subjectId || null,
    };
    if (!task && plan.questionStreak >= 2 && !askedForQuestion) plan.followUp = 'none';
    if (member) member.lastIntent = intent;
    const token = `${++serial}-${at}`;
    const explicitMotifRequest = explicitlyRequestsRoleMotif(sourceText);
    const motifRecent = (member?.outputs || []).slice(-3).filter(x => x.roleMotif).length >= 2;
    const suppressRoleMotifs = !!member && !explicitMotifRequest && (member.preferences.roleMotifs === 'avoid' || motifRecent);
    plan.suppressRoleMotifs = suppressRoleMotifs;
    const expressionText = buildText(intent, c, member, at - c.lastAt, primary?.subjectId || null, obs.length > 1, suppressRoleMotifs, responseAct);
    const grounding=memoryGroundingCue(primary?[primary]:[]);
    const groundingCue=grounding.kind==='ordinary'?'':`\n${grounding.text}`;
    const presentation = classifyResponsePresentation({ query: sourceText });
    const presentationCue = ['PROVENANCE','VERBATIM'].includes(presentation.mode) ? responsePresentationInstructions(presentation) : '';
    const everydayCue = explicitMotifRequest ? '' : '\n先接对方的具体内容，不另起角色旁白；第一人称自然用“我”或省略，不主动补本鲸、人家、尾巴、机房或饭饭。多人消息不混成同一人的经历或更正。' + (presentationCue ? ` ${presentationCue}` : '');
    const memberCue = chat.includes(':group:')&&primary?'\n这一轮回答最新发言人；前面其他发言人的经历不是当前这个人的经历。直接接发言内容，不插入辨认发言人的旁白。':'';
    const casualCue = !task&&['general_chat','banter','emotional_disclosure','short_ack'].includes(intent)?'\n轻松接话不需要编自己的线下见闻；没有来源就不说今天看见、刚去过或亲身做过。想讲趣事可用假设或想象，不伪装亲历。':'';
    const result = { text: (expressionText + everydayCue + groundingCue + memberCue + casualCue).slice(0, MAX_TEXT), plan, token };
    c.lastAt = at; touch(chats, chat, c);
    batches.set(batchKey, { at, result, memberId: primary?.subjectId || '', chat, token, finalized: false });
    prune(at);
    return result;
  }
  function finishTurn({ chatKey, batchId, token, output, success = true } = {}) {
    if (disposed || success !== true) return false;
    const chat = str(chatKey, 512), batch = str(batchId, 256);
    if (!scope || !/^wechat:(?:group|private):[1-9]\d{0,15}$/.test(chat) || !batch) return false;
    const key = `${scope}\0${chat}\0${batch}`, entry = batches.get(key);
    if (!entry || entry.finalized || !token || entry.token !== token || entry.chat !== chat || !entry.memberId) return false;
    const rawOutput = str(output, 12000);
    if (!/^RESPOND:\s*/i.test(rawOutput)) return false;
    let featureText = rawOutput.replace(/^RESPOND:\s*/i, '');
    // Ignore valid protocol metadata only for feature extraction; the original
    // assistant output remains untouched in the caller's send path.
    const metadataAt = featureText.lastIndexOf('STICKER_LABELS:');
    if (metadataAt >= 0) {
      const metadata = featureText.slice(metadataAt + 'STICKER_LABELS:'.length).trim();
      try {
        JSON.parse(metadata);
        featureText = featureText.slice(0, metadataAt);
      } catch { /* malformed suffix is user-visible text, so keep it */ }
    }
    featureText = featureText.replace(/(?:\s*\[STICKER:[A-Z0-9_-]+\])+\s*$/i, '');
    const out = norm(featureText);
    if (!out || /^SILENT\s*$/i.test(out) || /^(?:\[?(?:tool|function)[ _-]?call\]?|<tool_call>)/i.test(out) || out.length < 2) return false;
    entry.finalized = true;
    const c = chats.get(chat), member = c?.members.get(entry.memberId);
    if (!member) return false;
    const question = isQuestionEnding(featureText);
    member.recentQuestionEnds = question ? Math.min(3, member.recentQuestionEnds + 1) : 0;
    const opening = out.slice(0, 6).replace(/[，。！？!?,、\s]/g, '').slice(0, 4);
    member.openings.push(opening);
    member.openings = member.openings.slice(-4);
    member.repeatedOpenings = member.openings.length >= 3 && member.openings.slice(-3).every(v => v && v === member.openings.at(-1)) ? Math.min(3, member.repeatedOpenings + 1) : 0;
    const roleMotif = roleMotifCount(out) > 0;
    member.outputs.push({ at: clock(), question, opening, roleMotif });
    member.outputs = member.outputs.slice(-4);
    return true;
  }
  function dispose() { disposed = true; chats.clear(); batches.clear(); }
  function diagnostics() { return { accountScopeConfigured: !!scope, chats: chats.size, members: [...chats.values()].reduce((n,c) => n + c.members.size, 0), pendingOrRecentBatches: batches.size, disposed }; }
  return { beginTurn, finishTurn, dispose, diagnostics };
}

function clampInt(value, fallback, min, max) {
  const n = Number(value);
  if (!Number.isFinite(n)) return fallback;
  return Math.min(max, Math.max(min, Math.floor(n)));
}

export default createConversationDirector;
