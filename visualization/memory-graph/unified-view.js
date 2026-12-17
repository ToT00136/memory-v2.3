(function (root) {
  'use strict';
  const ALL = 'imported-all';
  const plain = x => typeof x === 'string' ? x.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/gu, '\ufffd') : '';
  const originKey = row => JSON.stringify([row.accountScope, row.chatKey, row.subjectId]);
  const sessionKey = row => JSON.stringify([row.accountScope, row.chatKey]);
  const sourceKey = (row, sourceId) => JSON.stringify([row.accountScope, row.chatKey, row.subjectId, sourceId]);
  const trace = () => ({queryNodeId: null, retrievedIds: [], rawAssociationIds: [], adoptedIds: [], injectedIds: [], steps: []});

  function build(payload, options) {
    options = options || {};
    if (!payload || payload.format !== 'memory-graph-live' || payload.readOnly !== true || payload.perspective !== 'third-person') {
      throw new Error('统一导入视图只接受独立历史视角的只读数据。');
    }
    const facts = payload.facts || [], rawSources = payload.sources || [];
    if (!Array.isArray(facts) || !Array.isArray(rawSources) || facts.length > 10000 || rawSources.length > 10000) {
      throw new Error('统一导入列表无效或超过本地显示上限。');
    }
    const labels = new Map((payload.scopeLabels || []).map(x => [originKey(x), x]));
    const sessions = new Map((payload.historySessions || []).map(x => [sessionKey(x), x]));
    for (const row of facts) {
      if (!sessions.has(sessionKey(row))) sessions.set(sessionKey(row), {
        accountScope: row.accountScope, chatKey: row.chatKey, chatLabel: row.chatKey,
        accountLabel: String(row.subject || '').split('/')[1] || '历史导入'});
    }
    const orderedSessions = [...sessions.keys()].sort();
    const centers = new Map(orderedSessions.map((key, index) => [key, {
      x: (index % 7 - 3) * 112, y: (Math.floor(index / 7) - 2) * 112, z: Math.sin(index * 1.7) * 65}]));
    const sourceRows = new Map(rawSources.map(x => [sourceKey(x, x.sourceId), x]));
    const search = String(options.search || '').trim().toLocaleLowerCase();
    const platform = String(options.platform || '').toLocaleLowerCase();
    const role = String(options.role || '');
    const memoryNodes = [], edges = [], sourceNodes = new Map(), sourceByMemory = new Map();
    const groupMembers = new Map(), scopes = new Set();
    const provenance = (row, authorRole) => {
      const named = labels.get(originKey(row)) || {}, session = sessions.get(sessionKey(row)) || {};
      const parts = String(row.subject || named.subjectLabel || '').split('/');
      return {originAccountScope: row.accountScope, originChatKey: row.chatKey, originSubjectId: row.subjectId,
        originSubjectLabel: plain(named.subjectLabel || row.subject || row.subjectId),
        originSessionTitle: plain(session.chatLabel || row.chatKey),
        originPlatform: plain(parts[1] || String(session.accountLabel || '').split('·').at(-1)?.trim() || 'unknown'),
        sourceRole: authorRole || 'unknown', perspective: row.perspective || payload.perspective,
        originGroupKey: sessionKey(row)};
    };

    for (const row of facts) {
      const support = (row.sourceIds || []).map(id => sourceRows.get(sourceKey(row, id))).filter(Boolean);
      const roles = [...new Set(support.map(x => x.role || 'unknown'))];
      const origin = provenance(row, roles.join(' / ') || 'unknown');
      if (platform && origin.originPlatform.toLocaleLowerCase() !== platform) continue;
      if (role && !roles.includes(role)) continue;
      const searchable = [row.content, row.subject, origin.originSessionTitle, origin.originPlatform,
        ...support.map(x => x.text)].join('\n').toLocaleLowerCase();
      if (search && !searchable.includes(search)) continue;
      const id = 'memory:' + row.id;
      const node = {id, scopeId: ALL, type: 'memory', memoryId: row.id,
        label: plain(row.content).slice(0, 512), content: plain(row.content), recordType: row.kind,
        status: row.archived ? 'archived' : row.status, hasEvidence: support.length > 0 && row.hasEvidence !== false,
        confidence: row.confidence, importance: row.importance, observedAt: row.observedAt, createdAt: row.createdAt,
        updatedAt: row.updatedAt, eventStart: row.eventStart, eventEnd: row.eventEnd, topicKey: row.topicKey,
        supersedes: row.supersedes, supersededBy: row.supersededBy, ...origin};
      memoryNodes.push(node); scopes.add(originKey(row));
      if (!groupMembers.has(origin.originGroupKey)) groupMembers.set(origin.originGroupKey, []);
      groupMembers.get(origin.originGroupKey).push(node);
      const evidence = [];
      for (const src of support) {
        const key = sourceKey(src, src.sourceId);
        if (!sourceNodes.has(key)) sourceNodes.set(key, {
          id: 'source:' + key, scopeId: ALL, type: 'source', sourceId: src.sourceId, recordType: 'source_record',
          label: plain((src.role || 'unknown') + ' · ' + src.text).slice(0, 512), sourceText: plain(src.text),
          observedAt: src.timeUnknown ? null : src.observedAt, sourceStart: src.sourceStart,
          sourceLength: src.sourceLength, truncated: src.truncated,
          ...provenance({...src, subject: row.subject}, src.role || 'unknown')});
        const source = sourceNodes.get(key); evidence.push(source);
        edges.push({id: 'support:' + id + ':' + source.id, scopeId: ALL, from: id, to: source.id,
          type: 'supports', label: '原始来源证据', accepted: true});
      }
      sourceByMemory.set(id, evidence);
    }

    const filtered = Boolean(search || platform || role), hubs = [];
    for (const key of orderedSessions) {
      const session = sessions.get(key), members = groupMembers.get(key) || [];
      if (filtered && !members.length) continue;
      const title = plain(session.chatLabel || session.chatKey), platformLabel = plain(session.accountLabel || '历史导入');
      const hub = {id: 'session:' + key, scopeId: ALL, type: 'topic', label: title.slice(0, 512),
        content: `${platformLabel} · ${title}\n当前显示 ${members.length} 条记忆。会话连接线仅表示原始归属，不代表记录之间存在语义关联。` +
          (!members.length && !filtered ? '\n此会话仅有全文归档，没有原生记忆索引；没有补造记忆节点。' : ''),
        status: 'current', recordType: 'imported_session_group', originGroupKey: key,
        originAccountScope: session.accountScope, originChatKey: session.chatKey,
        originSubjectId: '会话分组（无单一作者）', originSubjectLabel: '原始会话分组',
        originSessionTitle: title, originPlatform: platformLabel, position: centers.get(key)};
      hubs.push(hub);
      const ordered = members.slice().sort((a, b) => a.id.localeCompare(b.id));
      ordered.forEach((node, index) => {
        const center = centers.get(key), angle = index * 2.399963229728653;
        const radius = 16 + 38 * Math.sqrt((index + 1) / (ordered.length + 1));
        node.position = {x: center.x + Math.cos(angle) * radius, y: center.y + Math.sin(angle) * radius,
          z: center.z + Math.sin(index * .73) * 32};
        for (const source of sourceByMemory.get(node.id) || []) {
          if (!source.position) source.position = {x: node.position.x + 5, y: node.position.y + 5, z: node.position.z + 6};
        }
        edges.push({id: 'session-member:' + node.id, scopeId: ALL, from: node.id, to: hub.id,
          type: 'topic_member', label: '原始会话归属（非语义关联）', accepted: true});
      });
    }
    const nodes = [...memoryNodes, ...sourceNodes.values(), ...hubs];
    const scenario = {id: ALL, label: '所有导入记忆 · 统一视图', state: 'unified', snapshotAt: payload.snapshotAt,
      query: search, notes: ['全部导入记忆在同一视图中浏览，保留每条记录的原始平台、会话、作者和来源。分组线只是出处归属，不是推断关系；未改写数据库身份或事实。'], nodes, edges};
    return {scope: {id: ALL, account: '全部导入来源', chat: '全部导入会话', subject: '全部作者', label: '所有导入记忆'},
      scenario, nodes, edges, list: memoryNodes.slice(), topics: [], trace: trace(), rejected: 0,
      sourceByMemory, counts: {memories: memoryNodes.length, totalMemories: facts.length,
        sessions: sessions.size, visibleSessions: hubs.length, scopes: scopes.size, sourceRecords: sourceNodes.size},
      stats: {nodes: nodes.length, edges: edges.length, candidates: 0, injected: 0}};
  }

  function layout(nodes) {
    return new Map(nodes.map(node => [node.id, node.position || {x: 0, y: 0, z: 0}]));
  }
  root.MemoryGraphUnified = Object.freeze({build, layout});
})(typeof globalThis !== 'undefined' ? globalThis : this);
