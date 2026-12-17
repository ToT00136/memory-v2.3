"""Shared-data-driven shape/canonicalization rules; these confer no authority."""
import hashlib
import json
import math
import re

from . import AUTHORITY

EXECUTION = AUTHORITY['execution']
SOURCE = AUTHORITY['source']
HEX = re.compile(AUTHORITY['hexPattern'])
CHAT = re.compile(AUTHORITY['chatPattern'])


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def canonical_hex(value, *, fold=False):
    if not isinstance(value, str) or not HEX.fullmatch(value.lower() if fold else value):
        raise ValueError('canonical 64-hex identifier required')
    return value.lower() if fold else value


def wire_integer(value):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not 0 <= value <= AUTHORITY['maxSafeInteger'] or not math.isfinite(value) or int(value) != value):
        raise ValueError('bounded non-negative wire integer required')
    return int(value)


def source_revoke_request(body):
    if not isinstance(body, dict) or set(body) != set(SOURCE['revokeFields']):
        raise ValueError('invalid source revoke fields')
    chat, message = body['conversationKey'], body['messageId']
    if not isinstance(chat, str) or not CHAT.fullmatch(chat):
        raise ValueError('invalid conversation')
    subject = canonical_hex(body['subjectId'], fold=True)
    if (not isinstance(message, str) or not message or any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in message)
            or len(message.encode('utf-16-le')) // 2 > SOURCE['maxMessageIdUtf16']):
        raise ValueError('invalid opaque message identifier')
    return {'conversationKey': chat, 'subjectId': subject, 'messageId': message,
            'expectedGeneration': wire_integer(body['expectedGeneration']),
            'sourceId': hashlib.sha256((chat + '\0' + subject + '\0' + message).encode('utf-8')).hexdigest()}


def source_status_request(body):
    if (not isinstance(body, dict) or set(body) != set(SOURCE['statusFields']) or
            not isinstance(body['conversationKey'], str) or not CHAT.fullmatch(body['conversationKey']) or
            not isinstance(body['observations'], list) or len(body['observations']) > SOURCE['maxObservations']):
        raise ValueError('invalid source status')
    observations, seen = [], set()
    for row in body['observations']:
        if not isinstance(row, dict):
            raise ValueError('invalid source reference')
        subject, source = canonical_hex(row.get('subjectId'), fold=True), canonical_hex(row.get('sourceId'), fold=True)
        if (subject, source) not in seen:
            observations.append({'subjectId': subject, 'sourceId': source}); seen.add((subject, source))
    return {'conversationKey': body['conversationKey'], 'observations': observations}


def execution_binding(body):
    from core.memory.ToolExecutionEvidence import validate_execution
    if not isinstance(body, dict):
        raise ValueError('invalid execution binding')
    data = {field: body.get(field) for field in EXECUTION['fields']}
    for field in EXECUTION['idFields']:
        data[field] = canonical_hex(data[field])
    if not isinstance(data['chatKey'], str) or not CHAT.fullmatch(data['chatKey']):
        raise ValueError('invalid execution conversation')
    for field, limit in EXECUTION['arrayLimits'].items():
        values = data[field]
        if not isinstance(values, list) or not 1 <= len(values) <= limit:
            raise ValueError('invalid execution references')
        data[field] = sorted({canonical_hex(value) for value in values})
    for field in ('expectedGeneration', 'observedAt'):
        data[field] = wire_integer(data[field])
    data['execution'] = validate_execution(data['execution'])
    return json.loads(canonical(data))
