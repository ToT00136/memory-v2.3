import os
import sys
import tempfile
import unittest
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.memory.MemoryStore import MemoryStore
from core.memory.WriteJournal import WriteJournal


ACCOUNT = "a" * 64
SUBJECT = "b" * 64
CHAT = "wechat:private:12345"
SOURCE = "c" * 64


class WriteJournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "memory.db")
        self.now = [1_800_000_000_000]
        self.store = MemoryStore(self.path, now=lambda: self.now[0])
        self.journal = WriteJournal(self.store)

    def tearDown(self):
        self.store._db.close()
        self.tmp.cleanup()

    def body(self, **kw):
        b = {"accountScope": ACCOUNT, "chatKey": CHAT, "requestId": "req-1",
             "expectedGeneration": 0, "subjectIds": [SUBJECT], "sourceIds": [SOURCE],
             "text": "用户说最近开始学法语", "observations": [{"sourceText": "最近开始学法语", "text":"最近开始学法语", "sourceId":SOURCE,
             "subjectId": SUBJECT, "subject":"小明", "at":1800000000000, "originalLength": 7, "truncated": False, "modelReply": "ignore"}]}
        b.update(kw)
        return b

    def test_restart_idempotency_and_status_sanitized(self):
        result = self.journal.enqueue(self.body())
        self.assertEqual("pending", result["status"])
        dup = self.journal.enqueue(self.body())
        self.assertEqual(result["jobId"], dup["jobId"])
        with self.assertRaises(ValueError):
            self.journal.enqueue(self.body(text="different"))
        self.store._db.close()
        self.store = MemoryStore(self.path, now=lambda: self.now[0])
        self.journal = WriteJournal(self.store)
        state = self.journal.status(self.body())
        self.assertEqual("pending", state["status"])
        self.assertNotIn("task", state)

    def test_capacity_preserves_accepted_duplicate_and_rejects_only_new_job(self):
        accepted = []
        for i in range(64):
            result = self.journal.enqueue(self.body(requestId=f"capacity-{i}"))
            self.assertEqual(result["status"], "pending")
            self.assertIn("jobId", result)
            accepted.append(result)

        duplicate = self.journal.enqueue(self.body(requestId="capacity-0"))
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["status"], "pending")
        self.assertEqual(duplicate["jobId"], accepted[0]["jobId"])
        self.assertNotIn("capacity", duplicate)

        rejected = self.journal.enqueue(self.body(requestId="capacity-64"))
        self.assertEqual(rejected["status"], "ignored")
        self.assertTrue(rejected["capacity"])
        self.assertNotIn("jobId", rejected)
        self.assertEqual(self.store._db.execute(
            "SELECT count(*) FROM memory_write_jobs").fetchone()[0], 64)
        self.assertIsNone(self.store._db.execute(
            "SELECT job_id FROM memory_write_jobs WHERE request_id=?",
            ("capacity-64",)).fetchone())

    def test_busy_database_raises_before_admission_and_can_be_retried(self):
        self.store._db.execute("PRAGMA busy_timeout=0")
        writer = sqlite3.connect(self.path, timeout=0)
        try:
            writer.execute("BEGIN IMMEDIATE")
            with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                self.journal.enqueue(self.body())
            self.assertFalse(self.store._db.in_transaction)
            self.assertEqual(self.store._db.execute(
                "SELECT count(*) FROM memory_write_jobs").fetchone()[0], 0)
        finally:
            writer.rollback()
            writer.close()

        accepted = self.journal.enqueue(self.body())
        self.assertEqual(accepted["status"], "pending")
        self.assertIn("jobId", accepted)
        row = self.store._db.execute(
            "SELECT job_id,status FROM memory_write_jobs").fetchone()
        self.assertEqual(tuple(row), (accepted["jobId"], "pending"))

    def test_sensitive_excerpt_is_not_persisted_and_forget_cancels(self):
        res = self.journal.enqueue(self.body(observations=[{"sourceText": "我的手机号是13812345678", "text":"手机号", "sourceId":SOURCE,"subjectId":SUBJECT,"subject":"小明","at":1800000000000}]))
        raw = self.store._db.execute("select payload,status from memory_write_jobs where job_id=?", (res["jobId"],)).fetchone()
        self.assertIsNone(raw[0]); self.assertEqual("ignored",raw[1])
        self.assertEqual("ignored", self.journal.status(self.body())["status"])
        active=self.journal.enqueue(self.body(requestId="req-active"))
        self.journal.cancel_scope(ACCOUNT, CHAT, 1)
        self.assertEqual("cancelled", self.journal.status(self.body(requestId="req-active"))["status"])
        self.assertIsNone(self.store._db.execute("select payload from memory_write_jobs where job_id=?", (active["jobId"],)).fetchone()[0])

    def test_lease_reclaim_fencing_and_attempt_limit(self):
        res = self.journal.enqueue(self.body())
        claim = self.journal.claim({"accountScope": ACCOUNT, "chatKey": CHAT, "workerId": "w1", "leaseMs": 30000})["items"][0]
        self.now[0] += 30_001
        second = self.journal.claim({"accountScope": ACCOUNT, "chatKey": CHAT, "workerId": "w2"})["items"][0]
        stale = self.journal.finish({"accountScope": ACCOUNT,"chatKey": CHAT,"jobId": res["jobId"],"leaseToken": claim["leaseToken"],"expectedGeneration": 0,"status":"stored"})
        self.assertTrue(stale["stale"])
        self.now[0] += 10_000
        self.journal.finish({"accountScope":ACCOUNT,"chatKey":CHAT,"jobId":res["jobId"],"leaseToken":second["leaseToken"],"expectedGeneration":0,"status":"retry_wait","errorCode":"temporary"})
        self.now[0] += 400_000
        second=self.journal.claim({"accountScope":ACCOUNT,"chatKey":CHAT,"workerId":"w3"})["items"][0]
        done=self.journal.finish({"accountScope":ACCOUNT,"chatKey":CHAT,"jobId":res["jobId"],"leaseToken":second["leaseToken"],"expectedGeneration":0,"status":"retry_wait"})
        self.assertEqual("failed",done["status"])
        with self.assertRaises(ValueError):
            self.journal.finish({"accountScope":ACCOUNT,"chatKey":CHAT,"jobId":res["jobId"],"leaseToken":second["leaseToken"],"expectedGeneration":0,"status":"failed","errorCode":"raw secret"})

    def test_expiry_scrubs_and_generation_fence(self):
        j = WriteJournal(self.store, ttl_ms=60_000)
        res = j.enqueue(self.body())
        self.now[0] += 60_001
        self.assertEqual("expired", j.status(self.body())["status"])
        self.assertIsNone(self.store._db.execute("select payload from memory_write_jobs where job_id=?",(res["jobId"],)).fetchone()[0])
        self.store._db.execute("update scopes set generation=1 where account=? and chat=?",(ACCOUNT,CHAT)); self.store._db.commit()
        self.assertTrue(j.enqueue(self.body()) ["stale"])

    def test_exact_observation_shape_and_terminal_idempotency_digest(self):
        result=self.journal.enqueue(self.body())
        leased=self.journal.claim({"accountScope":ACCOUNT,"chatKey":CHAT,"workerId":"worker"})["items"][0]
        self.assertEqual({"subjectId":SUBJECT,"subject":"小明","sourceId":SOURCE,"text":"最近开始学法语","sourceText":"最近开始学法语","at":1800000000000,"originalLength":7,"truncated":False,"role":"unknown","originalText":"最近开始学法语"},leased["task"]["observations"][0])
        done=self.journal.finish({"accountScope":ACCOUNT,"chatKey":CHAT,"jobId":result["jobId"],"leaseToken":leased["leaseToken"],"expectedGeneration":0,"status":"ignored"})
        self.assertEqual("ignored",done["status"])
        with self.assertRaises(ValueError): self.journal.enqueue(self.body(text="not same"))
        for bad in ({"subjectId":SUBJECT,"subject":"小明","sourceId":"bad","text":"x","at":1},
                    {"subjectId":SUBJECT,"subject":"小明","sourceId":SOURCE,"text":"x","at":True}):
            with self.assertRaises(ValueError): self.journal.enqueue(self.body(observations=[bad]))

    def test_pending_chats_scope_filter_and_generation_type(self):
        self.journal.enqueue(self.body())
        self.assertEqual([CHAT],self.journal.pending_chats(ACCOUNT,[CHAT,"wechat:group:9"]))
        with self.assertRaises(ValueError): self.journal.claim({"accountScope":ACCOUNT,"chatKey":CHAT,"workerId":"w","expectedGeneration":True})


    def commit_body(self, **extra):
        return {"accountScope": ACCOUNT, "chatKey": CHAT, "requestId": "commit",
                "expectedGeneration": 0, "items": [{"subjectId": SUBJECT,
                "subject": "fixture", "kind": "fact", "content": "learning Rust",
                "sourceIds": [SOURCE], "importance": .7, "confidence": .9}], **extra}

    def test_finish_at_exact_lease_deadline_preserves_reclaimable_job(self):
        job = self.journal.enqueue(self.body())
        claim = self.journal.claim({"accountScope": ACCOUNT, "chatKey": CHAT,
                                    "workerId": "first", "leaseMs": 30000})["items"][0]
        self.now[0] += 30000
        result = self.journal.finish({"accountScope": ACCOUNT, "chatKey": CHAT,
            "jobId": job["jobId"], "leaseToken": claim["leaseToken"],
            "expectedGeneration": 0, "status": "ignored"})
        self.assertTrue(result["stale"])
        row = self.store._db.execute("SELECT status,payload FROM memory_write_jobs").fetchone()
        self.assertEqual(row[0], "processing")
        self.assertIsNotNone(row[1])
        next_claim = self.journal.claim({"accountScope": ACCOUNT, "chatKey": CHAT,
                                         "workerId": "second"})["items"][0]
        self.assertNotEqual(next_claim["leaseToken"], claim["leaseToken"])

    def test_receipt_replay_and_stale_generation_skip_encoder(self):
        body = self.commit_body()
        receipt = self.store.remember(body)
        with patch.object(self.store, "_encode", side_effect=AssertionError("must not encode")):
            self.assertEqual(self.store.remember(body), receipt)
            stale = self.store.remember(self.commit_body(requestId="stale", expectedGeneration=1))
            self.assertTrue(stale["stale"])
        self.assertFalse(self.store._db.in_transaction)

    def test_preflight_preserves_caller_transaction(self):
        self.store._db.execute("CREATE TABLE fixture_work(value TEXT)")
        self.store._db.execute("INSERT INTO fixture_work VALUES ('uncommitted')")
        with patch.object(self.store, "_encode") as encode:
            with self.assertRaises(sqlite3.OperationalError):
                self.store.remember(self.commit_body())
            encode.assert_not_called()
        self.assertTrue(self.store._db.in_transaction)
        self.assertEqual(self.store._db.execute("SELECT value FROM fixture_work").fetchone()[0], "uncommitted")
        self.store._db.rollback()

    def test_recovery_budget_is_shared_across_queries_and_rolls_back(self):
        with self.journal.recovery_budget(max_steps=1000) as budget:
            self.store._db.execute("BEGIN IMMEDIATE")
            self.store._db.execute("INSERT INTO scopes(account,chat,generation) VALUES(?,?,0)",
                                   (ACCOUNT, "wechat:private:999"))
            # Each individual read is cheap; their combined work must be bounded.
            for _ in range(10000):
                self.store._db.execute("SELECT count(*) FROM scopes").fetchone()
            self.fail("recovery did unbounded aggregate SQL work")
        self.assertTrue(budget["exhausted"])
        self.assertFalse(self.store._db.in_transaction)
        self.assertIsNone(self.store._db.execute("SELECT 1 FROM scopes WHERE chat=?",
                                               ("wechat:private:999",)).fetchone())
        self.assertEqual(self.store._db.execute("SELECT 1").fetchone()[0], 1)

    def test_recovery_budget_keeps_committed_claim_and_does_not_hide_errors(self):
        self.journal.enqueue(self.body())
        with self.journal.recovery_budget(max_steps=10000) as budget:
            claim = self.journal.claim({"accountScope": ACCOUNT, "chatKey": CHAT,
                                        "workerId": "fixture"})["items"][0]
            for _ in range(100000):
                self.store._db.execute("SELECT 1").fetchone()
            self.fail("budget did not stop recovery")
        self.assertTrue(budget["exhausted"])
        row = self.store._db.execute("SELECT status,lease_token FROM memory_write_jobs").fetchone()
        self.assertEqual(tuple(row), ("processing", claim["leaseToken"]))
        with self.assertRaisesRegex(sqlite3.OperationalError, "no such table"):
            with self.journal.recovery_budget():
                self.store._db.execute("SELECT * FROM nonexistent_fixture_table")
        self.assertEqual(self.store._db.execute("SELECT 1").fetchone()[0], 1)

    def test_superseded_worker_cannot_commit_after_encoding(self):
        job = self.journal.enqueue(self.body())
        first = self.journal.claim({"accountScope": ACCOUNT, "chatKey": CHAT,
                                   "workerId": "old", "leaseMs": 30000})["items"][0]
        replacement = []
        def encode(texts):
            self.now[0] += 30000
            replacement.extend(self.journal.claim({"accountScope": ACCOUNT,
                "chatKey": CHAT, "workerId": "new"})["items"])
            return None, None, [None for _ in texts]
        with patch.object(self.store, "_encode", side_effect=encode):
            with self.assertRaisesRegex(ValueError, "stale write lease"):
                self.store.remember(self.commit_body(requestId="req-1",
                    writeJobId=job["jobId"], writeLeaseToken=first["leaseToken"]))
        self.assertEqual(self.store._db.execute("SELECT count(*) FROM memories").fetchone()[0], 0)
        self.assertEqual(self.store._db.execute("SELECT count(*) FROM requests").fetchone()[0], 0)
        self.assertFalse(self.journal.renew({"accountScope": ACCOUNT, "chatKey": CHAT,
            "jobId": job["jobId"], "leaseToken": first["leaseToken"],
            "expectedGeneration": 0})["renewed"])
        self.assertTrue(self.journal.finish({"accountScope": ACCOUNT, "chatKey": CHAT,
            "jobId": job["jobId"], "leaseToken": first["leaseToken"],
            "expectedGeneration": 0, "status": "ignored"})["stale"])
        row = self.store._db.execute("SELECT status,lease_token,payload FROM memory_write_jobs").fetchone()
        self.assertEqual(tuple(row[:2]), ("processing", replacement[0]["leaseToken"]))
        self.assertIsNotNone(row[2])
        saved = self.store.remember(self.commit_body(requestId="req-1",
            writeJobId=job["jobId"], writeLeaseToken=replacement[0]["leaseToken"]))
        self.assertEqual(saved["stored"], 1)

    def test_lease_expiring_during_encoding_is_rechecked_before_write(self):
        job = self.journal.enqueue(self.body())
        claim = self.journal.claim({"accountScope": ACCOUNT, "chatKey": CHAT,
                                    "workerId": "encoder", "leaseMs": 30000})["items"][0]
        def encode(texts):
            self.assertFalse(self.store._db.in_transaction)
            self.now[0] += 30000
            return None, None, [None for _ in texts]
        with patch.object(self.store, "_encode", side_effect=encode) as encoder:
            with self.assertRaisesRegex(ValueError, "stale write lease"):
                self.store.remember(self.commit_body(requestId="req-1",
                    writeJobId=job["jobId"], writeLeaseToken=claim["leaseToken"]))
            encoder.assert_called_once()
        self.assertEqual(self.store._db.execute("SELECT count(*) FROM memories").fetchone()[0], 0)
        self.assertFalse(self.store._db.in_transaction)


