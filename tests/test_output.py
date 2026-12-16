from __future__ import annotations

import io
import os
import pathlib
import tempfile
import unittest
from unittest import mock

import support  # noqa: F401

from hax_web import FetchData, SearchData, output


class TtyBuffer(io.StringIO):
    def isatty(self) -> bool:
        return True


def fake_hax(directory: str, has_md: bool) -> None:
    """Put a hax in `directory` that accepts `--md` only if `has_md`, as older ones reject it."""
    script = pathlib.Path(directory, "hax")
    script.write_text('#!/bin/sh\n[ "$1" = --md ]\n' if has_md else "#!/bin/sh\nexit 1\n")
    script.chmod(0o755)


def formatter_on_path(has_md: bool | None) -> str | None:
    """markdown_formatter() with PATH holding only a fake hax, or nothing when `has_md` is None."""
    with tempfile.TemporaryDirectory() as directory:
        if has_md is not None:
            fake_hax(directory, has_md)
        with mock.patch.dict(os.environ, {"PATH": directory}):
            found = output.markdown_formatter()
        return found and found.removeprefix(directory)


class OutputTests(unittest.TestCase):
    def test_markdown_formatter_needs_hax_with_md(self) -> None:
        self.assertEqual(formatter_on_path(has_md=True), "/hax")
        self.assertIsNone(formatter_on_path(has_md=False))
        self.assertIsNone(formatter_on_path(has_md=None))

    def test_direct_output_is_unchanged(self) -> None:
        value = "word " * 120
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(output.limit_agent_lines(value), value)

    def test_hax_output_stays_below_line_cap(self) -> None:
        value = "word " * 300 + "\n" + "é" * 300 + "\n"
        with mock.patch.dict(os.environ, {"AI_AGENT": "hax"}):
            rendered = output.limit_agent_lines(value)
        self.assertTrue(rendered.endswith("\n"))
        self.assertTrue(
            all(len(line.encode()) <= output.AGENT_LINE_BYTES for line in rendered.splitlines())
        )

    def test_tty_output_uses_hax(self) -> None:
        stdout = TtyBuffer()
        completed = mock.Mock(returncode=0)
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch("sys.stdout", stdout):
            with mock.patch.object(output, "markdown_formatter", return_value="/bin/hax"):
                with mock.patch.object(output.subprocess, "run", return_value=completed) as run:
                    output.write_markdown("# Heading\n", False)
        run.assert_called_once_with(
            ["/bin/hax", "--md"], input="# Heading\n", encoding="utf-8", check=False
        )
        self.assertEqual(stdout.getvalue(), "")

    def test_tty_output_without_hax_is_unchanged(self) -> None:
        stdout = TtyBuffer()
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch("sys.stdout", stdout):
                with mock.patch.object(output, "markdown_formatter", return_value=None):
                    output.write_markdown("# Heading\n", False)
        self.assertEqual(stdout.getvalue(), "# Heading\n")

    def test_markdown_stays_unformatted_with_no_render_or_a_dumb_terminal(self) -> None:
        for environment, no_render in (({}, True), ({"TERM": "dumb"}, False)):
            stdout = TtyBuffer()
            with mock.patch.dict(os.environ, environment, clear=True):
                with mock.patch("sys.stdout", stdout):
                    with mock.patch.object(output, "markdown_formatter") as formatter:
                        output.write_markdown("# Heading\n", no_render)
            formatter.assert_not_called()
            self.assertEqual(stdout.getvalue(), "# Heading\n", environment)


