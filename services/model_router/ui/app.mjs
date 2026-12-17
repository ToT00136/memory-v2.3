import {RouterAPI,APIError,FormError,PROTOCOLS,ROUTE_NAMES,profileName,scopeLabel,toDraft,modelDraft,buildProfile,defaultEndpoint,eligible,filteredProfiles,clone} from './model.mjs';

const $ = id => document.getElementById(id);
const paths = {
  layers:'M12 3 3 8l9 5 9-5-9-5ZM3 12l9 5 9-5M3 16l9 5 9-5',
  chart:'M4 4v16h16M8 15v-4m5 4V7m5 8v-5',
  settings:'M9 3h6l1 3 3 1 2 5-2 5-3 1-1 3H9l-1-3-3-1-2-5 2-5 3-1 1-3ZM15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z',
  shield:'M12 3 4 6v6c0 5 8 9 8 9s8-4 8-9V6l-8-3Zm-4 9 3 3 5-6',
  help:'M9 9a3 3 0 1 1 5 2c-2 1-2 2-2 3m0 3h.01M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0Z',
  sun:'M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5',
  chevron:'m8 10 4 4 4-4', plus:'M12 5v14M5 12h14',close:'m6 6 12 12M6 18 18 6',
  search:'M16 16l5 5M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0Z',
  refresh:'M20 7v5h-5M4 17v-5h5M5 8a8 8 0 0 1 14-3l1 2M4 17l1 2a8 8 0 0 0 14-3',
  check:'m5 12 4 4L19 6', info:'M12 11v6m0-10h.01M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0Z',
  edit:'m15 4 5 5M4 20l5-1L21 7l-4-4L5 15l-1 5Z',copy:'M9 9h11v11H9V9ZM15 5V3H3v12h2',
  trash:'M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7',
  server:'M4 4h16v6H4V4Zm0 10h16v6H4v-6ZM7 7h.01M7 17h.01M15 7h2m-2 10h2',
  cloud:'M6 18a5 5 0 0 1-1-10 7 7 0 0 1 13-1 5.5 5.5 0 1 1 0 11H6Z',
  cpu:'M7 7h10v10H7V7ZM9 3v4m6-4v4M9 17v4m6-4v4M3 9h4m-4 6h4m10-6h4m-4 6h4',
  arrow:'M4 12h16m-6-6 6 6-6 6', download:'M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5',
  lock:'M6 10h12v11H6V10Zm2 0V6a4 4 0 0 1 8 0v4', unplug:'M9 3v4m6-4v4M6 7h12v4a6 6 0 0 1-12 0V7Zm6 10v4',
};
function icon(name) { const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('aria-hidden','true');const path=document.createElementNS(svg.namespaceURI,'path');path.setAttribute('d',paths[name]??paths.layers);svg.append(path);return svg; }
function fillIcons(root=document) { for(const el of root.querySelectorAll('[data-icon]')) el.replaceChildren(icon(el.dataset.icon)); }
function node(tag,className,text) { const e=document.createElement(tag);if(className)e.className=className;if(text!==undefined)e.textContent=text;return e; }
function button(label,className,action,iconName) { const b=node('button',className);b.type='button';if(iconName)b.append(icon(iconName));if(label)b.append(document.createTextNode(label));if(action)b.addEventListener('click',action);return b; }
function iconButton(label,name,action,disabled=false) { const b=button('', 'icon-button',action,name);b.setAttribute('aria-label',label);b.title=label;b.disabled=disabled;return b; }
const state={api:null,session:null,scope:null,profiles:[],routes:[],usage:null,view:'providers',routeAlias:'',busy:false,ticket:0,edit:null,draft:null,switchTarget:null,deleteTarget:null};
let toastTimer;
function toast(message,error=false) { clearTimeout(toastTimer);$('toast').textContent=message;$('toast').classList.toggle('error',error);$('toast').hidden=false;toastTimer=setTimeout(()=>{$('toast').hidden=true;},5500); }
function errorText(error) { return error instanceof APIError || error instanceof FormError ? error.message : '无法连接 Router，或请求超时。请检查当前服务；没有改用其他服务。'; }
function showError(id,error) { $(id).textContent=errorText(error);$(id).hidden=false;if(error.status===401)disconnect(false); }
function currentRoute() { return state.routes.find(r=>r.alias===state.routeAlias); }
function currentScopeOptions() { return state.session?.scopes??[]; }
function showDialog(id) { const dialog=$(id);if(!dialog.open)dialog.showModal(); }
function closeDialog(id) { if($(id).dataset.busy!=='true')$(id).close(); }
function formBusy(id,busy) {
  const dialog=$(id);dialog.dataset.busy=String(busy);dialog.setAttribute('aria-busy',String(busy));
  for(const input of dialog.querySelectorAll('button,input,select')) {
    if(busy){input.dataset.previousDisabled=String(input.disabled);input.disabled=true;}
    else{input.disabled=input.dataset.previousDisabled==='true';delete input.dataset.previousDisabled;}
  }
}

