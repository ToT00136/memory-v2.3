"""Six explicit SDK actions using synthetic content only.

Run from the repository root with ``python3 -m examples.host_memory`` after
starting memory_service with examples/memory.example.json. No model is called.
The host supplies its credential through MEMORY_HOST_TOKEN.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import uuid

from memory_sdk import MemoryClient


def run_demo(client, scope, subject='project:demo'):
    """Create and then remove this invocation's synthetic memory and source."""
    run_id = uuid.uuid4().hex
    source_id = 'synthetic-example:' + run_id
    content = '合成示例项目 ' + run_id[:8] + ' 使用本地记忆检索。'
    context = {'scope': scope, 'subjectIds': [subject]}
    generation = client.capabilities(scope)['memoryGeneration']
    saved = client.remember({'scope': scope, 'expectedGeneration': generation,
        'idempotencyKey': 'example-remember:' + run_id,
        'items': [{'clientItemId': run_id, 'subjectId': subject, 'kind': 'decision',
                   'content': content, 'slot': 'synthetic-example-' + run_id,
                   'sourceRefs': [{'subjectId': subject, 'sourceId': source_id}]}],
        'sourceRecords': [{'subjectId': subject, 'sourceId': source_id, 'kind': 'synthetic_example',
                           'content': content, 'observedAt': datetime.now(timezone.utc).isoformat()}]})
    generation = saved['memoryGeneration']
    recalled = client.recall({**context, 'query': content, 'expectedGeneration': generation})
    working = client.working_set({**context, 'expectedGeneration': generation, 'needKey': 'synthetic-example',
        'selectors': [{'subjectId': subject, 'kind': 'decision', 'slot': 'synthetic-example-' + run_id}]})
    evidence = client.evidence({**context, 'expectedGeneration': generation, 'memoryIds': saved['data']['memoryIds'],
                               'includeOriginal': False})
    forgotten = client.forget({'scope': scope, 'expectedGeneration': generation,
        'idempotencyKey': 'example-forget:' + run_id, 'selector': {'memoryIds': saved['data']['memoryIds']}})
    revoked = client.revoke({'scope': scope, 'expectedGeneration': forgotten['memoryGeneration'],
        'idempotencyKey': 'example-revoke:' + run_id,
        'sourceRefs': [{'subjectId': subject, 'sourceId': source_id}]})
    return {'remember': len(saved['data']['memoryIds']), 'recall': len(recalled['data']['items']),
            'workingSet': len(working['data']['items']), 'evidence': len(evidence['data']['items']),
            'forget': forgotten['data']['forgottenCount'], 'revoke': revoked['data']['revokedCount'],
            'memoryGeneration': revoked['memoryGeneration']}


def main():
    parser = argparse.ArgumentParser(description='Explicit six-operation synthetic Memory SDK example')
    parser.add_argument('--url', default='http://127.0.0.1:5032')
    parser.add_argument('--tenant', default='local')
    parser.add_argument('--workspace', default='demo')
    parser.add_argument('--namespace', default='notes')
    parser.add_argument('--subject', default='project:demo')
    args = parser.parse_args()
    if not os.environ.get('MEMORY_HOST_TOKEN'):
        parser.error('MEMORY_HOST_TOKEN is required')
    client = MemoryClient(args.url, lambda: os.environ['MEMORY_HOST_TOKEN'])
    result = run_demo(client, {'tenantId': args.tenant, 'workspaceId': args.workspace, 'namespace': args.namespace}, args.subject)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
