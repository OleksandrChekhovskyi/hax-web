from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import urllib.parse
from typing import Final, NamedTuple, TextIO

from . import FetchData, SearchData, SearchResult, WebError
from .markdown import (
    close_raw_block,
    demote_excerpt_headings,
    drop_leading_title,
    outline,
    strip_permalinks,
)
from .text import sanitize_text

ISO_TIMESTAMP: Final = re.compile(r"(\d{4}-\d{2}-\d{2})T[\d:.]+(?:Z|[+-]\d{2}:?\d{2})?")

# Results after those shown in full are listed by title up to this many, keeping the output short
# when a provider returns dozens.
SEARCH_LISTED_RESULTS: Final = 5

# Ends a saved page that the provider returned only in part.
INCOMPLETE_NOTE: Final = "*The page continues beyond what the provider returned.*"
# The same, among the notes on stderr, where it survives a filter such as grep.
PARTIAL_PAGE_NOTE: Final = "[The provider returned only part of this page.]\n"

# Sections beyond these are counted rather than listed, and longer titles are cut, keeping the note
# to a few lines.
OUTLINE_MAX_SECTIONS: Final = 20
OUTLINE_TITLE_MAX_CHARS: Final = 60

# Legacy: hax before 0.8.0 cuts tool output lines at 500 bytes. Remove the line splitting once that
# version is the oldest supported.
AGENT_LINE_BYTES: Final = 480


def markdown_label(value: object) -> str:
    text = " ".join(sanitize_text(value).split())
    return re.sub(r"([\\`*_\[\]<>#|])", r"\\\1", text)


def display_url(value: object) -> str:
    return urllib.parse.quote(sanitize_text(value), safe=":/?#[]@!$&'()*+,;=%")


def split_long_line(line: str, max_bytes: int) -> list[str]:
    chunks = []
    while len(line.encode()) > max_bytes:
        bytes_used = 0
        cut = 0
        for index, char in enumerate(line):
            char_bytes = len(char.encode())
            if bytes_used + char_bytes > max_bytes:
                break
            bytes_used += char_bytes
            cut = index + 1

        whitespace = max(line.rfind(" ", 0, cut), line.rfind("\t", 0, cut))
        if whitespace > 0 and len(line[:whitespace].encode()) >= max_bytes // 2:
            chunks.append(line[:whitespace])
            line = line[whitespace + 1 :]
        else:
            chunks.append(line[:cut])
            line = line[cut:]
    chunks.append(line)
    return chunks


def limit_agent_lines(value: str) -> str:
    if os.environ.get("AI_AGENT") != "hax":
        return value
    lines = []
    for line in value.splitlines():
        lines.extend(split_long_line(line, AGENT_LINE_BYTES))
    suffix = "\n" if value.endswith("\n") else ""
    return "\n".join(lines) + suffix


