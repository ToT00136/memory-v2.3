"""Pipe-only cognitive answer fixture: authenticated Handler and RAM SQLite.

All inputs are synthetic. No listening sockets, configuration files, credentials,
models, database files, or service processes are used.
"""
import hashlib
import json
import sys
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.memory.MemoryPipeline import MemoryPipeline
from core.memory.MemoryStore import MemoryStore
from services.MemoryService import ApiError, Handler

A, S, C = 'a' * 64, 'b' * 64, 'wechat:private:600006'
NOW = 1761609600000


class Fixture:
    def __init__(self, inertia=True, gestalt=True):
        self.memory = {'enabled': True, 'inertia': {'enabled': inertia},
                       'gestalt': {'enabled': gestalt}, 'growth': {'enabled': False},
                       'organization': {'enabled': False}, 'reranker': {'enabled': False},
                       'retrieval': {'enabled': True, 'candidateLimit': 12,
                                     'implicitLimit': 5, 'explicitLimit': 5,
                                     'evidenceLimit': 0, 'evidenceChars': 0}}
        self.store = MemoryStore(':memory:', now=lambda: NOW,
                                 inertia=self.memory['inertia'], gestalt=self.memory['gestalt'])
        self.pipeline = MemoryPipeline(None)
        self.records = {}

    def body(self, **extra):
        return {'accountScope': A, 'chatKey': C, **extra}

    def generation(self):
        return self.store.stats(self.body())['generation']

    def dispatch(self, route, body, token='synthetic-cognitive-test-token'):
        @contextmanager
        def lease():
            yield self.store

        def policy(account, chat, **_):
            if (account, chat) != (A, C):
                raise ApiError(403, 'scope_denied')
            return {}, self.memory

        app = SimpleNamespace(token='synthetic-cognitive-test-token', policy=policy,
                              store_lease=lease, _refresh_store=lambda: None,
                              pipeline=self.pipeline, record_v4_request=lambda *a, **kw: None)
        handler = Handler.__new__(Handler)
        handler.server = SimpleNamespace(app=app)
        handler.command, handler.path = 'POST', route
        raw = json.dumps(body, ensure_ascii=False).encode()
        handler.headers = {'Authorization': 'Bearer ' + token, 'Content-Length': str(len(raw))}
        handler.rfile, handler.wfile = BytesIO(raw), BytesIO()
        statuses = []
        handler.send_response = statuses.append
        handler.send_header = lambda *a: None
        handler.end_headers = lambda: None
        handler.dispatch_request()
        return {'status': statuses[-1], 'body': json.loads(handler.wfile.getvalue())}

    def seed(self, cmd):
        label = cmd['label']
        source = hashlib.sha256(('cognitive-answer-source:' + label).encode()).hexdigest()
        content = cmd.get('content', '我去爬山了')
        item = {'subjectId': S, 'subject': 'fixture', 'kind': 'event', 'content': content,
                'claimText': content, 'sourceIds': [source], 'confidence': .9,
                'importance': cmd.get('importance', .9)}
        for name in ('slot', 'supersedes'):
            if name in cmd:
                item[name] = cmd[name]
        response = self.dispatch('/remember', self.body(
            requestId='seed-' + label, expectedGeneration=self.generation(), items=[item],
            sourceRecords=[{'subjectId': S, 'sourceId': source, 'text': content,
                            'role': cmd.get('role', 'user'), 'observedAt': NOW,
                            'truncated': False, 'originalLength': len(content)}]))
        if response['status'] != 200 or not response['body'].get('memoryIds'):
            raise AssertionError(response)
        record = {'id': response['body']['memoryIds'][0], 'sourceId': source,
                  'content': content, 'generation': response['body']['generation']}
        self.records[label] = record
        return record

    def close(self):
        self.pipeline.close()
        self.store.close()


def main():
    fixture = None
    for line in sys.stdin:
        try:
            cmd = json.loads(line)
            op = cmd['op']
            if op == 'init':
                if fixture:
                    fixture.close()
                fixture = Fixture(cmd.get('inertia', True), cmd.get('gestalt', True))
                result = {'ok': True}
            elif op == 'seed':
                result = fixture.seed(cmd)
            elif op == 'http':
                result = fixture.dispatch(cmd['route'], cmd['body'],
                                          cmd.get('token', 'synthetic-cognitive-test-token'))
            elif op == 'role':
                record = fixture.records[cmd['label']]
                fixture.store._db.execute('UPDATE source_records SET role=? WHERE source_id=?',
                                          (cmd['role'], record['sourceId']))
                fixture.store._db.commit()
                result = {'ok': True, 'generation': fixture.generation()}
            elif op == 'counts':
                result = {table: fixture.store._db.execute('SELECT count(*) FROM ' + table).fetchone()[0]
                          for table in ('memories', 'sources', 'source_records')}
                result['generation'] = fixture.generation()
                result['canonical'] = [dict(row) for row in fixture.store._db.execute(
                    'SELECT id,kind,content,slot,confidence,importance FROM memories ORDER BY id')]
            elif op == 'stop':
                print(json.dumps({'ok': True}), flush=True)
                break
            else:
                raise ValueError('unknown synthetic operation')
            print(json.dumps(result, ensure_ascii=False, separators=(',', ':')), flush=True)
        except Exception as error:
            print(json.dumps({'fixtureError': type(error).__name__, 'detail': str(error)}), flush=True)
    if fixture:
        fixture.close()


if __name__ == '__main__':
    main()
