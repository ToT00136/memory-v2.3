"""Registered WeChat/QQ/DSH ingress without importing or starting those hosts.

Both legacy and v2 callers use the same Ownership lease and backend. No failure
falls back to a second writer. Install this boundary on every participating host
before freezing/cutting over; unadapted direct database writers are not fenced.
"""
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone

from memory_service.security import digest, scope_key

METHODS = {'remember': 'remember', 'recall': 'recall', 'forget': 'forget', 'revoke-source': 'revoke',
           'working-set': 'working_set', 'evidence': 'evidence', 'source-status': 'source_status'}


@dataclass(frozen=True)
class HostBinding:
    host: str
    account: str
    chat: str
    scope: dict
    subjects: dict

    def __post_init__(self):
        if self.host not in ('wechat', 'qq', 'dsh') or not self.account or not self.chat:
            raise ValueError('invalid host binding')
        scope_key(self.scope)
        if not self.subjects or len(set(self.subjects.values())) != len(self.subjects):
            raise ValueError('one-to-one subject binding required')

    @property
    def key(self): return digest([self.account, self.chat, self.scope])


class HostMemoryAdapter:
    def __init__(self, binding, legacy, *, client=None, ownership=None, enabled=False):
        if type(enabled) is not bool or not callable(legacy):
            raise ValueError('invalid host configuration')
        if enabled and (client is None or ownership is None):
            raise ValueError('v2 requires an explicit client and shared ownership registry')
        self.binding, self.legacy, self.client = deepcopy(binding), legacy, client
        self.ownership, self.enabled = ownership, enabled
        if ownership:
            ownership.register(binding.key)

    def _subject(self, subject, reverse=False):
        mapping = {v: k for k, v in self.binding.subjects.items()} if reverse else self.binding.subjects
        if subject not in mapping:
            raise PermissionError('subject not bound to host')
        return mapping[subject]

    def to_v2(self, operation, body):
        if body.get('accountScope') != self.binding.account or body.get('chatKey') != self.binding.chat:
            raise PermissionError('account/chat binding mismatch')
        result = {'scope': self.binding.scope, 'perspective': body.get('perspective', 'self')}
        for key in ('expectedGeneration', 'query', 'limit', 'maxChars', 'includeOriginal', 'needKey', 'memoryIds', 'evidenceIds'):
            if key in body:
                result[key] = deepcopy(body[key])
        if operation in ('remember', 'forget', 'revoke-source'):
            result['idempotencyKey'] = body.get('requestId') or 'legacy-' + digest([operation, body])
        if operation == 'remember':
            result['items'] = []
            for item in body['items']:
                subject = self._subject(item['subjectId'])
                result['items'].append({'subjectId': subject, 'kind': item['kind'], 'content': item['content'],
                    **{k: item[k] for k in ('slot', 'supersedes') if item.get(k)},
                    'sourceRefs': [{'subjectId': subject, 'sourceId': s} for s in item['sourceIds']]})
            result['sourceRecords'] = [{'subjectId': self._subject(r['subjectId']), 'sourceId': r['sourceId'],
                'kind': 'host_event', 'content': r['text'],
                'observedAt': datetime.fromtimestamp(r['observedAt'] / 1000, timezone.utc).isoformat()}
                for r in body.get('sourceRecords', [])]
        elif operation == 'forget':
            result['selector'] = {'memoryIds': [body['memoryId']]} if 'memoryId' in body else {'subjectIds': [self._subject(body['subjectId'])]}
        elif operation == 'revoke-source':
            result['sourceRefs'] = [{'subjectId': self._subject(body['subjectId']), 'sourceId': body['sourceId']}]
        elif operation == 'source-status':
            return {'scope': self.binding.scope, 'subjectId': self._subject(body['subjectId']), 'sourceIds': body['sourceIds']}
        else:
            result['subjectIds'] = [self._subject(s) for s in body.get('subjectIds', self.binding.subjects)]
            if operation == 'working-set':
                result.setdefault('needKey', 'legacy-host')
                result['selectors'] = [{**r, 'subjectId': self._subject(r['subjectId'])} for r in body['selectors']]
        return result

    def from_v2(self, response):
        data = deepcopy(response['data'])
        result = {'ok': True, 'generation': response['memoryGeneration'], **data}
        if 'forgottenCount' in data:
            result['forgotten'] = data['forgottenCount']
        if 'items' in data:
            result['items'] = []
            for item in data['items']:
                row = deepcopy(item)
                if 'memoryId' in row:
                    row['id'] = row.pop('memoryId')
                if 'subjectId' in row:
                    row['subjectId'] = self._subject(row['subjectId'], reverse=True)
                if 'provenance' in row and isinstance(row['provenance'], list):
                    row['sourceIds'] = [r['sourceId'] for r in row.pop('provenance')]
                result['items'].append(row)
        return result

    def call_legacy(self, operation, body):
        operation = operation.removeprefix('/v1/').strip('/')
        if operation not in METHODS:
            raise ValueError('unsupported compatibility operation')
        prepared = self.to_v2(operation, body)  # Validate binding on both paths.
        if self.ownership is None:
            return self.legacy(operation, deepcopy(body))
        with self.ownership.lease(self.binding.key) as owner:
            if owner == 'legacy':
                return self.legacy(operation, deepcopy(body))
            if not self.enabled:
                raise RuntimeError('host must enable v2 before consuming the new owner')
            return self.from_v2(getattr(self.client, METHODS[operation])(prepared))

    def call_v2(self, operation, body):
        """Native callers share v2 only after handoff; never create a second store."""
        if operation not in METHODS or body.get('scope') != self.binding.scope:
            raise PermissionError('scope binding mismatch')
        body = deepcopy(body)
        if operation in ('recall', 'working-set', 'evidence'):
            body.setdefault('subjectIds', list(self.binding.subjects.values()))
        subjects = set(body.get('subjectIds', [])) | {r['subjectId'] for r in body.get('items', [])}
        subjects |= {r['subjectId'] for r in body.get('sourceRefs', [])}
        subjects |= {r['subjectId'] for r in body.get('sourceRecords', [])}
        subjects |= {r['subjectId'] for r in body.get('selectors', [])}
        subjects |= set(body.get('selector', {}).get('subjectIds', []))
        if body.get('subjectId'):
            subjects.add(body['subjectId'])
        for subject in subjects:
            self._subject(subject, reverse=True)
        if not self.enabled or self.ownership is None:
            raise RuntimeError('v2 host path is disabled')
        with self.ownership.lease(self.binding.key) as owner:
            if owner != 'v2':
                raise RuntimeError('v2 writer has not acquired ownership')
            return getattr(self.client, METHODS[operation])(deepcopy(body))
