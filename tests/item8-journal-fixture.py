"""Offline stdio adapter: real journal/store, synthetic clock, no HTTP or models."""
import json
import sys
import tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.memory.MemoryStore import MemoryStore
from core.memory.WriteJournal import WriteJournal

with tempfile.TemporaryDirectory(prefix='item8-', dir=Path(__file__).resolve().parents[1]) as root:
    clock = [1800000000000]
    store = MemoryStore(str(Path(root) / 'memory.db'), now=lambda: clock[0])
    store.write_journal = WriteJournal(store)
    try:
        for line in sys.stdin:
            try:
                command = json.loads(line)
                route, body = command['route'], command.get('body', {})
                if route == 'advance':
                    clock[0] += 120001
                    result = {'ok': True}
                elif route == '/writes/recover':
                    result = store.write_journal.claim({**body, 'chatKey': 'wechat:private:12345', 'leaseMs': 120000})
                    result['items'] = [{**j, 'chatKey': 'wechat:private:12345'} for j in result['items']]
                elif route.startswith('/writes/'):
                    result = getattr(store.write_journal, route.rsplit('/', 1)[1])(body)
                elif route == '/working-set':
                    result = store.working_set(body)
                else:
                    raise ValueError('unexpected route ' + route)
                print(json.dumps(result), flush=True)
            except Exception as exc:
                print(json.dumps({'fixtureError': str(exc)}), flush=True)
    finally:
        store.close()
