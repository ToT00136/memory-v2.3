import importlib.util
import sys
import tempfile
import threading
import unittest
from pathlib import Path

MODULE = Path(__file__).parents[1] / "platform" / "scripts" / "memory_store.py"
sys.path.insert(0,str(MODULE.parent))
spec = importlib.util.spec_from_file_location("memory_store", MODULE)
ms = importlib.util.module_from_spec(spec); spec.loader.exec_module(ms)

ACCOUNT = "a" * 64
SUBJECT = "b" * 64
OTHER = "c" * 64


class ToyEmbedder:
    name = "test-v1"
    dimension = 3
    def encode(self, texts):
        return [[1, 0, 0] if ("rust" in t.lower() or "learn programming" in t.lower()) else [0, 1, 0] for t in texts]


class MemoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parents[1] / "work")
        self.clock = [1_800_000_000_000]
        self.store = ms.MemoryStore(Path(self.tmp.name) / "test.sqlite", now=lambda: self.clock[0])
        self.scope = {"accountScope": ACCOUNT, "chatKey": "wechat:group:123"}

    def tearDown(self): self.store.close(); self.tmp.cleanup()

    def item(self, content, **kw):
        x = dict(subjectId=SUBJECT, subject="小明", kind="fact", content=content, importance=.7,
                 confidence=.9, sourceIds=["source-" + content], observedAt=self.clock[0])
        x.update(kw); return x

    def remember(self, item, req, gen=0):
        return self.store.remember({**self.scope, "requestId": req, "expectedGeneration": gen, "items": [item]})

    def test_persists_and_scopes_by_account_chat_and_subject(self):
        self.remember(self.item("小明在学 Rust"), "r1")
        self.assertEqual(len(self.store.recall({**self.scope, "query": "Rust"})["items"]), 1)
        self.assertEqual(self.store.recall({**self.scope, "chatKey": "wechat:private:123", "query": "Rust"})["items"], [])
        self.assertEqual(self.store.recall({**self.scope, "accountScope": "d"*64, "query": "Rust"})["items"], [])
        self.assertEqual(self.store.recall({**self.scope, "query": "Rust", "subjectIds": [OTHER]})["items"], [])
        self.store.close()
        self.store = ms.MemoryStore(Path(self.tmp.name) / "test.sqlite", now=lambda: self.clock[0])
        self.assertEqual(len(self.store.recall({**self.scope, "query": "Rust"})["items"]), 1)

    def test_short_chinese_query_fallback(self):
        self.remember(self.item("小明喜欢咖啡"), "r1")
        self.assertTrue(self.store.recall({**self.scope, "query": "咖啡"})["items"])

    def test_same_subject_exact_or_slot_value_dedup_not_other_subject(self):
        self.remember(self.item("喜欢简短回答", slot="reply-style"), "r1")
        same = self.item("喜欢简短回答", slot="reply-style", sourceIds=["s2"])
        self.assertEqual(self.remember(same, "r2")["stored"], 0)
        other = self.item("喜欢简短回答", subjectId=OTHER, subject="小红", slot="reply-style", sourceIds=["s3"])
        self.assertEqual(self.remember(other, "r3")["stored"], 1)
        self.assertEqual(self.store.stats(self.scope)["active"], 2)

    def test_conservative_learning_phrase_equivalence_preserves_negation(self):
        first=self.item("我在学 Rust。",sourceIds=["learning-1"])
        self.assertEqual(self.remember(first,"learning-1")["stored"],1)
        variant=self.item("我在学习 Rust",sourceIds=["learning-2"])
        self.assertEqual(self.remember(variant,"learning-2")["stored"],0)
        negative=self.item("我不在学习 Rust",sourceIds=["learning-3"])
        self.assertEqual(self.remember(negative,"learning-3")["stored"],1)
        negative_variant=self.item("我不在学 Rust。",sourceIds=["learning-4"])
        self.assertEqual(self.remember(negative_variant,"learning-4")["stored"],0)
        self.assertEqual(self.store.stats(self.scope)["active"],2)

    def test_idempotent_request_and_source(self):
        r = self.remember(self.item("会 Rust"), "r1")
        self.assertEqual(self.remember(self.item("会 Rust"), "r1"), r)
        x = self.item("会 Rust", sourceIds=["source-会 Rust"])
        self.assertEqual(self.remember(x, "r2")["stored"], 0)
        self.assertEqual(self.store.stats(self.scope)["active"], 1)

    def test_correction_history_and_stale_generation_protection(self):
        old = self.remember(self.item("正在学 Rust", slot="learning-language"), "r1")["memoryIds"][0]
        new = self.item("改学 Go", slot="learning-language", value="Go", sourceIds=["correct"], supersedes=old)
        self.assertEqual(self.remember(new, "r2")["stored"], 1)
        self.assertEqual(self.store.stats(self.scope)["total"], 2)
        self.assertEqual(self.store.stats(self.scope)["active"], 1)
        forgotten = self.store.forget({**self.scope, "memoryId": self.store.recall({**self.scope,"query":"Go"})["items"][0]["id"]})
        self.assertEqual(forgotten["generation"], 1)
        stale = self.store.remember({**self.scope,"requestId":"late","expectedGeneration":0,"items":[self.item("迟到的旧提炼")]})
        self.assertTrue(stale["stale"])

    def test_half_life_and_no_recency_only_recall(self):
        self.remember(self.item("偏好猫咪", observedAt=self.clock[0]), "r1")
        self.assertEqual(self.store.recall({**self.scope,"query":"完全不相关的问题"})["items"], [])
        a=self.store.recall({**self.scope,"query":"偏好猫"})["items"][0]["score"]
        self.clock[0] += 14*86400000
        b=self.store.recall({**self.scope,"query":"偏好猫"})["items"][0]["score"]
        self.assertAlmostEqual((b/(a or 1)), .5, delta=.03)

    def test_embedding_recall_and_degraded_health(self):
        self.assertTrue(self.store.health()["degraded"])
        self.remember(self.item("正在学习 Rust"), "r1")
        self.store.close()
        self.store=ms.MemoryStore(Path(self.tmp.name)/"semantic.sqlite",embedder=ToyEmbedder(),now=lambda:self.clock[0],semantic_threshold=.9)
        self.remember(self.item("正在学习 Rust"), "s1")
        self.assertTrue(self.store.recall({**self.scope,"query":"learn programming language","limit":3})["items"])

    def test_forget_subject_generation_and_concurrent_writes(self):
        errors=[]
        def write(n):
            try: self.remember(self.item("条目内容"+str(n), sourceIds=["concurrent"+str(n)]), "thread"+str(n))
            except Exception as e: errors.append(e)
        threads=[threading.Thread(target=write,args=(i,)) for i in range(8)]
        [t.start() for t in threads]; [t.join() for t in threads]
        self.assertEqual(errors, [])
        before=self.store.stats(self.scope)["generation"]
        result=self.store.forget({**self.scope,"subjectId":SUBJECT})
        self.assertEqual(result["forgotten"], 8)
        self.assertEqual(result["generation"], before+1)
        self.assertEqual(self.store.recall({**self.scope,"query":"条目"})["items"], [])

    def test_two_facts_one_source_and_replayed_source(self):
        a=self.item("小明喜欢喝咖啡", sourceIds=["msg-42"])
        b=self.item("小明周末喜欢徒步", kind="preference", slot="weekend-activity", sourceIds=["msg-42"])
        result=self.store.remember({**self.scope,"requestId":"multi","expectedGeneration":0,"items":[a,b]})
        self.assertEqual(result["stored"],2)
        replay=self.store.remember({**self.scope,"requestId":"multi-retry","expectedGeneration":0,"items":[a,b]})
        self.assertEqual(replay["stored"],0)
        self.assertEqual(len(set(replay["memoryIds"])),2)
        self.assertEqual(self.store.stats(self.scope)["active"],2)

    def test_supersede_restore_prior_value_and_forget_physically_removes_history(self):
        old=self.remember(self.item("喜欢简短回答",slot="reply-style"),"pref1")["memoryIds"][0]
        new=self.item("偏好详细回答",slot="reply-style",supersedes=old,sourceIds=["pref2"])
        self.remember(new,"pref2")
        restore=self.item("喜欢简短回答",slot="reply-style",supersedes=self.store.recall({**self.scope,"query":"偏好详细"})["items"][0]["id"],sourceIds=["pref3"])
        self.assertEqual(self.remember(restore,"pref3")["stored"],1)
        result=self.store.forget({**self.scope,"subjectId":SUBJECT})
        self.assertEqual(result["forgotten"],3)
        self.assertEqual(self.store.stats(self.scope)["total"],0)
        self.assertEqual(self.store.recall({**self.scope,"query":"简短回答"})["items"],[])
        self.assertEqual(self.store._db.execute("SELECT count(*) FROM memory_fts").fetchone()[0],0)
        self.assertEqual(self.store._db.execute("SELECT count(*) FROM tombstones").fetchone()[0],3)

    def test_validation_identifiers_and_tokenizer_not_false_positive(self):
        self.remember(self.item("学习 tokenizer 分词算法"),"tok")
        for content in ("电话13812345678", "身份证号11010519491231002X", "api_key=abcdefghijk123"):
            with self.assertRaises(ValueError): self.remember(self.item(content,sourceIds=["s-"+content]),"bad"+content)
        with self.assertRaises(ValueError): self.store.remember({**self.scope,"requestId":"missing-gen","items":[]})
        self.assertTrue(self.store.recall({**self.scope,"query":"tokenizer"})["items"])

    def test_commitments_do_not_decay_and_time_is_human_readable(self):
        self.remember(self.item("周五提交项目报告",kind="commitment"),"commit")
        self.remember(self.item("喜欢清淡饮食",kind="preference",sourceIds=["pref"],slot="diet"),"pref")
        a=self.store.recall({**self.scope,"query":"提交项目报告"})["items"][0]
        self.clock[0]+=30*86400000
        b=self.store.recall({**self.scope,"query":"提交项目报告"})["items"][0]
        self.assertEqual(a["score"],b["score"])
        self.assertEqual(b["when"],"1个月前"); self.assertEqual(b["ageDays"],30)

    def test_chinese_human_time_buckets(self):
        now=self.clock[0]
        days=(0,1,3,9,20,60,800)
        expected=("今天","昨天","3天前","上周","2周前","2个月前","2年前")
        for d,label in zip(days,expected):
            self.assertEqual(ms._human_when(now-d*86400000,now),label)

    def test_stale_idempotent_request_does_not_return_pre_forget_success(self):
        item=self.item("小明熟悉 Python")
        original=self.remember(item,"replay-after-forget")
        self.store.forget({**self.scope,"memoryId":original["memoryIds"][0]})
        replay=self.remember(item,"replay-after-forget",gen=0)
        self.assertTrue(replay["stale"])
        self.assertEqual(self.store.stats(self.scope)["active"],0)

    def test_same_value_explicit_supersedes_is_allowed(self):
        old=self.remember(self.item("偏好简短答复",slot="reply-style"),"same-old")["memoryIds"][0]
        same=self.item("偏好简短答复",slot="reply-style",supersedes=old,sourceIds=["same-new"])
        result=self.remember(same,"same-new")
        self.assertEqual(result["stored"],1)
        self.assertEqual(self.store.stats(self.scope)["active"],1)
        self.assertEqual(self.store.stats(self.scope)["total"],2)

    def test_two_character_punctuation_query(self):
        self.remember(self.item("小明在学 Rust 编程"),"rust")
        self.assertTrue(self.store.recall({**self.scope,"query":"Rust！"})["items"])

    def test_fts_scope_is_applied_before_candidate_limit(self):
        target=self.item("共有关键词项目记忆目标", sourceIds=["local-target"])
        self.remember(target,"local-target")
        # Crowd the global FTS index with 220 records from another chat, all matching the query.
        for i in range(220):
            mid=f"foreign-{i}"
            cur=self.store._db.execute("INSERT INTO memories(id,account,chat,subject_id,subject,kind,content,norm_content,slot,value_norm,importance,confidence,observed_at,created_at,updated_at,active,supersedes,generation,model,dimension,vector) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid,"e"*64,"wechat:group:777",OTHER,"other","fact",f"共有关键词项目记忆外部{i}",f"foreign-{i}",None,"",.5,.9,self.clock[0],self.clock[0],self.clock[0],1,None,0,None,None,None))
            self.store._db.execute("INSERT INTO memory_fts(rowid,content) VALUES(?,?)",(cur.lastrowid,"共有关键词项目记忆外部"))
        self.store._db.commit()
        got=self.store.recall({**self.scope,"query":"共有关键词项目记忆"})["items"]
        self.assertTrue(any(x["content"]=="共有关键词项目记忆目标" for x in got))


if __name__ == "__main__": unittest.main()