class IdleMaintenanceRecoveryTests(unittest.TestCase):
    def run_work(self, results, during=None):
        from core.memory.MemoryPipeline import MemoryPipeline
        memory = {"organization": {"enabled": True}}
        app = SimpleNamespace(policy=lambda *key: ({}, memory), store_lease=lambda: nullcontext(object()))
        pipeline = MemoryPipeline(app)
        pipeline._last_recall = -1e12
        # Run one queue item synchronously; no real worker or timing races.
        pipeline._thread = object()
        key = (ACCOUNT, CHAT)
        self.assertTrue(pipeline.schedule(*key, memory, 1))
        calls = []
        task_done = pipeline._queue.task_done
        def settle():
            task_done()
            pipeline._stop.set()
        pipeline._queue.task_done = settle
        def maintain(body):
            calls.append(body["expectedGeneration"])
            if during: during(pipeline, memory, len(calls))
            result = results[len(calls)-1]
            if isinstance(result, Exception):
                raise result
            return result
        with patch("core.memory.MemoryPipeline.MemoryMaintenance") as maintenance:
            maintenance.return_value.maintain.side_effect = maintain
            pipeline._work()
        self.assertFalse(pipeline._queued)
        return pipeline, calls

    def test_stale_and_deferred_retry_latest_generation_then_cooldown(self):
        p, calls = self.run_work([{"stale": True, "generation": 2},
            {"ok": True, "deferred": True, "generation": 3}, {"ok": True, "generation": 3}])
        self.assertEqual(calls, [1, 2, 3])
        self.assertFalse(p._pending)
        self.assertIn((ACCOUNT, CHAT), p._last)
        self.assertEqual(p.last_maintenance["status"], "complete")

    def test_coalesced_generation_arriving_during_success_is_not_lost(self):
        def newer(p, memory, attempt):
            if attempt == 1:
                self.assertEqual(p.schedule(ACCOUNT, CHAT, memory, 9), "deferred")
                self.assertEqual(p.schedule(ACCOUNT, CHAT, memory, 4), "deferred")
        p, calls = self.run_work([{"ok": True, "generation": 1}, {"ok": True, "generation": 9}], newer)
        self.assertEqual(calls, [1, 9])
        self.assertFalse(p._pending)

    def test_retry_exhaustion_keeps_latest_work_without_cooldown(self):
        p, calls = self.run_work([{"stale": True, "generation": n} for n in (2, 3, 4)])
        self.assertEqual(calls, [1, 2, 3])
        self.assertEqual(p._pending[(ACCOUNT, CHAT)], 4)
        self.assertNotIn((ACCOUNT, CHAT), p._last)
        self.assertEqual(p.last_maintenance["reason"], "retry_budget_exhausted")
        p._stop.clear()
        self.assertTrue(p.schedule(ACCOUNT, CHAT, {"organization": {"enabled": True}}, 1))
        self.assertEqual(p._queue.get_nowait()[1], 4)


    def test_ordinary_failure_retains_work_with_cooldown_and_no_retry_loop(self):
        p, calls = self.run_work([RuntimeError("synthetic maintenance failure")])
        self.assertEqual(calls, [1])
        self.assertEqual(p._pending[(ACCOUNT, CHAT)], 1)
        self.assertIn((ACCOUNT, CHAT), p._last)
        self.assertEqual(p.last_maintenance["status"], "skipped")
        self.assertEqual(p._queue.unfinished_tasks, 0)
        p._stop.clear()
        self.assertEqual(p.schedule(ACCOUNT, CHAT, {"organization": {"enabled": True}}, 2), "deferred")

    def test_failure_cooldown_keeps_newer_generation_for_later_retry(self):
        p, calls = self.run_work([RuntimeError("synthetic maintenance failure")])
        p._stop.clear()
        memory = {"organization": {"enabled": True}}
        self.assertEqual(p.schedule(ACCOUNT, CHAT, memory, 9), "deferred")
        self.assertEqual(p._queue.unfinished_tasks, 0)
        self.assertEqual(p._pending[(ACCOUNT, CHAT)], 9)
        # A later trigger may carry an older snapshot; retained work wins.
        p._last.clear()
        self.assertTrue(p.schedule(ACCOUNT, CHAT, memory, 2))
        self.assertEqual(p._queue.get_nowait()[1], 9)

    def test_pending_metadata_is_bounded_without_dropping_queued_scopes(self):
        from core.memory.MemoryPipeline import MemoryPipeline
        p = MemoryPipeline(object())
        pinned = (ACCOUNT, CHAT)
        p._queued.add(pinned)
        p._pending[pinned] = 9
        for i in range(513):
            p._pending[(ACCOUNT, str(i))] = i
        with p._queue_lock:
            p._trim_pending_locked()
        self.assertEqual(len(p._pending), 512)
        self.assertEqual(p._pending[pinned], 9)
        self.assertNotIn((ACCOUNT, "0"), p._pending)


