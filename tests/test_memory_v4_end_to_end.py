"""Real loopback HTTP + SQLite + shipped CPU embedding/reranker, synthetic data only."""
from pathlib import Path
import hashlib,importlib.util,json,sys,threading,time,unittest,urllib.request,urllib.error,uuid

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE/'platform/scripts'))
spec=importlib.util.spec_from_file_location('memory_v4_http',BASE/'platform/scripts/memory-api.py')
api=importlib.util.module_from_spec(spec);spec.loader.exec_module(api)
A='a'*64;P='b'*64;Q='c'*64;CHAT='wechat:private:99000001';OTHER='wechat:private:99000002';GROUP='wechat:group:99001001'

class V4HttpCpuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root=BASE/'work'/('v4-http-cpu-'+uuid.uuid4().hex[:10]);(cls.root/'config').mkdir(parents=True);(cls.root/'state/weflow').mkdir(parents=True)
        c=json.loads((BASE/'platform/config/wechatagent.example.json').read_text(encoding='utf-8-sig'))
        c['memory']['enabled']=True;c['memory']['retrieval']['enabled']=True;c['memory']['organization']['enabled']=False
        c['wechat']['whitelist']={'private':[99000001,99000002],'groups':[99001001]}
        (cls.root/'config/wechatagent.json').write_text(json.dumps(c,ensure_ascii=False),encoding='utf-8')
        (cls.root/'state/weflow/active-account.json').write_text(json.dumps({'id':A}),encoding='utf-8')
        cls.app=api.MemoryApplication(cls.root)
        assert cls.app.embedding_status['backend']=='onnx-cpu',cls.app.embedding_status
        assert cls.app.pipeline.reranker_status['backend']=='onnx-cpu-cross-encoder',cls.app.pipeline.reranker_status
        cls.server=api.ThreadingHTTPServer(('127.0.0.1',0),api.Handler);cls.server.app=cls.app;cls.server.daemon_threads=True
        cls.url='http://127.0.0.1:'+str(cls.server.server_port)
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.thread.join(3);cls.app.close()
    def setUp(self):
        for chat in [CHAT,OTHER,GROUP]:
            for subject in [P,Q]:self.app.store.forget({'accountScope':A,'chatKey':chat,'subjectId':subject})
    def request(self,route,data=None,token=None,raw=None):
        body=None if data is None and raw is None else (raw if raw is not None else json.dumps({'accountScope':A,'chatKey':CHAT,**data},ensure_ascii=False).encode('utf-8'))
        req=urllib.request.Request(self.url+route,body,{'Content-Type':'application/json','Authorization':'Bearer '+(self.app.token if token is None else token)})
        try:
            with urllib.request.urlopen(req,timeout=10) as r:return r.status,json.load(r)
        except urllib.error.HTTPError as e:return e.code,json.loads(e.read())
    def rpc(self,route,data):
        code,result=self.request(route,data);self.assertEqual(code,200,(route,code,result));return result
    def generation(self,chat=CHAT):return self.rpc('/stats',{'chatKey':chat})['generation']
    def remember(self,content,*,kind='fact',slot='study_language',source_text=None,subject=P,chat=CHAT,supersedes=None,source=None):
        sid=source or hashlib.sha256(uuid.uuid4().bytes).hexdigest();observed=int(time.time()*1000)
        item={'subjectId':subject,'subject':'同名测试用户','kind':kind,'slot':slot,'content':content,'sourceIds':[sid],'confidence':.95,'importance':.8,'observedAt':observed}
        if supersedes:item['supersedes']=supersedes
        body={'chatKey':chat,'expectedGeneration':self.generation(chat),'requestId':uuid.uuid4().hex,'items':[item],'sourceRecords':[{'subjectId':subject,'sourceId':sid,'text':source_text or content,'observedAt':observed}]}
        self.last_remember_body=body
        saved=self.rpc('/remember',body);self.assertTrue(saved['ok']);return saved['memoryIds'][0],sid
    def recall(self,query,*,subject=P,chat=CHAT):return self.rpc('/recall',{'chatKey':chat,'query':query,'subjectIds':[subject],'limit':8})
    def test_skip_and_clock_preserve_generation_without_embedding(self):
        self.remember('正在学习 Rust 编程')
        encoder=self.app.store.embedder;original=encoder.encode;calls=[]
        def spy(texts):calls.extend(texts);return original(texts)
        encoder.encode=spy
        try:
            g=self.generation()
            for query,action in [('你好','skip'),('晚安','skip'),('现在几点？','clock'),('今天几号？','clock')]:
                result=self.recall(query);self.assertEqual(result['plan']['action'],action);self.assertEqual(result['items'],[]);self.assertEqual(result['generation'],g)
                if action=='clock':self.assertRegex(result['currentTime']['currentUtc'],r'^\d{4}-\d{2}-\d{2}T');self.assertEqual(result['currentTime']['timeZone'],'Europe/London')
            self.assertEqual(calls,[])
        finally:encoder.encode=original
    def test_real_implicit_food_recall_and_small_budget(self):
        mid,_=self.remember('不吃辣，喜欢清淡的面食',kind='preference',slot='diet_preference')
        self.remember('正在学习 Rust 编程')
        self.remember('下周参加编程讨论会',kind='event',slot='schedule')
        result=self.recall('今晚吃什么比较适合我？')
        self.assertIn(mid,{x['id'] for x in result['items']},result)
        self.assertLessEqual(len(result['items']),2)
        self.assertTrue(all(x['subjectId']==P for x in result['items']))
    def test_exact_source_evidence_and_duplicate_write(self):
        text='记住：项目代号是蓝鲸-A7，不是A9。\n提交说明里要保留这个代号。'
        mid,source=self.remember('项目代号是蓝鲸-A7',slot='project_code',source_text=text)
        replayed=self.rpc('/remember',self.last_remember_body);self.assertIn(mid,replayed['memoryIds'])
        result=self.recall('我之前说的项目代号原话是什么？')
        self.assertIn(mid,{x['id'] for x in result['items']},result)
        self.assertTrue(any(e['sourceId']==source and e['text']==text for e in result['evidence']),result)
        self.assertLessEqual(sum(len(e['text']) for e in result['evidence']),800)
        stats=self.rpc('/stats',{});self.assertEqual(stats['active'],1)
    def test_current_and_explicit_history_are_distinct(self):
        old,_=self.remember('正在学习 Rust 编程')
        new,_=self.remember('正在学习 Go 编程，已不再学习 Rust',supersedes=old,source_text='我不学 Rust 了，现在只学习 Go 编程。')
        current=self.recall('我现在在学什么编程语言？')
        self.assertIn(new,{x['id'] for x in current['items']},current);self.assertNotIn(old,{x['id'] for x in current['items']})
        history=self.recall('我原来学的是什么，后来改学什么？')
        self.assertTrue(history['plan']['includeSuperseded']);self.assertIn(old,{x['id'] for x in history['items']},history)
        byid={x['id']:x for x in history['items']};self.assertEqual(byid[old]['status'],'superseded')
        forgotten=self.rpc('/forget',{'memoryId':new});self.assertGreaterEqual(forgotten['forgotten'],2)
        self.assertEqual(self.recall('我原来学的是什么，后来改学什么？')['items'],[])
        self.assertEqual(self.rpc('/evidence',{'subjectIds':[P],'memoryIds':[old,new],'expectedGeneration':forgotten['generation'],'includeSuperseded':True})['items'],[])
    def test_member_chat_and_account_scope_fail_closed(self):
        mine,_=self.remember('喜欢清淡，不吃辣',kind='preference',slot='diet_preference',chat=GROUP)
        other,_=self.remember('特别喜欢重辣火锅',kind='preference',slot='diet_preference',chat=GROUP,subject=Q)
        result=self.recall('我喜欢什么口味？',chat=GROUP);self.assertIn(mine,{x['id'] for x in result['items']},result);self.assertNotIn(other,{x['id'] for x in result['items']})
        self.assertEqual(self.recall('我喜欢什么口味？',chat=OTHER)['items'],[])
        self.assertEqual(self.rpc('/evidence',{'chatKey':GROUP,'subjectIds':[P],'memoryIds':[other],'expectedGeneration':self.generation(GROUP)})['items'],[])
        code,data=self.request('/recall',{'accountScope':'d'*64,'query':'喜欢什么','subjectIds':[P]});self.assertEqual(code,403)
    def test_working_set_uses_current_slot_and_detects_stale_generation(self):
        mid,_=self.remember('约好明天下午归还图书',kind='commitment',slot='return_book')
        generation=self.generation()
        request={'subjectIds':[P],'selectors':[{'subjectId':P,'kind':'event','slot':'return_book'}],'expectedGeneration':generation}
        current=self.rpc('/working-set',request);self.assertIn(mid,{x['id'] for x in current['items']})
        self.rpc('/forget',{'memoryId':mid})
        stale=self.rpc('/working-set',request);self.assertTrue(stale['stale']);self.assertEqual(stale['items'],[])
    def test_http_errors_have_stable_bounded_responses(self):
        code,data=self.request('/health',token='wrong');self.assertEqual(code,401);self.assertEqual(data['error'],'unauthorized')
        for body in [b'[]',b'null',b'{broken']:
            code,data=self.request('/recall',raw=body);self.assertEqual(code,400);self.assertIn('error',data)
        code,data=self.request('/working-set',{'subjectIds':[P],'selectors':[{'subjectId':Q,'kind':'fact','slot':'study_language'}],'expectedGeneration':self.generation()});self.assertEqual(code,400)
        code,data=self.request('/recall',{'query':'x'*4001,'subjectIds':[P]});self.assertEqual(code,400)
    def test_explicit_unanswerable_does_not_inject_unrelated_profile(self):
        self.remember('正在学习 Rust 编程')
        result=self.recall('我之前说的宠物叫什么名字？')
        self.assertEqual(result['items'],[],result);self.assertTrue(result['abstain'])

    def test_continuity_is_separate_and_scope_and_generation_safe(self):
        mid,_=self.remember('夜班从晚上十点开始，早上六点结束',kind='event',slot='night_shift')
        generation=self.generation()
        req={'query':'我之前提到的宠物叫什么名字？','subjectIds':[P],
             'continuityIds':[mid],'continuityGeneration':generation}
        result=self.rpc('/recall',req)
        self.assertEqual(result['items'],[],result);self.assertTrue(result['abstain'])
        self.assertEqual([x['id'] for x in result['continuityItems']],[mid])
        self.assertNotIn('evidence',result['continuityItems'][0])
        # Explicit scope is authoritative; IDs from a different person or chat cannot leak.
        self.assertEqual(self.rpc('/recall',{**req,'subjectIds':[Q]})['continuityItems'],[])
        self.assertEqual(self.rpc('/recall',{**req,'chatKey':OTHER})['continuityItems'],[])
        self.rpc('/forget',{'memoryId':mid})
        self.assertEqual(self.rpc('/recall',req)['continuityItems'],[])
        # Even another valid row cannot be revived by an old generation.
        new,_=self.remember('夜班从晚上十点开始，早上六点结束',kind='event',slot='night_shift')
        self.assertEqual(self.rpc('/recall',{**req,'continuityIds':[new]})['continuityItems'],[])

    def test_continuity_schema_is_bounded_and_paired(self):
        bad=[{'continuityIds':['x']},{'continuityGeneration':1},
             {'continuityIds':[True],'continuityGeneration':1},
             {'continuityIds':['x'],'continuityGeneration':True},
             {'continuityIds':['x'*129],'continuityGeneration':1},
             {'continuityIds':['x','y','z'],'continuityGeneration':1}]
        for extra in bad:
            code,_=self.request('/recall',{'query':'宠物名字？','subjectIds':[P],**extra})
            self.assertEqual(code,400,extra)
    def test_sensitive_source_is_not_retained_as_evidence(self):
        mid,_=self.remember('正在学习 Rust 编程',source_text='我在学Rust，password=synthetic_secret_value_12345')
        result=self.rpc('/evidence',{'subjectIds':[P],'memoryIds':[mid],'expectedGeneration':self.generation()})
        self.assertEqual(result['items'],[])

if __name__=='__main__':unittest.main(verbosity=2)
