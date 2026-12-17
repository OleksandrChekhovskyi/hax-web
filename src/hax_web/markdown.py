from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, NamedTuple


class Section(NamedTuple):
    """A heading and the lines it covers, numbered from 1, through the line before the next heading
    at its level or above."""

    title: str
    first_line: int
    last_line: int


class RawBlock(NamedTuple):
    """A fenced code or HTML block, whose lines are not Markdown until one matches `end`."""

    end: re.Pattern[str]
    closer: str


@dataclass
class Container:
    """The document or a list item, whose lines continue at `indent` columns or deeper."""

    indent: int
    block: RawBlock | None = None


FENCE_START: Final = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
LIST_MARKER: Final = re.compile(r" {0,3}(?:[-+*]|[0-9]{1,9}[.)])(?= |$)")
ATX_HEADING: Final = re.compile(r" {0,3}(#{1,6})(?=[ \t]|$)(.*)")


HTML_BLOCK_TAGS: Final = (
    "address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|"
    "details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|"
    "h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol|"
    "optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|th|thead|title|tr|"
    "track|ul"
)


HTML_BLOCKS: Final = (
    (
        re.compile(r" {0,3}<(pre|script|style|textarea)(?=[ \t>]|$)", re.I),
        re.compile(r"</(?:pre|script|style|textarea)>", re.I),
        r"</\1>",
    ),
    (re.compile(r" {0,3}<!--"), re.compile("-->"), "-->"),
    (re.compile(r" {0,3}<\?"), re.compile(r"\?>"), "?>"),
    (re.compile(r" {0,3}<![A-Za-z]"), re.compile(">"), ">"),
    (re.compile(r" {0,3}<!\[CDATA\["), re.compile(r"\]\]>"), "]]>"),
    (
        re.compile(rf" {{0,3}}</?(?:{HTML_BLOCK_TAGS})(?=[ \t>]|/>|$)", re.I),
        re.compile(r"^[ \t]*$"),
        "",
    ),
)


def open_raw_block(line: str) -> RawBlock | None:
    # A closer at the opener's indentation also closes the block when it is really inside a list
    # item that lazy continuation kept open.
    indent = line[: len(line) - len(line.lstrip(" "))]
    fence = FENCE_START.match(line)
    if fence is not None:
        marker, info = fence.groups()
        if marker[0] == "`" and "`" in info:
            return None
        end = re.compile(rf"^ {{0,3}}{marker[0]}{{{len(marker)},}}[ \t]*$")
        return RawBlock(end, indent + marker)
    for start, end, closer in HTML_BLOCKS:
        html = start.match(line)
        if html is None:
            continue
        if end.search(line):
            return None
        closer = html.expand(closer)
        return RawBlock(end, indent + closer if closer else "")
    return None


def list_item_indent(line: str) -> int:
    marker = LIST_MARKER.match(line)
    if marker is None:
        return 0
    text = line[marker.end() :]
    spaces = len(text) - len(text.lstrip(" "))
    return marker.end() + (spaces if 1 <= spaces <= 4 and text.strip() else 1)


def scan_raw_blocks(lines: Sequence[str]) -> tuple[list[bool], str | None]:
    """Flag lines inside raw blocks and return the line that closes a block left open, if any.

    A list item, with any raw block in it, ends at a nonblank line indented less than its content,
    so only top-level blocks need a closer. Keep it that way: list detection ignores paragraph
    interruption and lazy continuation, and a closer for a misdetected block would open one.
    """
    in_raw = []
    containers = [Container(0)]
    for line in lines:
        line = line.expandtabs(4)
        if line.strip():
            indent = len(line) - len(line.lstrip(" "))
            while indent < containers[-1].indent:
                containers.pop()
        container = containers[-1]
        content = line[container.indent :]
        if container.block is not None:
            in_raw.append(True)
            if container.block.end.search(content):
                container.block = None
            continue
        item_indent = list_item_indent(content)
        while item_indent:
            container = Container(container.indent + item_indent)
            containers.append(container)
            content = content[item_indent:]
            item_indent = list_item_indent(content)
        container.block = open_raw_block(content)
        in_raw.append(container.block is not None)

    block = containers[0].block if len(containers) == 1 else None
    return in_raw, block.closer if block is not None and block.closer else None


