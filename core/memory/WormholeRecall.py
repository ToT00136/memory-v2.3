"""Compatibility import for the association-recall implementation."""
from core.memory.AssociationRecall import (
    MAX_EXTRA,
    MAX_SCAN,
    ensure_schema,
    expand_associations,
)


def expand_wormhole(store, body, limit=2):
    return expand_associations(store, body, limit=limit)


__all__ = ["MAX_SCAN", "MAX_EXTRA", "ensure_schema", "expand_wormhole"]
