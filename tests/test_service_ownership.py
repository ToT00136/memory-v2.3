"""Phase-1 service ownership: real subprocesses, temporary state, no sockets/models."""

from contextlib import ExitStack
import errno
import importlib
import json
import os
from pathlib import Path
import queue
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
from tests.process_barriers import kill_owned
service = importlib.import_module('services.MemoryService')
lock_module = importlib.import_module('core.memory.StoreFileLock')


def _worker(root, state, fault):
    """Run the real CLI startup with only its socket listener replaced."""
    class NoNetworkServer:
        def __init__(self, *args, **kwargs):
            (root / 'listener-created').touch()

        def serve_forever(self, **kwargs):
            print(json.dumps({'status': 'running', 'state': str(self.app.state),
                              'storeReady': self.app.store is not None}), flush=True)
            while True:
                command = sys.stdin.readline().strip()
                if command != 'refresh':
                    return
                config = root / 'config' / 'wechatagent.json'
                current = json.loads(config.read_text(encoding='utf-8'))
                current['memory']['halfLifeDays'] = 21
                config.write_text(json.dumps(current), encoding='utf-8')
                previous = self.app.store
                self.app._refresh_store()
                print(json.dumps({'status': 'refreshed',
                                  'replaced': self.app.store is not previous}), flush=True)

        def server_close(self):
            pass

    from core.memory.MemoryPipeline import MemoryPipeline
    original_pipeline_init = MemoryPipeline.__init__

    def track_pipeline(pipeline, *args, **kwargs):
        (root / 'pipeline-created').touch()
        original_pipeline_init(pipeline, *args, **kwargs)

    with ExitStack() as stack:
        stack.enter_context(patch.object(service, 'ThreadingHTTPServer', NoNetworkServer))
        stack.enter_context(patch.object(MemoryPipeline, '__init__', track_pipeline))
        if fault == 'journal':
            from core.memory.MemoryStore import MemoryStore
            original_close = MemoryStore.close

            def record_replacement_close(store):
                (root / 'replacement-closed').touch()
                return original_close(store)

            stack.enter_context(patch.object(MemoryStore, 'close', record_replacement_close))
        if fault == 'open':
            stack.enter_context(patch.object(lock_module.os, 'open',
                                             side_effect=PermissionError(errno.EACCES, 'synthetic denial')))
        elif fault == 'missing_backend':
            import builtins
            original_import = builtins.__import__
            backend = 'msvcrt' if os.name == 'nt' else 'fcntl'

            def unavailable(name, *args, **kwargs):
                if name == backend:
                    raise ImportError('synthetic missing lock backend')
                return original_import(name, *args, **kwargs)

            stack.enter_context(patch.object(builtins, '__import__', side_effect=unavailable))
        elif fault != 'none':
            if os.name == 'nt':
                import msvcrt
                backend, operation = msvcrt, 'locking'
                exclusive = lambda flags: flags == msvcrt.LK_NBLCK
            else:
                import fcntl
                backend, operation = fcntl, 'flock'
                exclusive = lambda flags: bool(flags & fcntl.LOCK_EX)
            original_lock = getattr(backend, operation)
            acquisitions = 0

            def fail_lock(fd, flags, *args):
                nonlocal acquisitions
                if exclusive(flags):
                    acquisitions += 1
                    failure_at = {'schema': 2, 'journal': 3}.get(fault, 1)
                    if acquisitions == failure_at:
                        if fault == 'unexpected':
                            raise RuntimeError('synthetic lock exception')
                        code = errno.ENOSYS if fault == 'unsupported' else errno.EIO
                        raise OSError(code, 'synthetic OS lock failure')
                return original_lock(fd, flags, *args)

            stack.enter_context(patch.object(backend, operation, side_effect=fail_lock))
        print(json.dumps({'status': 'ready'}), flush=True)
        if not sys.stdin.readline():
            raise RuntimeError('parent closed startup gate')
        sys.argv = ['MemoryService', '--root', str(root)]
        if state != '-':
            sys.argv += ['--state-dir', state]
        service.main()


class ServiceOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / 'service'
        config = self.root / 'config'
        config.mkdir(parents=True)
        (config / 'wechatagent.json').write_text(json.dumps({'memory': {
            'enabled': True, 'embedding': {'backend': 'lexical'},
            'organization': {'enabled': False}}}), encoding='utf-8')
        self.default_state = self.root / 'state' / 'memory'

    def start(self, state=None, fault='none'):
        proc = popen_utf8(
            [sys.executable, '-u', str(Path(__file__).resolve()), '--worker',
             str(self.root), str(state) if state is not None else '-', fault],
            cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True)
        proc.events = queue.Queue()

        def read_events():
            try:
                for line in proc.stdout:
                    proc.events.put(json.loads(line))
            finally:
                proc.events.put(None)

        reader = threading.Thread(target=read_events, daemon=True)
        reader.start()

        def cleanup():
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)
            reader.join(timeout=10)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                stream.close()

        self.addCleanup(cleanup)
        self.assertEqual(self.event(proc), {'status': 'ready'})
        return proc

    def event(self, proc):
        try:
            return proc.events.get(timeout=15)
        except queue.Empty:
            self.fail('subprocess did not reach startup/lifetime barrier')

    def send(self, proc, command='start'):
        proc.stdin.write(command + '\n')
        proc.stdin.flush()

    def running(self, proc):
        self.send(proc)
        event = self.event(proc)
        self.assertIsNotNone(event, 'service exited before acquiring ownership')
        self.assertEqual(event['status'], 'running')
        self.assertTrue(event['storeReady'])
        self.assertIsNone(proc.poll())
        return event

    def stopped(self, proc):
        self.send(proc, 'stop')
        proc.wait(timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr.read())
        self.assertIsNone(self.event(proc))

    def refused(self, proc, *, eof_seen=False):
        if not eof_seen:
            self.assertIsNone(self.event(proc))
        proc.wait(timeout=15)
        self.assertNotEqual(proc.returncode, 0)
        error = proc.stderr.read()
        self.assertIn('MemoryService startup refused:', error)
        return error

    def test_concurrent_start_exactly_one_owner_and_clear_nonzero_loser(self):
        first, second = self.start(), self.start()
        self.send(first)
        self.send(second)
        events = [self.event(first), self.event(second)]
        winners = [p for p, event in zip((first, second), events)
                   if event is not None and event.get('status') == 'running']
        self.assertEqual(len(winners), 1, events)
        winner = winners[0]
        self.assertTrue(next(event for event in events if event is not None)['storeReady'])
        loser = second if winner is first else first
        error = self.refused(loser, eof_seen=True)
        self.assertIn('already in use', error)
        self.assertIn(str(self.default_state), error)
        self.assertIsNone(winner.poll())
        self.stopped(winner)
        self.assertTrue((self.default_state / '.memory-service.lock').exists())
        # The persistent file must be reusable after orderly service shutdown.
        replacement = self.start()
        self.running(replacement)
        self.stopped(replacement)

    def test_sigkill_releases_kernel_ownership_without_lock_file_cleanup(self):
        owner = self.start()
        self.running(owner)
        lock = self.default_state / '.memory-service.lock'
        before = lock.stat().st_ino
        kill_owned(owner)
        self.assertNotEqual(owner.returncode, 0)
        self.assertEqual(lock.stat().st_ino, before)
        replacement = self.start()
        self.running(replacement)
        self.assertEqual(lock.stat().st_ino, before)
        self.stopped(replacement)

    def test_different_state_directories_share_root_and_run_independently(self):
        first_state, second_state = self.base / 'state-a', self.base / 'state-b'
        first, second = self.start(first_state), self.start(second_state)
        self.assertEqual(self.running(first)['state'], str(first_state))
        self.assertEqual(self.running(second)['state'], str(second_state))
        for state in (first_state, second_state):
            self.assertTrue((state / 'memory.sqlite3').exists())
            self.assertTrue((state / '.memory-service.lock').exists())
        self.stopped(first)
        self.assertIsNone(second.poll())
        competing = self.start(second_state)
        self.send(competing)
        self.assertIn('already in use', self.refused(competing))
        self.stopped(second)

    def test_existing_lock_contents_never_decide_ownership(self):
        self.default_state.mkdir(parents=True)
        lock = self.default_state / '.memory-service.lock'
        # Even a live PID in informational/stale bytes cannot deny an OS lock.
        contents = json.dumps({'pid': os.getpid(), 'status': 'owned'})
        lock.write_text(contents, encoding='utf-8')
        proc = self.start()
        self.running(proc)
        competing = self.start()
        self.send(competing)
        self.assertIn('already in use', self.refused(competing))
        self.stopped(proc)
        self.assertEqual(lock.read_text(encoding='utf-8'), contents)

    def test_service_lock_survives_store_replacement_until_service_closes(self):
        owner = self.start()
        self.running(owner)
        self.send(owner, 'refresh')
        self.assertEqual(self.event(owner), {'status': 'refreshed', 'replaced': True})
        competing = self.start()
        self.send(competing)
        self.assertIn('already in use', self.refused(competing))
        self.stopped(owner)

    def test_lock_unavailable_or_erroring_refuses_before_initialization_or_listener(self):
        for fault in ('open', 'missing_backend', 'unsupported', 'io', 'unexpected'):
            with self.subTest(fault=fault):
                state = self.base / fault
                proc = self.start(state, fault)
                self.send(proc)
                error = self.refused(proc)
                self.assertIn('exclusive state-directory lock unavailable', error)
                self.assertFalse((state / 'memory-token.txt').exists())
                self.assertFalse((state / 'memory.sqlite3').exists())
                self.assertFalse((state / 'idle-tidy.json').exists())
                self.assertFalse((self.root / 'listener-created').exists())
                self.assertFalse((self.root / 'pipeline-created').exists())

    @unittest.skipUnless(os.name == 'posix', 'schema directory lock uses flock on POSIX')
    def test_schema_lock_error_refuses_startup_before_pipeline_and_listener(self):
        self.initialization_lock_failure('schema')

    @unittest.skipUnless(os.name == 'posix', 'journal directory lock uses flock on POSIX')
    def test_journal_lock_error_closes_replacement_store_and_allows_clean_retry(self):
        self.initialization_lock_failure('journal')

    def initialization_lock_failure(self, fault):
        proc = self.start(fault=fault)
        self.send(proc)
        self.refused(proc)
        self.assertFalse((self.root / 'listener-created').exists())
        self.assertFalse((self.root / 'pipeline-created').exists())
        if fault == 'journal':
            self.assertTrue((self.root / 'replacement-closed').exists())
        # Partial initialization must release the lifetime lock for a clean retry.
        replacement = self.start()
        self.running(replacement)
        self.stopped(replacement)

    def test_arbitrary_ownership_exception_never_reaches_initialization(self):
        with patch.object(service, 'StoreFileLock', side_effect=ValueError('synthetic lock error')), \
                patch.object(service.MemoryApplication, '_initialize') as initialize:
            with self.assertRaisesRegex(RuntimeError, 'MemoryService startup refused:.*lock unavailable'):
                service.MemoryApplication(self.root)
        initialize.assert_not_called()

    def test_listener_construction_and_cleanup_errors_release_service_ownership(self):
        for phase in ('bind', 'close'):
            with self.subTest(phase=phase):
                with patch.object(sys, 'argv', ['MemoryService', '--root', str(self.root)]), \
                        patch.object(service, 'ThreadingHTTPServer') as server:
                    if phase == 'bind':
                        server.side_effect = OSError('synthetic listener failure')
                    else:
                        server.return_value.server_close.side_effect = OSError('synthetic listener failure')
                    with self.assertRaisesRegex(OSError, 'synthetic listener failure'):
                        service.main()
                replacement = self.start()
                self.running(replacement)
                self.stopped(replacement)

    def test_unlock_exception_is_reported_and_descriptor_is_still_closed(self):
        path = self.base / 'release.lock'
        lock = lock_module.StoreFileLock(path, timeout=0)
        self.addCleanup(lock.close)
        fd = lock._fd
        backend = importlib.import_module('msvcrt' if os.name == 'nt' else 'fcntl')
        operation = 'locking' if os.name == 'nt' else 'flock'
        with patch.object(backend, operation, side_effect=OSError(errno.EIO, 'synthetic unlock failure')):
            with self.assertRaisesRegex(lock_module.StoreFileLockError, 'lock release failed'):
                lock.close()
        with self.assertRaises(OSError) as raised:
            os.fstat(fd)
        self.assertEqual(raised.exception.errno, errno.EBADF)
        self.assertTrue(path.exists())
        # Descriptor closure releases even when explicit unlock itself errored.
        with lock_module.StoreFileLock(path, timeout=0):
            pass


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--worker':
        _worker(Path(sys.argv[2]), sys.argv[3], sys.argv[4])
    else:
        unittest.main()
