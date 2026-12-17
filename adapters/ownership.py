"""One durable owner for both legacy and v2 ingress; never dual-write.

Every participating host must use this dispatcher. A transaction is held through
the operation so a cutover cannot race a write in another process. A crash after
the data commit still requires the backend's normal idempotency receipt on retry.
"""
import contextlib
import sqlite3
import threading


class Ownership:
    def __init__(self, path):
        self.db = sqlite3.connect(str(path), check_same_thread=False, timeout=15)
        self.lock = threading.RLock()
        self.db.execute('CREATE TABLE IF NOT EXISTS owners(binding TEXT PRIMARY KEY, owner TEXT, revision INTEGER)')
        self.db.commit()

    def register(self, binding):
        with self.lock, self.db:
            self.db.execute("INSERT OR IGNORE INTO owners VALUES(?,'legacy',0)", (binding,))

    def current(self, binding):
        with self.lock:
            row = self.db.execute('SELECT owner,revision FROM owners WHERE binding=?', (binding,)).fetchone()
        if row is None:
            raise ValueError('unregistered binding')
        return {'owner': row[0], 'revision': row[1]}

    def handoff(self, binding, owner, *, expected_revision):
        if owner not in ('legacy', 'v2', 'frozen'):
            raise ValueError('invalid owner')
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            current = self.current(binding)
            if current['revision'] != expected_revision:
                raise ValueError('ownership revision conflict')
            if current['owner'] != 'frozen' and owner != 'frozen':
                raise ValueError('freeze both ingress paths before handoff')
            self.db.execute('UPDATE owners SET owner=?,revision=revision+1 WHERE binding=?', (owner, binding))
        return self.current(binding)

    @contextlib.contextmanager
    def lease(self, binding):
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            owner = self.current(binding)['owner']
            if owner == 'frozen':
                raise RuntimeError('memory ingress is frozen')
            yield owner

    def dispatch(self, binding, operation, request, *, legacy, v2):
        with self.lease(binding) as owner:
            return (v2 if owner == 'v2' else legacy)(operation, request)

    def close(self):
        self.db.close()
