from __future__ import annotations

import os
from typing import Final

from . import FetchData, JsonObject, SearchData, SearchResult, WebError
from .markdown import FENCE_START, close_raw_block, leaves_raw_block_open
from .text import sanitize_text
from .transport import post_json

API_BASE: Final = "https://api.exa.ai"
# A highlight joins the passages it quotes with this paragraph.
ELISION: Final = "\n\n...\n\n"

# Results beyond the tenth cost extra.
SEARCH_RESULTS: int = 10


def unavailable() -> str | None:
    return None if os.environ.get("EXA_API_KEY") else "EXA_API_KEY is not set"


def post(path: str, payload: JsonObject) -> JsonObject:
    reason = unavailable()
    if reason is not None:
        raise WebError(reason)
    return post_json(API_BASE + path, payload, {"x-api-key": os.environ["EXA_API_KEY"]}, "Exa")


def continues_raw_block(passage: str, following: str) -> bool:
    """Whether `passage` leaves a raw block open that the first fence of `following` closes."""
    if not leaves_raw_block_open(passage):
        return False
    lines = following.splitlines()
    fence = next((i for i, line in enumerate(lines) if FENCE_START.match(line)), None)
    if fence is None:
        return False
    return not leaves_raw_block_open(passage + ELISION + "\n".join(lines[: fence + 1]))


def close_elided_blocks(highlight: str) -> str:
    """Close the raw blocks of each passage, which may begin or end inside a code block: a fence
    left open would otherwise turn the passages after it into code. A passage left open continues
    into the next one when that closes it, as where the elision falls inside a code block or the
    code itself has a "..." line."""
    passages: list[str] = []
    for passage in highlight.split(ELISION):
        if passages and continues_raw_block(passages[-1], passage):
            passages[-1] += ELISION + passage
        else:
            passages.append(passage)
    return ELISION.join(close_raw_block(passage) for passage in passages)


def normalize_search(response: JsonObject, query: str) -> SearchData:
    raw_results = response.get("results")
    if not isinstance(raw_results, list):
        raise WebError("Exa search response did not contain results")
    results: list[SearchResult] = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        highlights = item.get("highlights")
        if not isinstance(highlights, list):
            highlights = []
        fragments = (sanitize_text(x).strip() for x in highlights if isinstance(x, str))
        excerpt = "\n\n".join(close_elided_blocks(x) for x in fragments if x)
        results.append(
            {
                "title": sanitize_text(item.get("title")) or "Untitled",
                "url": sanitize_text(item.get("url")),
                "published_at": sanitize_text(item.get("publishedDate")),
                "author": sanitize_text(item.get("author")),
                "excerpt": excerpt,
            }
        )
    return {"query": query, "results": results}


def content_error(response: JsonObject, url: str) -> WebError:
    statuses = response.get("statuses")
    if not isinstance(statuses, list):
        statuses = []
    for status in statuses:
        if not isinstance(status, dict) or status.get("status") != "error":
            continue
        detail = status.get("error")
        if not isinstance(detail, dict):
            detail = {}
        tag = sanitize_text(detail.get("tag")) or "content unavailable"
        http_status = detail.get("httpStatusCode")
        suffix = f" (HTTP {http_status})" if isinstance(http_status, int) else ""
        return WebError(f"could not fetch {url}: {tag}{suffix}")
    return WebError(f"Exa returned no content for {url}")


def normalize_fetch(response: JsonObject, requested_url: str, max_chars: int) -> FetchData:
    results = response.get("results")
    if not isinstance(results, list) or not results or not isinstance(results[0], dict):
        raise content_error(response, requested_url)
    item = results[0]
    text = item.get("text")
    content = sanitize_text(text).strip()
    if not content:
        raise content_error(response, requested_url)
    truncated = isinstance(text, str) and len(text) >= max_chars
    return {
        "requested_url": requested_url,
        "url": sanitize_text(item.get("url")) or requested_url,
        "title": sanitize_text(item.get("title")) or "Untitled",
        "published_at": sanitize_text(item.get("publishedDate")),
        "author": sanitize_text(item.get("author")),
        "content": close_raw_block(content) if truncated else content,
        "truncated": truncated,
    }


def search(query: str, limit: int) -> SearchData:
    query = query.strip()
    if not query:
        raise WebError("query must not be empty")
    response = post(
        "/search",
        {
            "query": query,
            "type": "auto",
            "numResults": limit,
            "contents": {"highlights": True},
        },
    )
    return normalize_search(response, query)


def fetch(url: str, max_chars: int, fresh: bool) -> FetchData:
    options: JsonObject = {"urls": [url], "text": {"maxCharacters": max_chars}}
    if fresh:
        options["maxAgeHours"] = 0
    response = post("/contents", options)
    return normalize_fetch(response, url, max_chars)
