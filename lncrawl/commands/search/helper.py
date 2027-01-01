from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from difflib import SequenceMatcher
import logging
from threading import Event
from typing import TYPE_CHECKING

import questionary
from rich.markup import escape
from slugify import slugify

from ...context import ctx

if TYPE_CHECKING:
    from sourcelib.models import SearchResult

    from ...server.models import SourceItem

logger = logging.getLogger(__name__)


@dataclass
class CombinedSearchResult:
    """What several sources have under one title."""

    title: str
    novels: list["SearchResult"]


def prompt_query() -> str:
    return questionary.text(
        qmark="🔍",
        message="Search query:",
        validate=lambda x: (
            True if x and len(x.strip()) >= 2 else "Search query must be at least 2 characters long"
        ),
    ).unsafe_ask()


def perform_search(
    query: str,
    sources: list["SourceItem"],
    limit: int,
    concurrency: int,
    timeout: float,
) -> list[CombinedSearchResult]:
    """Perform the actual search across sources."""
    from ...services.system.taskman import TaskManager

    signal = Event()
    taskman = TaskManager(concurrency, signal=signal)

    logger.info(f'Searching {len(sources)} sources for "{query}"')
    futures = [
        taskman.submit_task(search_job, source, query, signal, timeout) for source in sources
    ]

    # Wait for all tasks to finish with progress
    answered = 0
    failed = 0
    records: list[SearchResult] = []
    try:
        for result in taskman.resolve(
            futures,
            unit="source",
            desc="Searching",
            signal=signal,
            timeout=timeout,
        ):
            answered += 1
            if result is None:
                failed += 1
            else:
                records += result
    except KeyboardInterrupt:
        signal.set()
    except FutureTimeout:
        logger.warning(
            f"{len(sources) - answered} of {len(sources)} sources did not answer "
            f"within {timeout:.0f}s; raise --timeout to wait longer"
        )
    except Exception:
        logger.error("Failed to perform search!", exc_info=ctx.logger.is_info)
    finally:
        signal.set()
        taskman.shutdown()

    if failed:
        hint = "" if ctx.logger.is_info else "; run `lncrawl -ll search` to see why"
        logger.warning(f"{failed} of {len(sources)} sources failed{hint}")

    # Combine the search results
    combined: dict[str, list[SearchResult]] = {}
    for item in records:
        item.title = item.title.strip()
        item.info = item.info.strip()
        key = slugify(item.title)
        if len(key) <= 2:
            continue
        # Several addresses of one site give the same results.
        same = combined.setdefault(key, [])
        if all(item.url != other.url for other in same):
            same.append(item)

    # Process combined search results
    results: list[CombinedSearchResult] = []
    for novels in combined.values():
        novels.sort(key=lambda x: x.url)
        results.append(CombinedSearchResult(title=novels[0].title, novels=novels))

    # slugify makes a hyphen of a straight apostrophe, but not of a curly one
    def slug(text: str) -> str:
        return slugify(text.replace("'", "").replace("’", ""))

    wanted = slug(query)

    def relevance(x: CombinedSearchResult) -> tuple[bool, float, int]:
        """Contains the query from a word start, similarity to it, then number of sources"""
        title = slug(x.title)
        ratio = SequenceMatcher(a=title, b=wanted).ratio()
        return f"-{wanted}" not in f"-{title}", -ratio, -len(x.novels)

    results.sort(key=relevance)

    return results[:limit]


def search_job(
    source: "SourceItem", query: str, signal: Event, timeout: float
) -> list["SearchResult"] | None:
    """The results of one source, or None if it failed"""
    url = source.url
    try:
        # A stalled request holds a worker, and the exit, for as long as its own timeout.
        crawler = ctx.sources.init_crawler(url, timeout=min(timeout, 30), probe=True)
        original_signal = crawler.scraper.signal
        crawler.scraper.signal = signal
        try:
            results = crawler.search(query)
        finally:
            crawler.scraper.signal = original_signal
            crawler.close()
    except Exception as e:
        logger.info(f"[red]{url}[/red] {escape(repr(e))}")
        return None

    logger.info(f"[green]{url}[/green] Found {len(results)} results")
    return results
