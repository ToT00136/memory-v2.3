"""Ensure repository root is importable for unittest discover and -m runs."""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_root_s = str(_ROOT)
if _root_s not in sys.path:
    sys.path.insert(0, _root_s)

# Sibling fixtures (e.g. growth_protocol_fixture) are imported by bare name;
# make them importable under `python -m unittest tests.<module>` as well.
_tests_s = str(Path(__file__).resolve().parent)
if _tests_s not in sys.path:
    sys.path.insert(1, _tests_s)

# Also apply the same checkout-local policy for focused `-m unittest tests.X`.
from tests.workspace_temp import install as _install_workspace_temp
_install_workspace_temp()