function disconnect(notify=true) { state.ticket++;state.api=null;state.session=null;state.scope=null;state.profiles=[];state.routes=[];state.usage=null;$('admin-token').value='';render();if(notify)toast('已断开连接，页面内存中的凭证已清除。'); }
function setBusy(busy) { state.busy=busy;for(const id of ['add-button','refresh-button','route-select'])$(id).disabled=busy||!state.session; }
async function connect(token) {
  const api=new RouterAPI(token);
  const session=await api.call('GET','session');
  if(!session.scopes.length)throw new Error('no scopes');
  state.api=api;state.session=session;state.scope=session.scopes[0];state.routeAlias='';
  $('admin-token').value='';closeDialog('connect-dialog');await load();
}
async function load() {
  if(!state.api||!state.scope)return;
  const ticket=++state.ticket, api=state.api, scope=clone(state.scope);setBusy(true);
  try {
    const [profiles,routes,usage]=await Promise.all(['profiles','routes','usage'].map(path=>api.call('GET',path,{scope})));
    if(ticket!==state.ticket)return;
    state.profiles=profiles.data;state.routes=routes.data;state.usage=usage;
    if(!state.routes.some(r=>r.alias===state.routeAlias))state.routeAlias=state.routes[0]?.alias??'';
    render();
  } catch(error) { if(ticket===state.ticket){if(error.status===401||error.status===403)disconnect(false);toast(errorText(error),true);} }
  finally { if(ticket===state.ticket){setBusy(false);renderProviders();} }
}
function render() {
  $('connection-label').textContent=state.session ? (state.session.demo?'演示已连接':state.session.principalId) : '连接 Router';
  $('connection-dot').classList.toggle('connected',!!state.session);
  $('mode-banner').hidden=!state.session;
  if(state.session){$('mode-banner').replaceChildren(icon(state.session.demo?'shield':'info'),document.createTextNode(state.session.demo ? '演示模式 · 合成配置，仅在本进程保存，关闭后重置。不会连接真实模型。' : state.session.persistence==='file' ? '已连接项目 Router · 保存会写回启动时指定的配置文件；不修改其他宿主配置。' : '进程内配置 · 当前未配置持久化，重启后改动会丢失。'));}
  $('footer-status').textContent=state.session ? (state.session.persistence==='file'?'配置持久化已接入':'仅进程内保存') : '本地管理界面';
  $('footer-scope').textContent=state.scope?scopeLabel(state.scope):'凭证仅保存在当前页面内存';
  $('nav-count').textContent=String(state.profiles.length);
  const select=$('route-select');select.replaceChildren();
  for(const route of state.routes){const option=node('option','',ROUTE_NAMES[route.alias]?`${ROUTE_NAMES[route.alias]} · ${route.alias}`:route.alias);option.value=route.alias;select.append(option);}
  if(!state.routes.length){const option=node('option','',state.session?'没有可管理的路由用途':'连接后选择用途');select.append(option);}
  select.value=state.routeAlias;
  const route=currentRoute(), profile=state.profiles.find(p=>p.id===route?.candidates[0]);
  $('current-provider').textContent=profile?profileName(profile):state.session?'尚无首选供应商':'尚未连接 Router';
  $('current-model').textContent=profile?`${profile.modelMap[route.alias]?.upstreamModel??'缺少映射'}${profile.enabled===false?' · 已停用':''}`:state.session?'请确认凭证拥有该路由所有关联空间的管理权限。':'选择供应商，即可切换此用途的模型。';
  setBusy(state.busy);select.disabled=state.busy||!state.routes.length;
  $('add-button').hidden=state.view!=='providers';
  renderProviders();renderUsage();renderSettings();
}
function empty(container,title,description,action,label) { const panel=node('div','empty-state');const graphic=node('div','empty-icon');graphic.append(icon('layers'));panel.append(graphic,node('h3','',title),node('p','',description));if(action)panel.append(button(label,'button primary',action));container.append(panel); }
function renderProviders() {
  const container=$('provider-list');container.replaceChildren();
  if(!state.session){empty(container,'先连接你的模型 Router','用管理员凭证管理此项目的供应商。页面不会发现或读取其他应用的密钥。',()=>showDialog('connect-dialog'),'连接 Router');$('result-count').textContent='';return;}
  const route=currentRoute(), visible=filteredProfiles(state.profiles,route,$('search').value,$('protocol-filter').value);
  $('result-count').textContent=`${visible.length} 个供应商`;
  if(!visible.length){empty(container,state.profiles.length?'没有匹配的供应商':'添加第一个供应商',state.profiles.length?'换一个模型名、地址或协议试试。':'填写 API 地址和模型名称，配置完成后再选择是否设为首选。',state.profiles.length?null:()=>openProfile(), '添加供应商');return;}
  for(const profile of visible){
    const active=profile.id===route?.candidates[0];
    const card=node('article','provider-card'+(active?' selected':''));card.setAttribute('aria-label',profileName(profile));
    const top=node('div','provider-top'),avatar=node('div','provider-avatar '+profile.protocol);avatar.append(icon(profile.protocol==='anthropic_messages'?'cpu':/local|127\.0\.0\.1|localhost/.test(profile.baseUrl)?'server':'cloud'));
    const identity=node('div','provider-identity'),title=node('div','provider-title-line');title.append(node('h3','',profileName(profile)),node('span','tag',PROTOCOLS[profile.protocol]??profile.protocol));
    if(profile.enabled===false)title.append(node('span','tag off','已停用'));
    identity.append(title,node('p','provider-address',profile.baseUrl));
    const actions=node('div','provider-actions');
    if(active){const pill=node('span','selected-pill');pill.append(icon('check'),document.createTextNode('当前首选'));actions.append(pill);}
    else{const use=button('设为首选','button secondary',()=>openSwitch(profile),'arrow');use.disabled=!eligible(profile,route)||state.busy;use.title=use.disabled?'请启用供应商并添加当前用途的模型映射':'';actions.append(use);}
    actions.append(iconButton(`编辑 ${profileName(profile)}`,'edit',()=>openProfile(profile)),iconButton(`复制 ${profileName(profile)}`,'copy',()=>openProfile(profile,true)));
    const inUse=state.routes.some(r=>r.candidates.includes(profile.id));
    actions.append(iconButton(inUse?'使用中的配置需先移出路由':`删除 ${profileName(profile)}`,'trash',()=>openDelete(profile),inUse));
    top.append(avatar,identity,actions);card.append(top);
    if(profile.notes)card.append(node('p','provider-description',profile.notes));
    const bottom=node('div','provider-bottom'),model=(Object.hasOwn(profile.modelMap,route?.alias??'')?profile.modelMap[route.alias]:null)??Object.values(profile.modelMap)[0],chip=node('span','model-chip');chip.append(icon('cpu'),node('span','',model?.upstreamModel??'未配置模型'));bottom.append(chip);
    if(model){bottom.append(node('span','minor',`上下文 ${Number(model.contextLimit).toLocaleString()}`));if(model.capabilities.includes('tools'))bottom.append(node('span','tag','工具调用'));if(model.capabilities.includes('stream'))bottom.append(node('span','tag','流式'));}
    if(!Object.hasOwn(profile.modelMap,route?.alias??''))bottom.append(node('span','minor','未映射当前用途'));
    bottom.append(node('span','minor revision',`${Object.keys(profile.modelMap).length} 个映射 · rev ${profile.revision}`));card.append(bottom);container.append(card);
  }
}
function renderUsage(){
  const container=$('usage-content');container.replaceChildren();
  if(!state.session){empty(container,'连接后查看用量','这里只显示 Router 实际记账的 token 与可选费用估算。',()=>showDialog('connect-dialog'),'连接 Router');return;}
  const u=state.usage;if(!u)return;
  const summary=node('div','usage-summary');
  const costs=(u.estimatedCost??[]).map(c=>`${c.currency} ${Number(c.amount).toLocaleString(undefined,{maximumFractionDigits:6})}`).join(' / ')||'未计价';
  for(const [label,value,note] of [['请求尝试',u.attempts,'包含重试与失败的尝试'],['已知 token',Number(u.knownTokens).toLocaleString(),'依据上游返回的 usage'],['未知用量预留',Number(u.reservedUnknownTokens).toLocaleString(),`${u.unknownAttempts} 次用量尚不明确`],['估算费用',costs,`${u.unpricedAttempts} 次未计价；非真实账单`]]){const block=node('div','usage-metric');block.append(node('span','',label),node('strong','',String(value)),node('small','',note));summary.append(block);}container.append(summary);
  if(!u.items.length){empty(container,'还没有模型调用记录','编辑、检查或切换配置不会产生 token。演示模式不执行生成请求。');return;}
  const wrap=node('div','table-wrap'),table=node('table'),head=node('thead'),hr=node('tr');for(const label of ['供应商 / 模型','Token','估算费用','结果'])hr.append(node('th','',label));head.append(hr);table.append(head);const body=node('tbody');
  for(const item of [...u.items].reverse()){const row=node('tr');row.append(node('td','',`${item.profile} / ${item.model}`),node('td','',item.tokens==null?`预留 ${item.reserved}`:String(item.tokens)),node('td','',item.estimatedCost?`${item.estimatedCost.currency} ${item.estimatedCost.amount}`:'未知 / 未计价'),node('td','',({settled:'已结算',outcome_unknown:'结果未知',reserved:'已预留'})[item.state]??item.state));body.append(row);}table.append(body);wrap.append(table);container.append(wrap,node('p','view-note','统计按当前空间过滤，不混合币种；最近明细最多显示 1000 次尝试。'));
}
function renderSettings(){
  const container=$('settings-content');container.replaceChildren();
  const panel=node('div','settings-card');panel.append(node('h3','','当前连接'),node('p','','仅管理当前启动的 Router，不接管其他应用的模型配置。'));
  const details=node('dl');for(const [label,value] of [['Router 地址',location.origin],['管理员',state.session?.principalId??'未连接'],['配置保存',state.session?(state.session.persistence==='file'?'启动时指定的配置文件（原子写回）':'进程内，重启重置'):'尚未连接'],['模型请求','页面不发送生成请求或连通性探测'],['API Key','由宿主 env:// 引用提供；不在浏览器保存']])details.append(node('dt','',label),node('dd','',value));panel.append(details);
  if(state.session){const label=node('label','field'),select=node('select');select.id='scope-select';label.append(node('span','','管理空间'));for(const [i,s] of currentScopeOptions().entries()){const option=node('option','',scopeLabel(s));option.value=String(i);select.append(option);}select.value=String(currentScopeOptions().findIndex(s=>JSON.stringify(s)===JSON.stringify(state.scope)));select.addEventListener('change',async()=>{state.scope=clone(currentScopeOptions()[Number(select.value)]);state.profiles=[];state.routes=[];state.usage=null;render();await load();});label.append(select);panel.append(label);}
  const actions=node('div','settings-actions');actions.append(button(state.session?'更换管理员凭证':'连接 Router','button primary',()=>showDialog('connect-dialog'),'lock'));
  if(state.session)actions.append(button('导出当前可见配置','button secondary',exportConfig,'download'),button('断开连接','button secondary',()=>disconnect(),'unplug'));
  panel.append(actions);container.append(panel);
  const note=node('div','settings-card');note.append(node('h3','','授权不会随模型切换扩大'),node('p','','供应商的外发域、scope、令牌预算与在线来源许可仍由 Router 检查。编辑模型不创建外发授权，不读取 provider secret。'));container.append(note);
}
function exportConfig(){const data={format:'memory-router-visible-config',scope:state.scope,profiles:state.profiles,routes:state.routes.map(({affectedScopeCount,...r})=>r)};const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));const a=node('a');a.href=url;a.download='memory-model-config.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);toast('已导出当前可见配置，不包含管理员 Token 或实际密钥。');}

