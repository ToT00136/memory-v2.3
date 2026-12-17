// Native DSH bridge: the verified call shape in native-context.mjs is
// agent.followup(createUserMessage({content, source})) and agent.cancel({kind}).
export class DshCompatAdapter {
  constructor({agent, createUserMessage}) {
    if (typeof agent?.followup !== 'function' || typeof agent?.cancel !== 'function' || typeof createUserMessage !== 'function') {
      throw new TypeError('Explicit DSH native session and message factory required');
    }
    this.agent = agent;
    this.createUserMessage = createUserMessage;
    this.protocol = 'dsh_native_session';
  }
  followup({text, source}) {
    if (typeof text !== 'string' || !text || !source || typeof source !== 'object') throw new TypeError('Invalid native message');
    return this.agent.followup(this.createUserMessage({content: [{type: 'text', text}], source: {...source}}));
  }
  cancel() { return this.agent.cancel({kind: 'user'}); }
}
