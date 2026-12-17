"""Coalesced local vector repair. No scope gate or DB lock around inference."""
import threading


class EmbeddingIndexer:
    def __init__(self, runtime):
        self.runtime = runtime
        self.condition = threading.Condition()
        self.tasks = {}
        self.running = False
        self.stopped = False
        self.error = None
        self.updated = 0
        self.thread = threading.Thread(target=self._run, name='memory-vector-index', daemon=True)
        self.thread.start()

    def submit(self, body, batch_size):
        key = (body.get('perspective', 'self'), tuple(sorted(body.get('subjectIds', []))))
        with self.condition:
            if self.stopped:
                return False
            if key not in self.tasks and len(self.tasks) >= 32:
                return False
            self.tasks[key] = (dict(body), min(batch_size, 8))
            self.condition.notify()
            return True

    def _run(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.tasks or self.stopped)
                if self.stopped:
                    self.condition.notify_all()
                    return
                key = next(iter(self.tasks))
                body, batch = self.tasks.pop(key)
                self.running = True
            try:
                # Bounded per wake; another recall can enqueue the remainder.
                for _ in range(64):
                    if self.stopped or not self.runtime.policy['enabled'] or not self.runtime.store.embedder:
                        break
                    result = self.runtime.store.reindex_embeddings(body, limit=batch)
                    self.updated += result['updated']
                    if not result.get('remaining') or not result['updated']:
                        break
                self.error = None
            except Exception as error:
                self.error = type(error).__name__  # no text, paths or provider details
            finally:
                with self.condition:
                    self.running = False
                    self.condition.notify_all()

    def wait_idle(self, timeout=15):
        with self.condition:
            return self.condition.wait_for(lambda: not self.tasks and not self.running, timeout)

    def close(self, timeout=130):
        with self.condition:
            self.stopped = True
            self.tasks.clear()
            self.condition.notify_all()
        self.thread.join(timeout)
        if self.thread.is_alive():
            raise RuntimeError('vector indexer still stopping; retain store ownership')