function inputField(label,id,value,{type='text',readOnly=false,placeholder=''}={}){const wrap=node('label','field');wrap.append(node('span','',label));const input=node('input');input.id=id;input.type=type;input.value=String(value??'');input.readOnly=readOnly;input.placeholder=placeholder;if(type==='number'){input.min='1';input.step='1';}wrap.append(input);return wrap;}
function check(label,id,checked){const wrap=node('label','check-row');const input=node('input');input.type='checkbox';input.id=id;input.checked=checked;wrap.append(input,document.createTextNode(label));return wrap;}
function renderModels(){const container=$('model-rows');container.replaceChildren();for(const [i,row] of state.draft.models.entries()){
  const block=node('div','model-row'),header=node('div','model-row-head');header.append(node('strong','',`${ROUTE_NAMES[row.alias]??row.alias??'新增映射'}${row.alias===state.routeAlias?' · 当前用途':''}`),iconButton('移除此模型映射','trash',()=>{collectModels();state.draft.models.splice(i,1);renderModels();updatePreview();},state.draft.models.length===1||!!state.edit&&state.routes.some(r=>r.alias===row.alias&&r.candidates.includes(state.edit.id))));block.append(header);
  const identity=node('div','model-identity-grid');identity.append(inputField('调用别名',`model-${i}-alias`,row.alias,{readOnly:!!state.edit&&Object.hasOwn(state.edit.modelMap,row.alias)}),inputField('实际模型名称 *',`model-${i}-name`,row.upstreamModel,{placeholder:'填上游提供的准确模型 ID'}));block.append(identity);
  const grid=node('div','form-grid');grid.append(inputField('上下文上限（token）',`model-${i}-context`,row.contextLimit,{type:'number'}),inputField('最大输出（token）',`model-${i}-output`,row.outputLimit,{type:'number'}));block.append(grid);
  const caps=node('div','capability-row');for(const [name,label] of [['tools','工具调用'],['stream','流式输出'],['developer','Developer 角色']]){const control=check(label,`model-${i}-${name}`,row.capabilities.includes(name));if(name==='developer'&&$('protocol').value==='anthropic_messages'){const input=control.querySelector('input');input.disabled=true;input.checked=false;control.title='Messages 协议不支持 Developer 角色';}caps.append(control);}block.append(caps);
  const priced=check('设置可选费用估算',`model-${i}-priced`,row.priced);priced.classList.add('price-toggle');block.append(priced);
  const prices=node('div','price-fields');prices.hidden=!row.priced;const first=node('div','form-grid');first.append(inputField('币种（三位大写代码）',`model-${i}-currency`,row.currency),inputField('输入 / 每百万 token',`model-${i}-inputPerMillion`,row.inputPerMillion));const second=node('div','form-grid');second.append(inputField('输出 / 每百万 token',`model-${i}-outputPerMillion`,row.outputPerMillion),inputField('缓存读取单价（可选）',`model-${i}-cachedInputPerMillion`,row.cachedInputPerMillion));prices.append(first,second,inputField('缓存写入单价（可选）',`model-${i}-cacheWritePerMillion`,row.cacheWritePerMillion));block.append(prices);priced.querySelector('input').addEventListener('change',event=>{prices.hidden=!event.target.checked;updatePreview();});container.append(block);
}}
function collectModels(){if(!state.draft)return;state.draft.models=state.draft.models.map((_,i)=>({alias:$(`model-${i}-alias`).value,upstreamModel:$(`model-${i}-name`).value,contextLimit:$(`model-${i}-context`).value,outputLimit:$(`model-${i}-output`).value,capabilities:['text',...['tools','stream','developer'].filter(c=>$(`model-${i}-${c}`).checked)],priced:$(`model-${i}-priced`).checked,...Object.fromEntries(['currency','inputPerMillion','outputPerMillion','cachedInputPerMillion','cacheWritePerMillion'].map(k=>[k,$(`model-${i}-${k}`).value]))}));}
function collectDraft(){collectModels();return {...state.draft,...Object.fromEntries([['id','profile-id'],['displayName','display-name'],['notes','notes'],['protocol','protocol'],['baseUrl','base-url'],['secretRef','secret-ref'],['apiVersion','api-version'],['endpointPath','endpoint-path'],['timeout','timeout']].map(([key,id])=>[key,$(id).value])),enabled:$('profile-enabled').checked,allowHttp:$('allow-http').checked,allowPrivate:$('allow-private').checked};}
function openProfile(profile=null,duplicate=false){
  if(!state.session)return;state.edit=duplicate?null:profile;state.draft=toDraft(profile,state.routeAlias||state.session.aliases[0]||'chat-default');
  if(duplicate){state.draft.id=profile.id+'-copy';state.draft.displayName=profileName(profile)+' 副本';}
  $('profile-title').textContent=profile?(duplicate?'复制供应商':'编辑供应商'):'添加供应商';
  $('profile-subtitle').textContent=profile&&!duplicate?`${profileName(profile)} · rev ${profile.revision}${profile.allowedScopes.length>1?` · 共享 ${profile.allowedScopes.length} 个空间，保存会影响这些空间`:''}`:'保存配置不会调用模型；设为首选需要单独操作。';
  for(const [key,id] of [['id','profile-id'],['displayName','display-name'],['notes','notes'],['protocol','protocol'],['baseUrl','base-url'],['secretRef','secret-ref'],['apiVersion','api-version'],['endpointPath','endpoint-path'],['timeout','timeout']])$(id).value=state.draft[key];
  $('profile-id').readOnly=!!state.edit;$('profile-enabled').checked=state.draft.enabled;$('allow-http').checked=state.draft.allowHttp;$('allow-private').checked=state.draft.allowPrivate;
  $('api-version-field').hidden=state.draft.protocol!=='anthropic_messages';$('profile-error').hidden=true;$('profile-validation').hidden=true;$('advanced-settings').open=false;
  for(const input of $('profile-form').querySelectorAll('[aria-invalid]'))input.removeAttribute('aria-invalid');
  renderModels();updatePreview();showDialog('profile-dialog');$('display-name').focus();
}
function updatePreview(){if(!state.draft)return;try{$('json-preview').textContent=JSON.stringify(buildProfile(collectDraft(),state.scope,state.edit),null,2);}catch(error){$('json-preview').textContent=errorText(error);}}
function formError(error){$('profile-validation').hidden=true;showError('profile-error',error);if(error instanceof FormError){const target=$(error.field);if(target){for(let p=target.parentElement;p;p=p.parentElement)if(p.tagName==='DETAILS')p.open=true;target.setAttribute('aria-invalid','true');target.focus();}else $('profile-error').focus();}else $('profile-error').focus();}
async function saveProfile(validate=false){$('profile-error').hidden=true;$('profile-validation').hidden=true;formBusy('profile-dialog',true);$('profile-validation').textContent=validate?'正在校验配置结构…':'正在保存配置…';$('profile-validation').hidden=false;
  try{const profile=buildProfile(collectDraft(),state.scope,state.edit);if(validate){await state.api.call('POST','validate-profile',{scope:state.scope,body:profile});$('profile-validation').textContent='配置结构通过校验。没有联网、没有生成调用，也没有保存。';$('profile-validation').hidden=false;}
    else{await state.api.call(state.edit?'PUT':'POST',state.edit?'profiles/'+encodeURIComponent(profile.id):'profiles',{scope:state.scope,body:profile,revision:state.edit?.revision});formBusy('profile-dialog',false);closeDialog('profile-dialog');toast('配置已保存。当前用途的首选供应商未自动改变。');await load();}}
  catch(error){formError(error);}finally{if($('profile-dialog').dataset.busy==='true')formBusy('profile-dialog',false);}}
