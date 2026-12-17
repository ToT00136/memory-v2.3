"""Host-neutral physical storage identifiers (column names are legacy ABI).

These IDs partition data; they never authenticate a caller. Host admission and
tenant/workspace/namespace authorization belong to the owning service adapter.
"""
import re

IDENTIFIER = re.compile(r'^[0-9a-fA-F]{64}$')
PARTITION = re.compile(r'^(?!\s)(?!.*\s$)[^\x00-\x1f]{1,256}$')


def storage_scope(account, partition):
    if not isinstance(account, str) or not IDENTIFIER.fullmatch(account):
        raise ValueError('storage owner must be a 64-hex identifier')
    if (not isinstance(partition, str) or not 1 <= len(partition) <= 256
            or partition != partition.strip() or any(ord(c) < 32 for c in partition)):
        raise ValueError('storage partition must be a bounded identifier without controls')
    return account.lower(), partition
