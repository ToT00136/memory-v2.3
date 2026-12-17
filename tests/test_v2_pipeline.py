"""End-to-end v2 memory pipeline tests against an isolated local HTTP fixture.

Runs only against a disposable fixture under work/; model assets are read-only.
No production service, WeChat process, or installation state is touched.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import pathlib
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import unittest

from core.assets import asset_path
ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "platform" / "scripts"
sys.path.insert(0, str(SCRIPTS))

spec = importlib.util.spec_from_file_location("memory_api_v2_pipeline_test", SCRIPTS / "memory-api.py")
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)

ACCOUNT = "c" * 64
CHAT = "wechat:group:123"
ALT_CHAT = "wechat:group:456"
SUBJECT = hashlib.sha256(b"pipeline-member-a").hexdigest()
SUBJECT_B = hashlib.sha256(b"pipeline-member-b").hexdigest()
DAY = 86400000


class PipelineHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = ROOT / "work"
        work.mkdir(parents=True, exist_ok=True)
        cls._temp = tempfile.TemporaryDirectory(prefix="pipeline-http-", dir=work)
        cls.fixture = pathlib.Path(cls._temp.name)
        (cls.fixture / "config").mkdir(parents=True)
        (cls.fixture / "state" / "weflow").mkdir(parents=True)
        cls.vendor = asset_path(ROOT / "runtime" / "vendor313")
        cls.embedding_model = asset_path(ROOT / "models" / "bge-small-zh-v1.5")
        cls.reranker_model = asset_path(ROOT / "models" / "bge-reranker-base-onnx")
        cls.base_memory = {
            "enabled": True,
            "halfLifeDays": 14,
            "recallLimit": 8,
            "organization": {
                "enabled": False,
                "maxItems": 300,
                "clusterThreshold": 0.8,
                "archiveAfterDays": 90,
                "archiveMaxImportance": 0.65,
                "intervalSeconds": 600,
            },
            "embedding": {
                "backend": "onnx",
                "modelDir": str(cls.embedding_model),
                "vendorDir": str(cls.vendor),
                "semanticThreshold": 0.55,
            },
            "reranker": {"enabled": False},
        }
        cls.config = {
            "memory": cls.base_memory,
            "wechat": {"whitelist": {"groups": ["123", "456"], "private": []}},
        }
        cls._write_config()
        (cls.fixture / "state" / "weflow" / "active-account.json").write_text(
            json.dumps({"id": ACCOUNT}), encoding="utf-8")
        cls.app = api.MemoryApplication(cls.fixture, state_dir=cls.fixture / "state" / "memory")
        cls.server = api.ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
        cls.server.app = cls.app
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, name="test-memory-http", daemon=True)
        cls.server_thread.start()
        cls.base_url = "http://127.0.0.1:%d" % cls.server.server_address[1]

    @classmethod
    def _write_config(cls):
        (cls.fixture / "config" / "wechatagent.json").write_text(
            json.dumps(cls.config, ensure_ascii=False), encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        try:
            cls.server.shutdown()
            cls.server.server_close()
            cls.server_thread.join(timeout=2)
        finally:
            cls.app.close()
            cls._temp.cleanup()

    def setUp(self):
        # Keep standard API tests deterministic and avoid background organization.
        self.config["memory"] = json.loads(json.dumps(self.base_memory))
        self._write_config()
        self.app.pipeline.configure(self.config["memory"])

    def post(self, path, body, expected_status=200):
        request = urllib.request.Request(
            self.base_url + path,
            data=json.dumps({"accountScope": ACCOUNT, "chatKey": CHAT, **body}, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": "Bearer " + self.app.token, "Content-Type": "application/json"},
            method="POST")
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                status = response.status
                value = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            status = exc.code
            value = json.loads(exc.read().decode("utf-8"))
        self.assertEqual(status, expected_status, value)
        return value

    def stats(self, chat=CHAT, account=ACCOUNT):
        return self.post("/stats", {}, expected_status=200) if (chat, account) == (CHAT, ACCOUNT) else self._post_scope("/stats", chat, account, {})

    def _post_scope(self, path, chat, account, body, expected_status=200):
        request = urllib.request.Request(self.base_url + path,
            data=json.dumps({"accountScope": account, "chatKey": chat, **body}).encode(),
            headers={"Authorization": "Bearer " + self.app.token, "Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                status, payload = response.status, json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            status, payload = exc.code, json.loads(exc.read().decode())
        self.assertEqual(status, expected_status, payload)
        return payload

    def remember(self, items, chat=CHAT, account=ACCOUNT):
        generation = self.stats(chat=chat, account=account)["generation"]
        return self._post_scope("/remember", chat, account, {
            "requestId": "req-" + hashlib.sha256((str(time.time_ns()) + json.dumps(items, sort_keys=True)).encode()).hexdigest()[:32],
            "expectedGeneration": generation,
            "items": items,
        })

    @staticmethod
    def item(text, subject=SUBJECT, kind="fact", importance=.5, observed_at=None, slot=None, source=None):
        obj = {"subjectId": subject, "subject": "小明", "kind": kind, "content": text,
               "importance": importance, "confidence": .95,
               "sourceIds": [source or "src-" + hashlib.sha256((text + str(time.time_ns())).encode()).hexdigest()[:24]]}
        if observed_at is not None:
            obj["observedAt"] = observed_at
        if slot:
            obj["slot"] = slot
        return obj

    def test_run_archives_old_trivia_keeps_commitments_clusters_and_archive_recall_restore(self):
        now = self.app.store.now()
        archived_fact = self.item("我喜欢收集孤本邮票", importance=.2, observed_at=now-120*DAY)
        commitment = self.item("下周要提交项目申请", kind="commitment", importance=.1, observed_at=now-120*DAY)
        # Exact same semantic text under separate memory kinds avoids surface dedup and
        # gives the real local embedder a deterministic cosine-1 theme pair.
        themed_a = self.item("我最近喜欢研究古典邮票和邮政历史", kind="fact", importance=.8)
        themed_b = self.item("我最近喜欢研究古典邮票和邮政历史", kind="event", importance=.8)
        stored = self.remember([archived_fact, commitment, themed_a, themed_b])
        archived_id, commitment_id, theme_a_id, theme_b_id = stored["memoryIds"]

        result = self.post("/maintenance/run", {"expectedGeneration": stored["generation"], "archive": True})
        self.assertTrue(result["ok"], result)
        self.assertIn(archived_id, result["archive"]["memoryIds"])
        self.assertNotIn(commitment_id, result["archive"]["memoryIds"])
        self.assertTrue(any({theme_a_id, theme_b_id}.issubset(set(c["memberIds"])) for c in result["clusters"]["clusters"]))

        # Store default active layer excludes the archive; explicit history can retrieve it.
        self.assertNotIn(archived_id, [x["id"] for x in self.app.store.recall(
            {"accountScope": ACCOUNT, "chatKey": CHAT, "query": "孤本邮票", "limit": 12})["items"]])
        self.assertIn(archived_id, [x["id"] for x in self.app.store.recall(
            {"accountScope": ACCOUNT, "chatKey": CHAT, "query": "孤本邮票", "limit": 12, "includeArchived": True})["items"]])
        # API historical-query and empty-hit fallback are both explicitly same-scope.
        hist = self.post("/recall", {"query": "以前提到孤本邮票", "limit": 8})
        self.assertTrue(any(x["id"] == archived_id for x in hist["items"]))
        self.assertTrue(hist["archiveRecall"])
        fallback = self.post("/recall", {"query": "孤本邮票", "limit": 8})
        self.assertTrue(fallback["archiveRecall"])

        # Restore by API, then an affirmative repeat from the same subject reactivates it.
        generation = self.stats()["generation"]
        restored = self.post("/maintenance/restore", {"expectedGeneration": generation, "memoryIds": [archived_id]})
        self.assertEqual(restored["restored"], 1)
        active = self.app.store.recall({"accountScope": ACCOUNT, "chatKey": CHAT, "query": "孤本邮票", "limit": 12})
        self.assertIn(archived_id, [x["id"] for x in active["items"]])
        generation = self.stats()["generation"]
        # Confirmed fact after it is archived: duplicate reconciliation drops its archive row.
        rearchive = self.post("/maintenance/archive", {"expectedGeneration": generation, "memoryIds": [archived_id]})
        self.assertEqual(rearchive["archived"], 1)
        confirmed = self.remember([self.item("我喜欢收集孤本邮票", importance=.4, source="source-confirmed-post-archive")])
        self.assertEqual(confirmed["memoryIds"][0], archived_id)
        self.assertEqual(self.stats()["archived"], 0)
        self.assertIn(archived_id, [x["id"] for x in self.app.store.recall(
            {"accountScope": ACCOUNT, "chatKey": CHAT, "query": "孤本邮票", "limit": 12})["items"]])

    def test_same_display_name_subject_and_scope_isolation(self):
        text_a = "小明的爱好是养兰花"
        text_b = "小明的爱好是修收音机"
        self.remember([self.item(text_a, subject=SUBJECT)])
        self.remember([self.item(text_b, subject=SUBJECT_B)])
        only_a = self.post("/recall", {"query": "养兰花", "subjectIds": [SUBJECT], "limit": 8})
        only_b = self.post("/recall", {"query": "修收音机", "subjectIds": [SUBJECT_B], "limit": 8})
        self.assertTrue(all(x["subjectId"] == SUBJECT for x in only_a["items"]))
        self.assertTrue(all(x["subjectId"] == SUBJECT_B for x in only_b["items"]))
        self.assertNotEqual(only_a["items"][0]["id"], only_b["items"][0]["id"])

        # Same exact fact in another store scope cannot leak into this API scope.
        other_account = "d" * 64
        other_chat = "wechat:group:999"
        other_generation = self.app.store.stats({"accountScope": other_account, "chatKey": other_chat})["generation"]
        other_saved = self.app.store.remember({"accountScope": other_account, "chatKey": other_chat,
            "requestId": "isolated-scope-fixture", "expectedGeneration": other_generation,
            "items": [self.item(text_a, subject=SUBJECT, source="isolated-scope-source")]})
        self.assertTrue(other_saved["ok"])
        own = self.app.store.recall({"accountScope": ACCOUNT, "chatKey": CHAT, "query": "养兰花", "subjectIds": [SUBJECT]})
        self.assertNotIn(other_saved["memoryIds"][0], [x["id"] for x in own["items"]])
        self._post_scope("/stats", CHAT, other_account, {}, expected_status=403)
        self._post_scope("/stats", other_chat, ACCOUNT, {}, expected_status=403)

    def test_forget_api_removes_cluster_and_review_derived_records(self):
        a = self.item("我的爱好是研究古典机械钟", slot="hobby")
        b = self.item("我的爱好是研究复古机械钟", slot="hobby")
        c = self.item("我的爱好是研究古典机械钟", kind="event")
        saved = self.remember([a, b, c])
        ids = saved["memoryIds"]
        before = self.post("/maintenance/run", {"expectedGeneration": saved["generation"], "archive": False})
        self.assertGreaterEqual(before["clusters"]["clusters"].__len__(), 1)
        self.assertGreaterEqual(before["review"]["count"], 1)
        forgotten = self.post("/forget", {"memoryId": ids[0]})
        self.assertGreaterEqual(forgotten["forgotten"], 1)
        with self.app.store._lock:
            remaining_member = self.app.store._db.execute("SELECT count(*) FROM memory_cluster_members WHERE memory_id=?", (ids[0],)).fetchone()[0]
            review_refs = [json.loads(r[0]) for r in self.app.store._db.execute("SELECT memory_ids FROM memory_reviews WHERE account=? AND chat=?", (ACCOUNT, CHAT))]
        self.assertEqual(remaining_member, 0)
        self.assertFalse(any(set(ref).intersection(ids[:forgotten["forgotten"]]) for ref in review_refs))

    def test_real_reranker_returns_status_and_scores_and_never_resurrects_superseded_plan(self):
        old = self.item("原计划下月搬到杭州工作", slot="location_plan", importance=.9)
        new = self.item("新计划下月留在苏州工作", slot="location_plan", importance=.95)
        saved = self.remember([old, new])
        old_id, new_id = saved["memoryIds"]
        review = self.post("/maintenance/review", {"expectedGeneration": saved["generation"]})
        proposal = next(p for p in review["proposals"] if set(p["memoryIds"]) == {old_id, new_id})
        applied = self.post("/maintenance/apply", {"expectedGeneration": review["generation"], "reviewId": proposal["reviewId"],
            "action": "supersede", "targetMemoryId": old_id, "successorMemoryId": new_id, "confirmed": True})
        self.assertTrue(applied["ok"], applied)

        memory = json.loads(json.dumps(self.base_memory))
        memory["reranker"] = {"enabled": True, "modelDir": str(self.reranker_model), "vendorDir": str(self.vendor),
            "maxCandidates": 8, "budgetMs": 200, "minScore": 0.0}
        self.app.pipeline.configure(memory)
        self.assertEqual(self.app.pipeline.reranker_status["backend"], "onnx-cpu-cross-encoder")
        self.config["memory"] = memory
        self._write_config()
        response = self.post("/recall", {"query": "杭州原计划", "limit": 8})
        self.assertIn(response["reranker"]["status"], {"reranked", "cache"})
        self.assertTrue(response["items"])
        self.assertTrue(all("rerankScore" in x and "score" in x for x in response["items"]))
        self.assertNotIn(old_id, [x["id"] for x in response["items"]])

    def test_missing_model_and_timeout_rank_fallback_remain_http_200(self):
        memory = json.loads(json.dumps(self.base_memory))
        memory["reranker"] = {"enabled": True, "modelDir": str(self.fixture / "missing-reranker"),
                               "vendorDir": str(self.vendor), "maxCandidates": 8, "budgetMs": 100}
        self.config["memory"] = memory
        self._write_config()
        self.app.pipeline.configure(memory)
        self.assertEqual(self.app.pipeline.reranker_status["backend"], "unavailable")
        self.remember([self.item("平时喜欢喝乌龙茶"), self.item("平时不喜欢喝浓咖啡")])
        unavailable = self.post("/recall", {"query": "喜欢喝什么茶", "limit": 8})
        self.assertIn(unavailable["reranker"]["status"], {"unavailable_fallback", "empty"})

        from memory_reranker import BudgetedReranker
        class SlowModel:
            name = "slow-fallback-test"
            def score_pairs(self, query, documents):
                time.sleep(.25)
                return [.5] * len(documents)
            def dispose(self):
                pass
        slow = BudgetedReranker(SlowModel())
        self.app.pipeline.reranker = slow
        memory["reranker"]["modelDir"] = str(self.fixture / "missing-reranker")
        memory["reranker"]["budgetMs"] = 1
        self.config["memory"] = memory
        self._write_config()
        timeout = self.post("/recall", {"query": "乌龙茶", "limit": 8})
        self.assertEqual(timeout["reranker"]["status"], "timeout_fallback")
        self.assertTrue(all("score" in x for x in timeout["items"]))
        slow.dispose()
        self.app.pipeline.reranker = None

    def test_enabled_background_organization_does_not_block_remember_and_drains(self):
        from memory_maintenance import MemoryMaintenance
        original = MemoryMaintenance.maintain
        entered = threading.Event()
        def slow_maintain(instance, body):
            entered.set()
            time.sleep(.3)
            return original(instance, body)
        MemoryMaintenance.maintain = slow_maintain
        previous_embedder = self.app.store.embedder
        self.app.store.embedder = None  # deterministic fast remember path for the latency assertion
        try:
            memory = json.loads(json.dumps(self.base_memory))
            memory["organization"]["enabled"] = True
            memory["organization"]["intervalSeconds"] = 30
            self.config["memory"] = memory
            self._write_config()
            self.app.pipeline._last_recall=time.monotonic()-4  # already-idle fixture; production waits for a quiet window
            started = time.perf_counter()
            saved = self.remember([self.item("我最近在整理旧书签")], chat=ALT_CHAT)
            elapsed = time.perf_counter() - started
            self.assertTrue(saved["ok"])
            self.assertLess(elapsed, .2, "remember waited for background maintenance")
            self.assertTrue(entered.wait(1), "background maintenance was not scheduled")
            self.assertTrue(self.app.pipeline.drain(timeout=3))
            self.assertEqual(self.app.pipeline.last_maintenance["status"], "complete")
        finally:
            self.app.store.embedder = previous_embedder
            MemoryMaintenance.maintain = original

    def test_priority_scheduler_waits_for_active_chat_then_runs_in_quiet_window(self):
        from memory_maintenance import MemoryMaintenance
        original=MemoryMaintenance.maintain;entered=threading.Event()
        def observe(instance,body):
            entered.set()
            return {'ok':True,'generation':body['expectedGeneration']}
        MemoryMaintenance.maintain=observe
        memory=json.loads(json.dumps(self.base_memory));memory['organization']['enabled']=True
        self.config['memory']=memory;self._write_config()
        pipeline=self.app.pipeline
        with pipeline._queue_lock:pipeline._last.pop((ACCOUNT,CHAT),None)
        with pipeline._priority:pipeline._active_recalls=1;pipeline._last_recall=time.monotonic()
        try:
            self.remember([self.item('我正在做聊天优先级调度测试')])
            self.assertFalse(entered.wait(.1),'maintenance must not start while a chat is active')
            with pipeline._priority:
                pipeline._active_recalls=0;pipeline._last_recall=time.monotonic()-4;pipeline._priority.notify_all()
            self.assertTrue(entered.wait(1));self.assertTrue(pipeline.drain(3))
        finally:
            with pipeline._priority:pipeline._active_recalls=0;pipeline._priority.notify_all()
            pipeline.drain(3);MemoryMaintenance.maintain=original

    def test_forget_during_reranking_cannot_return_deleted_fact_or_promote_generation(self):
        memory=json.loads(json.dumps(self.base_memory));memory['reranker']={'enabled':True,'modelDir':str(self.reranker_model),'vendorDir':str(self.vendor),'budgetMs':100,'maxCandidates':8,'maxLength':128,'minScore':.01}
        self.config['memory']=memory;self._write_config();self.app.pipeline.configure(memory)
        saved=self.remember([self.item('我有一个专门的火星旅行竞态测试计划',importance=.9)])
        target=saved['memoryIds'][0];previous=self.app.pipeline.reranker;store=self.app.store
        class ForgetDuringRank:
            def rank(instance,query,items,budget_ms):
                store.forget({'accountScope':ACCOUNT,'chatKey':CHAT,'memoryId':target})
                return {'items':[{**x,'rerankScore':.99} for x in items],'status':'reranked','elapsedMs':0,'model':'concurrent-forget-test'}
            def dispose(instance):pass
        self.app.pipeline.reranker=ForgetDuringRank()
        try:
            got=self.post('/recall',{'query':'专门的火星旅行竞态测试计划','subjectIds':[SUBJECT],'limit':8})
            self.assertNotIn(target,[x['id'] for x in got['items']]);self.assertTrue(got['staleAfterRecall'])
            self.assertEqual(got['generation'],saved['generation'],'privacy fence must remain on the old snapshot')
        finally:self.app.pipeline.reranker=previous


if __name__ == "__main__":
    unittest.main()
