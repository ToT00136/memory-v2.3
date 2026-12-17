"""Synthetic host injection around the real authenticated one-shot runtime.

Product GrowthRuntime never loads these test credentials. Its untrusted entry
point continues to reject execution evidence without a host-supplied verifier.
"""
from pathlib import Path
from unittest.mock import patch
from core.memory import GrowthRuntime
from growth_protocol_fixture import verifier

ROOT = Path(__file__).resolve().parents[1]


class HostStore(GrowthRuntime.ExistingStore):
    def __init__(self, file):
        super().__init__(file)
        self.trusted_execution = verifier(self.now)


def run_as_host(file, action, envelope):
    target = Path(file).resolve()
    if not any(target.is_relative_to(ROOT / 'runtime' / folder)
               for folder in ('test-data', 'test-temp')):
        raise ValueError('synthetic host database required')
    # Preserve the production path, authentication, scope checks and dispatch.
    # Only the constructor dependency is supplied by this synthetic test host.
    with patch.object(GrowthRuntime, 'ExistingStore', HostStore):
        return GrowthRuntime.run(file, action, envelope)