function openSwitch(profile){state.switchTarget=profile;const route=currentRoute();$('switch-detail').replaceChildren(node('small','',`${ROUTE_NAMES[route.alias]??route.alias} · ${route.alias}`),node('strong','',profileName(profile)),node('code','',profile.modelMap[route.alias].upstreamModel),node('small','',`${PROTOCOLS[profile.protocol]} · 路由 rev ${route.revision}${route.affectedScopeCount>1?` · 影响 ${route.affectedScopeCount} 个共享空间`:''}`));$('keep-fallbacks').checked=false;$('switch-error').hidden=true;showDialog('switch-dialog');}
function openDelete(profile){state.deleteTarget=profile;$('delete-description').textContent=profileName(profile);$('delete-error').hidden=true;showDialog('delete-dialog');}

fillIcons();$('router-origin').value=location.origin;
for(const dialog of document.querySelectorAll('dialog'))dialog.addEventListener('cancel',event=>{if(dialog.dataset.busy==='true')event.preventDefault();});
for(const b of document.querySelectorAll('[data-close]'))b.addEventListener('click',()=>closeDialog(b.dataset.close));
for(const b of document.querySelectorAll('[data-view]'))b.addEventListener('click',()=>{state.view=b.dataset.view;for(const nav of document.querySelectorAll('[data-view]')){nav.classList.toggle('active',nav===b);if(nav===b)nav.setAttribute('aria-current','page');else nav.removeAttribute('aria-current');}for(const view of ['providers','usage','settings'])$(view+'-view').hidden=view!==state.view;const names={providers:['模型配置','管理供应商、模型与路由。切换只影响后续请求。'],usage:['用量与费用','查看当前空间的真实记账记录，区分已知、预留和未计价。'],settings:['连接设置','管理员凭证、管理空间与配置保存方式。']};$('page-title').textContent=names[state.view][0];$('page-subtitle').textContent=names[state.view][1];render();});
$('connection-button').addEventListener('click',()=>showDialog('connect-dialog'));
$('help-button').addEventListener('click',()=>showDialog('help-dialog'));
$('theme-button').addEventListener('click',()=>{const dark=document.documentElement.dataset.theme!=='dark';document.documentElement.dataset.theme=dark?'dark':'light';$('theme-button').setAttribute('aria-label',dark?'切换为浅色主题':'切换为深色主题');});
$('connect-form').addEventListener('submit',async event=>{event.preventDefault();$('connect-error').hidden=true;$('connect-submit').disabled=true;try{await connect($('admin-token').value.trim());}catch(error){showError('connect-error',error);}finally{$('connect-submit').disabled=false;}});
$('connect-dialog').addEventListener('close',()=>{$('admin-token').value='';$('connect-error').hidden=true;});
$('refresh-button').addEventListener('click',load);$('add-button').addEventListener('click',()=>openProfile());
$('route-select').addEventListener('change',()=>{state.routeAlias=$('route-select').value;render();});
$('search').addEventListener('input',renderProviders);$('protocol-filter').addEventListener('change',renderProviders);
$('add-model').addEventListener('click',()=>{collectModels();state.draft.models.push(modelDraft(''));renderModels();$(`model-${state.draft.models.length-1}-alias`).focus();updatePreview();});
$('protocol').addEventListener('change',()=>{collectModels();state.draft.protocol=$('protocol').value;renderModels();$('api-version-field').hidden=$('protocol').value!=='anthropic_messages';$('endpoint-path').value=defaultEndpoint($('protocol').value,$('base-url').value);updatePreview();});
$('base-url').addEventListener('change',()=>{if($('endpoint-path').value===defaultEndpoint(state.draft.protocol,state.draft.baseUrl))$('endpoint-path').value=defaultEndpoint($('protocol').value,$('base-url').value);state.draft.baseUrl=$('base-url').value;updatePreview();});
$('profile-form').addEventListener('input',event=>{event.target.removeAttribute('aria-invalid');$('profile-validation').hidden=true;updatePreview();});
$('profile-form').addEventListener('submit',event=>{event.preventDefault();saveProfile();});$('validate-button').addEventListener('click',()=>saveProfile(true));
$('switch-form').addEventListener('submit',async event=>{event.preventDefault();const route=currentRoute();formBusy('switch-dialog',true);try{await state.api.call('POST','routes/'+encodeURIComponent(route.alias)+'/activate',{scope:state.scope,revision:route.revision,body:{profileId:state.switchTarget.id,keepFallbacks:$('keep-fallbacks').checked}});formBusy('switch-dialog',false);closeDialog('switch-dialog');toast(`已将 ${profileName(state.switchTarget)} 设为当前用途首选。`);await load();}catch(error){showError('switch-error',error);}finally{if($('switch-dialog').dataset.busy==='true')formBusy('switch-dialog',false);}});
$('delete-form').addEventListener('submit',async event=>{event.preventDefault();formBusy('delete-dialog',true);try{await state.api.call('DELETE','profiles/'+encodeURIComponent(state.deleteTarget.id),{scope:state.scope,revision:state.deleteTarget.revision});formBusy('delete-dialog',false);closeDialog('delete-dialog');toast('供应商配置已删除。');await load();}catch(error){showError('delete-error',error);}finally{if($('delete-dialog').dataset.busy==='true')formBusy('delete-dialog',false);}});
document.addEventListener('keydown',event=>{if((event.ctrlKey||event.metaKey)&&event.key===','){event.preventDefault();showDialog('connect-dialog');}});
render();
try{const response=await fetch('/router/v1/ui-bootstrap',{cache:'no-store',redirect:'error'});if(response.ok){const bootstrap=await response.json();if(bootstrap.demo&&bootstrap.token)await connect(bootstrap.token);}}catch{toast('Router 暂不可用，请从连接窗口重试。',true);}
