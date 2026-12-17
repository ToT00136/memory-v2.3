"""Regression coverage for explicit personal-recall anchor normalization."""
from __future__ import annotations
import hashlib, importlib.util, json, sys, tempfile, threading, time, urllib.request, urllib.error, unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/"platform"/"scripts"))
spec=importlib.util.spec_from_file_location("text_index_recall_anchor_api",ROOT/"platform"/"scripts"/"memory-api.py")
api=importlib.util.module_from_spec(spec);spec.loader.exec_module(api)
from core.memory.MemoryStore import MemoryStore
from core.memory.QueryPlanner import plan_query
from core.memory.TextIndex import query_tokens, supplemental_query_anchors

ACCOUNT="e"*64
SUBJECT=hashlib.sha256(b"text-index-recall-anchor-subject").hexdigest()
BASE_ID="f"*64

class TextIndexRecallAnchorHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out=ROOT/"work"/"evaluation-20261028"/"lexical"
        cls.out.mkdir(parents=True,exist_ok=True)
        tmp_root=cls.out/"tmp";tmp_root.mkdir(parents=True,exist_ok=True)
        cls.temp=tempfile.TemporaryDirectory(prefix="anchor-http-",dir=tmp_root)
        cls.fixture=Path(cls.temp.name)
        (cls.fixture/"config").mkdir();(cls.fixture/"state"/"weflow").mkdir(parents=True)
        cls.groups=[str(67123+i) for i in range(60)]
        memory={"enabled":True,"halfLifeDays":14,"recallLimit":8,
          "organization":{"enabled":False},
          "embedding":{"backend":"onnx","modelDir":str(ROOT/"models"/"bge-small-zh-v1.5"),
                        "vendorDir":str(ROOT/"runtime"/"vendor313"),"semanticThreshold":.55},
          "reranker":{"enabled":False},"journal":{"enabled":False},"wormhole":{"enabled":False},
          "retrieval":{"enabled":True,"candidateLimit":12,"implicitLimit":2,"explicitLimit":8,
            "evidenceLimit":0,"evidenceChars":800,"minRerankScore":.05,"explicitMinRerankScore":.005}}
        config={"memory":memory,"wechat":{"whitelist":{"groups":cls.groups,"private":[]}}}
        (cls.fixture/"config"/"wechatagent.json").write_text(json.dumps(config,ensure_ascii=False),encoding="utf-8")
        (cls.fixture/"state"/"weflow"/"active-account.json").write_text(json.dumps({"id":ACCOUNT}),encoding="utf-8")
        cls.app=api.MemoryApplication(cls.fixture,state_dir=cls.fixture/"state"/"memory")
        cls.server=api.ThreadingHTTPServer(("127.0.0.1",0),api.Handler);cls.server.app=cls.app;cls.server.daemon_threads=True
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
        cls.base=f"http://127.0.0.1:{cls.server.server_port}"
        cls.auth={"Authorization":"Bearer "+cls.app.token,"Content-Type":"application/json"}
        cls.serial=0

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.thread.join(timeout=2);cls.app.close();cls.temp.cleanup()

    def setUp(self):
        type(self).serial+=1
        self.chat=f"wechat:group:{self.groups[self.serial]}"
        self.subject=hashlib.sha256(f"anchor-member-{self.serial}".encode()).hexdigest()
        self.source=f"{self.serial:064x}"
        self.write_counter=0

    def post(self,path,body):
        request=urllib.request.Request(self.base+path,data=json.dumps({"accountScope":ACCOUNT,"chatKey":self.chat,**body},ensure_ascii=False).encode(),headers=self.auth,method="POST")
        try:
            with urllib.request.urlopen(request,timeout=60) as response:return response.status,json.loads(response.read().decode())
        except urllib.error.HTTPError as error:return error.code,json.loads(error.read().decode())

    def remember_hobby(self,content="用户爱好是游泳。",*,subject=None,source=None):
        self.write_counter+=1
        subject=subject or self.subject;source=source or self.source
        item={"subjectId":subject,"subject":"Synthetic member","kind":"preference","slot":"hobby",
              "content":content,"claimText":content,"importance":.8,"confidence":.95,"sourceIds":[source]}
        status,result=self.post("/remember",{"requestId":f"text-anchor-{self.serial}-{self.write_counter}","expectedGeneration":0,
            "items":[item],"sourceRecords":[{"subjectId":subject,"sourceId":source,"text":content,"observedAt":int(time.time()*1000)}]})
        self.assertEqual(status,200,result);self.assertEqual(result.get("stored"),1,result)
        return result["memoryIds"][0]

    def recall(self,query,*,subject=None,chat=None):
        if chat is not None:
            request=urllib.request.Request(self.base+"/recall",data=json.dumps({"accountScope":ACCOUNT,"chatKey":chat,"subjectIds":[subject or self.subject],"query":query,"limit":8},ensure_ascii=False).encode(),headers=self.auth,method="POST")
            try:
                with urllib.request.urlopen(request,timeout=60) as response:return response.status,json.loads(response.read().decode())
            except urllib.error.HTTPError as error:return error.code,json.loads(error.read().decode())
        return self.post("/recall",{"subjectIds":[subject or self.subject],"query":query,"limit":8})

    def test_01_reported_hobby_question_recalls_source_backed_fact(self):
        memory_id=self.remember_hobby()
        status,result=self.recall("你还记得我的爱好吗？")
        self.assertEqual(status,200,result)
        self.assertIn(memory_id,[item["id"] for item in result.get("items",[])],result)
        item=next(item for item in result["items"] if item["id"]==memory_id)
        self.assertEqual(item["content"],"用户爱好是游泳。")
        self.assertTrue(item.get("hasEvidence"))

    def test_02_question_suffix_variant_recalls_same_field(self):
        memory_id=self.remember_hobby()
        status,result=self.recall("你还记得我的爱好是什么吗？")
        self.assertEqual(status,200,result)
        self.assertIn(memory_id,[item["id"] for item in result.get("items",[])],result)

    def test_03_interest_field_is_one_literal_contiguous_anchor(self):
        self.assertEqual(supplemental_query_anchors("你还记得我的兴趣是什么吗？"),["兴趣"])

    def test_04_original_query_phrase_is_retained_unchanged(self):
        query="你还记得我的爱好吗？"
        self.assertEqual(query_tokens(query),["你还记得我的爱好吗"])
        self.assertEqual(supplemental_query_anchors(query),["爱好"])

    def test_05_ordinary_question_does_not_get_personal_recall_anchor(self):
        self.assertEqual(supplemental_query_anchors("我的爱好是什么？"),[])

    def test_06_quoted_recall_question_does_not_get_anchor(self):
        self.assertEqual(supplemental_query_anchors("“你还记得我的爱好吗？”"),[])

    def test_07_code_mentioned_recall_question_does_not_get_anchor(self):
        self.assertEqual(supplemental_query_anchors("`你还记得我的爱好吗？`"),[])

    def test_08_explicit_denial_before_memory_verb_does_not_get_anchor(self):
        self.assertEqual(supplemental_query_anchors("你不记得我的爱好吗？"),[])

    def test_09_negated_fact_inside_question_does_not_get_anchor(self):
        self.assertEqual(supplemental_query_anchors("你还记得我不喜欢的爱好吗？"),[])

    def test_10_generic_information_field_does_not_get_anchor(self):
        self.assertEqual(supplemental_query_anchors("你还记得我的信息吗？"),[])

    def test_11_generic_content_field_does_not_get_anchor(self):
        self.assertEqual(supplemental_query_anchors("你还记得我的内容吗？"),[])

    def test_12_multiple_fields_are_ambiguous_and_not_split(self):
        self.assertEqual(supplemental_query_anchors("你还记得我的爱好和工作吗？"),[])

    def test_13_unknown_cjk_phrase_is_not_split_into_ngrams(self):
        self.assertEqual(supplemental_query_anchors("你还记得我的星河计划吗？"),[])

    def test_14_scope_triple_is_preserved_and_candidate_budget_is_unchanged(self):
        tmp_root=self.out/"tmp";tmp_root.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="scope-budget-",dir=tmp_root) as td:
            now=int(time.time()*1000);store=MemoryStore(Path(td)/"scope.sqlite3",now=lambda:now)
            try:
                account_b="a"*64;chat_b="wechat:group:67999";subject_b="b"*64
                source_n=0;ids=[]
                def add(account,chat,subject):
                    nonlocal source_n
                    source_n+=1;source=f"{source_n:064x}";text="用户爱好是游泳。"
                    saved=store.remember({"accountScope":account,"chatKey":chat,
                        "requestId":f"scope-anchor-{source_n}",
                        "expectedGeneration":store.stats({"accountScope":account,"chatKey":chat})["generation"],
                        "items":[{"subjectId":subject,"subject":"成员","kind":"preference","slot":"hobby",
                            "content":text,"claimText":text,"importance":.8,"confidence":.95,"sourceIds":[source]}],
                        "sourceRecords":[{"subjectId":subject,"sourceId":source,"text":text,"observedAt":now}]})
                    ids.append(saved["memoryIds"][0])
                add(ACCOUNT,self.chat,self.subject)
                add(account_b,self.chat,self.subject)
                add(ACCOUNT,chat_b,self.subject)
                add(ACCOUNT,self.chat,subject_b)
                query="你还记得我的爱好吗？"
                plan=plan_query(query,{"enabled":True,"candidateLimit":12,"implicitLimit":2,"explicitLimit":8})
                result=store.recall({"accountScope":ACCOUNT,"chatKey":self.chat,"subjectIds":[self.subject],
                    "query":query,"limit":plan["limit"],"expectedGeneration":store.stats({"accountScope":ACCOUNT,"chatKey":self.chat})["generation"]})
                self.assertEqual([x["id"] for x in result["items"]],[ids[0]])
                self.assertLessEqual(plan["candidateLimit"],12)
                self.assertLessEqual(plan["limit"],8)
                self.assertLessEqual(len(result["items"]),plan["limit"])
            finally:store.close()

    def test_15_third_party_property_is_not_treated_as_the_users_field(self):
        self.assertEqual(supplemental_query_anchors("你还记得我的朋友的爱好吗？"),[])

    def test_16_interest_hobby_compound_is_one_explicit_field(self):
        self.assertEqual(supplemental_query_anchors("你还记得我的兴趣爱好吗？"),["兴趣爱好"])

    def test_17_embedded_field_word_inside_nonfield_name_is_not_extracted(self):
        self.assertEqual(supplemental_query_anchors("你还记得我的爱好标签吗？"),[])


if __name__=="__main__":unittest.main(verbosity=2)
