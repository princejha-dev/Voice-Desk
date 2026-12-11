"""Ensure repo root, runtime, and apps/api are importable without manual PYTHONPATH."""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT_DIR = Path(__file__).resolve().parents[2]
for _p in (_ROOT_DIR, _ROOT_DIR / "runtime", _ROOT_DIR / "apps" / "api"):
    _s = str(_p)
    if _s not in sys.path:
        sys.path.insert(0, _s)
