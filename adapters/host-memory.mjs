// Shared opt-in host boundary for WeChat, QQ and DSH. No state/config discovery.
import {MemoryClient} from '../sdk/js/index.mjs';

export function createHostMemory({host, legacy, enabled = false, client, baseUrl, tokenProvider,
  binding, ownerLease, verifyEvent, fetch: fetcher} = {}) {
  if (!['wechat', 'qq', 'dsh'].includes(host) || typeof legacy !== 'function' || typeof enabled !== 'boolean') {
    throw new TypeError('Explicit host and legacy callback required');
  }
  if (enabled && (!binding?.scope || !Array.isArray(binding.subjectIds) || !binding.subjectIds.length || typeof ownerLease !== 'function')) {
    throw new TypeError('v2 requires registered scope, subjects and shared owner lease');
  }
  const sdk = enabled ? (client ?? new MemoryClient({baseUrl, tokenProvider, fetch: fetcher})) : null;
  const methods = {remember:'remember', recall:'recall', forget:'forget', 'revoke-source':'revoke',
    'working-set':'workingSet', evidence:'evidence', 'source-status':'sourceStatus'};
  async function call(operation, payload) {
    if (!methods[operation]) throw new TypeError('Unsupported memory operation');
    if (!enabled && !ownerLease) return legacy(operation, payload);
    return ownerLease(async owner => {
      if (owner === 'frozen') throw new Error('MEMORY_OWNER_FROZEN');
      if (owner === 'legacy') return legacy(operation, payload);
      if (owner !== 'v2' || !enabled) throw new Error('MEMORY_OWNER_MISMATCH');
      payload = structuredClone(payload);
      if (['recall','working-set','evidence'].includes(operation)) payload.subjectIds ??= [...binding.subjectIds];
      if (JSON.stringify(Object.entries(payload.scope ?? {}).sort()) !== JSON.stringify(Object.entries(binding.scope).sort())) throw new Error('MEMORY_SCOPE_MISMATCH');
      const subjects = [...(payload.subjectIds ?? []), ...(payload.items ?? []).map(x => x.subjectId),
        ...(payload.sourceRecords ?? []).map(x => x.subjectId), ...(payload.sourceRefs ?? []).map(x => x.subjectId),
        ...(payload.selectors ?? []).map(x => x.subjectId), ...(payload.selector?.subjectIds ?? []),
        ...(payload.subjectId ? [payload.subjectId] : [])];
      if (subjects.some(s => !binding.subjectIds.includes(s))) throw new Error('MEMORY_SUBJECT_MISMATCH');
      // No fallback to legacy on v2 timeout, rejection or uncertain commit.
      return sdk[methods[operation]](payload);
    });
  }
  async function rememberEvent(raw, {selectedContent, expectedGeneration, kind = 'fact'} = {}) {
    if (!enabled || typeof verifyEvent !== 'function') throw new Error('VERIFIED_EVENT_REQUIRED');
    const event = await verifyEvent(raw);
    if (!event || event.host !== host || event.conversationId !== binding.conversationId ||
        !binding.subjectIds.includes(event.subjectId) || typeof event.sourceId !== 'string' ||
        !Number.isFinite(Date.parse(event.observedAt))) throw new Error('EVENT_BINDING_MISMATCH');
    const ref = {subjectId:event.subjectId, sourceId:event.sourceId};
    return call('remember', {scope:binding.scope, expectedGeneration, idempotencyKey:event.sourceId,
      items:[{subjectId:event.subjectId, kind, content:selectedContent, sourceRefs:[ref]}],
      sourceRecords:[{...ref, kind:'host_event', content:event.content, observedAt:event.observedAt}]});
  }
  return Object.freeze({call, rememberEvent, mode:enabled ? 'owner-controlled-v2' : 'legacy'});
}

