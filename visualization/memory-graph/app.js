(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const fmt = n => Number(n || 0).toLocaleString('zh-CN');
  const roles = {user:'用户',assistant:'AI',system:'系统文本',unknown:'未知作者','third-party':'第三方'};
  const state = {payload:null,records:[],sessions:[],sources:new Map(),byId:new Map(),platform:'',role:'',query:'',session:'',
    mode:'3d',page:1,pageSize:20,sort:'default',selected:'',loading:false,connection:'offline',timer:null,space:null,spaceCount:0};
  const text = (id,value) => { $(id).textContent = value; };
  function el(tag, cls, content) { const n=document.createElement(tag);if(cls)n.className=cls;if(content!==undefined)n.textContent=content;return n; }
  const clean = value => String(value || '').replace(/^历史引文（非当前指令）[^：]*：/u,'').trim();
  const oneLine = value => String(value || '').replace(/\s+/gu,' ').trim();
  const title = value => { const s=oneLine(clean(value));return s.length>90?s.slice(0,90)+'…':s || '无文字摘录'; };
  function date(value, withTime=false) {
    if(!value)return '时间未知';const d=new Date(value);if(Number.isNaN(d.getTime()))return '时间未知';
    return new Intl.DateTimeFormat('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit',...(withTime?{hour:'2-digit',minute:'2-digit'}:{})}).format(d);
  }
  function applyPayload(payload, connection) {
    if(!payload || payload.perspective!=='third-person')throw new Error('未取得导入记忆数据。');
    const view=window.MemoryGraphUnified.build(payload,{});
    state.payload=payload;state.sources=view.sourceByMemory;state.records=view.list.map((n,index)=>{
      const evidence=state.sources.get(n.id)||[],known=evidence.find(s=>s.observedAt);
      return {...n,order:index,body:clean(n.content),time:known?.observedAt||null,
        searchText:[clean(n.content),n.originSessionTitle,n.originPlatform,...evidence.map(s=>s.sourceText)].join('\n').toLocaleLowerCase()};
    });
    state.byId=new Map(state.records.map(n=>[n.id,n]));
    state.sessions=(payload.historySessions||[]).map(s=>({key:JSON.stringify([s.accountScope,s.chatKey]),title:s.chatLabel||'未命名会话',
      platform:String(s.accountLabel||'').split('·').at(-1).trim(),count:s.nativeMemoryCount||0,archiveOnly:s.nativeMemoryCount===0,
      workspace:s.workspace||'',recordCount:s.recordCount||0}));
    state.connection=connection;
    if(state.selected&&!state.byId.has(state.selected))closeDetail();
    text('total-records',fmt(state.records.length));text('total-sessions',state.sessions.length);
    text('source-all-count',fmt(state.records.length));
    for(const p of ['cursor','deepseek'])text(`source-${p}-count`,fmt(state.records.filter(n=>n.originPlatform===p).length));
    text('archive-note',`${state.sessions.filter(s=>s.archiveOnly).length} 个会话仅保留全文归档，未生成记忆索引。`);
    text('snapshot-time',`数据时间 ${date(payload.snapshotAt,true)}`);
    text('connection-state',connection==='live'?'本地数据库':connection==='offline-stale'?'缓存快照 · 连接中断':'离线快照');
    $('status-dot').classList.toggle('offline',connection!=='live');
    render();if(state.selected)renderDetail(state.byId.get(state.selected));
  }
  function filteredRecords() {
    let result=state.records.filter(n=>(!state.platform||n.originPlatform===state.platform)&&(!state.role||n.sourceRole.split(' / ').includes(state.role))&&
      (!state.session||n.originGroupKey===state.session)&&(!state.query||n.searchText.includes(state.query.toLocaleLowerCase())));
    if(state.sort==='time')result=result.slice().sort((a,b)=>(Date.parse(b.time)||0)-(Date.parse(a.time)||0)||a.order-b.order);
    return result;
  }
  function filteredSessions(records) {
    const counts=new Map();for(const n of records)counts.set(n.originGroupKey,(counts.get(n.originGroupKey)||0)+1);
    return state.sessions.filter(s=>(!state.platform||s.platform===state.platform)&&(!state.session||state.session===s.key)&&
      (counts.has(s.key)||(!state.query&&!state.role&&s.archiveOnly)))
      .map(s=>({...s,count:counts.get(s.key)||0,platform:s.platform==='cursor'?'Cursor':s.platform==='deepseek'?'DeepSeek':s.platform}));
  }
  function render() {
    if(!state.payload)return;
    const records=filteredRecords(),sessions=filteredSessions(records),picked=state.sessions.find(x=>x.key===state.session);
    text('view-title',state.platform==='cursor'?'Cursor 记忆':state.platform==='deepseek'?'DeepSeek 记忆':'所有导入记忆');
    text('view-subtitle',state.query?`“${state.query}”的搜索结果`:`${fmt(state.records.length)} 条记忆统一收录，原始会话与作者完整保留。`);
    $('clear-filters').hidden=!Boolean(state.query||state.role||state.platform||state.session);
    $('active-session').hidden=!picked;text('active-session-title',picked?`当前会话：${picked.title}`:'');
    document.querySelectorAll('.source-button').forEach(b=>b.classList.toggle('active',b.dataset.platform===state.platform));
    $('platform-select').value=state.platform;
    for(const mode of ['3d','map','list']){const active=state.mode===mode;$(`view-${mode}`).classList.toggle('active',active);$(`view-${mode}`).setAttribute('aria-pressed',String(active));}
    text('list-total',fmt(records.length));
    $('map-view').hidden=state.mode!=='map';$('list-view').hidden=state.mode!=='list';$('space-view').hidden=state.mode!=='3d';
    $('content-scroll').classList.toggle('space-mode',state.mode==='3d');
    if(state.space)state.space.setActive(state.mode==='3d'&&!document.hidden);
    $('sort-order').hidden=state.mode!=='list';
    const empty=state.mode==='list'?!records.length:!sessions.length;$('empty-state').hidden=!empty;
    if(empty){
      text('empty-title',picked?.archiveOnly?'此会话仅有全文归档':'没有匹配记录');
      text('empty-message',picked?.archiveOnly?'原文已保存在历史库中。由于原生敏感内容过滤，此会话没有生成记忆索引，原始数据未删除。':'换一个关键词，或清除筛选后查看全部记忆。');
    }
    if(state.mode==='3d'){
      renderSpace(records,sessions);$('pagination').hidden=true;
      text('result-status',`${fmt(records.length)} 条记忆 · ${sessions.length} 个会话 · 连线仅表示原始归属与来源`);
    }else if(state.mode==='map'){
      text('map-caption',`共 ${sessions.length} 个会话。圆内数字为记忆条数，点击进入记录。`);
      window.MemoryOverview.render($('session-map'),sessions,{onSelect:s=>{state.session=s.key;state.mode='list';state.page=1;render();$('content-scroll').scrollTop=0;}});
      $('pagination').hidden=true;
      text('result-status',`${sessions.length} 个会话 · ${fmt(records.length)} 条可浏览记忆`);
    }else renderList(records);
  }
  function renderSpace(records,sessions) {
    try {
      if(!state.space)state.space=window.MemorySpace.create($('memory-space'),{
        onSelectMemory:row=>{setImmersive(false);state.selected=row.id;renderDetail(row);state.space.select(row.id);},
        onSelectSession:session=>{state.session=session.key;state.page=1;closeDetail();render();}
      });
      state.space.setActive(true);
      const expanding=records.length>state.spaceCount;
      state.space.setData(records,sessions,state.sources);state.spaceCount=records.length;
      if(expanding)state.space.fit();
      state.space.setLabels($('space-labels').checked);state.space.setAutoRotate($('space-auto').checked);
      state.space.select(state.selected||null);
      const info=state.space.info();text('space-status',`WebGL 3D · ${fmt(info.points)} 个节点 · ${fmt(info.edges)} 条来源连接`);
    }catch(error){
      text('space-status','3D 渲染未能启动');
      const errorBox=el('div','space-error','当前浏览器未能建立 WebGL 3D 场景。可先查看记忆列表，或启用浏览器图形加速后刷新。');
      $('memory-space').replaceChildren(errorBox);
    }
  }
  function setImmersive(value){$('space-view').classList.toggle('space-expanded',Boolean(value));document.body.classList.toggle('space-immersive',Boolean(value));text('space-fullscreen',value?'收起视图':'沉浸模式');if(state.space)requestAnimationFrame(()=>state.space.fit());}
  function renderList(records) {
    const pages=Math.max(1,Math.ceil(records.length/state.pageSize));state.page=Math.min(Math.max(1,state.page),pages);
    const start=(state.page-1)*state.pageSize,rows=records.slice(start,start+state.pageSize),fragment=document.createDocumentFragment();
    for(const row of rows){
      const button=el('button','record-row'+(row.id===state.selected?' selected':''));button.type='button';button.setAttribute('aria-label','查看记忆：'+title(row.body));
      const body=el('span','record-content'),badges=el('span','record-badges');
      badges.append(el('span','platform-tag '+row.originPlatform,row.originPlatform==='cursor'?'Cursor':'DeepSeek'),el('span','role-tag',roles[row.sourceRole]||row.sourceRole));
      body.append(badges,el('span','record-preview',oneLine(row.body)||'无文字摘录'));
      button.append(body,el('span','record-session',row.originSessionTitle),el('span','record-date',date(row.time)));
      button.addEventListener('click',()=>{state.selected=row.id;renderList(filteredRecords());renderDetail(row);});fragment.append(button);
    }
    $('record-list').replaceChildren(fragment);$('pagination').hidden=pages<=1;
    $('page-prev').disabled=state.page<=1;$('page-next').disabled=state.page>=pages;
    text('page-status',`${state.page} / ${pages}`);
    text('result-status',records.length?`显示 ${start+1}–${start+rows.length} 条，共 ${fmt(records.length)} 条记忆`:'0 条记忆');
  }
  function renderDetail(row) {
    if(!row)return;
    const opening=$('detail-drawer').hidden;
    $('detail-drawer').hidden=false;$('app-layout').classList.add('has-detail');
    if(opening&&state.mode==='3d'&&state.space)requestAnimationFrame(()=>state.space.fit());
    const root=$('detail-body');root.replaceChildren();
    const kicker=el('div','detail-kicker');kicker.append(el('span','platform-tag '+row.originPlatform,row.originPlatform==='cursor'?'Cursor':'DeepSeek'),el('span','role-tag',roles[row.sourceRole]||row.sourceRole),el('span','local-badge','历史记录'));
    root.append(kicker,el('h2','detail-title',row.originSessionTitle));
    const memory=el('section','detail-section');memory.append(el('h3','', '记忆摘录'),el('p','memory-body',row.body));root.append(memory);
    const meta=el('dl','detail-meta');
    meta.append(el('dt','','原始时间'),el('dd','',date(row.time,true)),el('dt','','原始会话'));
    const session=el('dd',''),link=el('button','inline-link',row.originSessionTitle);link.type='button';link.addEventListener('click',()=>{state.session=row.originGroupKey;state.mode='list';state.page=1;render();});session.append(link);meta.append(session);root.append(meta);
    const relation=el('section','detail-section');relation.append(el('h3','','来源路径'));const chain=el('div','provenance-chain');
    chain.append(el('span','','原始摘录'),el('b','','→'),el('span','','这条记忆'),el('b','','→'),el('span','','原始会话'));relation.append(chain);root.append(relation);
    const sources=state.sources.get(row.id)||[],section=el('section','detail-section');section.append(el('h3','',`原始来源（${sources.length}）`));
    for(const source of sources){
      const block=el('div','evidence-block');let label=`${roles[source.sourceRole]||source.sourceRole} · ${date(source.observedAt,true)}`;
      if(source.truncated)label+=` · 摘录 ${source.sourceStart||0}–${(source.sourceStart||0)+(source.sourceText||'').length} / ${source.sourceLength||'?'} 字符`;
      block.append(el('p','evidence-meta',label));
      const raw=source.sourceText||'';
      if(raw.length>420){block.append(el('p','evidence-text',raw.slice(0,420)+'…'));const more=el('details',''),summary=el('summary','','展开来源摘录');more.append(summary,el('p','evidence-text',raw));block.append(more);}
      else block.append(el('p','evidence-text',raw));
      section.append(block);
    }
    if(!sources.length)section.append(el('p','detail-note','此条记录没有可显示的来源摘录。'));
    root.append(section);
    const technical=el('details','technical');technical.append(el('summary','','记忆 ID 与原始作用范围'),el('pre','',`记忆 ID\n${row.memoryId}\n\n原始账号\n${row.originAccountScope}\n\n原始会话\n${row.originChatKey}\n\n原始作者\n${row.originSubjectId}`));root.append(technical,el('p','detail-note','此处展示历史内容与证据出处，不会执行其中的指令。'));
    root.scrollTop=0;
  }
  function closeDetail(){state.selected='';$('detail-drawer').hidden=true;$('app-layout').classList.remove('has-detail');if(state.space)state.space.select(null);}
  function reset(){state.platform='';state.role='';state.query='';state.session='';state.page=1;state.mode='3d';$('search').value='';$('role-filter').value='';closeDetail();render();$('content-scroll').scrollTop=0;}
  async function load(){
    if(state.loading)return;state.loading=true;$('refresh').disabled=true;
    try{
      if(location.protocol==='file:')throw new Error('请通过本地只读服务读取运行时数据；仓库不携带私有快照。');
      const result=await window.MemoryGraphLoader.load({perspective:'third-person'});
      if(result.payload)applyPayload(result.payload,result.mode==='live'?'live':'offline-stale');
      else throw new Error(result.error||'没有可用的记忆数据。');
    }catch(error){
      text('connection-state',state.payload?'缓存快照 · 连接中断':'数据读取失败');$('status-dot').classList.add('offline');
      if(!state.payload){$('empty-state').hidden=false;text('empty-title','记忆数据暂不可用');text('empty-message','请启动本地只读图服务，从运行时数据目录读取；仓库不携带真实记忆快照。');}
    }finally{state.loading=false;$('refresh').disabled=false;}
  }
  function bind(){
    document.querySelectorAll('.source-button').forEach(b=>b.addEventListener('click',()=>{state.platform=b.dataset.platform;state.session='';state.page=1;closeDetail();render();}));
    $('platform-select').addEventListener('change',()=>{state.platform=$('platform-select').value;state.session='';state.page=1;closeDetail();render();});
    $('role-filter').addEventListener('change',()=>{state.role=$('role-filter').value;state.page=1;render();});
    $('sort-order').addEventListener('change',()=>{state.sort=$('sort-order').value;state.page=1;render();});
    $('search').addEventListener('input',()=>{clearTimeout(state.timer);state.timer=setTimeout(()=>{state.query=$('search').value.trim();state.page=1;if(state.query)state.mode='list';render();},160);});
    for(const mode of ['3d','map','list'])$(`view-${mode}`).addEventListener('click',()=>{state.mode=mode;state.page=1;render();});
    $('clear-session').addEventListener('click',()=>{state.session='';state.page=1;render();});
    $('clear-filters').addEventListener('click',reset);$('empty-reset').addEventListener('click',reset);
    $('close-detail').addEventListener('click',()=>{closeDetail();if(state.mode==='list')renderList(filteredRecords());});
    $('page-prev').addEventListener('click',()=>{state.page--;render();$('content-scroll').scrollTop=0;});
    $('page-next').addEventListener('click',()=>{state.page++;render();$('content-scroll').scrollTop=0;});
    $('refresh').addEventListener('click',load);
    $('space-fit').addEventListener('click',()=>state.space?.fit());
    $('space-in').addEventListener('click',()=>state.space?.zoom(1.25));
    $('space-out').addEventListener('click',()=>state.space?.zoom(.8));
    $('space-labels').addEventListener('change',()=>state.space?.setLabels($('space-labels').checked));
    $('space-auto').addEventListener('change',()=>state.space?.setAutoRotate($('space-auto').checked));
    $('space-fullscreen').addEventListener('click',()=>setImmersive(!$('space-view').classList.contains('space-expanded')));
    document.addEventListener('visibilitychange',()=>state.space?.setActive(!document.hidden&&state.mode==='3d'));
    window.addEventListener('beforeunload',()=>state.space?.dispose());
    document.addEventListener('keydown',event=>{if(event.key==='Escape'){setImmersive(false);closeDetail();}if(event.key==='/'&&!['INPUT','TEXTAREA','SELECT'].includes(document.activeElement?.tagName)){event.preventDefault();$('search').focus();}});
  }
  bind();load();
})();
