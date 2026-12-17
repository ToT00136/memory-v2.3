"""Immutable-by-convention DTO plus pre-encoded JSON; no socket work here."""
import json


class PreparedEnvelope(dict):
    def __init__(self, value):
        super().__init__(value)
        self.encoded = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')


def prepare_envelope(value):
    return PreparedEnvelope(value)