// Existing native social host lifecycle, shared by WeChat/QQ and DSH. The
// verified observations and item selector are injected by the trusted host;
// this adapter never instantiates a provider or mines arbitrary message text.
export function createV2TurnBridge({configuration, legacyFactory, render}) {
  const {bindingForChat, ownerLease, verifyObservations, selectItems, client} = configuration;
  if (typeof bindingForChat !== 'function' || typeof ownerLease !== 'function' ||
      typeof verifyObservations !== 'function' || !client) throw new TypeError('Incomplete trusted v2 host registration');
  let legacy, disposed = false, lastError = null;
  const pending = new Set(), epochs = new Map();
  const route = (method, key, args, run) => {
    if (disposed) throw new Error('MEMORY_DISPOSED');
    const binding = bindingForChat(key);
    if (!binding?.scope || !binding.subjectMap) throw new Error('MEMORY_CHAT_NOT_REGISTERED');
    return ownerLease(key, async owner => {
      if (owner === 'legacy') return (legacy ??= legacyFactory())[method](key, ...args);
      if (owner !== 'v2') throw new Error('MEMORY_OWNER_FROZEN');
      return run(binding);
    });
  };
  const observations = async (key, input, binding) => {
    const result = await verifyObservations(key, input);
    if (!Array.isArray(result) || result.length > 96 || result.some(o => !binding.subjectMap[o.subjectId] ||
      typeof o.sourceId !== 'string' || typeof o.text !== 'string' || !Number.isFinite(o.at))) throw new Error('UNVERIFIED_OBSERVATIONS');
    return result;
  };
  const subject = (binding, id) => {
    const value = binding.subjectMap[id];
    if (!value) throw new Error('MEMORY_SUBJECT_MISMATCH');
    return value;
  };
  const bridge = {
    recallTurn(key, input, batchId, options = {}) {
      return route('recallTurn', key, [input, batchId, options], async binding => {
        const obs = await observations(key, input, binding);
        const subjects = [...new Set(obs.map(o => subject(binding, o.subjectId)))];
        if (!subjects.length) return {text:'', generation:null, subjectIds:[], items:[], diagnostics:{mode:'v2', count:0}};
        const result = await client.recall({scope:binding.scope, subjectIds:subjects, perspective:options.perspective ?? 'self',
          query:obs.map(o => o.text).join(' ').slice(0,4000) || 'memory', limit:6});
        const reverse = Object.fromEntries(Object.entries(binding.subjectMap).map(([a,b]) => [b,a]));
        const items = result.data.items.map(item => ({...item, id:item.memoryId, subjectId:reverse[item.subjectId],
          sourceIds:item.provenance.map(r => r.sourceId),
          src:[...((item.retrievalSignals?.lexicalHit || item.retrievalSignals?.partialHit) ? ['fts'] : []),
               ...(item.retrievalSignals?.semanticScore != null ? ['dense'] : [])]}));
        const rendered = render ? render({items, maxChars:1800}) : {text:items.map(i => i.content).join('\n').slice(0,1800), renderedIds:items.map(i => i.id)};
        const text = rendered.text;
        return {text, items, generation:result.memoryGeneration, subjectIds:obs.map(o => o.subjectId),
          contextItemIds:rendered.renderedIds, diagnostics:{mode:'v2', count:items.length}, v2Scope:binding.scope};
      });
    },
    scheduleExtract(key, input, assistantText, batchId, recallState) {
      if (disposed || typeof selectItems !== 'function' || pending.size >= 64) return false;
      const epoch = epochs.get(key) ?? 0;
      const task = route('scheduleExtract', key, [input, assistantText, batchId, recallState], async binding => {
        const obs = await observations(key, input, binding);
        const selected = await selectItems({key, observations:obs, assistantText, batchId});
        if (!Array.isArray(selected) || selected.length > 12) throw new Error('INVALID_SELECTED_ITEMS');
        if (!selected.length || disposed || epoch !== (epochs.get(key) ?? 0)) return false;
        const used = new Map();
        const items = selected.map(item => ({subjectId:subject(binding,item.subjectId), kind:item.kind, content:item.content,
          ...(item.slot ? {slot:item.slot} : {}), sourceRefs:item.sourceIds.map(id => {
            const source = obs.find(o => o.sourceId === id && o.subjectId === item.subjectId);
            if (!source) throw new Error('UNVERIFIED_SOURCE');
            const ref = {subjectId:subject(binding,item.subjectId), sourceId:id};
            used.set(JSON.stringify(ref), {...ref, kind:'host_event', content:source.sourceText ?? source.text,
              observedAt:new Date(source.at).toISOString()});
            return ref;
          })}));
        const expectedGeneration = recallState?.generation ?? (await client.capabilities(binding.scope)).memoryGeneration;
        if (disposed || epoch !== (epochs.get(key) ?? 0)) return false;
        return client.remember({scope:binding.scope, expectedGeneration, idempotencyKey:batchId,
          items, sourceRecords:[...used.values()]});
      });
      pending.add(task);
      task.catch(error => { lastError = error.code ?? error.message; }).finally(() => pending.delete(task));
      return true; // Queue acceptance, not a durable-write receipt.
    },
    sourceStatus(key, input) {
      return route('sourceStatus', key, [input], async binding => {
        const revoked = [], groups = new Map();
        for (const ref of input) {
          const sid = subject(binding,ref.subjectId);
          if (!groups.has(sid)) groups.set(sid,new Set());
          groups.get(sid).add(ref.sourceId);
        }
        let generation = (await client.capabilities(binding.scope)).memoryGeneration;
        for (const [subjectId, ids] of groups) {
          const result = await client.sourceStatus({scope:binding.scope,subjectId,sourceIds:[...ids]});
          if (generation !== result.memoryGeneration) throw new Error('SOURCE_STATUS_CHANGED');
          revoked.push(...result.data.items.filter(x => x.status === 'revoked').map(x => x.sourceId));
        }
        if (generation !== (await client.capabilities(binding.scope)).memoryGeneration) throw new Error('SOURCE_STATUS_CHANGED');
        return {ok:true,generation,revokedSourceIds:revoked};
      });
    },
    async assertSourcesCurrent(key, refs) {
      const result = await bridge.sourceStatus(key,refs);
      if (result.revokedSourceIds.length) throw new Error('SOURCE_REVOKED');
      return result;
    },
    revokeSource(key, body) {
      bridge.invalidateSourceState(key);
      return route('revokeSource',key,[body],async binding => {
        const result = await client.revoke({scope:binding.scope,expectedGeneration:body.expectedGeneration,
          idempotencyKey:`revoke:${body.subjectId}:${body.sourceId}:${body.expectedGeneration}`,
          sourceRefs:[{subjectId:subject(binding,body.subjectId),sourceId:body.sourceId}]});
        return {ok:true,generation:result.memoryGeneration,...result.data};
      });
    },
    revalidateResident(key, state, args = {}) {
      return route('revalidateResident',key,[state,args],async binding => {
        if (state.generation !== (await client.capabilities(binding.scope)).memoryGeneration) {
          state.text='';state.items=[];state.contextItemIds=[];state.staleAfterRecall=true;
        }
        return state;
      });
    },
    invalidateSourceState(key) { epochs.set(key,(epochs.get(key) ?? 0)+1);legacy?.invalidateSourceState?.(key); },
    async drain() { await Promise.allSettled([...pending]);return lastError === null; },
    dispose() { disposed=true;legacy?.dispose(); },
    diagnostics() { return {mode:'v2-owner-controlled',queuedWrites:pending.size,lastErrorCode:lastError}; },
    growthEnabled() { return false; },
  };
  return bridge;
}