class StoreRotationFixtureTests(unittest.TestCase):
    def test_cognitive_config_rotation_waits_for_lease_and_closes_old_store(self):
        from services.MemoryService import MemoryApplication
        app = MemoryApplication.__new__(MemoryApplication)
        old = Mock()
        replacement = Mock()
        rotated = Mock()
        app._lock = threading.RLock()
        app.store = old
        app._store_users = 0
        app._store_config_signature = None
        app.root = app.config_file = app.db_path = "synthetic"
        app.trusted_identity = app.trusted_execution = None
        config = {"memory": {"inertia": {"enabled": False}, "gestalt": {"enabled": False}}}
        with patch("services.MemoryService.read_json", return_value=config), \
             patch("services.MemoryService.create_embedder", return_value=(None, {"backend": "lexical"})), \
             patch("core.memory.MemoryStore.MemoryStore", side_effect=[replacement, rotated]) as factory, \
             patch("core.memory.WriteJournal.WriteJournal"):
            with self.assertRaisesRegex(RuntimeError, "fixture"):
                with app.store_lease() as leased:
                    self.assertIs(leased, old)
                    app._refresh_store()
                    factory.assert_not_called()
                    old.close.assert_not_called()
                    raise RuntimeError("fixture")
            self.assertEqual(app._store_users, 0)
            app._refresh_store()
            self.assertIs(app.store, replacement)
            old.close.assert_called_once()
            self.assertEqual(factory.call_args.kwargs["inertia"], {"enabled": False})
            app._refresh_store()
            self.assertEqual(factory.call_count, 1)
            config["memory"]["gestalt"] = {"enabled": True, "maxCompletions": 2}
            app._refresh_store()
            self.assertEqual(factory.call_count, 2)
            self.assertIs(app.store, rotated)
            replacement.close.assert_called_once()
            self.assertEqual(factory.call_args.kwargs["gestalt"], config["memory"]["gestalt"])


