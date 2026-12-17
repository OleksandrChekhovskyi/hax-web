"""Fetched pages saved as Markdown files, which output that shows only a page's start points to, and
which a repeated fetch reuses instead of asking the provider again."""

from __future__ import annotations

import contextlib
import hashlib
import os
import pathlib
import re
import tempfile
import urllib.parse
from typing import Final

# A saved page answers repeated fetches for a day. It stays readable for a week, since the path in
# earlier output may be read long after the fetch, as when a conversation is resumed.
REUSE_SECONDS: Final = 24 * 60 * 60
KEEP_SECONDS: Final = 7 * 24 * 60 * 60

SLUG_MAX_CHARS: Final = 80
# The names save() writes: pages, and the temporary files it renames into place.
SAVED_NAME: Final = re.compile(r".+-[0-9a-f]{8}\.md|\..+\.tmp")


def cache_home() -> pathlib.Path:
    value = os.environ.get("XDG_CACHE_HOME", "")
    base = pathlib.Path(value) if os.path.isabs(value) else pathlib.Path.home() / ".cache"
    return base / "hax-web"


def pages_dir() -> pathlib.Path:
    return cache_home() / "fetch"


def page_path(provider: str, url: str) -> pathlib.Path:
    """Where the page at `url`, as `provider` returns it, is saved. The name reads as the URL's host
    and path; a hash of the provider and the whole URL keeps names unique."""
    parts = urllib.parse.urlsplit(url)
    digest = hashlib.sha256(f"{provider}\n{url}".encode()).hexdigest()[:8]
    slug = re.sub(r"[^a-z0-9.]+", "-", (parts.netloc + parts.path).lower()).strip("-.")
    slug = slug[:SLUG_MAX_CHARS].rstrip("-.") or "page"
    return pages_dir() / f"{slug}-{digest}.md"


def load(path: pathlib.Path, now: float) -> str | None:
    """The page saved at `path`, or None when there is none younger than REUSE_SECONDS."""
    try:
        if now - path.stat().st_mtime >= REUSE_SECONDS:
            return None
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def save(path: pathlib.Path, document: str) -> None:
    """Write `document` to `path` whole or not at all. Raises OSError."""
    # The saved URLs are a browsing history, so the cache is private.
    cache_home().mkdir(mode=0o700, parents=True, exist_ok=True)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(document)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def prune(now: float) -> None:
    """Delete saved files older than KEEP_SECONDS, as far as possible, and nothing else."""
    try:
        entries = list(os.scandir(pages_dir()))
    # RuntimeError: there is no home directory to hold a cache.
    except (OSError, RuntimeError):
        return
    for entry in entries:
        if not SAVED_NAME.fullmatch(entry.name):
            continue
        with contextlib.suppress(OSError):
            if entry.is_file(follow_symlinks=False) and now - entry.stat().st_mtime >= KEEP_SECONDS:
                os.unlink(entry.path)
