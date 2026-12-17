import pathlib
import sys
import tempfile
import unittest

from core.assets import asset_path
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "platform" / "scripts"))
VENDOR = asset_path(ROOT / "runtime" / "vendor313")
if VENDOR.is_dir():
    sys.path.insert(0, str(VENDOR))
try:
    import numpy as _test_numpy
except ImportError:
    _test_numpy = None
from memory_store import MemoryStore
from memory_maintenance import MemoryMaintenance, initialize_schema, invalidate_derived


ACCOUNT = "a" * 64
ACCOUNT2 = "b" * 64
SUBJECT = "1" * 64
SUBJECT2 = "2" * 64


class FakeEmbedder:
    name = "test-semantic-v1"
    dimension = 3
    np = _test_numpy

    def encode(self, texts):
        out = []
        for text in texts:
            t = text.lower()
            if any(x in t for x in ("rust", "编程", "代码", "程序")):
                out.append([1, .02, 0])
            elif any(x in t for x in ("跑步", "运动", "健身")):
                out.append([.02, 1, 0])
            else:
                out.append([0, 0, 1])
        return out


class MemoryMaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now = 2_000_000_000_000
        self.store = MemoryStore(pathlib.Path(self.tmp.name) / "mem.db", embedder=FakeEmbedder(), now=lambda: self.now)
        self.maint = MemoryMaintenance(self.store)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def scope(self, account=ACCOUNT, chat="wechat:group:123", generation=None, **kwargs):
        if generation is None:
            generation = self.store.stats({"accountScope": account, "chatKey": chat})["generation"]
        return {"accountScope": account, "chatKey": chat, "expectedGeneration": generation, **kwargs}

    def add(self, content, *, account=ACCOUNT, chat="wechat:group:123", subject=SUBJECT,
            kind="fact", slot=None, importance=.5, age_days=0, source=None):
        stats = self.store.stats({"accountScope": account, "chatKey": chat})
        observed = self.now - age_days * 86400000
        result = self.store.remember({"accountScope": account, "chatKey": chat,
            "requestId": "req-" + str(self.now) + "-" + str(self.store.stats()["total"]),
            "expectedGeneration": stats["generation"], "items": [{"subjectId": subject, "subject": "成员",
            "kind": kind, "content": content, "slot": slot, "importance": importance,
            "confidence": .9, "observedAt": observed, "sourceIds": [source or "src-" + str(self.store.stats()["total"])]}]})
        self.assertTrue(result["ok"], result)
        self.now += 1
        return result["memoryIds"][0]

    def test_schema_and_three_level_scope_isolation(self):
        a = self.add("喜欢研究 Rust 编程")
        self.add("喜欢研究 Rust 编程", account=ACCOUNT2)
        self.add("喜欢研究 Rust 编程", chat="wechat:private:123")
        self.add("喜欢研究 Rust 编程", subject=SUBJECT2)
        res = self.maint.cluster(self.scope())
        self.assertEqual(res["clusters"], [])
        with self.store._lock:
            names = {r[0] for r in self.store._db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"memory_archives", "memory_clusters", "memory_cluster_members", "memory_reviews"} <= names)
        self.assertEqual(self.store._db.execute("SELECT count(*) FROM memories WHERE account=? AND chat=? AND subject_id=?", (ACCOUNT,"wechat:group:123",SUBJECT)).fetchone()[0], 1)

    def test_conflicting_or_negated_facts_are_review_only_not_merged(self):
        x = self.add("喜欢长回复", slot="reply_style")
        y = self.add("不喜欢长回复", slot="reply_style")
        before = self.store.stats(self.scope())["active"]
        result = self.maint.review(self.scope())
        self.assertTrue(result["ok"])
        self.assertGreaterEqual(result["count"], 1)
        self.assertEqual(self.store.stats(self.scope())["active"], before)
        p = next(p for p in result["proposals"] if set(p["memoryIds"]) == {x, y})
        self.assertTrue(p["negationDiffers"])
        self.assertEqual(len(p["evidence"]), 2)
        self.assertEqual(self.store._db.execute("SELECT count(*) FROM memory_reviews").fetchone()[0], result["count"])

    def test_generation_gate_for_write_and_cluster_scope(self):
        self.add("正在学习 Rust")
        with self.store._lock:
            self.store._db.execute("UPDATE scopes SET generation=1 WHERE account=? AND chat=?", (ACCOUNT,"wechat:group:123"))
            self.store._db.commit()
        stale = self.maint.archive(self.scope(generation=0))
        self.assertTrue(stale["stale"])
        with self.assertRaises(ValueError):
            self.maint.archive({"accountScope": ACCOUNT, "chatKey": "wechat:group:123"})

    def test_same_topic_cluster_uses_real_embedder_vectors(self):
        self.add("正在学习 Rust 编程")
        self.add("最近研究程序和代码")
        self.add("每周喜欢跑步运动")
        result = self.maint.cluster(self.scope(),)
        self.assertFalse(result["degraded"])
        self.assertTrue(any(len(c["memberIds"]) == 2 for c in result["clusters"]))
        for c in result["clusters"]:
            self.assertTrue(c["synopsis"] in {"正在学习 Rust 编程", "最近研究程序和代码", "每周喜欢跑步运动"})

    def test_no_embedder_explicitly_degrades(self):
        self.store.close()
        self.store = MemoryStore(pathlib.Path(self.tmp.name) / "no-embed.db", now=lambda: self.now)
        self.maint = MemoryMaintenance(self.store)
        self.add("正在学习 Rust", account=ACCOUNT)
        result = self.maint.cluster(self.scope())
        self.assertTrue(result["degraded"])
        self.assertEqual(result["reason"], "embedding_unavailable")

    def test_old_low_value_archive_commitment_retained_restore_and_text_remains(self):
        old = self.add("几年前喜欢收集旧邮票", age_days=120, importance=.2)
        keep = self.add("下周记得提交申请", kind="commitment", age_days=120, importance=.1)
        result = self.maint.archive(self.scope())
        self.assertEqual(result["memoryIds"], [old])
        raw = self.store._db.execute("SELECT content FROM memories WHERE id=?", (old,)).fetchone()[0]
        self.assertEqual(raw, "几年前喜欢收集旧邮票")
        self.assertEqual(self.store._db.execute("SELECT count(*) FROM memory_archives WHERE memory_id=?", (keep,)).fetchone()[0], 0)
        generation = result["generation"]
        restored = self.maint.restore(self.scope(generation=generation, memoryIds=[old]))
        self.assertEqual(restored["memoryIds"], [old])
        self.assertEqual(self.store._db.execute("SELECT count(*) FROM memory_archives WHERE memory_id=?", (old,)).fetchone()[0], 0)

    def test_apply_review_explicit_supersede_and_keep_both(self):
        old = self.add("住在杭州", slot="city")
        new = self.add("住在苏州", slot="city")
        rr = self.maint.review(self.scope())
        p = next(p for p in rr["proposals"] if set(p["memoryIds"]) == {old, new})
        result = self.maint.apply_review(self.scope(reviewId=p["reviewId"], action="supersede", targetMemoryId=old, successorMemoryId=new, confirmed=True))
        self.assertTrue(result["ok"])
        self.assertEqual(self.store._db.execute("SELECT active FROM memories WHERE id=?", (old,)).fetchone()[0], 0)
        self.assertEqual(self.store._db.execute("SELECT active FROM memories WHERE id=?", (new,)).fetchone()[0], 1)
        self.assertEqual(self.store._db.execute("SELECT count(*) FROM memory_supersessions WHERE newer_id=? AND older_id=?", (new,old)).fetchone()[0], 1)
        self.assertEqual(self.store._db.execute("SELECT count(*) FROM memory_clusters").fetchone()[0], 0)
        self.assertEqual(self.store._db.execute("SELECT count(*) FROM audit_events WHERE memory_id=? AND event='maintenance_superseded'", (old,)).fetchone()[0], 1)
        forgotten=self.store.forget({"accountScope":ACCOUNT,"chatKey":"wechat:group:123","memoryId":new})
        self.assertEqual(set(forgotten["memoryIds"]),{old,new})

    def test_review_requires_confirmation_rowversion_and_rejects_similarity_only_supersede(self):
        one = self.add("计划下月开始学 Rust 编程")
        two = self.add("计划下月开始研究代码写法")
        rr = self.maint.review(self.scope())
        p = next(p for p in rr["proposals"] if set(p["memoryIds"]) == {one, two})
        with self.assertRaisesRegex(ValueError, "confirmed=true"):
            self.maint.apply_review(self.scope(reviewId=p["reviewId"], action="keep_both"))
        with self.assertRaisesRegex(ValueError, "review-only"):
            self.maint.apply_review(self.scope(reviewId=p["reviewId"], action="supersede", targetMemoryId=one, successorMemoryId=two, confirmed=True))
        # A fresh review becomes stale if a member changed without changing generation.
        rr = self.maint.review(self.scope())
        p = next(p for p in rr["proposals"] if set(p["memoryIds"]) == {one, two})
        self.store._db.execute("UPDATE memories SET updated_at=updated_at+1 WHERE id=?", (one,))
        self.store._db.commit()
        stale = self.maint.apply_review(self.scope(reviewId=p["reviewId"], action="keep_both", confirmed=True))
        self.assertTrue(stale["stale"])

    def test_invalidate_derived_is_transaction_composable_and_rollback_restores_rows(self):
        one = self.add("正在学习 Rust 编程")
        two = self.add("最近研究程序和代码")
        self.maint.cluster(self.scope())
        self.maint.review(self.scope())
        before_clusters = self.store._db.execute("SELECT count(*) FROM memory_clusters").fetchone()[0]
        before_reviews = self.store._db.execute("SELECT count(*) FROM memory_reviews").fetchone()[0]
        self.store._db.execute("BEGIN IMMEDIATE")
        invalidate_derived(self.store._db, ACCOUNT, "wechat:group:123", [one])
        self.store._db.rollback()
        self.assertEqual(self.store._db.execute("SELECT count(*) FROM memories WHERE id=?", (one,)).fetchone()[0], 1)
        self.assertEqual(self.store._db.execute("SELECT count(*) FROM memory_clusters").fetchone()[0], before_clusters)
        self.assertEqual(self.store._db.execute("SELECT count(*) FROM memory_reviews").fetchone()[0], before_reviews)

    def test_organization_defaults_truncation_and_empty_subject_filter_preserve_other_data(self):
        self.add("正在学习 Rust 编程")
        self.add("最近研究程序和代码")
        self.add("每周喜欢跑步运动", subject=SUBJECT2)
        scoped = MemoryMaintenance(self.store, {"organization": {"maxItems": 2, "clusterThreshold": .8,
                                                                   "archiveAfterDays": 90, "archiveMaxImportance": .65}})
        result = scoped.cluster(self.scope(maxItems=2))
        self.assertTrue(result["truncated"])
        self.assertEqual(result["processedCount"], 2)
        # Build other-subject data, then an empty filter must not clear it.
        scoped.cluster(self.scope(subjectIds=[SUBJECT2]))
        before = self.store._db.execute("SELECT count(*) FROM memory_clusters WHERE subject_id=?", (SUBJECT2,)).fetchone()[0]
        scoped.cluster(self.scope(subjectIds=[]))
        scoped.review(self.scope(subjectIds=[]))
        self.assertEqual(self.store._db.execute("SELECT count(*) FROM memory_clusters WHERE subject_id=?", (SUBJECT2,)).fetchone()[0], before)

    def test_cluster_member_limit_partitions_without_dropping_facts(self):
        ids=[self.add("正在学习 Rust 编程 第"+str(i)+"阶段") for i in range(5)]
        scoped=MemoryMaintenance(self.store,{"organization":{"maxItems":300,"clusterThreshold":.8},
                                              "maxClusterMembers":2,"maxClusters":80})
        result=scoped.cluster(self.scope())
        observed=[mid for c in result["clusters"] for mid in c["memberIds"]]
        self.assertTrue(all(len(c["memberIds"])<=2 for c in result["clusters"]))
        self.assertEqual(set(observed),set(ids))

    def test_organization_archive_policy_and_maintain_archives_before_clustering(self):
        old = self.add("以前喜欢收集旧邮票", importance=.64, age_days=100)
        self.add("正在学习 Rust 编程", importance=.8)
        self.add("最近研究程序和代码", importance=.8)
        scoped = MemoryMaintenance(self.store, {"organization": {"maxItems": 300, "clusterThreshold": .8,
                                                                   "archiveAfterDays": 90, "archiveMaxImportance": .65}})
        result = scoped.maintain(self.scope(archive=True))
        self.assertTrue(result["ok"])
        self.assertIn(old, result["archive"]["memoryIds"])
        cluster_ids = {mid for c in result["clusters"]["clusters"] for mid in c["memberIds"]}
        self.assertNotIn(old, cluster_ids)

    def test_cluster_embedding_error_does_not_disclose_local_paths(self):
        class Broken(FakeEmbedder):
            def encode(self, texts):
                raise RuntimeError(r"D:\private\model-cache\secret.onnx")
        self.store.close()
        self.store = MemoryStore(pathlib.Path(self.tmp.name) / "broken.db", now=lambda: self.now)
        self.maint = MemoryMaintenance(self.store)
        self.add("测试记忆向量异常")
        self.store.embedder = Broken()
        res = self.maint.cluster(self.scope())
        self.assertEqual(res["reason"], "embedding_failed")
        self.assertNotIn("secret.onnx", str(res))

    def test_forget_hook_removes_entire_cluster_and_review_derivatives(self):
        one = self.add("正在学习 Rust 编程")
        two = self.add("最近研究程序和代码")
        self.maint.cluster(self.scope())
        self.maint.review(self.scope())
        self.assertGreater(self.store._db.execute("SELECT count(*) FROM memory_clusters").fetchone()[0], 0)
        result = invalidate_derived(self.store._db, ACCOUNT, "wechat:group:123", [one])
        self.assertGreaterEqual(result["clusters"], 1)
        self.assertEqual(self.store._db.execute("SELECT count(*) FROM memory_clusters").fetchone()[0], 0)
        self.assertEqual(self.store._db.execute("SELECT count(*) FROM memory_reviews").fetchone()[0], 0)
        self.store._db.commit()

    def test_interrupt_defers_review_and_cluster_without_replacing_derived_rows_then_retries(self):
        ids = [self.add("我喜欢研究 Rust 编程 第" + str(i) + "阶段", slot="topic") for i in range(10)]
        original_cluster = self.maint.cluster(self.scope())
        original_review = self.maint.review(self.scope())
        self.assertTrue(original_cluster["clusters"])
        self.assertTrue(original_review["proposals"])
        with self.store._lock:
            clusters_before = [tuple(r) for r in self.store._db.execute(
                "SELECT id,subject_id,synopsis,representative_ids FROM memory_clusters ORDER BY id")]
            members_before = [tuple(r) for r in self.store._db.execute(
                "SELECT cluster_id,memory_id,ordinal,score FROM memory_cluster_members ORDER BY cluster_id,memory_id")]
            reviews_before = [tuple(r) for r in self.store._db.execute(
                "SELECT id,subject_id,memory_ids,proposal,status FROM memory_reviews ORDER BY id")]
            facts_before = self.store._db.execute("SELECT count(*) FROM memories").fetchone()[0]

        checks = {"n": 0}
        def interrupt_review():
            checks["n"] += 1
            return checks["n"] >= 4
        self.maint.settings["_interrupt"] = interrupt_review
        deferred_review = self.maint.review(self.scope())
        self.assertTrue(deferred_review["deferred"], deferred_review)
        self.assertFalse(deferred_review["ok"])
        with self.store._lock:
            self.assertEqual([tuple(r) for r in self.store._db.execute(
                "SELECT id,subject_id,synopsis,representative_ids FROM memory_clusters ORDER BY id")], clusters_before)
            self.assertEqual([tuple(r) for r in self.store._db.execute(
                "SELECT cluster_id,memory_id,ordinal,score FROM memory_cluster_members ORDER BY cluster_id,memory_id")], members_before)
            self.assertEqual([tuple(r) for r in self.store._db.execute(
                "SELECT id,subject_id,memory_ids,proposal,status FROM memory_reviews ORDER BY id")], reviews_before)
            self.assertEqual(self.store._db.execute("SELECT count(*) FROM memories").fetchone()[0], facts_before)

        checks["n"] = 0
        # For numpy-capable embedders checks 5/6 bracket the matrix operation; without
        # numpy check 5 interrupts at the first pairwise outer iteration.
        cluster_interrupt_at = 6 if _test_numpy is not None else 5
        def interrupt_cluster():
            checks["n"] += 1
            return checks["n"] >= cluster_interrupt_at
        self.maint.settings["_interrupt"] = interrupt_cluster
        deferred_cluster = self.maint.cluster(self.scope())
        self.assertTrue(deferred_cluster["deferred"], deferred_cluster)
        with self.store._lock:
            self.assertEqual([tuple(r) for r in self.store._db.execute(
                "SELECT id,subject_id,synopsis,representative_ids FROM memory_clusters ORDER BY id")], clusters_before)
            self.assertEqual([tuple(r) for r in self.store._db.execute(
                "SELECT cluster_id,memory_id,ordinal,score FROM memory_cluster_members ORDER BY cluster_id,memory_id")], members_before)
            self.assertEqual([tuple(r) for r in self.store._db.execute(
                "SELECT id,subject_id,memory_ids,proposal,status FROM memory_reviews ORDER BY id")], reviews_before)
            self.assertEqual(self.store._db.execute("SELECT count(*) FROM memories").fetchone()[0], facts_before)

        self.maint.settings.pop("_interrupt")
        retry = self.maint.maintain(self.scope(archive=False))
        self.assertTrue(retry["ok"], retry)
        self.assertFalse(retry.get("deferred", False))
        top_deferred = MemoryMaintenance(self.store, {"_interrupt": lambda: True}).maintain(self.scope(archive=False))
        self.assertTrue(top_deferred["deferred"], top_deferred)


if __name__ == "__main__":
    unittest.main()
