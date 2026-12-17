from __future__ import annotations

import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from support import ROOT

from hax_web import VERSION, FetchData, SearchData, SearchResult, WebError, cache, cli, exa

URL = "https://example.com/doc"


def page(content: str) -> FetchData:
    return {
        "requested_url": URL,
        "url": URL,
        "title": "Doc",
        "published_at": "",
        "author": "",
        "content": content,
        "truncated": False,
    }


class TtyBuffer(io.StringIO):
    def isatty(self) -> bool:
        return True


class ClosedPipe(io.StringIO):
    """Stdout whose reader has gone, as when an agent pipes the page into head."""

    def flush(self) -> None:
        raise BrokenPipeError


class FetchTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cache_home = pathlib.Path(directory.name)
        environment = mock.patch.dict(
            os.environ, {"XDG_CACHE_HOME": str(self.cache_home), "TERM": "xterm"}
        )
        environment.start()
        self.addCleanup(environment.stop)
        self.content = "\n".join(f"line {number}" for number in range(1, 101))

    def fetch(self, *args: str, stdout: io.StringIO | None = None) -> tuple[str, str, mock.Mock]:
        """Run fetch and return what it wrote to stdout and stderr, and the provider mock."""
        return self.fetch_url(URL, *args, stdout=stdout)

    def fetch_url(
        self, url: str, *args: str, stdout: io.StringIO | None = None
    ) -> tuple[str, str, mock.Mock]:
        stdout = stdout or io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(exa, "fetch", return_value=page(self.content)) as provider:
            with mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
                cli.main(["fetch", url, "--provider", "exa", "--no-render", *args])
        return stdout.getvalue(), stderr.getvalue(), provider

    def test_long_page_shows_its_start_and_notes_where_the_whole_is(self) -> None:
        printed, notes, provider = self.fetch("--max-chars", "200")
        provider.assert_called_once_with(URL, cli.PAGE_MAX_CHARS, False)
        saved = next((self.cache_home / "hax-web" / "fetch").iterdir())
        self.assertTrue(printed.startswith("# Doc\n"), printed)
        self.assertNotIn("line 100", printed)
        self.assertIn("line 100", saved.read_text())
        # On stderr, the notes survive an agent piping the page through grep.
        self.assertNotIn("Full page", printed)
        self.assertIn(f"Full page: {saved}]", notes)

    def test_full_shows_the_whole_page_without_notes(self) -> None:
        printed, notes, _ = self.fetch("--full")
        self.assertIn("line 100", printed)
        self.assertEqual(notes, "")

    def test_full_keeps_long_lines_whole_for_hax(self) -> None:
        self.content = "x" * 1000
        with mock.patch.dict(os.environ, {"AI_AGENT": "hax"}):
            printed, _, _ = self.fetch("--full")
        self.assertIn("x" * 1000, printed)

    def test_notes_follow_even_when_the_reader_stops_early(self) -> None:
        stdout = ClosedPipe()
        stderr = io.StringIO()
        with mock.patch.object(exa, "fetch", return_value=page(self.content)):
            with mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
                with self.assertRaises(BrokenPipeError):
                    cli.main(["fetch", URL, "--provider", "exa", "--max-chars", "200"])
        self.assertIn("Full page:", stderr.getvalue())

    def test_a_fragment_is_part_of_the_page_fetched_and_saved(self) -> None:
        # A JavaScript router may read it to choose the page, and it cannot tell an anchor apart.
        for fragment in ("#/install", "#overview"):
            _, _, provider = self.fetch_url(URL + fragment)
            provider.assert_called_once_with(URL + fragment, cli.PAGE_MAX_CHARS, False)

    def test_any_run_deletes_expired_pages(self) -> None:
        self.fetch()
        saved = next((self.cache_home / "hax-web" / "fetch").iterdir())
        expired = time.time() - cache.KEEP_SECONDS
        os.utime(saved, (expired, expired))
        with mock.patch.object(exa, "search", return_value={"query": "q", "results": []}):
            with mock.patch("sys.stdout", io.StringIO()):
                cli.main(["search", "q", "--provider", "exa"])
        self.assertFalse(saved.exists())

    def test_notes_keep_lines_short_for_hax(self) -> None:
        self.content = "\n".join(f"## Section number {number}\ntext" for number in range(1, 30))
        with mock.patch.dict(os.environ, {"AI_AGENT": "hax"}):
            _, notes, _ = self.fetch("--max-chars", "100")
        self.assertIn("Later sections", notes)
        self.assertTrue(all(len(line.encode()) <= 480 for line in notes.splitlines()), notes)

    def test_json_returns_the_whole_page_unless_max_chars_is_given(self) -> None:
        _, _, provider = self.fetch("--json")
        provider.assert_called_once_with(URL, cli.PAGE_MAX_CHARS, False)
        _, _, provider = self.fetch("--json", "--max-chars", "20")
        provider.assert_called_once_with(URL, 20, False)

    def fetch_incomplete(self, *args: str) -> tuple[str, mock.Mock]:
        """Fetch a page the provider returned only in part, returning stderr and the provider."""
        incomplete = page(self.content)
        incomplete["truncated"] = True
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(exa, "fetch", return_value=incomplete) as provider:
            with mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
                cli.main(["fetch", URL, "--provider", "exa", *args])
        return stderr.getvalue(), provider

    def test_full_notes_a_page_the_provider_returned_in_part(self) -> None:
        notes, _ = self.fetch_incomplete("--full")
        self.assertEqual(notes, "\n[The provider returned only part of this page.]\n")

    def test_incomplete_page_is_noted_in_its_excerpt_and_when_reused(self) -> None:
        for _ in range(2):
            notes, _ = self.fetch_incomplete("--max-chars", "200")
            self.assertIn("Full page:", notes)
            self.assertIn("[The provider returned only part of this page.]", notes)

    def test_saved_page_answers_a_repeat_fetch_unless_fresh(self) -> None:
        first = self.fetch("--max-chars", "200")
        repeated = self.fetch("--max-chars", "200")
        repeated[2].assert_not_called()
        self.assertEqual(repeated[:2], first[:2])
        _, _, provider = self.fetch("--fresh")
        provider.assert_called_once_with(URL, cli.PAGE_MAX_CHARS, True)

    def test_person_at_a_terminal_reads_the_whole_page_unless_max_chars_is_given(self) -> None:
        printed, notes, _ = self.fetch(stdout=TtyBuffer())
        self.assertIn("line 100", printed)
        self.assertEqual(notes, "")
        printed, notes, _ = self.fetch("--max-chars", "200", stdout=TtyBuffer())
        self.assertNotIn("line 100", printed)
        self.assertIn("Full page:", notes)

    def test_without_a_home_directory_the_page_is_not_saved(self) -> None:
        with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": ""}):
            with mock.patch.object(pathlib.Path, "home", side_effect=RuntimeError("no home")):
                printed, notes, _ = self.fetch("--max-chars", "200")
        self.assertIn("line 1\n", printed)
        self.assertIn("The rest could not be saved", notes)

    def test_unsaved_page_still_shows_its_start(self) -> None:
        (self.cache_home / "hax-web").write_text("not a directory")
        printed, notes, _ = self.fetch("--max-chars", "200")
        self.assertIn("line 1\n", printed)
        self.assertIn("hax-web: cannot save the page:", notes)
        self.assertIn("The rest could not be saved", notes)


class SearchTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cache_home = pathlib.Path(directory.name)
        environment = mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.cache_home)})
        environment.start()
        self.addCleanup(environment.stop)
        self.available = 30

    def results(self, query: str, limit: int) -> SearchData:
        """As a provider answers: up to `limit` of the results it has for `query`."""
        found: list[SearchResult] = [
            {
                "title": f"R{index}",
                "url": f"https://r{index}.test",
                "published_at": "",
                "author": "",
                "excerpt": "x",
            }
            for index in range(1, min(limit, self.available) + 1)
        ]
        return {"query": query, "results": found}

    def search(self, *args: str) -> tuple[str, str, mock.Mock]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(exa, "search", side_effect=self.results) as provider:
            with mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
                cli.main(["search", "q", "--provider", "exa", "--no-render", *args])
        return stdout.getvalue(), stderr.getvalue(), provider

    def test_search_asks_for_what_the_provider_returns_at_its_base_price(self) -> None:
        printed, _, provider = self.search()
        provider.assert_called_once_with("q", exa.SEARCH_RESULTS)
        saved = cache.search_path("exa", "q").with_suffix(".md")
        self.assertIn("# 5. R5\n", printed)
        self.assertNotIn("# 6. R6", printed)
        self.assertIn(f"More results, in full in `{saved}`:", printed)
        self.assertIn("\n10. R10 · <https://r10.test> · lines ", printed)
        self.assertIn("# 10. R10\n", saved.read_text())

    def test_saved_results_answer_a_repeat_search_that_shows_more(self) -> None:
        self.search()
        printed, _, provider = self.search("-n", "8")
        provider.assert_not_called()
        self.assertIn("# 8. R8\n", printed)
        _, _, provider = self.search("-n", "15")
        provider.assert_called_once_with("q", 15)
        _, _, provider = self.search("--fresh")
        provider.assert_called_once_with("q", exa.SEARCH_RESULTS)

    def test_saved_results_that_hold_all_the_provider_found_are_reused(self) -> None:
        self.available = 3
        self.search()
        printed, _, provider = self.search("-n", "8")
        provider.assert_not_called()
        self.assertIn("# 3. R3\n", printed)

    def test_json_returns_the_results_shown_in_full(self) -> None:
        printed, _, _ = self.search("--json", "-n", "3")
        self.assertEqual(
            [result["title"] for result in json.loads(printed)["results"]], ["R1", "R2", "R3"]
        )

    def test_results_whose_markdown_is_from_another_save_are_not_reused(self) -> None:
        self.search()
        cache.save(cache.search_path("exa", "q").with_suffix(".md"), "# From another search\n")
        _, _, provider = self.search()
        provider.assert_called_once()

    def test_saved_results_for_another_query_are_not_reused(self) -> None:
        self.search()
        saved = cache.search_path("exa", "q")
        stored = json.loads(saved.read_text())
        stored["search"]["query"] = "another query"
        cache.save(saved, json.dumps(stored))
        _, _, provider = self.search()
        provider.assert_called_once()

    def test_arguments_that_are_not_utf8_are_rejected(self) -> None:
        for command in (["search", "bad\udcff"], ["fetch", "https://a.test/bad\udcff"]):
            with self.assertRaisesRegex(WebError, "not valid UTF-8"):
                cli.main([*command, "--provider", "exa"])

    def test_markdown_saved_without_its_json_still_serves_the_output(self) -> None:
        real_save = cache.save

        def fail_on_json(path: pathlib.Path, document: str) -> None:
            if path.suffix == ".json":
                raise OSError("disk full")
            real_save(path, document)

        with mock.patch.object(cache, "save", side_effect=fail_on_json):
            printed, notes, _ = self.search()
        self.assertIn("disk full", notes)
        self.assertIn("More results, in full in `", printed)
        self.assertIn("· lines ", printed)

    def test_a_failed_save_reports_it_and_lists_results_without_lines(self) -> None:
        # An earlier search's Markdown must not be offered as this one's.
        self.search()
        with mock.patch.object(cache, "save", side_effect=OSError("disk full")):
            printed, notes, _ = self.search("--fresh")
        self.assertIn("hax-web: cannot save the results: disk full", notes)
        self.assertIn("\nMore results:\n\n6. R6 · <https://r6.test>\n", printed)

    def test_without_a_home_directory_nothing_is_saved(self) -> None:
        with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": ""}):
            with mock.patch.object(pathlib.Path, "home", side_effect=RuntimeError("no home")):
                printed, notes, provider = self.search()
        provider.assert_called_once()
        self.assertEqual(notes, "")
        self.assertIn("\nMore results:\n", printed)


