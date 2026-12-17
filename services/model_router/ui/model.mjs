// Shared pure form logic; no DOM, browser storage, provider calls or host discovery.
export const PROTOCOLS = {openai_chat:'OpenAI Compatible', anthropic_messages:'Anthropic Messages'};
export const ROUTE_NAMES = {'chat-default':'日常对话', reflection:'记忆反思', 'code-analysis':'代码分析'};
export const clone = value => structuredClone(value);
export const profileName = profile => profile.displayName?.trim() || profile.id;
export const scopeLabel = scope => `${scope.tenantId} / ${scope.workspaceId} / ${scope.namespace}`;
export class FormError extends Error {
  constructor(field, message) { super(message); this.field = field; }
}
function required(value, field, label, max = 256) {
  if (typeof value !== 'string' || !value.trim() || value.trim().length > max || /[\x00-\x1f]/.test(value)) {
    throw new FormError(field, `请填写有效的${label}（最多 ${max} 个字符）。`);
  }
  return value.trim();
}
function integer(value, field, label, max = 10000000) {
  const number = Number(value);
  if (typeof value === 'boolean' || !Number.isSafeInteger(number) || number < 1 || number > max) throw new FormError(field, `${label}应为 1–${max} 的整数。`);
  return number;
}
export function defaultEndpoint(protocol, baseUrl = '') {
  let versioned = false;
  try { versioned = new URL(baseUrl).pathname.replace(/\/$/, '').endsWith('/v1'); } catch {}
  return `${versioned ? '' : '/v1'}${protocol === 'anthropic_messages' ? '/messages' : '/chat/completions'}`;
}
export function modelDraft(alias, model = {}) {
  return {alias, upstreamModel:model.upstreamModel ?? '', contextLimit:model.contextLimit ?? 64000,
    outputLimit:model.outputLimit ?? 4096, capabilities:model.capabilities ?? ['text','tools','stream'],
    priced:!!model.pricing, currency:model.pricing?.currency ?? 'USD',
    inputPerMillion:model.pricing?.inputPerMillion ?? '', outputPerMillion:model.pricing?.outputPerMillion ?? '',
    cachedInputPerMillion:model.pricing?.cachedInputPerMillion ?? '', cacheWritePerMillion:model.pricing?.cacheWritePerMillion ?? ''};
}
export function toDraft(profile, alias = 'chat-default') {
  return {id:profile?.id ?? '', displayName:profile?.displayName ?? '', notes:profile?.notes ?? '',
    protocol:profile?.protocol ?? 'openai_chat', baseUrl:profile?.baseUrl ?? '',
    secretRef:profile?.secretRef ?? 'env://LOCAL_MODEL_KEY', enabled:profile?.enabled !== false,
    apiVersion:profile?.apiVersion ?? '2023-06-01',
    endpointPath:profile?.endpointPaths?.generate ?? defaultEndpoint(profile?.protocol, profile?.baseUrl),
    allowHttp:profile?.allowInsecureHttp === true, allowPrivate:profile?.allowPrivateNetworks === true,
    timeout:profile?.timeoutMs?.total ?? 60000,
    models:profile ? Object.entries(profile.modelMap).map(([a,m]) => modelDraft(a,m)) : [modelDraft(alias)]};
}
export function buildProfile(draft, scope, original = null) {
  const id = required(draft.id, 'profile-id', '配置 ID', 128);
  if (!/^[A-Za-z0-9_-]+$/.test(id)) throw new FormError('profile-id', '配置 ID 只能包含英文字母、数字、横线和下划线。');
  if (original && original.id !== id) throw new FormError('profile-id', '已有配置的 ID 不变；可复制为新的配置。');
  if (!PROTOCOLS[draft.protocol]) throw new FormError('protocol', '请选择支持的 API 协议。');
  let url;
  try { url = new URL(required(draft.baseUrl, 'base-url', 'API 基础地址', 2048)); }
  catch (error) { if (error instanceof FormError) throw error; throw new FormError('base-url', '请输入完整的 http:// 或 https:// 地址。'); }
  if (!['http:','https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) {
    throw new FormError('base-url', '地址只接受 HTTP/HTTPS，不包含用户名、密钥、查询参数或片段。');
  }
  if (url.protocol === 'http:' && !draft.allowHttp) throw new FormError('allow-http', '此地址使用 HTTP，请在高级设置中明确允许 HTTP。');
  const secretRef = required(draft.secretRef, 'secret-ref', '密钥环境变量引用', 160);
  if (!/^env:\/\/[A-Za-z_][A-Za-z0-9_]*$/.test(secretRef)) throw new FormError('secret-ref', '填写 env://环境变量名，不在这里粘贴实际 API Key。');
  const endpointPath = required(draft.endpointPath, 'endpoint-path', '端点路径', 512);
  if (!endpointPath.startsWith('/') || endpointPath.startsWith('//') || /[?#\\]/.test(endpointPath)) {
    throw new FormError('endpoint-path', '端点路径应以单个 / 开头，不含查询参数。');
  }
  if (!draft.models.length || draft.models.length > 32) throw new FormError('models', '请配置 1–32 个模型映射。');
  const modelMap = {};
  for (const [index, row] of draft.models.entries()) {
    const field = `model-${index}`;
    const alias = required(row.alias, field+'-alias', '调用别名', 128);
    if (Object.hasOwn(modelMap, alias)) throw new FormError(field+'-alias', '调用别名重复，请为每个映射使用不同别名。');
    const previousModel = original && Object.hasOwn(original.modelMap,alias) ? original.modelMap[alias] : undefined;
    const model = {...clone(previousModel ?? {}),
      upstreamModel:required(row.upstreamModel, field+'-name', '实际模型名称'),
      contextLimit:integer(row.contextLimit, field+'-context', '上下文上限'),
      outputLimit:integer(row.outputLimit, field+'-output', '输出上限'),
      capabilities:['text', ...['tools','stream','developer'].filter(c => row.capabilities.includes(c) &&
        (c !== 'developer' || draft.protocol === 'openai_chat'))]};
    if (model.outputLimit > model.contextLimit) throw new FormError(field+'-output', '输出上限不能大于上下文上限。');
    if (row.priced) {
      if (!/^[A-Z]{3}$/.test(row.currency)) throw new FormError(field+'-currency', '币种使用三位大写代码，例如 USD、CNY。');
      const pricing = {currency:row.currency};
      for (const rate of ['inputPerMillion','outputPerMillion','cachedInputPerMillion','cacheWritePerMillion']) {
        const value = String(row[rate]).trim();
        if (!value && rate.startsWith('cache')) continue;
        if (!/^(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(value) || !Number.isFinite(Number(value))) {
          throw new FormError(field+'-'+rate, '单价应为非负十进制数；未设置价格时可关闭费用估算。');
        }
        pricing[rate] = value;
      }
      const previous = previousModel?.pricing;
      const same = previous && Object.keys(pricing).every(k => String(previous[k]) === pricing[k]) &&
        Object.keys(previous).filter(k => k !== 'revision').every(k => Object.hasOwn(pricing,k));
      pricing.revision = same ? previous.revision : (previous?.revision ?? 0) + 1;
      model.pricing = pricing;
    } else delete model.pricing;
    Object.defineProperty(modelMap, alias, {value:model, enumerable:true, configurable:true, writable:true});
  }
  const displayName = String(draft.displayName ?? '').trim();
  const notes = String(draft.notes ?? '').trim();
  if (displayName.length > 80) throw new FormError('display-name', '显示名称最多 80 个字符。');
  if (notes.length > 500) throw new FormError('notes', '备注最多 500 个字符。');
  const profile = {...clone(original ?? {}), id, displayName, notes, revision:(original?.revision ?? 0)+1,
    enabled:draft.enabled === true, protocol:draft.protocol, baseUrl:url.href.replace(/\/$/, ''),
    allowedHosts:[url.hostname], allowedPorts:[Number(url.port || (url.protocol === 'https:' ? 443 : 80))],
    secretRef, authScheme:draft.protocol === 'anthropic_messages' ? 'x_api_key' : 'bearer',
    disclosureDomain:original?.disclosureDomain ?? id, allowedScopes:clone(original?.allowedScopes ?? [scope]),
    capabilityRevision:original?.capabilityRevision ?? 1, modelMap,
    endpointPaths:{...clone(original?.endpointPaths ?? {}),generate:endpointPath},
    allowInsecureHttp:draft.allowHttp === true, allowPrivateNetworks:draft.allowPrivate === true,
    timeoutMs:{...clone(original?.timeoutMs ?? {}), total:integer(draft.timeout, 'timeout', '总超时', 300000)}};
  if (original && original.baseUrl.replace(/\/$/, '') === profile.baseUrl) {
    profile.allowedHosts = clone(original.allowedHosts);
    if (original.allowedPorts) profile.allowedPorts = clone(original.allowedPorts);
  }
  if (draft.protocol === 'anthropic_messages') profile.apiVersion = required(draft.apiVersion, 'api-version', 'API 版本', 80);
  if (original && JSON.stringify(original.modelMap) !== JSON.stringify(modelMap)) profile.capabilityRevision++;
  return profile;
}
export function eligible(profile, route) { return !!route && profile.enabled !== false && Object.hasOwn(profile.modelMap, route.alias); }
export function filteredProfiles(profiles, route, query = '', protocol = 'all') {
  const q = query.trim().toLocaleLowerCase();
  return profiles.filter(p => (protocol === 'all' || p.protocol === protocol) &&
    [profileName(p),p.id,p.baseUrl,...Object.values(p.modelMap).map(m => m.upstreamModel)].join(' ').toLocaleLowerCase().includes(q))
    .sort((a,b) => Number(b.id === route?.candidates[0]) - Number(a.id === route?.candidates[0]) || profileName(a).localeCompare(profileName(b),'zh-CN'));
}
export const ERRORS = {
  unauthorized:'管理员凭证无效，请重新连接。', token_expired:'凭证已过期，请重新连接。', forbidden:'当前凭证没有此操作或空间的管理权限。',
  profile_revision_conflict:'配置已被其他窗口修改。请刷新后重新编辑；当前输入未丢弃。',
  route_revision_conflict:'路由已被其他窗口切换。请刷新后再选择。', profile_exists:'这个配置 ID 已存在，请使用其他 ID。',
  profile_in_use:'这个供应商仍在路由中使用。先切换到其他供应商，再删除。',
  model_alias_in_use:'这个模型映射仍被路由引用。请先切换相关用途，再移除该映射。',
  profile_not_eligible:'该供应商已停用，或没有当前用途的模型映射。', route_scope_conflict:'该路由被多个空间共用，目标供应商或凭证没有覆盖所有空间。',
  invalid_profile:'配置未通过服务端校验，请检查地址、协议、模型映射和参数。', configuration_persistence_failed:'配置文件未能写入，当前配置没有改变。',
  resource_unavailable:'配置或路由已不存在，或不在当前授权范围。', local_origin_required:'请从本机 Router 页面操作，不使用跨站代理。'};
export class APIError extends Error {
  constructor(status, code) { super(ERRORS[code] ?? `操作未完成：${code}`);this.status=status;this.code=code; }
}
export class RouterAPI {
  constructor(token, fetcher = (...args) => globalThis.fetch(...args)) { this.token=token;this.fetcher=fetcher; }
  async call(method, path, {scope, body, revision} = {}) {
    const headers = {'Authorization':'Bearer '+this.token,'Content-Type':'application/json'};
    // HTTP headers are byte strings; retain Unicode scope IDs with JSON escapes.
    if (scope) headers['X-Router-Scope']=JSON.stringify(scope).replace(/[\u007f-\uffff]/g,
      character=>'\\u'+character.charCodeAt(0).toString(16).padStart(4,'0'));
    if (revision !== undefined) headers['If-Match']=String(revision);
    const response = await this.fetcher('/router/v1/'+path, {method,headers,redirect:'error',cache:'no-store',
      signal:AbortSignal.timeout(15000),...(body === undefined ? {} : {body:JSON.stringify(body)})});
    let value;
    try { value=await response.json(); } catch { throw new APIError(response.status,'invalid_response'); }
    if (!response.ok) throw new APIError(response.status,value.error?.code ?? value.error?.type ?? 'request_failed');
    return value;
  }
}
