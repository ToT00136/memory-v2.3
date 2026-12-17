"""Throttled scope housekeeping; requests never execute a maintenance sweep."""
import threading


class ScopeMaintenance:
    def __init__(self, runtime, interval=5):
        self.runtime, self.interval = runtime, interval
        self.stop = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self._run, name='memory-housekeeping', daemon=True)
        self.thread.start()

    def run_once(self):
        runtime = self.runtime
        from core.memory.StoreFactory import embedding_signature
        policy = runtime.policy
        # All model filesystem I/O and possible initialization are outside BOTH locks.
        signature = embedding_signature(runtime.store_factory.resource_dir, policy)
        embedding = (runtime.store_factory.configure(None, policy)
                     if signature != runtime._embedding_signature else None)
        # A busy request wins. Never queue up behind its release/socket gate.
        if not runtime.gate.acquire(blocking=False):
            return False
        try:
            if not runtime.store._lock.acquire(blocking=False):
                return False
            try:
                if runtime.policy != policy:
                    return False  # stale preparation cannot replace a new policy
                runtime.prune_retention(limit=32)
                runtime.expire_candidates(limit=32)
                if embedding is not None:
                    _, runtime.embedding_status = runtime.store_factory.configure(runtime.store, policy, embedding=embedding)
                    runtime._embedding_signature = signature
            finally:
                runtime.store._lock.release()
        finally:
            runtime.gate.release()
        return True

    def _run(self):
        while not self.stop.wait(self.interval):
            try:
                self.run_once()
                self.error = None
            except Exception as error:
                self.error = type(error).__name__  # no source/config/provider text

    def close(self):
        self.stop.set()
        self.thread.join(130)
        if self.thread.is_alive():
            raise RuntimeError('housekeeping still stopping; retain scope ownership')
