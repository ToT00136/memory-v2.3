const TOOL_BLOCKS = new Set(['tool-call', 'tool_call', 'tool_use']);
const REASONING_BLOCKS = new Set(['reasoning', 'analysis', 'thinking']);
const RESERVED = /^(?:RESPOND|回复|SILENT|OBSERVE|DEFER|STICKER)(?:\s|[:：]|\[|$)/i;
const HIDDEN_OR_CONTROL = /<\/?(?:think|analysis|reasoning|tool_call|function_call)\b|<\|[^|]*(?:tool|function|analysis|reasoning)[^|]*\|>|\[\/?(?:tool|function)[_-]?call\b|\b(?:thinking|analysis|reasoning)\s*:|\[STICKER:|STICKER_LABELS:/i;

// Only callers holding a native completed-turn event may pass completed=true.
// Text supplied by RPC/request bodies is deliberately not an input to this API.
export function nativeReplyEnvelope({message, completed=false, workMode='social'}={}) {
  if (!completed || workMode !== 'social' || !message || message.toolCalls?.length) return null;
  const blocks = Array.isArray(message.content) ? message.content : [];
  if (!blocks.length || blocks.some(block => TOOL_BLOCKS.has(block?.type))) return null;
  if (blocks.some(block => !REASONING_BLOCKS.has(block?.type) && block?.type !== 'text')) return null;
  const text = blocks.filter(block => block.type === 'text' && typeof block.text === 'string').map(block => block.text).join('');
  if (!text.trim()) return null;
  const trimmed = text.trim();
  if (/^\[STICKER:[^\]\r\n]+\]$/.test(trimmed))
    return {text,replyEnvelope:{version:'native-reply-envelope-v1',source:'native-final-message',added:false}};
  if (HIDDEN_OR_CONTROL.test(text)) return null;
  if (/^(?:RESPOND|回复)\s*[:：]\s*\S/i.test(trimmed) || /^(?:SILENT|OBSERVE|DEFER)$/i.test(trimmed))
    return {text, replyEnvelope:{version:'native-reply-envelope-v1',source:'native-final-message',added:false}};
  // A malformed reserved protocol header is repair/fallback territory, not a
  // candidate for automatic promotion.
  if (RESERVED.test(trimmed)) return null;
  return {text:`RESPOND: ${text}`,replyEnvelope:{version:'native-reply-envelope-v1',source:'native-final-message',added:true}};
}
