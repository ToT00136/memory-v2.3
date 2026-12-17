"""Optional channel mapping example; verification belongs to the trusted host.

The adapter prepares a payload only when the host explicitly selects content.
It neither sends messages nor remembers all chat traffic. It never handles a
Memory token, provider secret, or grants inferred from message text.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote


@dataclass(frozen=True)
class VerifiedEvent:
    """Returned by the host's authenticated transport verifier, not decoded text."""
    channel: str
    conversation_id: str
    sender_id: str
    event_id: str
    content: str
    observed_at: str


@dataclass(frozen=True)
class ChannelBinding:
    channel: str
    conversation_id: str
    sender_id: str
    tenant_id: str
    workspace_id: str
    namespace: str
    subject_id: str
    perspective: str = 'self'

    @property
    def scope(self):
        return {'tenantId': self.tenant_id, 'workspaceId': self.workspace_id, 'namespace': self.namespace}


class ChannelMemoryAdapter:
    def __init__(self, bindings, verify_event):
        if not callable(verify_event):
            raise ValueError('an authenticated transport verifier is required')
        self.verify_event = verify_event
        self.bindings = {}
        for binding in bindings:
            if not isinstance(binding, ChannelBinding):
                raise ValueError('invalid channel binding')
            key = (binding.channel, binding.conversation_id, binding.sender_id)
            if key in self.bindings:
                raise ValueError('ambiguous channel binding')
            if (any(not isinstance(value, str) or not value.strip() for value in (*key, *binding.scope.values(), binding.subject_id))
                    or binding.perspective not in ('self', 'user', 'third-person', 'hypothetical')):
                raise ValueError('invalid channel binding')
            self.bindings[key] = binding

    def prepare_remember(self, raw_event, *, selected_content, expected_generation, kind='fact'):
        """Prepare one explicitly selected assertion from an authenticated event.

        The service still authorizes the SDK credential independently. A channel
        binding does not itself grant Memory access or establish a user role.
        """
        event = self.verify_event(raw_event)
        if not isinstance(event, VerifiedEvent):
            raise PermissionError('event verification failed')
        binding = self.bindings.get((event.channel, event.conversation_id, event.sender_id))
        if binding is None:
            raise PermissionError('channel identity is not registered')
        if (type(expected_generation) is not int or expected_generation < 0 or
                not isinstance(selected_content, str) or not 1 <= len(selected_content.strip()) <= 4000 or
                not isinstance(event.content, str) or not event.content.strip() or len(event.content.encode('utf-8')) > 16384 or
                not isinstance(event.event_id, str) or not event.event_id.strip() or
                kind not in ('fact', 'preference', 'event', 'relation', 'commitment', 'decision', 'constraint')):
            raise ValueError('invalid selected channel content')
        try:
            observed = datetime.fromisoformat(event.observed_at.replace('Z', '+00:00'))
            if observed.tzinfo is None:
                raise ValueError()
        except (AttributeError, ValueError):
            raise ValueError('timezone-aware event timestamp is required') from None
        source_id = 'channel:' + ':'.join(quote(value, safe='') for value in
            (event.channel, event.conversation_id, event.event_id))
        if len(source_id) > 128:
            raise ValueError('channel source identifier is too long')
        return {'scope': binding.scope, 'perspective': binding.perspective,
            'expectedGeneration': expected_generation, 'idempotencyKey': source_id,
            'items': [{'subjectId': binding.subject_id, 'kind': kind, 'content': selected_content,
                       'sourceRefs': [{'subjectId': binding.subject_id, 'sourceId': source_id}]}],
            'sourceRecords': [{'subjectId': binding.subject_id, 'sourceId': source_id,
                               'kind': 'channel_event', 'content': event.content, 'observedAt': event.observed_at}]}
