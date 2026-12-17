from __future__ import annotations

import os
import pathlib
import stat
import tempfile
import unittest
from unittest import mock

import support  # noqa: F401

from hax_web import cache


class CacheTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = pathlib.Path(directory.name)
        environment = mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.root)})
        environment.start()
        self.addCleanup(environment.stop)

    def test_page_name_reads_as_the_url_and_is_unique_per_provider_and_url(self) -> None:
        url = "https://Docs.Python.org/3/library/asyncio-task.html"
        path = cache.page_path("exa", url)
        self.assertEqual(path.parent, self.root / "hax-web" / "fetch")
        self.assertRegex(
            path.name, r"^docs\.python\.org-3-library-asyncio-task\.html-[0-9a-f]{8}\.md$"
        )
        self.assertNotEqual(cache.page_path("codex", url), path)
        self.assertNotEqual(cache.page_path("exa", url + "?page=2"), path)
        self.assertNotEqual(cache.page_path("exa", url + "#/install"), path)

        long_name = cache.page_path("exa", "https://a.test/" + "segment/" * 30).name
        self.assertLessEqual(len(long_name), cache.SLUG_MAX_CHARS + len("-01234567.md"))

    def test_search_name_reads_as_the_query_and_is_unique_per_provider_and_query(self) -> None:
        path = cache.search_path("exa", "C23 constexpr changes")
        self.assertEqual(path.parent, self.root / "hax-web" / "search")
        self.assertRegex(path.name, r"^c23-constexpr-changes-[0-9a-f]{8}\.json$")
        self.assertEqual(cache.search_path("exa", " C23 constexpr changes "), path)
        self.assertNotEqual(cache.search_path("exa", "C23  constexpr changes"), path)
        self.assertNotEqual(cache.search_path("codex", "C23 constexpr changes"), path)

    def test_relative_cache_home_is_ignored(self) -> None:
        with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": "relative"}):
            self.assertEqual(cache.cache_home(), pathlib.Path.home() / ".cache" / "hax-web")

    def test_saved_page_is_reused_until_it_is_a_day_old(self) -> None:
        path = cache.page_path("exa", "https://a.test/page")
        self.assertIsNone(cache.load(path, 0))
        cache.save(path, "# Page\n")
        saved_at = path.stat().st_mtime
        self.assertEqual(cache.load(path, saved_at + cache.REUSE_SECONDS - 1), "# Page\n")
        self.assertIsNone(cache.load(path, saved_at + cache.REUSE_SECONDS))
        self.assertEqual(stat.S_IMODE((self.root / "hax-web").stat().st_mode), 0o700)
        self.assertEqual(list(path.parent.iterdir()), [path], "no temporary file is left")

    def test_prune_deletes_only_saved_files_older_than_a_week(self) -> None:
        old = cache.page_path("exa", "https://a.test/old")
        recent = cache.page_path("exa", "https://a.test/recent")
        cache.save(old, "old\n")
        cache.save(recent, "recent\n")
        now = recent.stat().st_mtime
        os.utime(old, (now - cache.KEEP_SECONDS, now - cache.KEEP_SECONDS))
        results = cache.search_path("exa", "old query")
        cache.save(results, "{}")
        os.utime(results, (now - cache.KEEP_SECONDS, now - cache.KEEP_SECONDS))
        other = cache.pages_dir() / "notes.txt"
        other.write_text("not a saved page\n")
        os.utime(other, (now - cache.KEEP_SECONDS, now - cache.KEEP_SECONDS))
        cache.prune(now)
        self.assertEqual(sorted(cache.pages_dir().iterdir()), sorted([other, recent]))
        self.assertFalse(results.exists())

    def test_prune_without_a_home_directory_does_nothing(self) -> None:
        with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": ""}):
            with mock.patch.object(pathlib.Path, "home", side_effect=RuntimeError("no home")):
                cache.prune(0)


if __name__ == "__main__":
    unittest.main()
