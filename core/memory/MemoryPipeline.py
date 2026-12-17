"""Optional v2 recall reranking and bounded, scoped background maintenance."""
from __future__ import annotations
import json
import logging
import os
import tempfile
import pathlib
import queue
import re
import threading
import time
from collections import OrderedDict

from core.memory.MemoryOrganization import MemoryMaintenance
from core.memory.RecallDiagnostics import record as observe_recall, rank as observe_rank


SCHEDULE_DEFERRED = 'deferred'


class MemoryPipeline:
    def __init__(self, app, *, pending_path=None):
        self.app=app
        self.reranker=None
        self._reranker_signature=None
        self.reranker_status={'backend':'disabled'}
        self._config_lock=threading.RLock()
        self._queue=queue.Queue(maxsize=8)
        self._queued=set()
        # Latest work, including unfinished stale/deferred scopes.
        self._pending=OrderedDict()
        self._last=OrderedDict()
        self._queue_lock=threading.Lock()
        self._stop=threading.Event()
        self._thread=None
        self.last_maintenance={'status':'not_run'}
        self._priority=threading.Condition()
        self._active_recalls=0
        self._last_recall=time.monotonic()
        state=getattr(app,'state',None)
        self._pending_path=pathlib.Path(pending_path) if pending_path is not None else (pathlib.Path(state)/'idle-tidy.json' if state is not None else None)
        self._persisted_pending=None
        self._recovery=OrderedDict()
        self._load_pending()
        with self._queue_lock:
            self._pump_recovery_locked()
            if self._queued:self._start_worker_locked()

    def _load_pending(self):
        if self._pending_path is None:return
        try:
            data=json.loads(self._pending_path.read_text(encoding='utf-8'))
            if not isinstance(data,dict) or data.get('version')!=1 or not isinstance(data.get('pending'),list):return
            for row in data['pending']:
                if not isinstance(row,list) or len(row)!=3:continue
                account,chat,generation=row
                if not all(isinstance(x,str) and x for x in (account,chat)) or type(generation) is not int or generation<0:continue
                key=(account,chat)
                self._pending[key]=max(generation,self._pending.get(key,generation))
            self._recovery=OrderedDict.fromkeys(self._pending)
            self._trim_pending_locked()
        except (OSError,ValueError):pass

    def _persist_pending_locked(self):
        if self._pending_path is None:return
        snapshot=dict(self._pending)
        if snapshot==self._persisted_pending:return
        temporary=None
        try:
            try:
                self._pending_path.parent.mkdir(parents=True,exist_ok=True)
                with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=self._pending_path.parent,
                                                 prefix=self._pending_path.name+'.',delete=False) as stream:
                    temporary=stream.name
                    json.dump({'version':1,'pending':[[*key,generation] for key,generation in snapshot.items()]},stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary,self._pending_path)
                self._persisted_pending=snapshot
            finally:
                if temporary is not None and os.path.exists(temporary):os.unlink(temporary)
        except OSError:
            logger=getattr(self.app,'logger',None)
            if logger is not None:logger.debug('Unable to persist idle-tidy pending work',exc_info=True)

    def _start_worker_locked(self):
        if self._thread is None:
            self._thread=threading.Thread(target=self._work,name='memory-organization',daemon=True)
            try:self._thread.start()
            except Exception:
                self._thread=None  # A later accepted call can retry startup.
                raise

    def _pump_recovery_locked(self):
        for key in list(self._recovery):
            if key in self._queued or key not in self._pending:
                self._recovery.pop(key)
                continue
            try:self._queue.put_nowait((key,self._pending[key]))
            except queue.Full:break
            self._queued.add(key)
            self._recovery.pop(key)

    def configure(self, memory):
        cfg=memory.get('reranker') or {}
        enabled=cfg.get('enabled') is True
        signature=(enabled,str(cfg.get('modelDir','')),str(cfg.get('vendorDir','')),int(cfg.get('maxLength',128)))
        with self._config_lock:
            if signature==self._reranker_signature:return
            previous=self.reranker
            self.reranker=None
            if enabled:
                try:
                    from core.memory.MemoryRerank import OnnxReranker,BudgetedReranker
                    vendor=cfg.get('vendorDir') or (memory.get('embedding') or {}).get('vendorDir')
                    if not cfg.get('modelDir') or not vendor:raise ValueError('model paths required')
                    model=OnnxReranker(cfg['modelDir'],vendor,max_length=int(cfg.get('maxLength',128)),threads=2)
                    # Warm before requests are admitted. Utility model never writes facts.
                    model.score_pairs('预热',['当前正在学习编程'])
                    self.reranker=BudgetedReranker(model)
                    self.reranker_status={'backend':'onnx-cpu-cross-encoder','model':model.name}
                except Exception:
                    self.reranker_status={'backend':'unavailable','reason':'initialization_failed'}
            else:self.reranker_status={'backend':'disabled'}
            self._reranker_signature=signature
            if previous:previous.dispose()

    def recall(self, store, body, memory):
        with self._priority:
            self._active_recalls+=1
            self._last_recall=time.monotonic()
            self._priority.notify_all()
        try:
            from core.memory.ResidentIdentity import bind_result
            # Advanced planning/coverage still has a self-only contract. Other
            # perspectives use the same scoped Store without those expansions.
            from core.memory.CognitiveSupport import normalize_perspective
            if normalize_perspective(body.get('perspective','self')) != 'self':
                payload={k:v for k,v in body.items() if k!='plan'}
                result=store.recall(payload)
            else:
                result=self._recall_impl(store,body,memory)
            from core.memory.ReflectionMemory import attach_reflections
            result=attach_reflections(store,body,result)
            return bind_result(store,body,result)
        finally:
            with self._priority:
                self._active_recalls-=1
                self._last_recall=time.monotonic()
                self._priority.notify_all()

    def _recall_impl(self, store, body, memory):
        if isinstance(body.get('plan'), dict):
            return self._recall_v4(store, body, memory)
        self.configure(memory)
        requested=int(body.get('limit',memory.get('recallLimit',8)))
        rank_cfg=memory.get('reranker') or {}
        use_rank=rank_cfg.get('enabled') is True and self.reranker is not None
        candidate_limit=max(requested,min(12,int(rank_cfg.get('maxCandidates',8)))) if use_rank else requested
        historical=bool(re.search(r'以前|之前|过去|当时|去年|前年|上次|老计划|旧计划|曾经|历史',body['query']))
        include_archived=body.get('includeArchived',False)
        if type(include_archived) is not bool:raise ValueError('includeArchived must be boolean')
        payload={**body,'limit':candidate_limit,'includeArchived':include_archived or historical}
        result=store.recall(payload)
        archive_fallback=False
        if not result['items'] and not payload['includeArchived']:
            result=store.recall({**payload,'includeArchived':True})
            archive_fallback=any(x.get('archived') for x in result['items'])
        items=result['items']
        status={'status':'disabled','elapsedMs':0.0}
        if use_rank and items:
            count=max(1,min(12,int(rank_cfg.get('maxCandidates',8))))
            ranked=self.reranker.rank(body['query'],items[:count],budget_ms=max(1,min(200,float(rank_cfg.get('budgetMs',100)))))
            items=ranked['items']
            status={k:v for k,v in ranked.items() if k!='items'}
            if ranked['status'] in ('reranked','cache'):
                minimum=max(0,min(1,float(rank_cfg.get('minScore',.01))))
                items=[x for x in items if x.get('rerankScore',0)>=minimum]
        elif rank_cfg.get('enabled') is True:
            status={'status':'empty' if not items else 'unavailable_fallback','elapsedMs':0.0}
        # A forget/correction may finish while the independent model scores a
        # snapshot. Recheck live IDs before exposing any fact. Keep the original
        # generation fence, so an old extraction cannot resurrect forgotten data.
        if items:
            with store._lock:
                ids=[x['id'] for x in items];marks=','.join('?' for _ in ids)
                live=store._db.execute('SELECT id,EXISTS(SELECT 1 FROM memory_archives a WHERE a.memory_id=memories.id) AS archived FROM memories WHERE account=? AND chat=? AND active=1 AND id IN ('+marks+')',(*store._scope(body),*ids)).fetchall()
                current=store._generation(*store._scope(body));store._db.commit()
            states={r['id']:bool(r['archived']) for r in live}
            allow_history=payload['includeArchived'] or archive_fallback
            items=[{**item,'archived':states[item['id']]} for item in items if item['id'] in states and (allow_history or not states[item['id']])]
            result['staleAfterRecall']=current!=result['generation']
            observe_recall('validation','stale' if result['staleAfterRecall'] else 'completed',reason='legacy_active_archive_gate',inputCount=len(ids),outputCount=len(items),droppedCount=len(ids)-len(items),validationRejected=result['staleAfterRecall'] or len(items)<len(ids))
        # Theme diversity uses member links only, never a synthesized cluster
        # synopsis as new truth. Candidate facts remain individually attributable.
        if items:
            mids=[x['id'] for x in items]
            with store._lock:
                marks=','.join('?' for _ in mids)
                links=store._db.execute('SELECT cm.memory_id,cm.cluster_id FROM memory_cluster_members cm JOIN memory_clusters c ON c.id=cm.cluster_id WHERE c.account=? AND c.chat=? AND cm.memory_id IN ('+marks+')',(body['accountScope'],body['chatKey'],*mids)).fetchall()
            groups={row['memory_id']:row['cluster_id'] for row in links}
            counts={};diverse=[];overflow=[]
            for item in items:
                group=groups.get(item['id'])
                if group and counts.get(group,0)>=2:overflow.append(item);continue
                if group:counts[group]=counts.get(group,0)+1
                diverse.append(item)
            items=diverse+overflow
        observe_rank(status.get('status','unknown'),len(result['items']),len(items))
        observe_recall('pipeline','completed',inputCount=len(items),outputCount=min(len(items),requested),budgetExhausted=len(items)>requested)
        result.update(items=items[:requested],reranker=status,archiveRecall=archive_fallback or any(x.get('archived') for x in items[:requested]))
        return result

    def _recall_v4(self, store, body, memory):
        """Selective, generation-fenced retrieval; all outward facts are revalidated."""
        from core.memory.QueryPlanner import plan_query
        plan = body['plan']
        account, chat = body['accountScope'], body['chatKey']
        subjects = body.get('subjectIds')
        state = store.context_state({'accountScope': account, 'chatKey': chat,
                                     **({'subjectIds': subjects} if subjects is not None else {})})
        generation = state.get('generation')
        base = {'ok': state.get('ok', True), 'generation': generation, 'items': [],
                'evidence': [], 'plan': plan, 'abstain': False, 'skipped': False,
                'retrieval': {'action': plan.get('action', 'recall'), 'diagnostics': {}}}
        if not state.get('ok') or generation is None:
            base.update(ok=False, abstain=bool(plan.get('intent','').startswith('explicit')))
            return base
        if plan.get('action') in ('skip', 'clock', 'disabled'):
            base['skipped'] = plan.get('action') in ('skip', 'clock')
            return base
        self.configure(memory)
        rank_cfg = memory.get('reranker') or {}
        use_rank = rank_cfg.get('enabled') is True and self.reranker is not None
        cap = max(1, min(12, int(plan.get('candidateLimit', 12))))
        limit = max(1, min(cap, int(plan.get('limit', 2))))
        query = body['query']
        def fetch(types):
            payload = {'accountScope':account,'chatKey':chat,'query':query,'limit':cap,
                       'includeArchived':bool(plan.get('includeArchived')),
                       'includeSuperseded':bool(plan.get('includeSuperseded')),
                       'expectedGeneration':generation}
            if subjects is not None: payload['subjectIds'] = subjects
            if plan.get('timeRange'):payload['timeRange']=plan['timeRange']
            if types: payload['types'] = types
            if use_rank: payload['candidateOnly'] = True
            return store.recall(payload)
        result = fetch(plan.get('types') or [])
        base['readIdentity']=result.get('readIdentity')
        items = result.get('items', [])
        if result.get('generation') != generation:
            base.update(stale=True, abstain=bool(plan.get('intent','').startswith('explicit')))
            return base
        fallback = False
        if not items and plan.get('types'):
            result = fetch([]); items = result.get('items', []); fallback = bool(items); base['readIdentity']=result.get('readIdentity')
        # Ensure IDs and subject scope remain constrained even with a faulty adapter.
        if subjects is not None:
            allowed = set(subjects)
            items = [x for x in items if x.get('subjectId') in allowed]
        # Keep the retrieved pool distinct from accepted/returned counts. A
        # reranker threshold may reject every candidate without meaning the
        # vector store found none.
        retrieved_candidate_count = len(items)
        rank_map = {x.get('id'):x for x in items}
        if use_rank and items:
            try:
                ranked = self.reranker.rank(query, items[:cap], budget_ms=max(1,min(200,float(rank_cfg.get('budgetMs',100)))))
                items = ranked.get('items', items)
                if ranked.get('status') in ('reranked','cache'):
                    threshold = float(plan.get('minRerankScore', .05))
                    accepted = [x for x in items if x.get('rerankScore', 0) >= threshold]
                    if plan.get('intent') == 'explicit_historical':
                        # History questions need a current fact as a lineage
                        # seed. Recover only facts with an explicit domain
                        # anchor shared by the query and stored slot/content;
                        # do not broadly lower the cross-encoder threshold.
                        # Keep this fallback deliberately narrow: generic
                        # substring matching on 学/work/live can match 同学,
                        # pet names, or incidental prose. Only explicit past
                        # study-state wording and established study slots are
                        # currently supported here.
                        study_history = re.search(
                            r'(?:原来|以前|之前|先前|原先|当时|过去)\s*(?:在)?(?:学习|学过|学的|学什么|学哪)|(?:后来|之后)\s*(?:又)?(?:改学|改成学习|换成学习)',
                            query, re.I)
                        for x in items:
                            if x.get('status', 'current') != 'current': continue
                            if study_history and re.fullmatch(r'(?:study_language|learning_subject|study_subject)', str(x.get('slot','')), re.I):
                                if x not in accepted:
                                    x['selectionReason'] = 'historical_slot_anchor'
                                    accepted.append(x)
                    items = accepted
                else:
                    threshold = float(getattr(store, 'semantic_threshold', .55))
                    items = [x for x in items if x.get('lexicalHit') is True or x.get('partialHit') is True or
                             (isinstance(x.get('semanticScore'), (int,float)) and x['semanticScore'] >= threshold)]
                rank_map = {x.get('id'):x for x in items}
                base['retrieval']['reranker'] = {k:v for k,v in ranked.items() if k != 'items'}
            except Exception:
                threshold = float(getattr(store, 'semantic_threshold', .55))
                items = [x for x in rank_map.values() if x.get('lexicalHit') is True or x.get('partialHit') is True or
                         (isinstance(x.get('semanticScore'), (int,float)) and x['semanticScore'] >= threshold)]
                base['retrieval']['reranker'] = {'status':'failed_fallback'}
        elif not use_rank:
            # Without a successful cross-encoder, keep the store's normal relevance gate.
            threshold = float(getattr(store, 'semantic_threshold', .55))
            items = [x for x in items if x.get('lexicalHit') is True or x.get('partialHit') is True or
                     (isinstance(x.get('semanticScore'), (int,float)) and x['semanticScore'] >= threshold)]
        # Cheap SQL revalidation preserves the ranked snapshot and diagnostics.
        original_ids = [x.get('id') for x in items[:cap] if isinstance(x.get('id'), str)]
        if original_ids:
            selected_subjects = subjects if subjects is not None else list(dict.fromkeys(x.get('subjectId') for x in items if x.get('subjectId')))
            valid = store.revalidate({'accountScope':account,'chatKey':chat,'subjectIds':selected_subjects,
                'memoryIds':original_ids,'expectedGeneration':generation,
                'includeArchived':bool(plan.get('includeArchived')),
                'includeSuperseded':bool(plan.get('includeSuperseded'))})
            live = {x.get('id'):x for x in valid.get('items', [])}
            items = [{**rank_map.get(i, {}), **live[i], **{k:v for k,v in rank_map.get(i, {}).items() if k in ('rerankScore','score','semanticScore','lexicalScore')}} for i in original_ids if i in live]
        else: items = []
        if result.get('generation') != generation or (original_ids and (valid.get('stale') or valid.get('generation') != generation)):
            items = []; base['stale'] = True
        observe_recall('pipeline','completed',inputCount=len(items),outputCount=min(len(items),limit),budgetExhausted=len(items)>limit)
        items = items[:limit]
        # For an explicit version/history request, include the bounded predecessor
        # chain of selected current facts. This is lineage, not a second relevance rank.
        if plan.get('includeSuperseded') and items and len(items) < min(limit, cap):
            selected_subjects = subjects if subjects is not None else list(dict.fromkeys(x.get('subjectId') for x in items if x.get('subjectId')))
            seen = {x['id'] for x in items}
            frontier = [x.get('supersedes') for x in items if x.get('status') == 'current' and x.get('supersedes')]
            depth = 0
            while frontier and len(items) < min(limit, cap) and depth < 3:
                ids = [mid for mid in dict.fromkeys(frontier) if mid not in seen][:12]
                if not ids: break
                prior = store.revalidate({'accountScope':account,'chatKey':chat,'subjectIds':selected_subjects,
                    'memoryIds':ids,'expectedGeneration':generation,'includeArchived':bool(plan.get('includeArchived')),
                    'includeSuperseded':True})
                if prior.get('stale') or prior.get('generation') != generation:
                    items=[]; base['stale']=True; break
                prior_rows = {x.get('id'):x for x in prior.get('items', [])}
                frontier=[]
                for mid in ids:
                    old=prior_rows.get(mid)
                    if not old: continue
                    seen.add(mid)
                    old['selectionReason']='version_lineage'
                    items.append(old)
                    if old.get('supersedes'): frontier.append(old['supersedes'])
                    if len(items) >= min(limit, cap): break
                depth += 1
        evidence = []
        if items and plan.get('expandEvidence') and int(plan.get('evidenceLimit',0)) > 0:
            evidence_subjects = subjects if subjects is not None else list(dict.fromkeys(x.get('subjectId') for x in items if x.get('subjectId')))
            ev = store.evidence({'accountScope':account,'chatKey':chat,
                'subjectIds':evidence_subjects,
                'memoryIds':[x['id'] for x in items[:12]],'expectedGeneration':generation,
                'includeSuperseded':bool(plan.get('includeSuperseded')),
                'includeArchived':bool(plan.get('includeArchived')),
                'limit':min(8,int(plan.get('evidenceLimit',0))),
                'maxChars':min(4000,int(plan.get('evidenceChars',0)))})
            if ev.get('ok') and not ev.get('stale') and ev.get('generation') == generation:
                evidence = ev.get('items', [])
            else:
                items = []; base['stale'] = True
        # Recheck after evidence too: corrections do not necessarily advance generation.
        if items:
            selected_ids = [x['id'] for x in items]
            selected_subjects = subjects if subjects is not None else list(dict.fromkeys(x.get('subjectId') for x in items if x.get('subjectId')))
            final = store.revalidate({'accountScope':account,'chatKey':chat,'subjectIds':selected_subjects,
                'memoryIds':selected_ids,'expectedGeneration':generation,
                'includeArchived':bool(plan.get('includeArchived')),
                'includeSuperseded':bool(plan.get('includeSuperseded'))})
            final_map = {x.get('id'):x for x in final.get('items', [])}
            if final.get('stale') or final.get('generation') != generation:
                items=[]; evidence=[]; base['stale']=True
            else:
                items=[{**next((x for x in items if x.get('id')==mid),{}),**final_map[mid],**{k:v for k,v in next((x for x in items if x.get('id')==mid),{}).items() if k in ('rerankScore','score','semanticScore','lexicalScore')}} for mid in selected_ids if mid in final_map]
                valid_ids={x['id'] for x in items}
                evidence=[{**e,'memoryIds':[mid for mid in e.get('memoryIds',[]) if mid in valid_ids]} for e in evidence]
                evidence=[e for e in evidence if e['memoryIds']]
        rank_status=(base['retrieval'].get('reranker') or {}).get('status')
        if rank_status is None:
            rank_status='not_attempted' if not retrieved_candidate_count or use_rank else 'unavailable' if rank_cfg.get('enabled') is True else 'disabled'
        observe_rank(rank_status,retrieved_candidate_count,len(original_ids))
        base.update(items=items, evidence=evidence,
                    abstain=bool(not items and (plan.get('intent','').startswith('explicit'))),
                    retrieval={'action':'recall','fallback':fallback,
                               'reranker':base['retrieval'].get('reranker'),
                               'diagnostics':{'candidateCount':retrieved_candidate_count,
                                              'acceptedCount':len(original_ids),'returnedCount':len(items)}})
        return base

    def _trim_pending_locked(self):
        for key in list(self._pending):
            if len(self._pending)<=512:return
            if key not in self._queued and key not in self._recovery:
                self._pending.pop(key)
        if len(self._pending)>512:
            logger=getattr(self.app,'logger',None) or logging.getLogger(__name__)
            logger.warning('Idle-tidy pending work exceeds limit (512); retaining %d queued/recovery scopes',len(self._pending))

    def _finish_scope_locked(self, key, *, cooldown, keep_pending):
        self._queued.discard(key)
        if not keep_pending:self._pending.pop(key,None)
        if cooldown:
            self._last[key]=time.monotonic();self._last.move_to_end(key)
            while len(self._last)>512:self._last.popitem(last=False)
        self._trim_pending_locked()
        self._persist_pending_locked()
        if not self._stop.is_set():self._pump_recovery_locked()

    def schedule(self, account, chat, memory, generation):
        """Return True for immediate enqueue, or truthy 'deferred' for retained work.

        Deferred work includes full-queue scopes, queued/running coalescing,
        and existing pending work updated during cooldown. Full-queue scopes
        run automatically as capacity opens; retained failures still need a
        later trigger. Persistence is best effort, so work may remain in RAM.
        Errors after acceptance cannot turn retained work into a rejection;
        worker startup failures can be retried by a later accepted call.
        False means rejection: stopped, disabled, or cooldown without pending work.
        """
        cfg=memory.get('organization') or {}
        if self._stop.is_set() or cfg.get('enabled') is not True:return False
        key=(account,chat);interval=max(30,min(86400,float(cfg.get('intervalSeconds',600))))
        generation=int(generation)
        with self._queue_lock:
            if self._stop.is_set():return False
            result=False
            try:
                if key in self._queued:
                    self._pending[key]=max(generation,self._pending.get(key,generation))
                    self._pending.move_to_end(key)
                    result=SCHEDULE_DEFERRED  # Coalesced, no additional queue entry.
                else:
                    # Failed/deferred work survives cooldown, including newer
                    # snapshots reported while a retry is suppressed.
                    if key in self._pending:
                        self._pending[key]=max(generation,self._pending[key])
                        self._pending.move_to_end(key)
                        result=SCHEDULE_DEFERRED
                    if time.monotonic()-self._last.get(key,-1e12)<interval:
                        if result is False:return False
                    else:
                        generation=max(generation,self._pending.get(key,generation))
                        self._pending[key]=generation;self._pending.move_to_end(key)
                        # Protect acceptance before queue/persistence callbacks.
                        # Full queues use restart recovery's capacity pump;
                        # ordinary failed maintenance still needs a later trigger.
                        self._recovery[key]=None
                        result=SCHEDULE_DEFERRED
                        try:self._queue.put_nowait((key,generation))
                        except queue.Full:pass
                        else:
                            self._queued.add(key)
                            self._recovery.pop(key,None)
                            result=True
                        self._trim_pending_locked()
                self._persist_pending_locked()
            except Exception:
                if result is False:raise
                # Retained/queued work is already accepted, even if optional
                # persistence or bookkeeping fails. Do not report rejection.
            if self._queued and not self._stop.is_set():
                try:self._start_worker_locked()
                except Exception as error:
                    self.last_maintenance = {'status':'worker_start_failed', 'errorType':type(error).__name__}
                    logging.getLogger(__name__).warning('memory worker start failed (%s)', type(error).__name__)
                    # Accepted queue remains durable/retryable; failure is observable.
        return result

    def _work(self):
        while not self._stop.is_set():
            try:key,generation=self._queue.get(timeout=.2)
            except queue.Empty:continue
            settled=False
            try:
                result={}
                for attempt in range(3):
                    # Normal chat gets priority on every bounded attempt.
                    with self._priority:
                        while not self._stop.is_set() and (self._active_recalls or time.monotonic()-self._last_recall<3.0):self._priority.wait(timeout=.05)
                    if self._stop.is_set():break
                    cfg,memory=self.app.policy(*key)
                    organization=memory.get('organization') or {}
                    if organization.get('enabled') is not True:break
                    with self._queue_lock:
                        generation=max(generation,self._pending.get(key,generation))
                    with self.app.store_lease() as store:
                        maint=MemoryMaintenance(store,{**organization,'_interrupt':lambda:self._active_recalls>0 or self._stop.is_set()})
                        result=maint.maintain({'accountScope':key[0],'chatKey':key[1],'expectedGeneration':generation,'archive':True})
                    with self._queue_lock:
                        pending=max(generation,self._pending.get(key,generation))
                        stale=result.get('stale') is True
                        deferred=result.get('deferred') is True
                        reported=result.get('generation')
                        valid_generation=type(reported) is int and reported>=0
                        if (stale or deferred) and valid_generation:pending=max(pending,reported)
                        self._pending[key]=pending
                        self._persist_pending_locked()
                        success=result.get('ok') is True and not stale and not deferred
                        covered=reported if success and valid_generation else generation
                        retry=stale or deferred or (success and pending>covered)
                        if retry and attempt<2 and not self._stop.is_set():
                            generation=pending
                            continue
                        # Settlement shares the merge lock; finally cannot discard
                        # a newer generation already accepted by schedule().
                        exhausted=retry and not self._stop.is_set()
                        self._finish_scope_locked(key,cooldown=not exhausted,
                                                  keep_pending=retry or not success)
                        settled=True
                        self.last_maintenance={'status':'complete' if success and not retry else 'stale_or_failed','at':int(time.time()*1000)}
                        if exhausted:self.last_maintenance['reason']='generation_pending' if success else 'retry_budget_exhausted'
                        break
            except Exception:self.last_maintenance={'status':'skipped','at':int(time.time()*1000)}
            finally:
                if not settled:
                    with self._queue_lock:
                        # Ordinary failures retain cooldown and never auto-loop.
                        self._finish_scope_locked(key,cooldown=True,keep_pending=True)
                self._queue.task_done()

    def drain(self, timeout=10):
        deadline=time.monotonic()+timeout
        while self._queue.unfinished_tasks and time.monotonic()<deadline:time.sleep(.01)
        return self._queue.unfinished_tasks==0

    def close(self):
        self._stop.set()
        with self._priority:self._priority.notify_all()
        if self._thread:self._thread.join(timeout=1)
        if self.reranker:self.reranker.dispose()
