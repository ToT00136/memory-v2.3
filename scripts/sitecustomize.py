"""Drop-in for runtime/python313 next to python.exe when import site is enabled.

Ensures the repository root (../..) is on sys.path for ``python -m services...``.
"""
from __future__ import annotations

import sys
from pathlib import Path

_root = Path(__file__).resolve().parents[1]
# When placed inside runtime/python313/, parents[2] is the repo root.
if Path(__file__).resolve().parent.name == "python313":
    _root = Path(__file__).resolve().parents[2]
_s = str(_root)
if _s not in sys.path:
    sys.path.insert(0, _s)
