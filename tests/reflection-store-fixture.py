"""Socket-free stdio transport over the real Handler, Pipeline and RAM Store."""
import json
import logging
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.memory.MemoryStore import MemoryStore
from core.memory.MemoryPipeline import MemoryPipeline
from services.MemoryService import Handler


class FakeReflectionBackend:
    def __init__(self):
        self.calls = 0

    def generate(self, request):
        self.calls += 1
        return {'content': 'Before reusing these memories, possibly check their current source roles.',
                'memoryIds': [m['memoryId'] for m in request['memories']],
                'sourceIds': sorted({s for m in request['memories'] for s in m['sourceIds']}),
                'uncertainty': 'model_inference_unverified',
                'usage': {'inputTokens': 80, 'outputTokens': 20, 'cost': '0.01'}}


with patch('socket.socket', side_effect=AssertionError('reflection fixture must not open sockets')):
    store = MemoryStore(':memory:', now=lambda: 1800000000000)
    app = SimpleNamespace(logger=logging.getLogger(__name__))
    pipeline = MemoryPipeline(app)
    app.pipeline = pipeline
    app.store_lease = lambda: nullcontext(store)
    app._refresh_store = lambda: None
    app.policy = lambda *args, **kwargs: ({}, {'organization': {'enabled': False}, 'reranker': {'enabled': False}})
    try:
        for line in sys.stdin:
            try:
                command = json.loads(line)
                route, body = command['route'], command.get('body', {})
                if route == '/fixture/use-fake-model':
                    store.reflection_config = body
                    store.reflection_backend = FakeReflectionBackend()
                    result = {'ok': True}
                elif route == '/fixture/inspect':
                    result = {'factCount': store._db.execute('SELECT count(*) FROM memories').fetchone()[0],
                              'sourceRecordCount': store._db.execute('SELECT count(*) FROM source_records').fetchone()[0],
                              'backendCalls': getattr(store.reflection_backend, 'calls', 0),
                              'reflectionStatuses': [row[0] for row in store._db.execute('SELECT status FROM memory_reflections ORDER BY created_at,id')]}
                else:
                    handler = Handler.__new__(Handler)
                    handler.server = SimpleNamespace(app=app)
                    handler.path, handler.command = route, 'POST'
                    handler.authorize = lambda: None
                    handler.body = lambda: body
                    sent = []
                    handler.send_json = lambda status, response: sent.append((status, response))
                    handler.dispatch_request()
                    if len(sent) != 1:
                        raise AssertionError('expected exactly one handler response')
                    status, result = sent[0]
                    if status != 200:
                        raise AssertionError('handler status ' + str(status) + ': ' + json.dumps(result))
                print(json.dumps(result), flush=True)
            except Exception as exc:
                print(json.dumps({'fixtureError': str(exc)}), flush=True)
    finally:
        pipeline.close()
        store.close()
