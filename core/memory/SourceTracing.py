"""Validation shared by offline store and API; originals remain opaque data."""
import re

ROLES = {'user', 'assistant', 'third-party', 'system', 'unknown'}
MAX_ORIGINAL = 100_000
SOURCE_ID_RE = re.compile(r'[0-9a-fA-F]{64}')


def normalize_source_id(value, *, allow_legacy=False):
    """Canonical hashes are lowercase; legacy opaque references stay exact.

    Never coerce numeric IDs: their decimal string representation must already
    be exact when it crosses the Python/JSON boundary.
    """
    if isinstance(value, str):
        if SOURCE_ID_RE.fullmatch(value):
            return value.lower()
        if allow_legacy and 1 <= len(value) <= 256:
            return value
    raise ValueError('sourceId must be a 64-hex string' if not allow_legacy
                     else 'sourceIds must contain 1..8 non-empty strings')


def validate_trace(record):
    role = record.get('role', 'unknown')
    if not isinstance(role, str) or role not in ROLES:
        raise ValueError('invalid source role')
    time_unknown = record.get('timeUnknown', False)
    if type(time_unknown) is not bool:
        raise ValueError('invalid timeUnknown')
    original = record.get('originalText')
    text = record.get('text')
    start = record.get('sourceStart', 0)
    if original is not None:
        if (not isinstance(original, str) or not 1 <= len(original) <= MAX_ORIGINAL
                or type(start) is not int or start < 0 or not isinstance(text, str)
                or original[start:start+len(text)] != text
                or record.get('originalLength', len(original)) != len(original)):
            raise ValueError('originalText must match the source extent and excerpt')
    elif (isinstance(text, str) and start == 0 and not record.get('truncated', False)
          and record.get('originalLength', len(text)) == len(text)):
        original = text
    return {'role': role, 'originalText': original, 'timeUnknown': time_unknown}
