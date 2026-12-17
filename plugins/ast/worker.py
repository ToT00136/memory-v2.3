"""Opt-in bounded indexing queue and polling watcher. No threads at import time."""
import copy
import json
import queue
import threading
import uuid

from memory_service.security import APIError, canonical, digest


class IndexWorker:
    def __init__(self, plugin, *, max_pending=8):
        if type(max_pending) is not int or not 1 <= max_pending <= 128:
            raise ValueError('invalid worker queue budget')
        self.plugin, self.queue = plugin, queue.Queue(max_pending)
        self.stopped, self.lock = threading.Event(), threading.RLock()
        self.callbacks = {}
        # Pending in-process authority cannot survive restart. Do not replay
        # serialized credentials or silently publish jobs under a new principal.
        with plugin.lock, plugin.db:
            for row in plugin.db.execute('SELECT id,payload FROM jobs').fetchall():
                payload = json.loads(row['payload'])
                if payload.get('status') in ('queued', 'running'):
                    payload.update(status='interrupted', error='worker_restarted')
                    plugin.db.execute('UPDATE jobs SET payload=? WHERE id=?', (canonical(payload), row['id']))
        self.thread = threading.Thread(target=self._run, name='memory-ast-index', daemon=True)
        self.thread.start()

    def submit(self, body, principal=None, *, execute=None):
        body, principal = copy.deepcopy(body), copy.deepcopy(principal)
        with self.lock, self.plugin.lock:
            if self.stopped.is_set():
                raise APIError(503, 'worker_stopped')
            scope, repo, _ = self.plugin._context(body, principal, 'ast:index',
                {'snapshotId', 'revision', 'mode', 'changedFiles', 'expectedIndexGeneration', 'idempotencyKey'},
                ('expectedIndexGeneration', 'idempotencyKey'))
            previous = self.plugin._receipt(scope, repo, principal, 'enqueue', body)
            if previous:
                return previous
            if self.queue.full():
                raise APIError(429, 'index_queue_full')
            job_id = 'ast_job_' + uuid.uuid4().hex
            result = {'jobId': job_id, 'status': 'queued'}
            with self.plugin.db:
                self.plugin.db.execute('INSERT INTO jobs VALUES(?,?,?,?,?)',
                    (job_id, scope, repo, self.plugin._principal(principal), canonical(result)))
                self.plugin._save_receipt(scope, repo, principal, 'enqueue', body, result)
            self.callbacks[job_id] = execute or (lambda: self.plugin.index(body, principal))
            self.queue.put_nowait(job_id)
            return result

    def _status(self, job_id, status, **extra):
        with self.plugin.lock, self.plugin.db:
            self.plugin.db.execute('UPDATE jobs SET payload=? WHERE id=?',
                (canonical({'jobId': job_id, 'status': status, **extra}), job_id))

    def _run(self):
        while not self.stopped.is_set() or not self.queue.empty():
            try:
                job_id = self.queue.get(timeout=.05)
            except queue.Empty:
                continue
            try:
                callback = self.callbacks.pop(job_id)
                if self.stopped.is_set():
                    self._status(job_id, 'cancelled')
                    continue
                self._status(job_id, 'running')
                result = callback()
                self._status(job_id, 'succeeded', result=result)
            except APIError as exc:
                self._status(job_id, 'failed', error=exc.code)
            except Exception:
                self._status(job_id, 'failed', error='index_failed')
            finally:
                self.queue.task_done()

    def close(self, timeout=130):
        self.stopped.set()
        self.thread.join(timeout)
        if self.thread.is_alive():
            raise RuntimeError('AST worker still stopping; retain plugin and scope ownership')


class RepositoryWatcher:
    """Host-owned polling watcher. Captures use the existing pinned-handle reader.

    The host can inject capture/submit callbacks to apply a live scope gate and
    credential recheck. Polling never evaluates source code or installs packages.
    """
    def __init__(self, plugin, worker, body, principal=None, *, interval=1.0, capture=None, submit=None):
        if not .05 <= interval <= 3600:
            raise ValueError('invalid watcher interval')
        self.plugin, self.worker, self.body, self.principal = plugin, worker, copy.deepcopy(body), copy.deepcopy(principal)
        self.interval, self.capture, self.submit = interval, capture, submit
        self.last, self.error, self.thread = None, None, None
        self.pending = None
        self.stopped = threading.Event()

    def poll(self):
        if self.pending:
            with self.plugin.lock:
                row = self.plugin.db.execute('SELECT payload FROM jobs WHERE id=?', (self.pending,)).fetchone()
                status = json.loads(row[0])['status'] if row else 'interrupted'
            if status in ('queued', 'running'):
                return None
            if status != 'succeeded':
                self.last = None
            self.pending = None
        if self.capture:
            signature, generation = self.capture()
        else:
            with self.plugin.lock:
                scope, repo, registration = self.plugin._context(self.body, self.principal, 'ast:index', set())
                files = self.plugin._freeze_files(scope, repo, registration)
                signature = digest([(p, m['rawBlobHash']) for p, _, m in files])
                generation = self.plugin.db.execute('SELECT COALESCE(MAX(generation),0) FROM generations WHERE scope=? AND repo=?',
                    (scope, repo)).fetchone()[0]
        if signature == self.last:
            return None
        body = {**self.body, 'expectedIndexGeneration': generation,
                'idempotencyKey': 'watch-' + digest([signature, generation])}
        result = self.submit(body) if self.submit else self.worker.submit(body, self.principal)
        self.last, self.error, self.pending = signature, None, result['jobId']
        return result

    def start(self):
        if self.thread is not None:
            raise RuntimeError('watcher already started')
        def run():
            while not self.stopped.is_set():
                try:
                    self.poll()
                except Exception as exc:
                    self.error = exc.code if isinstance(exc, APIError) else 'watch_failed'
                    self.last = None
                self.stopped.wait(self.interval)
        self.thread = threading.Thread(target=run, name='memory-ast-watch', daemon=True)
        self.thread.start()
        return self

    def close(self, timeout=130):
        self.stopped.set()
        if self.thread:
            self.thread.join(timeout)
            if self.thread.is_alive():
                raise RuntimeError('AST watcher still stopping')