def markdown_formatter() -> str | None:
    """The path of a hax on PATH that has `--md`, or None."""
    hax = shutil.which("hax")
    if hax is None:
        return None
    # Empty stdin makes `--md` print nothing and succeed; an older hax rejects the option.
    try:
        probe = subprocess.run(
            [hax, "--md", "-"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        return None
    return hax if probe.returncode == 0 else None


def read_by_person(stream: TextIO) -> bool:
    # A dumb terminal shows no escapes, and agents that run commands in a terminal often use one.
    return stream.isatty() and os.environ.get("TERM") != "dumb"


def write_markdown(value: str, no_render: bool, keep_long_lines: bool = False) -> None:
    """Write Markdown to stdout, formatted for a person at a terminal. `keep_long_lines` skips the
    line splitting for hax, which output piped into a search must not have."""
    hax = None if no_render or not read_by_person(sys.stdout) else markdown_formatter()
    if hax is None:
        sys.stdout.write(value if keep_long_lines else limit_agent_lines(value))
        return
    # hax formats for the terminal it writes to, so it takes stdout itself.
    sys.stdout.flush()
    result = subprocess.run([hax, "--md"], input=value, encoding="utf-8", check=False)
    if result.returncode != 0:
        raise WebError(f"hax --md exited with status {result.returncode}")


def display_date(value: str) -> str:
    timestamp = ISO_TIMESTAMP.fullmatch(value.strip())
    return timestamp[1] if timestamp else value


def metadata_line(url: str, published_at: str, author: str) -> str:
    """The source, date, and author as one line, which a Markdown renderer keeps together."""
    fields = []
    if url:
        fields.append(f"Source: <{display_url(url)}>")
    if published_at:
        fields.append(f"Published: {markdown_label(display_date(published_at))}")
    if author:
        fields.append(f"Author: {markdown_label(author)}")
    return " · ".join(fields)


def result_lines(index: int, result: SearchResult) -> list[str]:
    lines = [f"# {index}. {markdown_label(result['title'])}"]
    metadata = metadata_line(result["url"], result["published_at"], result["author"])
    if metadata:
        lines.append(metadata)
    if result["excerpt"]:
        lines.extend(["", strip_permalinks(demote_excerpt_headings(result["excerpt"]))])
    return lines


def search_document(data: SearchData) -> tuple[str, list[tuple[int, int]]]:
    """Every result in full as Markdown, and the first and last line of each, numbered from 1."""
    text = f"Search results: {markdown_label(data['query'])}"
    if not data["results"]:
        text += "\n\nNo results."
    newlines = 0
    ranges = []
    for index, result in enumerate(data["results"], 1):
        separator = "\n\n---\n\n" if index > 1 else "\n\n"
        block = "\n".join(result_lines(index, result))
        first = newlines + separator.count("\n") + 1
        newlines += separator.count("\n") + block.count("\n")
        ranges.append((first, newlines + 1))
        text += separator + block
    return text + "\n", ranges


def result_summary(index: int, result: SearchResult, lines: tuple[int, int] | None) -> str:
    fields = [markdown_label(result["title"])]
    if result["url"]:
        fields.append(f"<{display_url(result['url'])}>")
    if result["published_at"]:
        fields.append(markdown_label(display_date(result["published_at"])))
    if lines is not None:
        fields.append(f"lines {lines[0]}–{lines[1]}")
    return f"{index}. {' · '.join(fields)}"


def format_search(data: SearchData, shown: int | None = None, saved_path: str | None = None) -> str:
    """Search results as Markdown: the first `shown` in full, or all when it is None, and the next
    few by title, with their lines in the Markdown saved at `saved_path`, then a count of the
    rest."""
    document, ranges = search_document(data)
    results = data["results"]
    if shown is None or shown >= len(results):
        return document
    parts = ["\n".join(document.split("\n")[: ranges[shown - 1][1]]), "", "---", ""]
    if saved_path is None:
        parts.append("More results:")
    else:
        parts.append(f"More results, in full in `{saved_path}`:")
    parts.append("")
    listed = results[shown : shown + SEARCH_LISTED_RESULTS]
    for index, result in enumerate(listed, shown + 1):
        lines = None if saved_path is None else ranges[index - 1]
        parts.append(result_summary(index, result, lines))
    unlisted = len(results) - shown - len(listed)
    if unlisted and saved_path is not None:
        parts.extend(["", f"[{unlisted} more results, only in the saved file]"])
    elif unlisted:
        parts.extend(["", f"[{unlisted} more results; a larger -n shows them]"])
    return "\n".join(parts) + "\n"


def format_fetch(page: FetchData) -> str:
    content = drop_leading_title(strip_permalinks(page["content"]), page["title"])
    lines = [f"# {markdown_label(page['title'])}", ""]
    lines.append(metadata_line(page["url"], page["published_at"], page["author"]))
    lines.extend(["", "---", "", content])
    if page["truncated"]:
        lines.extend(["", INCOMPLETE_NOTE])
    return "\n".join(lines) + "\n"


def is_incomplete(document: str) -> bool:
    return document.rstrip("\n").endswith(INCOMPLETE_NOTE)


def sections_note(lines: list[str], start: int) -> str | None:
    sections = outline(lines, start)
    if not sections:
        return None
    listed = []
    for section in sections[:OUTLINE_MAX_SECTIONS]:
        title = section.title
        if len(title) > OUTLINE_TITLE_MAX_CHARS:
            title = title[: OUTLINE_TITLE_MAX_CHARS - 1] + "…"
        listed.append(f"{title} {section.first_line}–{section.last_line}")
    unlisted = len(sections) - len(listed)
    more = f" · {unlisted} more" if unlisted else ""
    return f"[Later sections, by line: {' · '.join(listed)}{more}]"


class Excerpt(NamedTuple):
    text: str
    notes: str  # empty when `text` is the whole page


def page_excerpt(document: str, max_chars: int, saved_path: str | None) -> Excerpt:
    """The start of a fetched page in whole lines within `max_chars`, and notes on the lines shown,
    where the whole page is saved, and the sections after them, with line numbers in the saved
    file. A page within `max_chars` comes back whole, without notes."""
    if len(document) <= max_chars:
        return Excerpt(document, "")
    # Lines end only at newlines, as tools reading the saved file count them; splitlines() would
    # also end them at the Unicode separators that pages contain.
    lines = re.findall(r"[^\n]*\n|[^\n]+\Z", document)
    shown_lines = 0
    shown_chars = 0
    for line in lines:
        if shown_chars + len(line) > max_chars:
            break
        shown_lines += 1
        shown_chars += len(line)

    excerpt = "".join(lines[:shown_lines])
    shown = f"Showing lines 1–{shown_lines} of {len(lines)}."
    # A long line, as a paragraph can be, would otherwise leave little of the page shown, perhaps
    # no more than its title.
    if not shown_lines or shown_chars < max_chars // 2:
        excerpt += lines[shown_lines][: max_chars - shown_chars]
        shown_lines += 1
        shown = f"Showing lines 1–{shown_lines} of {len(lines)}, line {shown_lines} only in part."
    if saved_path is None:
        rest = "The rest could not be saved; fetch again with a larger --max-chars to see it."
    else:
        rest = f"Full page: {saved_path}"
    notes = [f"[{shown} {rest}]\n"]
    if is_incomplete(document):
        notes.append(PARTIAL_PAGE_NOTE)
    sections = sections_note(lines, shown_lines)
    if sections is not None:
        notes.append(sections + "\n")
    return Excerpt(close_raw_block(excerpt.rstrip("\n")) + "\n", "".join(notes))
