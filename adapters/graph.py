"""Bounded v2 projection into the existing UI's memory-graph-live envelope."""
from datetime import datetime, timezone

from memory_service.security import digest

KINDS = ('fact', 'preference', 'event', 'relation', 'commitment', 'decision', 'constraint')


class V2GraphReader:
    def __init__(self, client, scope, subjects):
        if not subjects or len(subjects) > 32 or len(set(subjects)) != len(subjects):
            raise ValueError('invalid viewer subjects')
        self.client, self.scope, self.subjects = client, dict(scope), list(subjects)
        self.identity = 'v2:' + digest([scope, subjects])

    def export(self, *, perspective='self'):
        generation = self.client.capabilities(self.scope)['memoryGeneration']
        facts, sources, channels, labels = [], {}, [], []
        account, chat = digest(self.scope), 'v2:' + digest(self.scope)
        truncated = False
        for subject in self.subjects:
            result = self.client.working_set({'scope': self.scope, 'subjectIds': [subject], 'perspective': perspective,
                'expectedGeneration': generation, 'needKey': 'read-only-graph', 'limit': 24, 'maxChars': 16000,
                'selectors': [{'subjectId': subject, 'kind': kind} for kind in KINDS]})
            truncated |= result['data'].get('truncated', False)
            identity = {'accountScope': account, 'chatKey': chat, 'subjectId': subject, 'scope': self.scope}
            labels.append({**identity, 'accountLabel': self.scope['tenantId'], 'chatLabel': self.scope['workspaceId'], 'subjectLabel': subject})
            members = []
            for item in result['data']['items']:
                if len(facts) >= 256:
                    truncated = True
                    break
                members.append(item['memoryId'])
                facts.append({**identity, 'id': item['memoryId'], 'subject': subject, 'kind': item['kind'],
                    'content': item['content'], 'status': 'current', 'archived': False, 'slot': item.get('slot'),
                    'sourceIds': [r['sourceId'] for r in item['provenance']], 'hasEvidence': bool(item['evidenceIds']),
                    'evidenceIds': item['evidenceIds'], 'generation': generation, 'topicKey': None,
                    'observedAt': None, 'createdAt': None, 'updatedAt': None, 'importance': None, 'confidence': None})
                for ref in item['provenance']:
                    source = sources.setdefault((subject, ref['sourceId']), {**identity, 'sourceId': ref['sourceId'],
                        'text': '', 'role': 'unknown', 'memoryIds': [], 'originalAvailable': False})
                    source['memoryIds'].append(item['memoryId'])
            channels.append({**identity, 'channel': 'fact', 'memoryIds': members, 'derived': True, 'mode': 'derived_membership'})
        if self.client.capabilities(self.scope)['memoryGeneration'] != generation:
            raise ValueError('graph generation changed; retry')
        return {'format': 'memory-graph-live', 'version': 1, 'apiVersion': '2', 'readOnly': True,
            'perspective': perspective, 'scope': self.scope, 'memoryGeneration': generation,
            'totalFacts': None, 'exportedFacts': len(facts), 'facts': facts, 'sources': list(sources.values()),
            'growth': [], 'channels': channels, 'scopeLabels': labels, 'historySessions': [],
            'snapshotAt': datetime.now(timezone.utc).isoformat(),
            'availability': {'growth': False, 'channels': 'derived_membership', 'channelActivity': False},
            'warnings': ['v2_bounded_projection', 'source_originals_not_requested'] + (['facts_truncated'] if truncated else []),
            'channelExplanation': 'v2 source-backed facts only; original source text and legacy derived state are not exported.'}
