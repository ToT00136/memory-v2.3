"""One request through a fresh RAM store for the Node extraction/arbitration seam."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.memory.MemoryStore import MemoryStore


body = json.loads(sys.argv[1])
store = MemoryStore(':memory:', now=lambda: 1800000000000)
try:
    result = store.remember(body)
    rows = [dict(row) for row in store._db.execute('SELECT content,slot,active FROM memories')]
    print(json.dumps({'result': result, 'rows': rows}, ensure_ascii=False))
finally:
    store.close()