A, S, R = 'a'*64, 'b'*64, 'c'*64
NOW = int(datetime(2026, 11, 3, tzinfo=timezone.utc).timestamp()*1000)


class JournalSourceRegressions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self.tmp.name)/'memory.db', now=lambda: NOW)
        self.scope = dict(accountScope=A, chatKey='wechat:private:123')

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def observation(self):
        text = '我昨天去了伦敦。'
        return dict(subjectId=S, subject='Synthetic', sourceId=R, text=text,
                    sourceText=text, originalText=text+' 后续原文', originalLength=len(text+' 后续原文'),
                    sourceStart=0, truncated=True, role='assistant', at=NOW)

    def remember(self, obs, request, kind='fact'):
        record = {k:v for k,v in obs.items() if k not in ('sourceText', 'at', 'subject')}
        record.update(text=obs['sourceText'], observedAt=obs['at'])
        lease = getattr(self, 'lease', None) if request == 'job' else None
        return self.store.remember(dict(self.scope, requestId=request, expectedGeneration=0,
            **(dict(writeJobId=lease['jobId'], writeLeaseToken=lease['leaseToken']) if lease else {}),
            timeZone='Europe/London', sourceRecords=[record], items=[dict(subjectId=S,
            subject='Synthetic', kind=kind, content=obs['text'], claimText=obs['text'], sourceIds=[R])]))

    def recover(self, obs):
        journal = WriteJournal(self.store)
        journal.enqueue(dict(self.scope, requestId='job', expectedGeneration=0,
            observations=[obs], subjectIds=[S], sourceIds=[R]))
        self.lease = journal.claim(dict(self.scope, workerId='offline'))['items'][0]
        return self.lease['task']['observations'][0]

    def test_assistant_only_fact_rejected_directly_and_after_claim(self):
        obs = self.observation()
        self.assertEqual(self.remember(obs, 'direct')['stored'], 0)
        recovered = self.recover(obs)
        result = self.remember(recovered, 'job')
        self.assertEqual(result['stored'], 0)
        self.assertEqual(self.store.revalidate(dict(self.scope, memoryIds=result['memoryIds'], expectedGeneration=0))['items'], [])

    def test_recovery_preserves_and_validates_source_contract(self):
        obs = self.observation()
        recovered = self.recover(obs)
        for field in ('role', 'originalText', 'originalLength', 'sourceStart', 'truncated'):
            self.assertEqual(recovered.get(field), obs[field], field)
        journal = self.store.write_journal
        for patch in ({'role':'invented'}, {'originalText':'wrong'}, {'truncated':1}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                journal._payload(dict(observations=[{**obs, **patch}], subjectIds=[S]))

    def test_unknown_time_cannot_resolve_yesterday_even_with_supplied_anchor(self):
        for anchor in (None, '2026-11-03'):
            with self.subTest(anchor=anchor):
                self.scope['chatKey'] = 'wechat:private:' + ('124' if anchor else '125')
                obs = {**self.observation(), 'role':'user', 'timeUnknown':True}
                if anchor:
                    obs['anchorDate'] = anchor
                result = self.remember(obs, 'unknown', kind='event')
                item = self.store.revalidate(dict(self.scope, memoryIds=result['memoryIds'], expectedGeneration=0))['items'][0]
                self.assertNotIn('2026-11-02', str(item))
                self.assertIn('昨天', item['content'])
                self.assertEqual(item['temporal']['text'], '昨天')
                self.assertIsNone(item['temporal']['eventStart'])
                self.assertIsNone(item['temporal']['eventEnd'])


if __name__ == "__main__":
    unittest.main()
