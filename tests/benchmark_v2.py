"""Real loopback HTTP benchmark for the v2 embedding + cross-encoder pipeline.

Copies the v1 synthetic 3,000-row source with SQLite backup into an isolated
v2/work root. The source database is opened read-only and never modified.
"""
from __future__ import annotations
import importlib.util, json, math, pathlib, sqlite3, statistics, sys, threading, time, urllib.request, subprocess
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer

BASE = pathlib.Path(__file__).resolve().parents[1]
SOURCE = BASE/'work/memory-benchmark-3000.sqlite'
ACCOUNT = 'f' * 64
SUBJECT = 'e' * 64
CHAT = 'wechat:group:30001'
N = 3000

spec = importlib.util.spec_from_file_location('memory_api_bench_v2', BASE/'platform/scripts/memory-api.py')
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)

def percentile(values, p):
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s)-1, math.ceil(p*len(s))-1)]

def summarize(samples):
    vals = [x['elapsedMs'] for x in samples]
    return {'count':len(vals), 'p50Ms':round(statistics.median(vals),3) if vals else None,
            'p95Ms':round(percentile(vals,.95),3) if vals else None,
            'minMs':round(min(vals),3) if vals else None, 'maxMs':round(max(vals),3) if vals else None}

def backup_isolated(src_path, dst_path):
    if not src_path.is_file():
        raise FileNotFoundError(f'expected source benchmark database is missing: {src_path}')
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    source = sqlite3.connect(f'file:{src_path.as_posix()}?mode=ro', uri=True, timeout=15)
    target = sqlite3.connect(str(dst_path), timeout=15)
    try:
        source.backup(target)
        target.commit()
    finally:
        target.close()
        source.close()
    check = sqlite3.connect(f'file:{dst_path.as_posix()}?mode=ro', uri=True)
    try:
        rows, vectors, scopes = check.execute('SELECT count(*),sum(vector_blob IS NOT NULL),count(DISTINCT account||\':\'||chat) FROM memories').fetchone()
        if rows != N or vectors != N or scopes != 1:
            raise RuntimeError(f'copied database did not retain 3000 real vectors in one scope: rows={rows}, vectors={vectors}, scopes={scopes}')
        scope = check.execute('SELECT account,chat,count(*) FROM memories GROUP BY account,chat').fetchone()
        if scope != (ACCOUNT, CHAT, N):
            raise RuntimeError(f'copied database scope mismatch: {scope!r}')
    finally:
        check.close()
    return {'source':str(src_path),'isolatedCopy':str(dst_path),'records':rows,'persistedVectors':vectors,'scopeCount':scopes,'copyMethod':'SQLite backup from read-only source'}

