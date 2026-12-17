"""Real service lifecycle/crash checks; synthetic temp stores, no HTTP or models."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.utf8_io import popen_utf8
from tests.process_barriers import read_line, kill_owned

from core.memory.MemoryOrganization import MemoryMaintenance
from core.memory.MemoryPipeline import MemoryPipeline
from services.MemoryService import MemoryApplication

ACCOUNT, SUBJECT = 'a' * 64, 'b' * 64
CHAT, OTHER_CHAT = 'wechat:private:123', 'wechat:private:456'
MEMORY = {'enabled': True, 'journal': {'enabled': True},
          'organization': {'enabled': True}, 'embedding': {'backend': 'lexical'}}
TABLES = ('memories', 'sources', 'source_records', 'requests', 'memory_reviews',
          'memory_clusters', 'memory_cluster_members', 'memory_archives')


def _counts(app):
    with app.store._lock:
        return {table: app.store._db.execute('SELECT count(*) FROM ' + table).fetchone()[0]
                for table in TABLES}


def _seed(app):
    records, items = [], []
    for i, content in enumerate(('喜欢长回复', '不喜欢长回复'), 1):
        source = str(i) * 64
        original = '  Synthetic original\n' + content + '\n'
        records.append(dict(subjectId=SUBJECT, sourceId=source, text=original,
                            originalText=original, originalLength=len(original),
                            role='user' if i == 1 else 'third-party',
                            observedAt=1_800_000_000_000, timeUnknown=i == 2))
        items.append(dict(subjectId=SUBJECT, subject='Synthetic', kind='fact',
                          slot='reply_style', content=content, confidence=.9,
                          importance=.8, sourceIds=[source]))
    result = app.store.remember(dict(accountScope=ACCOUNT, chatKey=CHAT,
                                    requestId='seed', expectedGeneration=0,
                                    items=items, sourceRecords=records))
    assert result['ok'], result


def _say(message):
    print(json.dumps(message), flush=True)


def _barrier(phase, app):
    _say(dict(phase=phase, counts=_counts(app)))
    # A parent must explicitly release this barrier or kill this process.
    if not sys.stdin.readline():
        raise RuntimeError('parent closed crash barrier')


def _worker(phase, root):
    if phase == 'probe':
        try:
            app = MemoryApplication(root)
        except RuntimeError as error:
            _say({'blocked': True, 'reason': str(error)})
        else:
            app.close()
            _say({'blocked': False})
        return
    if phase == 'recover':
        app = MemoryApplication(root)
        app.store.now = lambda: 1_800_000_000_000
        try:
            app.pipeline._last_recall = -1e12
            with app.pipeline._priority:
                app.pipeline._priority.notify_all()
            assert app.pipeline.drain(timeout=10), 'recovered work did not drain'
            with app.store._lock:
                refs = [dict(row) for row in app.store._db.execute(
                    'SELECT source_id,role,original_text,time_unknown FROM source_records ORDER BY source_id')]
                integrity = app.store._db.execute('PRAGMA integrity_check').fetchone()[0]
                foreign_keys = app.store._db.execute('PRAGMA foreign_key_check').fetchall()
            _say(dict(counts=_counts(app), refs=refs, integrity=integrity,
                      foreignKeys=len(foreign_keys), pending=list(app.pipeline._pending)))
        finally:
            app.close()
        return

    # Keep admission deterministic; tests start the real worker explicitly below.
    with patch.object(MemoryPipeline, '_start_worker_locked'):
        app = MemoryApplication(root)
        app.store.now = lambda: 1_800_000_000_000
        if phase == 'hold':
            _barrier('owned', app)
            app.close()
            return
        _seed(app)
        app.pipeline.schedule(ACCOUNT, CHAT, MEMORY, 0)
        if phase == 'pending':
            _barrier('pending', app)
            return
        if phase in ('before_replace', 'after_replace'):
            replace = os.replace
            def at_replace(source, target):
                if Path(target).name == 'idle-tidy.json':
                    if phase == 'before_replace':
                        _barrier(phase, app)
                    replace(source, target)
                    if phase == 'after_replace':
                        _barrier(phase, app)
                else:
                    replace(source, target)
            with patch('core.memory.MemoryPipeline.os.replace', side_effect=at_replace):
                app.pipeline.schedule(ACCOUNT, OTHER_CHAT, MEMORY, 0)
            return

    maintain = MemoryMaintenance.maintain
    entered, release = threading.Event(), threading.Event()
    def during_maintenance(maintenance, body):
        if phase == 'before_maintenance':
            _barrier(phase, app)
        result = maintain(maintenance, body)
        assert result['ok'], result
        if phase == 'slow_shutdown':
            entered.set()
            if not release.wait(timeout=15):
                raise RuntimeError('parent did not release delayed settlement')
        if phase == 'after_maintenance':
            _barrier(phase, app)
        return result
    app.pipeline._last_recall = -1e12
    with patch.object(MemoryMaintenance, 'maintain', during_maintenance):
        with app.pipeline._queue_lock:
            app.pipeline._start_worker_locked()
        if phase == 'slow_shutdown':
            assert entered.wait(timeout=10), 'maintenance did not reach settlement'
            try:
                app.close()
            except RuntimeError as error:
                _say({'stopping': True, 'reason': str(error)})
            else:
                _say({'stopping': False})
            sys.stdin.readline()
            release.set()
        if not app.pipeline.drain(timeout=30):
            raise RuntimeError('parent did not terminate at maintenance barrier')
    app.close()
    if phase == 'slow_shutdown':
        _say({'closed': True})



class RestartRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.configure_root(self.base / 'default')

    def configure_root(self, root):
        self.root = root
        (self.root / 'config').mkdir(parents=True)
        (self.root / 'config' / 'wechatagent.json').write_text(json.dumps({
            'memory': MEMORY, 'wechat': {'whitelist': {'private': ['123', '456']}}}), encoding='utf-8')
        account = self.root / 'state' / 'weflow'
        account.mkdir(parents=True)
        (account / 'active-account.json').write_text(json.dumps({'id': ACCOUNT}), encoding='utf-8')
        self.pending = self.root / 'state' / 'memory' / 'idle-tidy.json'

    def start(self, phase):
        proc = popen_utf8([sys.executable, '-u', str(Path(__file__).resolve()),
                                 '--worker', phase, str(self.root)], cwd=ROOT,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        def cleanup():
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=10)
        self.addCleanup(cleanup)
        return proc

    def message(self, proc):
        line = read_line(proc)
        if not line:
            _, error = proc.communicate(timeout=10)
            self.fail('subprocess exited without barrier: ' + error)
        return json.loads(line)

    def finish(self, proc):
        output, error = proc.communicate(timeout=15)
        self.assertEqual(proc.returncode, 0, error)
        return json.loads(output)

    def kill(self, proc):
        kill_owned(proc)
        _, error = proc.communicate(timeout=10)
        self.assertNotEqual(proc.returncode, 0, error)

    def recover(self):
        recovered = self.finish(self.start('recover'))
        self.assertEqual(recovered['integrity'], 'ok')
        self.assertEqual(recovered['foreignKeys'], 0)
        self.assertEqual(recovered['pending'], [])
        self.assertEqual(json.loads(self.pending.read_text(encoding='utf-8'))['pending'], [])
        return recovered

    def assert_facts(self, state):
        self.assertEqual(state['counts']['memories'], 2)
        self.assertEqual(state['counts']['sources'], 2)
        self.assertEqual(state['counts']['source_records'], 2)
        self.assertEqual(state['counts']['requests'], 1)
        self.assertEqual([row['role'] for row in state['refs']], ['user', 'third-party'])
        self.assertEqual([row['time_unknown'] for row in state['refs']], [0, 1])
        self.assertEqual([row['original_text'] for row in state['refs']], [
            '  Synthetic original\n喜欢长回复\n',
            '  Synthetic original\n不喜欢长回复\n'])

    def test_sigkill_pending_and_maintenance_replay(self):
        for phase in ('pending', 'before_maintenance', 'after_maintenance'):
            with self.subTest(phase=phase):
                self.configure_root(self.base / phase)
                proc = self.start(phase)
                before = self.message(proc)
                self.assertEqual(before['phase'], phase)
                self.assertEqual(json.loads(self.pending.read_text(encoding='utf-8'))['pending'], [[ACCOUNT, CHAT, 0]])
                self.kill(proc)
                recovered = self.recover()
                self.assert_facts(recovered)
                self.assertGreater(recovered['counts']['memory_reviews'], 0)
                if phase == 'after_maintenance':
                    self.assertEqual(recovered['counts'], before['counts'])
                # Another process lifetime must not replay settled work.
                self.assertEqual(self.recover()['counts'], recovered['counts'])

    def test_sigkill_around_pending_snapshot_replace(self):
        for phase, chats in (('before_replace', [CHAT]),
                             ('after_replace', [CHAT, OTHER_CHAT])):
            with self.subTest(phase=phase):
                self.configure_root(self.base / phase)
                proc = self.start(phase)
                self.assertEqual(self.message(proc)['phase'], phase)
                self.kill(proc)
                self.assertEqual([row[1] for row in json.loads(self.pending.read_text(encoding='utf-8'))['pending']], chats)
                self.assert_facts(self.recover())

    def test_service_owner_lock_rejects_live_peer_and_recovers_after_sigkill(self):
        owner = self.start('hold')
        self.assertEqual(self.message(owner)['phase'], 'owned')
        peer = self.finish(self.start('probe'))
        self.assertTrue(peer['blocked'])
        self.assertIn('memory service state directory is already in use by another process', peer['reason'])
        self.kill(owner)
        self.assertFalse(self.finish(self.start('probe'))['blocked'])
        # Normal shutdown must also release the same persistent lock file.
        self.assertFalse(self.finish(self.start('probe'))['blocked'])

    def test_slow_shutdown_retains_ownership_until_worker_settles(self):
        owner = self.start('slow_shutdown')
        self.assertTrue(self.message(owner)['stopping'])
        self.assertTrue(self.finish(self.start('probe'))['blocked'])
        owner.stdin.write('\n')
        owner.stdin.flush()
        self.assertTrue(self.finish(owner)['closed'])
        self.assertFalse(self.finish(self.start('probe'))['blocked'])

    def test_failed_constructor_releases_service_ownership(self):
        # An invalid local config fails after ownership was acquired.
        config = self.root / 'config' / 'wechatagent.json'
        config.write_text('{broken', encoding='utf-8')
        with self.assertRaises(ValueError):
            MemoryApplication(self.root)
        config.write_text(json.dumps({'memory': MEMORY}), encoding='utf-8')
        self.assertFalse(self.finish(self.start('probe'))['blocked'])


class ServiceOwnershipDefaultsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def root(self, name, **settings):
        root = self.base / name
        (root / 'config').mkdir(parents=True)
        (root / 'config' / 'wechatagent.json').write_text(json.dumps({
            'memory': {'enabled': True, 'embedding': {'backend': 'lexical'}, **settings}}), encoding='utf-8')
        return root

    def application(self, root, state):
        # These ownership/configuration checks need no background work or models.
        with patch.object(MemoryPipeline, '_start_worker_locked'):
            app = MemoryApplication(root, state_dir=state)
        self.addCleanup(app.close)
        self.assertIsNotNone(app.store)
        return app

    def test_ownership_is_per_resolved_state_directory(self):
        state = self.base / 'shared-state'
        app = self.application(self.root('first'), state)
        second_root = self.root('second')
        with self.assertRaisesRegex(RuntimeError, 'memory service state directory is already in use'):
            MemoryApplication(second_root, state_dir=state / '..' / state.name)
        # A separate state directory can have an independent service owner.
        self.application(second_root, self.base / 'other-state')
        app.close()
        self.application(second_root, state)

    def test_service_does_not_enable_cognition_when_settings_are_absent_or_disabled(self):
        for name, settings in (('absent', {}), ('disabled', {
                'inertia': {'enabled': False}, 'gestalt': {'enabled': False}})):
            with self.subTest(settings=name):
                app = self.application(self.root(name, **settings), self.base / (name + '-state'))
                self.assertIsNone(app.store.inertia)
                self.assertIsNone(app.store.gestalt)
                scope = {'accountScope': ACCOUNT, 'chatKey': CHAT}
                self.assertFalse(app.store.record_inertia(scope)['enabled'])
                self.assertFalse(app.store.gestalt_complete(scope)['enabled'])


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--worker':
        _worker(sys.argv[2], sys.argv[3])
    else:
        unittest.main()