def leaves_raw_block_open(value: str) -> bool:
    return scan_raw_blocks(value.splitlines())[1] is not None


def close_raw_block(value: str) -> str:
    closer = scan_raw_blocks(value.splitlines())[1]
    return value if closer is None else value + "\n" + closer


def demote_excerpt_headings(value: str) -> str:
    lines = value.splitlines(keepends=True)
    in_raw = scan_raw_blocks(lines)[0]
    headings = []
    for index, (line, raw) in enumerate(zip(lines, in_raw)):
        heading = re.match(r"^ {0,3}(#{1,6})(?=[ \t]|$)", line)
        if heading is not None and not raw:
            headings.append((index, heading.start(1), heading.end(1)))

    if not any(end - start == 1 for _, start, end in headings):
        return value
    for index, start, end in headings:
        if end - start < 6:
            lines[index] = lines[index][:start] + "#" + lines[index][start:]
    return "".join(lines)


def drop_permalink(line: str) -> str:
    """`line` without a pilcrow that ends it, and the blanks before the pilcrow."""
    body = line.rstrip("\n")
    text = body.rstrip(" \t")
    if not text.endswith("¶"):
        return line
    return text[:-1].rstrip(" \t") + line[len(text) :]


def strip_permalinks(value: str) -> str:
    """Drop the pilcrow that documentation sites add after headings and definitions as a link to
    them, which pages turned into text keep as a stray character."""
    lines = value.splitlines(keepends=True)
    in_raw = scan_raw_blocks(lines)[0]
    return "".join(line if raw else drop_permalink(line) for line, raw in zip(lines, in_raw))


def heading_text(rest: str) -> str:
    """The text of an ATX heading from what follows its opening hashes, without the optional closing
    sequence: hashes that end the line after a space, or make up all of it."""
    text = rest.strip(" \t")
    unclosed = text.rstrip("#")
    if unclosed == text or (unclosed and unclosed[-1] not in " \t"):
        return text
    return unclosed.rstrip(" \t")


def drop_leading_title(value: str, title: str) -> str:
    """Drop the content's first line when it only repeats the page's title: as a heading, or as a
    paragraph of its own, which a following line would continue or underline."""
    first, newline, rest = value.lstrip("\n").partition("\n")
    heading = re.match(r" {0,3}#{1,6}(?=[ \t]|$)", first)
    text = heading_text(first[heading.end() :]) if heading else first
    standalone = heading is not None or not rest.split("\n", 1)[0].strip()
    return rest.lstrip("\n") if newline and standalone and text.strip() == title.strip() else value


def outline(lines: Sequence[str], start: int) -> list[Section]:
    """The main sections that begin at line index `start` or later: those at the shallowest heading
    level found there, and at the level below as well when that finds fewer than three. Level 1
    counts only on a page without deeper headings."""
    in_raw = scan_raw_blocks(lines)[0]
    headings = []
    for index, (line, raw) in enumerate(zip(lines, in_raw)):
        heading = ATX_HEADING.match(line)
        if heading is None or raw:
            continue
        title = " ".join(heading_text(heading[2]).split())
        if title:
            headings.append((index, len(heading[1]), title))
    # A fetched page's only real level-1 heading is usually its title, and code the provider left
    # unfenced turns comments into lookalikes. On pages with deeper headings, they neither list nor
    # end sections, since a comment ending one would cut it short.
    if any(level > 1 for _, level, _ in headings):
        headings = [heading for heading in headings if heading[1] > 1]

    later_levels = sorted({level for index, level, _ in headings if index >= start})
    if not later_levels:
        return []
    max_level = later_levels[0]
    top_count = sum(1 for index, level, _ in headings if index >= start and level == max_level)
    if top_count < 3 and len(later_levels) > 1:
        max_level = later_levels[1]

    # A section ends at the next heading at its level or above, which closes every deeper one.
    ends = [len(lines)] * len(headings)
    unclosed: list[int] = []
    for position, (index, level, _) in enumerate(headings):
        while unclosed and headings[unclosed[-1]][1] >= level:
            ends[unclosed.pop()] = index
        unclosed.append(position)
    return [
        Section(title, index + 1, ends[position])
        for position, (index, level, title) in enumerate(headings)
        if index >= start and level <= max_level
    ]