def main():
    if not SOURCE.is_file():
        subprocess.run([sys.executable,str(BASE/'tests/benchmark_memory.py')],check=True)
    stamp = time.strftime('%Y%m%d-%H%M%S') + '-' + str(time.time_ns()%1000000).zfill(6)
    root = BASE/'work'/('perf-v2-http-' + stamp)
    db = root/'state/memory/memory.sqlite3'
    root.mkdir(parents=True)
    source_info = backup_isolated(SOURCE, db)
    (root/'config').mkdir(parents=True)
    (root/'state/weflow').mkdir(parents=True)
    embed_model = BASE/'models/bge-small-zh-v1.5'
    rerank_model = BASE/'models/bge-reranker-base-onnx'
    vendor = BASE/'runtime/vendor313'
    memory_cfg = {
        'enabled':True, 'halfLifeDays':14, 'recallLimit':8,
        'chats':{CHAT:True},
        'embedding':{'backend':'onnx','modelDir':str(embed_model),'vendorDir':str(vendor),'semanticThreshold':.55},
        'reranker':{'enabled':True,'modelDir':str(rerank_model),'vendorDir':str(vendor),'maxLength':128,
                    'maxCandidates':8,'budgetMs':100,'minScore':.01},
        'organization':{'enabled':False}
    }
    cfg={'memory':memory_cfg,'wechat':{'whitelist':{'groups':[30001],'private':[]}}}
    (root/'config/wechatagent.json').write_text(json.dumps(cfg,ensure_ascii=False,indent=2),encoding='utf-8')
    (root/'state/weflow/active-account.json').write_text(json.dumps({'id':ACCOUNT}),encoding='utf-8')
    app = api.MemoryApplication(root)
    server = ThreadingHTTPServer(('127.0.0.1',0),api.Handler)
    server.daemon_threads = True
    server.app = app
    serve = threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.02},name='v2-benchmark-http',daemon=True)
    serve.start()
    url=f'http://127.0.0.1:{server.server_port}'
    def request(method, payload=None):
        headers={'Authorization':'Bearer '+app.token}
        data=None
        if payload is not None:
            data=json.dumps({'accountScope':ACCOUNT,'chatKey':CHAT,**payload},ensure_ascii=False).encode('utf-8')
            headers['Content-Type']='application/json'
        req=urllib.request.Request(url+method,data,headers,method='GET' if data is None else 'POST')
        t=time.perf_counter()
        with urllib.request.urlopen(req,timeout=10) as response:
            raw=json.load(response)
        return raw,(time.perf_counter()-t)*1000

    samples_by_case={}
    case_specs=[('exact','唯一事实编号00001','00001'),('semantic','他在学习哪一种编程语言','我正在学习Rust编程')]
    status_counts={}
    maintenance_report={}
    app_start_status={'embedding':dict(app.embedding_status),'reranker':dict(app.pipeline.reranker_status),
                      'organizationEnabled':memory_cfg['organization']['enabled']}
    try:
        if app.embedding_status.get('backend')!='onnx-cpu':
            raise RuntimeError(f'CPU BGE embedder did not initialize: {app.embedding_status}')
        if app.pipeline.reranker_status.get('backend')!='onnx-cpu-cross-encoder' or app.pipeline.reranker is None:
            raise RuntimeError(f'CPU cross-encoder did not initialize: {app.pipeline.reranker_status}')
        health,_=request('/health')
        if not health.get('ok') or health.get('embedding',{}).get('backend')!='onnx-cpu':
            raise RuntimeError(f'HTTP health did not confirm ONNX CPU: {health}')
        # Warm real HTTP paths separately; these calls are not part of the 30 timed requests.
        for label,query,needle in case_specs:
            got,_=request('/recall',{'subjectIds':[SUBJECT],'query':query,'limit':8})
            if not any(needle in item.get('content','') for item in got.get('items',[])):
                raise RuntimeError(f'{label} warm request did not return its expected fact: {got}')
        app.pipeline.reranker._cache.clear()

        for label,query,needle in case_specs:
            samples=[]
            for i in range(30):
                # Every even request explicitly clears only the cross-encoder LRU cache;
                # embedding/vector cache and SQLite remain warm. The following request
                # exercises the actual reranker cache if the prior score completed.
                forced_miss=(i%2==0)
                if forced_miss:
                    with app.pipeline.reranker._cache_lock:
                        app.pipeline.reranker._cache.clear()
                got,elapsed=request('/recall',{'subjectIds':[SUBJECT],'query':query,'limit':8})
                items=got.get('items') if isinstance(got,dict) else None
                correct=isinstance(items,list) and any(needle in item.get('content','') for item in items)
                if not correct:
                    raise RuntimeError(f'{label} expected fact missing at sample {i+1}: {got}')
                state=(got.get('reranker') or {}).get('status','missing')
                samples.append({'elapsedMs':round(elapsed,3),'cacheMode':'forced_rerank_cache_miss' if forced_miss else 'cache_retained',
                                'rerankerStatus':state,'returnedCount':len(items),'expectedFactInTop8':correct})
                status_counts[state]=status_counts.get(state,0)+1
            uncached=[s for s in samples if s['cacheMode']=='forced_rerank_cache_miss']
            retained=[s for s in samples if s['cacheMode']=='cache_retained']
            samples_by_case[label]={'query':query,'expectedSubstring':needle,'expectedFactCorrectCount':sum(s['expectedFactInTop8'] for s in samples),
                'emptyReturnCount':sum(s['returnedCount']==0 for s in samples),'rerankerStatusCounts':{k:sum(s['rerankerStatus']==k for s in samples) for k in sorted({x['rerankerStatus'] for x in samples})},
                'allExpectedFactsInTop8':all(s['expectedFactInTop8'] for s in samples),'allResultsNonEmpty':all(s['returnedCount']>0 for s in samples),
                'overall':summarize(samples),'forcedUncachedCrossEncoder':summarize(uncached),'cacheRetained':summarize(retained),'samples':samples}

        # Once-only real-vector review+cluster work on 300 facts, with concurrent real
        # HTTP recalls to estimate CPU contention from background maintenance work.
        # Each phase has its own 12-request probe; all data remain in the copied v2 DB.
        for op in ('review','cluster'):
            phase_samples=[]
            phase_started=time.perf_counter()
            finished=threading.Event(); op_result={}; op_error={}
            op_started=threading.Event()
            generation=app.store._generation(ACCOUNT,CHAT)
            def do_maintenance():
                try:
                    from memory_maintenance import MemoryMaintenance
                    maint=MemoryMaintenance(app.store,{'maxItems':300,'reviewSimilarity':.90,'clusterSimilarity':.80})
                    op_started.set()
                    op_result.update(getattr(maint,op)({'accountScope':ACCOUNT,'chatKey':CHAT,'expectedGeneration':generation,
                                                       'subjectIds':[SUBJECT],'maxItems':300}))
                except Exception as exc:op_error['error']=type(exc).__name__+': '+str(exc)
                finally:finished.set()
            worker=threading.Thread(target=do_maintenance,name='v2-maintenance-'+op,daemon=True);worker.start()
            if not op_started.wait(5):raise RuntimeError(f'{op} maintenance did not start')
            # Submit four actual HTTP requests together while the review/cluster worker
            # is inside the CPU section. This gives an honest small-sample contention
            # probe without serially waiting until maintenance has already finished.
            start_gate=threading.Barrier(5)
            def probe(i):
                query,needle=case_specs[i%len(case_specs)][1:]
                start_gate.wait(timeout=5)
                submitted_active=not finished.is_set()
                with app.pipeline.reranker._cache_lock:app.pipeline.reranker._cache.clear()
                got,elapsed=request('/recall',{'subjectIds':[SUBJECT],'query':query,'limit':8})
                items=got.get('items',[])
                phase_samples.append({'elapsedMs':round(elapsed,3),'rerankerStatus':(got.get('reranker') or {}).get('status','missing'),
                                      'expectedFactInTop8':any(needle in x.get('content','') for x in items),'returnedCount':len(items),
                                      'submittedWhileMaintenanceActive':submitted_active})
            probes=[threading.Thread(target=probe,args=(i,),name=f'v2-probe-{op}-{i}',daemon=True) for i in range(4)]
            for p in probes:p.start()
            start_gate.wait(timeout=5)
            for p in probes:p.join(timeout=20)
            if any(p.is_alive() for p in probes):raise RuntimeError(f'{op} concurrent HTTP probes did not finish')
            worker.join(timeout=60)
            if worker.is_alive():raise RuntimeError(f'{op} maintenance did not stop within 60 seconds')
            if op_error or op_result.get('ok') is not True or op_result.get('processedCount')!=300:
                maintenance_report[op]={'status':'failed','wallMs':round((time.perf_counter()-phase_started)*1000,3),
                    'error':op_error.get('error') or 'did_not_process_300_vectors','processedCount':op_result.get('processedCount'),
                    'concurrentQueryProbe':summarize(phase_samples),'concurrentProbeSamples':phase_samples}
            else:
                maintenance_report[op]={'status':'complete','wallMs':round((time.perf_counter()-phase_started)*1000,3),
                    'processedCount':op_result.get('processedCount'),'resultCount':op_result.get('count',len(op_result.get('clusters',[]))),
                    'degraded':op_result.get('degraded',False),'concurrentQueryProbe':summarize(phase_samples),
                    'concurrentProbeSamples':phase_samples,'allExpectedFactsInTop8':all(x['expectedFactInTop8'] for x in phase_samples)}

        all_samples=[s for case in samples_by_case.values() for s in case['samples']]
        allp95=percentile([s['elapsedMs'] for s in all_samples],.95)
        reranker_stats={k:sum(1 for s in all_samples if s['rerankerStatus']==k) for k in ('reranked','cache','timeout_fallback','busy_fallback')}
        result={'createdAtUtc':datetime.now(timezone.utc).isoformat(),'database':source_info,
            'records':N,'factsVectorCount':N,'transport':'real HTTP over 127.0.0.1 with random OS-selected port',
            'pipeline':{'embedding':app_start_status['embedding'],'reranker':app_start_status['reranker'],
                'candidateCount':8,'budgetMs':100,'minScore':.01,'organizationEnabled':False,
                'chatRecallBudgetMs':250,'legacyStrictTargetMs':100},
            'measurement':{'timedRequestsPerCase':30,'perCaseForcedUncachedCrossEncoderRequests':15,
                'perCaseCacheRetainedRequests':15,'cacheMethod':'clear only BudgetedReranker._cache under its lock before every even sample; embedding/vector and SQLite caches remain warm; report actual returned status counts',
                'expectedFactsCheckedOnEverySample':True,'assertedTopLimit':8,'statuses':dict(sorted(status_counts.items())),'rerankerStatusCounts':reranker_stats,
                'statusPercentages':{k:round(v/len(all_samples)*100,2) for k,v in sorted(status_counts.items())} if all_samples else {},
                'rerankerStatusPercentages':{k:round(v/len(all_samples)*100,2) for k,v in reranker_stats.items()} if all_samples else {},
                'emptyReturnCount':sum(s['returnedCount']==0 for s in all_samples),'correctResultCount':sum(s['expectedFactInTop8'] for s in all_samples),
                'totalQueryCorrectCount':len(all_samples),'overallP50Ms':round(statistics.median(s['elapsedMs'] for s in all_samples),3),
                'overallP95Ms':round(allp95,3),'overallMaxMs':round(max(s['elapsedMs'] for s in all_samples),3),
                'under250msRecallBudget':allp95<=250,'underLegacy100msTarget':allp95<=100},
            'cases':samples_by_case,'maintenanceCpuContention':{'enabled':True,'backgroundSchedulingConfig':False,
                'method':'one real persisted-vector review of 300 rows and one real persisted-vector cluster of 300 rows on isolated clone; each ran in a separate worker while four actual HTTP recall requests with forced rerank-cache misses were submitted together during the CPU phase',
                'priorAttemptBeforeRootFix':{'status':'failed','error':'NameError: name np is not defined in memory_maintenance.cluster while creating the similarity matrix','resolution':'root fixed the integration code to bind np=compatible; this final benchmark was rerun against the fixed code'},
                'phases':maintenance_report},
            'liveWeChatOrDSHTest':False,'sourceDatabaseModified':False,'runtimeServicesStarted':False}
        out=BASE/'artifacts/performance-v2.json'
        out.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps({'artifact':str(out),'databaseCopy':source_info,'pipeline':result['pipeline'],
            'measurement':{k:v for k,v in result['measurement'].items() if k not in ('cacheMethod',)},
            'cases':{k:{key:value for key,value in v.items() if key!='samples'} for k,v in samples_by_case.items()},
            'maintenanceCpuContention':result['maintenanceCpuContention']},ensure_ascii=False,indent=2))
        if not result['measurement']['under250msRecallBudget'] or result['measurement']['emptyReturnCount'] or result['measurement']['correctResultCount']!=60:
            raise SystemExit('benchmark correctness or 250 ms budget assertion failed; full evidence saved')
    finally:
        server.shutdown();server.server_close();serve.join(timeout=5);app.close()
        if serve.is_alive():raise RuntimeError('benchmark HTTP server thread failed to stop')
        if app.pipeline._thread is not None and app.pipeline._thread.is_alive():raise RuntimeError('maintenance worker remained alive after app.close')
        if app.pipeline.reranker is not None and app.pipeline.reranker._worker.is_alive():raise RuntimeError('reranker worker remained alive after app.close')

if __name__=='__main__':main()
