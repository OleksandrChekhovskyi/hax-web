from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import urllib.parse
from typing import Final, TextIO

from . import FetchData, SearchData, WebError
from .markdown import demote_excerpt_headings, drop_leading_title, strip_permalinks
from .text import sanitize_text

ISO_TIMESTAMP: Final = re.compile(r"(\d{4}-\d{2}-\d{2})T[\d:.]+(?:Z|[+-]\d{2}:?\d{2})?")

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


def write_markdown(value: str, no_render: bool) -> None:
    hax = None if no_render or not read_by_person(sys.stdout) else markdown_formatter()
    if hax is None:
        sys.stdout.write(limit_agent_lines(value))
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


def format_search(data: SearchData) -> str:
    lines = [f"Search results: {markdown_label(data['query'])}"]
    if not data["results"]:
        lines.extend(["", "No results."])
    for index, result in enumerate(data["results"], 1):
        if index > 1:
            lines.extend(["", "---"])
        lines.extend(["", f"# {index}. {markdown_label(result['title'])}"])
        metadata = metadata_line(result["url"], result["published_at"], result["author"])
        if metadata:
            lines.append(metadata)
        if result["excerpt"]:
            excerpt = strip_permalinks(demote_excerpt_headings(result["excerpt"]))
            lines.extend(["", excerpt])
    return "\n".join(lines) + "\n"


def format_fetch(page: FetchData) -> str:
    content = drop_leading_title(strip_permalinks(page["content"]), page["title"])
    lines = [f"# {markdown_label(page['title'])}", ""]
    lines.append(metadata_line(page["url"], page["published_at"], page["author"]))
    lines.extend(["", "---", "", content])
    if page["truncated"]:
        lines.extend(["", "*Content truncated at the character limit.*"])
    return "\n".join(lines) + "\n"
