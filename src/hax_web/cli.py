from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import sys
import time
from collections.abc import Callable, Sequence
from typing import Final, cast

from . import VERSION, Provider, SearchData, WebError, cache
from .output import (
    PARTIAL_PAGE_NOTE,
    Excerpt,
    format_fetch,
    format_search,
    is_incomplete,
    limit_agent_lines,
    page_excerpt,
    read_by_person,
    search_document,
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
# DeepSeek returns at most 50 results, and other providers fewer or at extra cost.
SEARCH_MAX_RESULTS: Final = 50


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
        "-n",
        "--limit",
        type=lambda value: positive_int(value, SEARCH_MAX_RESULTS),
        default=5,
        help="show this many results in full, and list the next few by title (default 5); more "
        "than one search returns at its base price, as past 10 from Exa, costs extra",
    )
    search_parser.add_argument(
        "--fresh", action="store_true", help="skip the saved results and search anew"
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


def cache_path(locate: Callable[[], pathlib.Path]) -> pathlib.Path | None:
    """The path `locate` gives, or None when there is no home directory to keep a cache in."""
    try:
        return locate()
    except RuntimeError:
        return None


def markdown_digest(markdown: str) -> str:
    return hashlib.sha256(markdown.encode()).hexdigest()


def load_results(path: pathlib.Path, query: str, shown: int, now: float) -> SearchData | None:
    """Recent saved results with at least `shown` of them, or all the search could find, whose
    Markdown copy is the one saved with them."""
    saved_json = cache.load(path, now, cache.SEARCH_REUSE_SECONDS)
    markdown = cache.load(path.with_suffix(".md"), now, cache.SEARCH_REUSE_SECONDS)
    if saved_json is None or markdown is None:
        return None
    try:
        saved = json.loads(saved_json)
    except ValueError:
        return None
    if not isinstance(saved, dict) or not isinstance(saved.get("search"), dict):
        return None
    results = saved["search"].get("results")
    requested = saved.get("requested")
    if not isinstance(results, list) or not isinstance(requested, int):
        return None
    # A save that stopped between its two files leaves a pair whose line ranges do not match.
    if saved.get("markdown_sha256") != markdown_digest(markdown):
        return None
    # File names are unique only as far as their short hash.
    if saved["search"].get("query") != query.strip():
        return None
    return cast(SearchData, saved["search"]) if shown <= max(len(results), requested) else None


def search_results(provider: Provider, args: argparse.Namespace) -> tuple[SearchData, str | None]:
    """The results, from the saved ones when they are recent, hold enough, and --fresh is not given,
    and the path of their Markdown copy. A search asks for as many results as the provider returns
    at its base price, so that more can be shown without searching again."""
    path = cache_path(lambda: cache.search_path(provider_name(provider), args.query))
    data = None
    if path is not None and not args.fresh:
        data = load_results(path, args.query, args.limit, time.time())
    if data is None:
        requested = max(args.limit, provider.SEARCH_RESULTS)
        data = provider.search(args.query, requested)
        if path is not None:
            markdown = search_document(data)[0]
            saved = {"requested": requested, "markdown_sha256": markdown_digest(markdown)}
            try:
                cache.save(path.with_suffix(".md"), markdown)
            except OSError as error:
                print(f"hax-web: cannot save the results: {error}", file=sys.stderr)
                path = None
            else:
                # Without the JSON, the Markdown still serves this output; only reuse is lost.
                try:
                    cache.save(path, json.dumps({**saved, "search": data}, ensure_ascii=False))
                except OSError as error:
                    print(f"hax-web: cannot save the results: {error}", file=sys.stderr)
    return data, None if path is None else str(path.with_suffix(".md"))


def fetch_markdown(provider: Provider, url: str, args: argparse.Namespace) -> Excerpt:
    """The page as Markdown, from the saved copy when one is recent and --fresh is not given. A
    person at a terminal without --max-chars, or --full, gets it whole; other readers get its start
    and notes on where the rest is saved."""
    path = cache_path(lambda: cache.page_path(provider_name(provider), url))
    document = None if args.fresh or path is None else cache.load(path, time.time())
    if document is None:
        document = format_fetch(provider.fetch(url, PAGE_MAX_CHARS, args.fresh))
        try:
            if path is not None:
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


def require_utf8(value: str, name: str) -> None:
    """Reject an argument with bytes that are not UTF-8, which Python keeps as lone surrogates."""
    try:
        value.encode()
    except UnicodeEncodeError:
        raise WebError(f"{name} is not valid UTF-8") from None


def main(argv: Sequence[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.command == "providers":
        sys.stdout.write(describe_providers())
        return
    if args.command == "search":
        require_utf8(args.query, "query")
    else:
        require_utf8(args.url, "URL")
    provider = select_provider(args.provider)
    # Every search and fetch checks for expired pages, so they go even when none is fetched anew.
    cache.prune(time.time())
    notes = ""
    keep_long_lines = False
    if args.command == "search":
        data, saved_path = search_results(provider, args)
        if args.json:
            shown: SearchData = {"query": data["query"], "results": data["results"][: args.limit]}
            rendered = json.dumps(shown, ensure_ascii=False, indent=2)
        else:
            rendered = format_search(data, args.limit, saved_path)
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
