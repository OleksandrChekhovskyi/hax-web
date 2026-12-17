from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Sequence
from typing import Final

from . import VERSION, Provider, WebError, cache
from .output import (
    PARTIAL_PAGE_NOTE,
    Excerpt,
    format_fetch,
    format_search,
    is_incomplete,
    limit_agent_lines,
    page_excerpt,
    read_by_person,
    write_markdown,
)
from .providers import (
    PROVIDER_ENV,
    PROVIDERS,
    describe_providers,
    provider_name,
    select_provider,
)
from .urls import validate_public_url

# Fetch asks providers for pages up to this length: whole pages in practice, bounded so that a
# pathological one cannot fill memory or the cache.
PAGE_MAX_CHARS: Final = 500_000
SHOWN_MAX_CHARS: Final = 5000


def positive_int(value: str, maximum: int) -> int:
    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be an integer") from error
    if not 1 <= number <= maximum:
        raise argparse.ArgumentTypeError(f"must be between 1 and {maximum}")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hax-web", description="Search the web and fetch pages as Markdown."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--provider", choices=PROVIDERS, help=f"override {PROVIDER_ENV} and auto-detection"
    )
    common.add_argument("--json", action="store_true", help="write normalized JSON")
    common.add_argument("--no-render", action="store_true", help="do not format Markdown")
    commands = parser.add_subparsers(dest="command", required=True)

    search_parser = commands.add_parser("search", parents=[common], help="search the web")
    search_parser.add_argument("query")
    search_parser.add_argument(
        "-n", "--limit", type=lambda value: positive_int(value, 20), default=5
    )

    fetch_parser = commands.add_parser("fetch", parents=[common], help="fetch a URL as Markdown")
    fetch_parser.add_argument("url")
    length = fetch_parser.add_mutually_exclusive_group()
    length.add_argument(
        "--max-chars",
        type=lambda value: positive_int(value, PAGE_MAX_CHARS),
        help=f"show at most this much of a longer page, whose saved copy holds the rest (default "
        f"{SHOWN_MAX_CHARS}, or all of it on a terminal); with --json, return at most this much",
    )
    length.add_argument(
        "--full", action="store_true", help="show the whole page, as for searching it with grep"
    )
    fetch_parser.add_argument(
        "--fresh", action="store_true", help="skip the saved copy and request a live crawl"
    )

    commands.add_parser("providers", help="list providers and show which one is selected")
    return parser


def fetch_markdown(provider: Provider, url: str, args: argparse.Namespace) -> Excerpt:
    """The page as Markdown, from the saved copy when one is recent and --fresh is not given. A
    person at a terminal without --max-chars, or --full, gets it whole; other readers get its start
    and notes on where the rest is saved."""
    path = cache.page_path(provider_name(provider), url)
    now = time.time()
    document = None if args.fresh else cache.load(path, now)
    if document is None:
        document = format_fetch(provider.fetch(url, PAGE_MAX_CHARS, args.fresh))
        try:
            cache.save(path, document)
        except OSError as error:
            print(f"hax-web: cannot save the page: {error}", file=sys.stderr)
            path = None
    if args.max_chars is None and read_by_person(sys.stdout):
        return Excerpt(document, "")
    if args.full:
        return Excerpt(document, PARTIAL_PAGE_NOTE if is_incomplete(document) else "")
    shown_chars = args.max_chars or SHOWN_MAX_CHARS
    return page_excerpt(document, shown_chars, None if path is None else str(path))


def main(argv: Sequence[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.command == "providers":
        sys.stdout.write(describe_providers())
        return
    provider = select_provider(args.provider)
    # Every search and fetch checks for expired pages, so they go even when none is fetched anew.
    cache.prune(time.time())
    notes = ""
    keep_long_lines = False
    if args.command == "search":
        data = provider.search(args.query, args.limit)
        rendered = (
            json.dumps(data, ensure_ascii=False, indent=2) if args.json else format_search(data)
        )
    elif args.json:
        max_chars = args.max_chars or PAGE_MAX_CHARS
        data = provider.fetch(validate_public_url(args.url), max_chars, args.fresh)
        rendered = json.dumps(data, ensure_ascii=False, indent=2)
    else:
        rendered, notes = fetch_markdown(provider, validate_public_url(args.url), args)
        keep_long_lines = args.full
    output = rendered if rendered.endswith("\n") else rendered + "\n"
    try:
        if args.json:
            sys.stdout.write(output)
        else:
            write_markdown(output, args.no_render, keep_long_lines)
        sys.stdout.flush()
    finally:
        if notes:
            # On stderr, the notes reach an agent even when it filters the page through grep or
            # head, as it would otherwise never learn that the whole page is saved, or where.
            sys.stderr.write("\n" + limit_agent_lines(notes))


def run() -> None:
    try:
        main()
    except WebError as error:
        print(f"hax-web: {error}", file=sys.stderr)
        raise SystemExit(1) from None
    except BrokenPipeError:
        # Python flushes stdout again on exit, which would fail the same way and report it.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        raise SystemExit(0) from None
