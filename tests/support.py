"""Shared test setup. Import this before hax_web: it puts src/ on the path and gives the tests a
scratch cache."""

from __future__ import annotations

import atexit
import os
import pathlib
import sys
import tempfile
from typing import Final

ROOT: Final = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

# Fetch and search prune the page cache, which must never be the user's.
_cache_home = tempfile.TemporaryDirectory()
atexit.register(_cache_home.cleanup)
os.environ["XDG_CACHE_HOME"] = _cache_home.name
