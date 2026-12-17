"""Persisted float-vector codec and normalized-vector similarity."""
import json
import struct


def decode_vector(blob, dimension, raw_json=None):
    if blob and dimension and len(blob) == 4 * int(dimension):
        n = int(dimension)
        return list(struct.unpack("<" + "f" * n, blob))
    if raw_json:
        try:
            return [float(x) for x in json.loads(raw_json)]
        except (ValueError, TypeError):
            pass
    return None


def cosine_normalized(a, b):
    if not a or not b or len(a) != len(b):
        return -1.0
    return sum(x * y for x, y in zip(a, b))