class FormatTests(unittest.TestCase):
    def test_markdown_escapes_labels_and_strips_terminal_controls(self) -> None:
        data: SearchData = {
            "query": "a # query",
            "results": [
                {
                    "title": "Bad\x1b[2J *title*",
                    "url": "https://example.com/a b",
                    "published_at": "",
                    "author": "",
                    "excerpt": "Useful text",
                }
            ],
        }
        rendered = output.format_search(data)
        self.assertNotIn("\x1b", rendered)
        self.assertIn(r"a \# query", rendered)
        self.assertIn(r"\*title\*", rendered)
        self.assertIn("https://example.com/a%20b", rendered)
        self.assertIn("\nUseful text\n", rendered)

    def test_search_demotes_excerpt_headings_below_result_titles(self) -> None:
        data: SearchData = {
            "query": "query",
            "results": [
                {
                    "title": "Result",
                    "url": "",
                    "published_at": "",
                    "author": "",
                    "excerpt": (
                        "## Earlier\n\n# Source heading\n\n### Detail\n\n"
                        "```python\n# code comment\n```\n\n###### Deep"
                    ),
                }
            ],
        }
        rendered = output.format_search(data)
        self.assertTrue(rendered.startswith("Search results: query\n"))
        self.assertIn("\n# 1. Result\n", rendered)
        self.assertIn("\n### Earlier\n\n## Source heading\n\n#### Detail\n", rendered)
        self.assertIn("```python\n# code comment\n```", rendered)
        self.assertIn("\n###### Deep\n", rendered)

    def test_markdown_metadata_cannot_add_lines(self) -> None:
        data: SearchData = {
            "query": "real\n## forged",
            "results": [
                {
                    "title": "Title\n---\n1. forged",
                    "url": "https://example.com/a b\nSource: <https://evil.test>",
                    "published_at": "2026\n## forged",
                    "author": "Alice\nSource: forged",
                    "excerpt": "",
                }
            ],
        }
        rendered = output.format_search(data)
        self.assertIn("Search results: real \\#\\# forged\n", rendered)
        self.assertIn("# 1. Title --- 1. forged\n", rendered)
        self.assertIn(
            "\nSource: <https://example.com/a%20b%0ASource:%20%3Chttps://evil.test%3E>"
            " · Published: 2026 \\#\\# forged · Author: Alice Source: forged\n",
            rendered,
        )

    def test_search_separates_results_and_keeps_metadata_on_one_line(self) -> None:
        data: SearchData = {
            "query": "query",
            "results": [
                {
                    "title": "First",
                    "url": "https://a.test",
                    "published_at": "2026-12-06T02:34:52.000Z",
                    "author": "Ann",
                    "excerpt": "One.",
                },
                {
                    "title": "Second",
                    "url": "",
                    "published_at": "9 months ago",
                    "author": "",
                    "excerpt": "Two.",
                },
            ],
        }
        self.assertEqual(
            output.format_search(data),
            "Search results: query\n\n# 1. First\n"
            "Source: <https://a.test> · Published: 2026-12-06 · Author: Ann\n\nOne.\n\n---\n\n"
            "# 2. Second\nPublished: 9 months ago\n\nTwo.\n",
        )

    def test_fetch_drops_the_repeated_title_and_permalinks(self) -> None:
        page: FetchData = {
            "requested_url": "https://a.test",
            "url": "https://a.test",
            "title": "Page",
            "published_at": "2026-11-26T16:00:00+00:00",
            "author": "",
            "content": "# Page\n\n## Usage¶\n\n```\nkeep ¶\n```",
            "truncated": False,
        }
        self.assertEqual(
            output.format_fetch(page),
            "# Page\n\nSource: <https://a.test> · Published: 2026-11-26\n\n---\n\n"
            "## Usage\n\n```\nkeep ¶\n```\n",
        )

    def test_truncated_page_ends_with_a_note(self) -> None:
        page: FetchData = {
            "requested_url": "https://a.test",
            "url": "https://a.test",
            "title": "Page",
            "published_at": "",
            "author": "",
            "content": "```\ncode\n```",
            "truncated": True,
        }
        self.assertTrue(
            output.format_fetch(page).endswith(
                "```\ncode\n```\n\n*Content truncated at the character limit.*\n"
            )
        )
        page["truncated"] = False
        self.assertNotIn("Content truncated", output.format_fetch(page))


if __name__ == "__main__":
    unittest.main()
