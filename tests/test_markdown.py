from __future__ import annotations

import unittest

import support  # noqa: F401

from hax_web import markdown
from hax_web.markdown import Section


class RawBlockTests(unittest.TestCase):
    def test_closes_unterminated_raw_blocks(self) -> None:
        for value, closer in (
            ("```python\ncode", "```"),
            ("````\ncode\n```", "````"),
            ("~~~\ncode\n```", "~~~"),
            ("<!-- note", "-->"),
            ("<PRE class=x>\ncode", "</PRE>"),
            ("<script>\nlet x;\n</style", "</script>"),
            ("<?php echo 1;", "?>"),
            ("<!DOCTYPE html", ">"),
            ("<![CDATA[ data", "]]>"),
            ("- ```\n  code\n```", "```"),
            ("<div>\n\n```\ncode", "```"),
            ("- Install and\nrun this:\n\n  ```sh\n  pip install foo", "  ```"),
        ):
            with self.subTest(value=value):
                self.assertEqual(markdown.close_raw_block(value), value + "\n" + closer)

    def test_leaves_terminated_and_non_raw_blocks_unchanged(self) -> None:
        for value in (
            "```\ncode\n```",
            "~~~~\ncode\n~~~~~  ",
            "```inline` span",
            "    ```",
            "<!-- one line -->",
            "<pre>code</PRE>",
            "<div>\ntext",
            "<!--\n```\n-->",
            "- ```python\n  print(1)\n  ```",
            "- a\n\n  ```\n  code\n  ```\n- b",
            "> ```\n> code",
            "- ```python\n  print(1)",
            "- a\n  - <!-- note",
            "Paragraph\n2. ```\n   code",
            "<div>\n```\n</div>\n\nText",
            "<details>\n<summary>More</summary>\n```",
        ):
            with self.subTest(value=value):
                self.assertEqual(markdown.close_raw_block(value), value)

    def test_every_truncation_point_is_closed(self) -> None:
        document = (
            "# Title\n\nText with `code`.\n\n```c\nint x;\n```\n\n"
            "<!--\ncomment\n-->\n\n~~~~\n```\n~~~~\n\n<pre>\nx\n</pre>\n\n"
            "1. Step\n\n   ```sh\n   run\n   ```\n- ```\n  code\n  ```\n"
        )
        for cut in range(len(document) + 1):
            closed = markdown.close_raw_block(document[:cut])
            with self.subTest(cut=cut):
                self.assertIsNone(markdown.scan_raw_blocks(closed.splitlines())[1])


class HeadingTests(unittest.TestCase):
    def test_excerpt_headings_are_unchanged_without_h1(self) -> None:
        excerpt = "## Source heading\n\n### Detail"
        self.assertEqual(markdown.demote_excerpt_headings(excerpt), excerpt)

    def test_excerpt_headings_inside_list_code_are_unchanged(self) -> None:
        excerpt = "# Heading\n\n- ```sh\n  # comment\n  ```\n\n# Next"
        self.assertEqual(
            markdown.demote_excerpt_headings(excerpt),
            "## Heading\n\n- ```sh\n  # comment\n  ```\n\n## Next",
        )

    def test_excerpt_headings_inside_html_blocks_are_unchanged(self) -> None:
        excerpt = "# Heading\n\n<pre>\n# shell prompt\n</pre>"
        self.assertEqual(
            markdown.demote_excerpt_headings(excerpt),
            "## Heading\n\n<pre>\n# shell prompt\n</pre>",
        )


class CleanupTests(unittest.TestCase):
    def test_permalinks_are_dropped_outside_raw_blocks(self) -> None:
        value = "## Usage¶\nrun(args) ¶\nbreak¶  \nA ¶ in text\n```\ncode ¶\n```"
        self.assertEqual(
            markdown.strip_permalinks(value),
            "## Usage\nrun(args)\nbreak  \nA ¶ in text\n```\ncode ¶\n```",
        )
        spaced = "a" + " " * 20000 + "b ¶\n"
        self.assertEqual(markdown.strip_permalinks(spaced), "a" + " " * 20000 + "b\n")

    def test_leading_title_is_dropped_only_when_repeated(self) -> None:
        for value, expected in (
            ("# Page\n\nText", "Text"),
            ("Page\n\nText", "Text"),
            ("\n## Page\nText", "Text"),
            ("# Page #\nText", "Text"),
            ("Pages\n\nText", "Pages\n\nText"),
            ("Page\nis a word.", "Page\nis a word."),
            ("Page\n====\nText", "Page\n====\nText"),
            ("# Page", "# Page"),
        ):
            with self.subTest(value=value):
                self.assertEqual(markdown.drop_leading_title(value, "Page"), expected)


def lines_of(value: str) -> list[str]:
    return value.splitlines(keepends=True)


class OutlineTests(unittest.TestCase):
    def test_lists_the_main_sections_from_the_start_line_with_their_lines(self) -> None:
        page = lines_of("# Page\nintro\n## A\na\n## B\n### B1\nb\n## C\nc\n")
        self.assertEqual(
            markdown.outline(page, 2),
            [Section("A", 3, 4), Section("B", 5, 7), Section("C", 8, 9)],
        )

    def test_adds_the_next_level_when_the_main_one_has_few_sections(self) -> None:
        page = lines_of("## Reference\n### get\nx\n### put\ny\n## Notes\nz\n")
        self.assertEqual(
            markdown.outline(page, 0),
            [
                Section("Reference", 1, 5),
                Section("get", 2, 3),
                Section("put", 4, 5),
                Section("Notes", 6, 7),
            ],
        )

    def test_level_one_counts_only_without_deeper_headings(self) -> None:
        # As DeepSeek returns code: unfenced, with comments that read as level-1 headings.
        page = lines_of("# Page\n## Usage\nrun()\n# Expected output:\n#     42\n## Notes\nn\n")
        self.assertEqual(
            markdown.outline(page, 1), [Section("Usage", 2, 5), Section("Notes", 6, 7)]
        )
        page = lines_of("# One\na\n# Two\nb\n")
        self.assertEqual(markdown.outline(page, 0), [Section("One", 1, 2), Section("Two", 3, 4)])

    def test_heading_text_drops_only_a_real_closing_sequence(self) -> None:
        for rest, text in (
            (" Title ##", "Title"),
            (" C#", "C#"),
            (" ##", ""),
            (" Title #  ", "Title"),
            (" " * 20000 + "Title", "Title"),
        ):
            with self.subTest(rest=rest[:30]):
                self.assertEqual(markdown.heading_text(rest), text)

    def test_reads_heading_text_and_skips_headings_in_code(self) -> None:
        page = lines_of("```\n# not a heading\n```\n#  Real   title ##\n# C#\n#\n")
        self.assertEqual(
            markdown.outline(page, 0), [Section("Real title", 4, 4), Section("C#", 5, 6)]
        )
        self.assertEqual(markdown.outline(page, 6), [])


if __name__ == "__main__":
    unittest.main()