class CliTests(unittest.TestCase):
    def test_json_output_is_normalized(self) -> None:
        result = {"query": "q", "results": []}
        stdout = io.StringIO()
        with mock.patch.dict(os.environ, {"AI_AGENT": "hax"}):
            with mock.patch.object(exa, "search", return_value=result):
                with mock.patch("sys.stdout", stdout):
                    cli.main(["search", "q", "--json", "--provider", "exa"])
        self.assertEqual(json.loads(stdout.getvalue()), result)

    def test_launcher_works_through_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            link = pathlib.Path(directory) / "hax-web"
            link.symlink_to(ROOT / "hax-web")
            result = subprocess.run(
                [sys.executable, str(link), "--version"],
                check=False,
                text=True,
                capture_output=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"hax-web {VERSION}")

    def test_reader_closing_the_pipe_early_is_not_an_error(self) -> None:
        # The provider is replaced in the child, which writes into a pipe already closed.
        script = (
            "import sys; sys.path.insert(0, sys.argv[1]); from unittest import mock; "
            "from hax_web import cli, exa; "
            "page = {'requested_url': '', 'url': 'https://a.test', 'title': 'T', "
            "'published_at': '', 'author': '', 'content': 'x\\n' * 10, 'truncated': False}; "
            "sys.argv = ['hax-web', 'fetch', '--provider', 'exa', '--full', 'https://a.test']; "
            "mock.patch.object(exa, 'fetch', return_value=page).start(); cli.run()"
        )
        reader, writer = os.pipe()
        os.close(reader)
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [sys.executable, "-c", script, str(ROOT / "src")],
                stdout=writer,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
                env={**os.environ, "XDG_CACHE_HOME": directory},
            )
        os.close(writer)
        self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_launcher_ignores_modules_in_working_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            pathlib.Path(directory, "json.py").write_text("raise SystemExit('shadowed')\n")
            result = subprocess.run(
                [sys.executable, str(ROOT / "hax-web"), "--version"],
                check=False,
                text=True,
                capture_output=True,
                cwd=directory,
            )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
