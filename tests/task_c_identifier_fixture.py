"""Stdio-only Task C adapter using the real in-memory Store and WriteJournal."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.memory.MemoryStore import MemoryStore
from core.memory.WriteJournal import WriteJournal


def main():
    store = MemoryStore(':memory:', now=lambda: 1800000000000)
    journal = WriteJournal(store)
    scope = {}
    try:
        for line in sys.stdin:
            try:
                command = json.loads(line)
                route, body = command['route'], command.get('body', {})
                if route == '/fixture/scope':
                    scope = body
                    result = {'ok': True}
                elif route == '/fixture/rows':
                    result = {
                        'sources': [dict(row) for row in store._db.execute(
                            'SELECT account,chat,subject_id,source_id,typeof(source_id) AS source_type FROM sources')],
                        'records': [dict(row) for row in store._db.execute(
                            'SELECT chat,source_id,text,original_text FROM source_records')],
                        'jobs': [dict(row) for row in store._db.execute(
                            'SELECT chat,request_id,typeof(request_id) AS request_type,status,payload FROM memory_write_jobs')],
                    }
                elif route == '/writes/recover':
                    result = journal.claim({**scope, **body, 'leaseMs': 120000})
                    result['items'] = [{**job, 'chatKey': scope['chatKey']} for job in result['items']]
                    result['statuses'] = [journal.status({**scope, **watch})
                                          for watch in body.get('watchJobs', [])]
                elif route.startswith('/writes/'):
                    result = getattr(journal, route.rsplit('/', 1)[1])(body)
                elif route == '/v1/source-status':
                    result = store.source_status(body)
                elif route == '/v1/revoke-source':
                    result = store.revoke_source(body)
                else:
                    method = {'/remember': store.remember, '/recall': store.recall,
                              '/working-set': store.working_set, '/evidence': store.evidence}[route]
                    result = method(body)
                print(json.dumps(result, ensure_ascii=False), flush=True)
            except Exception as exc:
                print(json.dumps({'fixtureError': type(exc).__name__ + ': ' + str(exc)}), flush=True)
    finally:
        store.close()


if __name__ == '__main__':
    main()
