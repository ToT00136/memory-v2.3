"""Measure real loopback HTTP recall over the synthetic 3,000-fact database."""
import importlib.util,json,math,pathlib,shutil,statistics,sys,tempfile,threading,time,urllib.request
from http.server import ThreadingHTTPServer
BASE=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('memory_api',BASE/'platform/scripts/memory-api.py');api=importlib.util.module_from_spec(spec);spec.loader.exec_module(api)
ACCOUNT='f'*64;SUBJECT='e'*64;CHAT='wechat:group:30001'
def main():
    source=BASE/'work/memory-benchmark-3000.sqlite'
    if not source.exists():raise SystemExit('Run tests/benchmark_memory.py first.')
    with tempfile.TemporaryDirectory(dir=BASE/'work',prefix='http-perf-') as temporary:
        root=pathlib.Path(temporary);(root/'config').mkdir();(root/'state/weflow').mkdir(parents=True);(root/'state/memory').mkdir()
        shutil.copy2(source,root/'state/memory/memory.sqlite3')
        cfg={'memory':{'enabled':True,'halfLifeDays':14,'recallLimit':8,'embedding':{'backend':'onnx','modelDir':str(BASE/'models/bge-small-zh-v1.5'),'vendorDir':str(BASE/'runtime/vendor313')}},'wechat':{'whitelist':{'groups':[30001],'private':[]}}}
        (root/'config/wechatagent.json').write_text(json.dumps(cfg),encoding='utf-8');(root/'state/weflow/active-account.json').write_text(json.dumps({'id':ACCOUNT}),encoding='utf-8')
        app=api.MemoryApplication(root);server=ThreadingHTTPServer(('127.0.0.1',0),api.Handler);server.app=app;thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        def recall(query):
            body=json.dumps({'accountScope':ACCOUNT,'chatKey':CHAT,'subjectIds':[SUBJECT],'query':query,'limit':8}).encode()
            request=urllib.request.Request(f'http://127.0.0.1:{server.server_port}/recall',body,{'Content-Type':'application/json','Authorization':'Bearer '+app.token})
            with urllib.request.urlopen(request,timeout=5) as response:return json.load(response)
        try:
            cases={}
            for label,query,needle in [('exact','唯一事实编号00001','00001'),('semantic','他在学习哪一种编程语言','Rust')]:
                t=time.perf_counter();first=recall(query);cold=(time.perf_counter()-t)*1000
                assert any(needle in x['content'] for x in first['items']),first
                samples=[]
                for _ in range(30):
                    t=time.perf_counter();got=recall(query);samples.append((time.perf_counter()-t)*1000)
                    assert any(needle in x['content'] for x in got['items']),got
                cases[label]={'coldFirstMs':cold,'warmP95Ms':sorted(samples)[math.ceil(.95*len(samples))-1],'warmMedianMs':statistics.median(samples),'samplesMs':samples,'expectedFactInTop8':True}
            result={'records':3000,'transport':'real HTTP loopback','modelBackend':app.embedding_status,'samplesPerCase':30,'cases':cases,'targetP95Ms':100,'allWarmP95UnderTarget':all(x['warmP95Ms']<100 for x in cases.values()),'liveWeChatTest':False}
            (BASE/'artifacts/performance-http.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(result,ensure_ascii=False,indent=2))
            if not result['allWarmP95UnderTarget']:raise SystemExit(1)
        finally:server.shutdown();server.server_close();thread.join();app.close()
if __name__=='__main__':main()
