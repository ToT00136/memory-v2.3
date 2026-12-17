import json
import os
import pathlib
import sqlite3
import sys
import tempfile
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from core.memory.MemoryPipeline import MemoryPipeline, SCHEDULE_DEFERRED


class IdleTidyPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / 'idle-tidy.json'
        self.memory = {'organization': {'enabled': True}}
        self.app = SimpleNamespace(policy=lambda *key: ({}, self.memory),
                                   store_lease=lambda: nullcontext(object()))

    def instance(self):
        with patch('core.memory.MemoryPipeline.threading.Thread'):
            return MemoryPipeline(self.app, pending_path=self.path)

    def enqueue(self, p, chat='chat', generation=1):
        with patch('core.memory.MemoryPipeline.threading.Thread'):
            return p.schedule('account', chat, self.memory, generation)

    def run_pending(self, p, effect=None):
        self.assertGreater(p._queue.qsize(), 0, "startup must queue durable todos")
        p._last_recall = -1e12
        calls = []
        done = p._queue.task_done
        def settle():
            done()
            if not p._queue.unfinished_tasks:
                p._stop.set()
        p._queue.task_done = settle
        def maintain(body):
            calls.append(body)
            if effect:
                return effect(p, body)
            return {'ok': True, 'generation': body['expectedGeneration']}
        with patch('core.memory.MemoryPipeline.MemoryMaintenance') as maintenance:
            maintenance.return_value.maintain.side_effect = maintain
            p._work()
        return calls

    def test_restart_coalesces_latest_and_completion_is_not_replayed(self):
        first = self.instance()
        self.enqueue(first)
        self.enqueue(first, generation=9)
        self.enqueue(first, generation=4)
        second = self.instance()
        self.assertEqual(second._queue.qsize(), 1)
        calls = self.run_pending(second)
        self.assertEqual([x['expectedGeneration'] for x in calls], [9])
        self.assertFalse(self.instance()._pending)

    def test_interrupted_run_is_replayed_idempotently(self):
        first = self.instance()
        self.enqueue(first)
        def interrupt(p, body):
            p._stop.set()
            return {'ok': True, 'deferred': True, 'generation': 2}
        self.run_pending(first, interrupt)
        second = self.instance()
        self.assertEqual([x['expectedGeneration'] for x in self.run_pending(second)], [2])
        self.assertFalse(self.instance()._pending)

    def test_shutdown_during_failure_keeps_unfinished_work(self):
        first = self.instance()
        self.enqueue(first)
        def interrupt(p, body):
            p._stop.set()
            raise RuntimeError('shutdown fixture')
        self.run_pending(first, interrupt)
        self.assertEqual(len(self.run_pending(self.instance())), 1)

    def test_runtime_state_directory_is_the_default_location(self):
        self.app.state = pathlib.Path(self.tmp.name)
        with patch('core.memory.MemoryPipeline.threading.Thread'):
            first = MemoryPipeline(self.app)
            first.schedule('account', 'chat', self.memory, 3)
            second = MemoryPipeline(self.app)
        self.assertEqual(second._pending[('account', 'chat')], 3)
        self.assertTrue(self.path.is_file())

    def test_failed_work_survives_restart(self):
        first = self.instance()
        self.enqueue(first)
        def fail(p, body):
            raise RuntimeError('offline fixture')
        self.run_pending(first, fail)
        self.assertEqual(len(self.run_pending(self.instance())), 1)

    def test_corrupt_and_invalid_files_are_tolerated(self):
        for content in ('{broken', 'null', '{"version":1,"pending":[["a","b",true],["a"],null]}'):
            self.path.write_text(content, encoding='utf-8')
            p = self.instance()
            self.assertFalse(p._pending)
            self.enqueue(p)
            self.assertEqual(len(self.run_pending(self.instance())), 1)

    def test_atomic_replacement_leaves_previous_snapshot_on_failure(self):
        p = self.instance()
        self.enqueue(p)
        before = self.path.read_bytes()
        with patch('core.memory.MemoryPipeline.os.replace', side_effect=OSError('fixture')):
            self.assertEqual(self.enqueue(p, generation=2), 'deferred')
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        # A failed write must not mark the newer RAM state as persisted.
        self.assertEqual(self.enqueue(p, generation=2), 'deferred')
        self.assertEqual(json.loads(self.path.read_text(encoding='utf-8'))['pending'], [['account', 'chat', 2]])

    def test_unwritable_journal_keeps_scheduling_and_worker_running(self):
        self.path.write_text('parent is a regular file', encoding='utf-8')
        self.path = self.path / 'idle-tidy.json'
        self.app.logger = Mock()
        p = self.instance()
        self.assertTrue(self.enqueue(p))
        self.assertEqual(p._pending[('account', 'chat')], 1)
        self.assertEqual(len(self.run_pending(p)), 1)
        self.assertEqual(p.last_maintenance['status'], 'complete')
        self.assertFalse(p._pending)
        self.assertEqual(p._queue.unfinished_tasks, 0)
        self.assertGreaterEqual(self.app.logger.debug.call_count, 2)

    def test_unchanged_pending_work_does_not_rewrite_snapshot(self):
        p = self.instance()
        with patch('core.memory.MemoryPipeline.os.replace', wraps=os.replace) as replace:
            self.assertIs(self.enqueue(p), True)
            self.assertEqual(self.enqueue(p), 'deferred')
            self.assertEqual(self.enqueue(p, generation=0), 'deferred')
            self.assertEqual(replace.call_count, 1)
            self.assertEqual(self.enqueue(p, generation=2), 'deferred')
            self.assertEqual(replace.call_count, 2)
            self.run_pending(p)
            self.assertEqual(replace.call_count, 3)  # Only completion changes the snapshot.

    def test_replay_after_completion_before_ack_does_not_duplicate_derived_records(self):
        from core.memory.MemoryStore import MemoryStore
        from core.memory.MemoryOrganization import MemoryMaintenance
        store = MemoryStore(pathlib.Path(self.tmp.name) / 'synthetic.sqlite3')
        self.addCleanup(store.close)
        account, subject, chat = 'a' * 64, 'b' * 64, 'wechat:private:12345'
        result = store.remember({'accountScope': account, 'chatKey': chat,
            'requestId': 'synthetic', 'expectedGeneration': 0, 'items': [
                {'subjectId': subject, 'subject': 'fixture', 'kind': 'fact',
                 'slot': 'reply_style', 'content': content, 'confidence': .9,
                 'importance': .8, 'sourceIds': ['c' * 64]}
                for content in ('喜欢长回复', '不喜欢长回复')]})
        self.assertTrue(result['ok'])
        first = self.instance()
        with patch('core.memory.MemoryPipeline.threading.Thread'):
            first.schedule(account, chat, self.memory, result['generation'])
        snapshot = self.path.read_bytes()
        def maintain(p, body):
            result = MemoryMaintenance(store, self.memory).maintain(body)
            self.assertTrue(result['ok'], result)
            return result
        self.run_pending(first, maintain)
        def counts():
            return tuple(store._db.execute('SELECT count(*) FROM ' + table).fetchone()[0]
                         for table in ('memories', 'memory_reviews', 'memory_clusters', 'memory_cluster_members', 'memory_archives'))
        before = counts()
        self.assertEqual(before[0], 2)
        self.assertGreater(before[1], 0)
        # Simulate a crash after maintenance commits but before its todo is removed.
        self.path.write_bytes(snapshot)
        self.run_pending(self.instance(), maintain)
        self.assertEqual(counts(), before)
        self.assertFalse(self.instance()._pending)

    def test_restart_drains_more_than_queue_capacity_without_duplicates(self):
        # Repeated lifetimes accumulate retained failures beyond the queue capacity.
        self.path.write_text(json.dumps({'version': 1, 'pending':
            [['account', str(i), i] for i in range(12)] + [['account', '0', 5]]}), encoding='utf-8')
        calls = self.run_pending(self.instance())
        self.assertEqual(len(calls), 12)
        self.assertEqual(len({x['chatKey'] for x in calls}), 12)
        self.assertEqual(next(x['expectedGeneration'] for x in calls if x['chatKey'] == '0'), 5)
        self.assertFalse(self.instance()._pending)

    def test_full_queue_retains_and_runs_new_scope_without_another_trigger(self):
        p = self.instance()
        for i in range(8):
            self.assertIs(self.enqueue(p, chat=str(i), generation=i), True)
        self.assertEqual(p._queue.qsize(), 8)
        deferred = self.enqueue(p, chat='ninth', generation=9)
        self.assertEqual(deferred, 'deferred')
        self.assertTrue(deferred)
        self.assertEqual(p._pending[('account', 'ninth')], 9)
        self.assertIn(['account', 'ninth', 9],
                      json.loads(self.path.read_text(encoding='utf-8'))['pending'])
        self.assertNotIn(('account', 'ninth'), p._queued)

        calls = self.run_pending(p)
        self.assertEqual(len(calls), 9)
        self.assertEqual([body['expectedGeneration'] for body in calls
                          if body['chatKey'] == 'ninth'], [9])
        self.assertFalse(p._pending)
        self.assertFalse(p._queued)
        self.assertEqual(json.loads(self.path.read_text(encoding='utf-8'))['pending'], [])

    def test_rejection_returns_false_without_retaining_new_work(self):
        p = self.instance()
        self.assertIs(p.schedule('account', 'chat', {}, 1), False)
        with patch('core.memory.MemoryPipeline.time.monotonic', return_value=1000):
            p._last[('account', 'chat')] = 1000
            self.assertIs(self.enqueue(p), False)
        p._stop.set()
        self.assertIs(self.enqueue(p), False)
        self.assertFalse(p._pending)
        self.assertEqual(p._queue.qsize(), 0)

    def test_trim_evicts_non_recovery_scopes_before_recovery_work(self):
        p = self.instance()
        recovered = ('account', 'recovered')
        p._pending[recovered] = 9
        p._recovery[recovered] = None
        for i in range(513):
            p._pending[('account', str(i))] = i
        with p._queue_lock:
            p._trim_pending_locked()
        self.assertEqual(len(p._pending), 512)
        self.assertEqual(p._pending[recovered], 9)
        self.assertIn(recovered, p._recovery)
        self.assertNotIn(('account', '0'), p._pending)
        self.assertNotIn(('account', '1'), p._pending)
        self.assertIn(('account', '2'), p._pending)

    def test_recovery_over_limit_is_logged_and_new_deferred_work_is_preserved(self):
        self.path.write_text(json.dumps({'version': 1, 'pending':
            [['account', str(i), i] for i in range(513)]}), encoding='utf-8')
        with self.assertLogs('core.memory.MemoryPipeline', level='WARNING') as logs:
            p = self.instance()
        self.assertIn('exceeds limit (512)', logs.output[0])
        self.assertEqual(len(p._pending), 513)
        self.assertEqual(p._queue.qsize(), 8)
        self.assertEqual(len(p._recovery), 505)

        self.app.logger = Mock()
        self.assertEqual(self.enqueue(p, chat='new', generation=999), 'deferred')
        self.assertEqual(len(p._pending), 514)
        self.assertEqual(p._pending[('account', 'new')], 999)
        self.assertIn(('account', 'new'), p._recovery)
        self.assertIn(['account', 'new', 999], json.loads(self.path.read_text(encoding='utf-8'))['pending'])
        self.app.logger.warning.assert_called_once()

        calls = self.run_pending(p)
        self.assertEqual(len(calls), 514)
        self.assertEqual(len({x['chatKey'] for x in calls}), 514)
        self.assertEqual(next(x['expectedGeneration'] for x in calls
                              if x['chatKey'] == 'new'), 999)
        self.assertFalse(p._pending)
        self.assertFalse(p._recovery)
        self.assertEqual(json.loads(self.path.read_text(encoding='utf-8'))['pending'], [])


class ScheduleContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.memory = {'organization': {'enabled': True, 'intervalSeconds': 60}}
        self.app = SimpleNamespace(policy=lambda *key: ({}, self.memory),
                                   store_lease=lambda: nullcontext(object()))
        self.threads = self.enterContext(patch('core.memory.MemoryPipeline.threading.Thread'))
        self.pipeline = MemoryPipeline(self.app, pending_path=pathlib.Path(self.tmp.name) / 'pending.json')
        self.key = ('account', 'chat')

    def schedule(self, generation=1, chat='chat', memory=None):
        return self.pipeline.schedule('account', chat,
                                      self.memory if memory is None else memory, generation)

    def run_pending(self, maintain=None):
        """Run the real worker deterministically, without starting any threads."""
        p = self.pipeline
        p._last_recall = -1e12
        done = p._queue.task_done

        def task_done():
            done()
            if not p._queue.unfinished_tasks:
                p._stop.set()

        p._queue.task_done = task_done
        with patch('core.memory.MemoryPipeline.MemoryMaintenance') as maintenance:
            maintenance.return_value.maintain.side_effect = maintain or (
                lambda body: {'ok': True, 'generation': body['expectedGeneration']})
            p._work()
            return maintenance.return_value.maintain.call_args_list

    def test_immediate_enqueue_reports_true_and_runs_exactly_once(self):
        self.assertIs(self.schedule(), True)
        self.assertEqual(self.pipeline._queued, {self.key})
        self.assertEqual(self.pipeline._pending[self.key], 1)
        self.threads.return_value.start.assert_called_once()
        calls = self.run_pending()
        self.assertEqual(len(calls), 1)
        self.assertFalse(self.pipeline._pending)

    def test_queued_or_running_duplicate_is_truthy_and_keeps_latest_generation(self):
        self.assertIs(self.schedule(), True)
        self.assertEqual(self.schedule(7), SCHEDULE_DEFERRED)
        self.assertEqual(self.schedule(3), SCHEDULE_DEFERRED)
        self.assertEqual(self.pipeline._queue.qsize(), 1)
        self.assertEqual(self.pipeline._pending[self.key], 7)
        calls = self.run_pending()
        self.assertEqual([call.args[0]['expectedGeneration'] for call in calls], [7])

    def test_full_queue_and_its_duplicate_are_truthy_and_automatically_drained(self):
        for i in range(8):
            self.assertIs(self.schedule(i, chat=str(i)), True)
        self.assertEqual(self.schedule(9), SCHEDULE_DEFERRED)
        self.assertEqual(self.schedule(12), SCHEDULE_DEFERRED)
        self.assertEqual(self.pipeline._queue.qsize(), 8)
        self.assertIn(self.key, self.pipeline._recovery)
        calls = self.run_pending()
        self.assertEqual(len(calls), 9)
        self.assertEqual([call.args[0]['expectedGeneration'] for call in calls
                          if call.args[0]['chatKey'] == 'chat'], [12])

    def test_disabled_rejects_without_merging_into_existing_work(self):
        self.assertIs(self.schedule(memory={}), False)
        self.assertFalse(self.pipeline._pending)
        self.assertIs(self.schedule(), True)
        self.assertIs(self.schedule(9, memory={'organization': {'enabled': False}}), False)
        self.assertEqual(self.pipeline._pending[self.key], 1)
        self.assertEqual(self.pipeline._queue.qsize(), 1)

    def test_shutdown_rejects_without_merging_into_existing_work(self):
        self.assertIs(self.schedule(), True)
        self.pipeline._stop.set()
        self.assertIs(self.schedule(9), False)
        self.assertIs(self.schedule(9, chat='new'), False)
        self.assertEqual(dict(self.pipeline._pending), {self.key: 1})
        self.assertEqual(self.pipeline._queue.qsize(), 1)

    def test_shutdown_race_at_admission_lock_rejects_without_retention(self):
        p = self.pipeline

        class ShutdownAtLock:
            def __enter__(self):
                p._stop.set()

            def __exit__(self, *args):
                return False

        p._queue_lock = ShutdownAtLock()
        self.assertIs(self.schedule(), False)
        self.assertFalse(p._pending)
        self.assertFalse(p._queued)
        self.assertEqual(p._queue.qsize(), 0)

    def test_cooldown_reports_deferred_only_when_work_is_retained(self):
        p = self.pipeline
        p._last[self.key] = 1000
        with patch('core.memory.MemoryPipeline.time.monotonic', return_value=1001):
            self.assertIs(self.schedule(), False)
            self.assertFalse(p._pending)
            p._pending[self.key] = 4
            self.assertEqual(self.schedule(8), SCHEDULE_DEFERRED)
        self.assertEqual(p._pending[self.key], 8)
        self.assertEqual(p._queue.qsize(), 0)

    def test_errors_after_enqueue_still_report_accepted(self):
        for method in ('_trim_pending_locked', '_persist_pending_locked', '_start_worker_locked'):
            with self.subTest(method=method):
                chat = method
                with patch.object(self.pipeline, method, side_effect=RuntimeError('offline fixture')):
                    self.assertIs(self.schedule(5, chat=chat), True)
                self.assertEqual(self.pipeline._pending[('account', chat)], 5)
                self.assertIn(('account', chat), self.pipeline._queued)
        self.assertEqual(self.pipeline._queue.qsize(), 3)

    def test_errors_after_full_queue_retention_still_report_deferred(self):
        for i in range(8):
            self.assertIs(self.schedule(i, chat=str(i)), True)
        with patch.object(self.pipeline, '_persist_pending_locked', side_effect=RuntimeError('offline fixture')):
            self.assertEqual(self.schedule(9), SCHEDULE_DEFERRED)
        self.assertIn(self.key, self.pipeline._recovery)
        self.assertEqual(self.pipeline._pending[self.key], 9)
        self.assertEqual(self.pipeline._queue.qsize(), 8)

    def test_unexpected_queue_error_reports_retained_recovery_then_retries(self):
        p = self.pipeline
        with patch.object(p._queue, 'put_nowait', side_effect=RuntimeError('queue unavailable')):
            self.assertEqual(self.schedule(5), SCHEDULE_DEFERRED)
        self.assertEqual(p._pending[self.key], 5)
        self.assertIn(self.key, p._recovery)
        self.assertEqual(p._queue.qsize(), 0)
        self.assertIs(self.schedule(9), True)
        self.assertNotIn(self.key, p._recovery)
        self.assertEqual(p._queue.qsize(), 1)
        self.assertEqual(p._pending[self.key], 9)

    def test_persistence_error_with_broken_logger_cannot_hide_enqueued_work(self):
        self.app.logger = Mock()
        self.app.logger.debug.side_effect = RuntimeError('logger unavailable')
        with patch('core.memory.MemoryPipeline.os.replace', side_effect=OSError('disk unavailable')):
            self.assertIs(self.schedule(5), True)
        self.assertEqual(self.pipeline._pending[self.key], 5)
        self.assertEqual(self.pipeline._queue.qsize(), 1)
        self.threads.return_value.start.assert_called_once()

    def test_persistence_error_after_duplicate_merge_still_reports_deferred(self):
        self.assertIs(self.schedule(), True)
        with patch.object(self.pipeline, '_persist_pending_locked', side_effect=RuntimeError('offline fixture')):
            self.assertEqual(self.schedule(9), SCHEDULE_DEFERRED)
        self.assertEqual(self.pipeline._pending[self.key], 9)
        self.assertEqual(self.pipeline._queue.qsize(), 1)

    def test_persistence_error_after_cooldown_merge_still_reports_deferred(self):
        p = self.pipeline
        p._pending[self.key] = 1
        p._last[self.key] = 1000
        with patch('core.memory.MemoryPipeline.time.monotonic', return_value=1001), \
             patch.object(p, '_persist_pending_locked', side_effect=RuntimeError('offline fixture')):
            self.assertEqual(self.schedule(9), SCHEDULE_DEFERRED)
        self.assertEqual(p._pending[self.key], 9)
        self.assertEqual(p._queue.qsize(), 0)

    def test_thread_start_failure_keeps_acceptance_and_duplicate_retries_start(self):
        self.threads.return_value.start.side_effect = [RuntimeError('thread unavailable'), None]
        self.assertIs(self.schedule(), True)
        self.assertIsNone(self.pipeline._thread)
        self.assertEqual(self.schedule(9), SCHEDULE_DEFERRED)
        self.assertEqual(self.threads.return_value.start.call_count, 2)
        self.assertIsNotNone(self.pipeline._thread)
        self.assertEqual(self.pipeline._queue.qsize(), 1)
        self.assertEqual(self.pipeline._pending[self.key], 9)

    def test_full_queue_admission_retries_a_previously_failed_worker_start(self):
        for i in range(8):
            self.assertIs(self.schedule(i, chat=str(i)), True)
        self.pipeline._thread = None
        self.threads.return_value.start.reset_mock()
        self.assertEqual(self.schedule(9), SCHEDULE_DEFERRED)
        self.threads.return_value.start.assert_called_once()
        self.assertIn(self.key, self.pipeline._recovery)

    def test_invalid_generation_raises_before_accepting_or_updating_work(self):
        self.assertIs(self.schedule(), True)
        with self.assertRaises(ValueError):
            self.schedule('invalid')
        self.assertEqual(self.pipeline._pending[self.key], 1)
        self.assertEqual(self.pipeline._queue.qsize(), 1)

    def test_busy_recall_accepts_work_and_worker_waits_for_quiet(self):
        p = self.pipeline
        p._active_recalls = 1
        self.assertIs(self.schedule(), True)

        def finish_recall(*args, **kwargs):
            p._active_recalls = 0
            p._last_recall = -1e12

        with patch.object(p._priority, 'wait', side_effect=finish_recall) as wait:
            calls = self.run_pending()
        wait.assert_called_once()
        self.assertEqual(len(calls), 1)
        self.assertFalse(p._pending)

    def test_store_lock_failure_retains_work_and_cooldown_merge_is_truthy(self):
        p = self.pipeline
        self.assertIs(self.schedule(), True)

        def locked(body):
            raise sqlite3.OperationalError('database is locked')

        calls = self.run_pending(locked)
        self.assertEqual(len(calls), 1)
        self.assertEqual(p.last_maintenance['status'], 'skipped')
        self.assertEqual(p._pending[self.key], 1)
        p._stop.clear()
        self.assertEqual(self.schedule(9), SCHEDULE_DEFERRED)
        self.assertEqual(p._pending[self.key], 9)
        self.assertEqual(p._queue.qsize(), 0)

    def test_maintenance_deferral_retains_new_generation_without_false_admission(self):
        p = self.pipeline
        self.assertIs(self.schedule(), True)
        calls = self.run_pending(lambda body: {'ok': False, 'deferred': True, 'generation': 9})
        self.assertEqual(len(calls), 3)
        self.assertEqual(p._pending[self.key], 9)
        self.assertFalse(p._queued)
        p._stop.clear()
        self.assertIs(self.schedule(10), True)
        self.assertEqual(p._pending[self.key], 10)
