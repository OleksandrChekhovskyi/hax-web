"""Fetched pages and search results saved as files, which output that shows only part of them points
to, and which a repeated fetch or search reuses instead of asking the provider again."""

from __future__ import annotations

import contextlib
import hashlib
import os
import pathlib
import re
import tempfile
import urllib.parse
from typing import Final

# A saved page answers repeated fetches for a day, and saved results repeated searches for an hour,
# as results go stale sooner. Both stay readable for a week, since a path in earlier output may be
# read long after, as when a conversation is resumed.
REUSE_SECONDS: Final = 24 * 60 * 60
SEARCH_REUSE_SECONDS: Final = 60 * 60
KEEP_SECONDS: Final = 7 * 24 * 60 * 60

SLUG_MAX_CHARS: Final = 80
# The names save() writes: pages and results, and the temporary files it renames into place.
SAVED_NAME: Final = re.compile(r".+-[0-9a-f]{8}\.(?:md|json)|\..+\.tmp")


def cache_home() -> pathlib.Path:
    value = os.environ.get("XDG_CACHE_HOME", "")
    base = pathlib.Path(value) if os.path.isabs(value) else pathlib.Path.home() / ".cache"
    return base / "hax-web"


def pages_dir() -> pathlib.Path:
    return cache_home() / "fetch"


def searches_dir() -> pathlib.Path:
    return cache_home() / "search"


def saved_name(provider: str, key: str, readable: str, fallback: str) -> str:
    """A file name, without extension, that reads as `readable`; a hash of the provider and `key`
    keeps names unique."""
    digest = hashlib.sha256(f"{provider}\n{key}".encode()).hexdigest()[:8]
    slug = re.sub(r"[^a-z0-9.]+", "-", readable.lower()).strip("-.")
    return f"{slug[:SLUG_MAX_CHARS].rstrip('-.') or fallback}-{digest}"


def page_path(provider: str, url: str) -> pathlib.Path:
    """Where the page at `url`, as `provider` returns it, is saved, named for its host and path."""
    parts = urllib.parse.urlsplit(url)
    return pages_dir() / f"{saved_name(provider, url, parts.netloc + parts.path, 'page')}.md"


def search_path(provider: str, query: str) -> pathlib.Path:
    """Where the results of searching `provider` for `query` are saved, as JSON; the same path with
    an .md extension holds them as Markdown. Spaces around the query, which providers drop, do not
    change it."""
    query = query.strip()
    return searches_dir() / f"{saved_name(provider, query, query, 'search')}.json"


def load(path: pathlib.Path, now: float, reuse_seconds: float = REUSE_SECONDS) -> str | None:
    """The file saved at `path`, or None when there is none younger than `reuse_seconds`."""
    try:
        if now - path.stat().st_mtime >= reuse_seconds:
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
        directories = [pages_dir(), searches_dir()]
    # There is no home directory to hold a cache.
    except RuntimeError:
        return
    entries: list[os.DirEntry[str]] = []
    for directory in directories:
        with contextlib.suppress(OSError):
            entries.extend(os.scandir(directory))
    for entry in entries:
        if not SAVED_NAME.fullmatch(entry.name):
            continue
        with contextlib.suppress(OSError):
            if entry.is_file(follow_symlinks=False) and now - entry.stat().st_mtime >= KEEP_SECONDS:
                os.unlink(entry.path)
