"""Reading a site that has no definition with a base that other sites already use.

A mirror, or another site on a known platform, needs nothing but a definition that names the base. This
finds out which one by letting each of them read the novel. It is what drafting a source does for an
administrator, except that nothing is saved: a match was checked against one novel only, so it is not a
source and is never registered as one.
"""

from __future__ import annotations

import logging
from threading import Event
from typing import Any

from scraper import extract_base, failure_kind
from scraper.failure import BLOCKED, EXHAUSTED, UNREACHABLE, status_code

from ...context import ctx
from ...exceptions import AbortedException
from ..crawling.crawler import Crawler
from .spec_tier import parse_spec

logger = logging.getLogger(__name__)

__all__ = ["PageMissed", "match_base"]


class PageMissed(RuntimeError):
    """No base was found, and one may be later: the site did not give out every page."""


def _is_missed(error: Exception) -> bool:
    """Whether *error* says nothing about the page, such as that there is none."""
    return (
        failure_kind(error) in (BLOCKED, EXHAUSTED, UNREACHABLE) or (status_code(error) or 0) >= 500
    )


def match_base(url: str, signal: Event | None = None) -> type[Crawler] | None:
    """A crawler for the site of the novel at *url*, or None when no base reads its chapters.

    Raises what the scraper raises when the page itself cannot be had.
    """
    root = ctx.config.crawler.spec_sources
    if root is None:
        return None

    from sourcelib.net.protocol import FetchError
    from sourcelib.net.scraper import ScraperFetcher
    from sourcelib.repository import normalise_host
    from sourcelib.tools.draft import draft

    missed: list[Exception] = []

    class PagesOnly(ScraperFetcher):
        def fetch(self, method: str, url: str, **options: Any) -> Any:
            try:
                return super().fetch(method, url, **options)
            except Exception as e:
                if _is_missed(e):
                    missed.append(e)
                raise

        def render(self, url: str, *, wait_for: str | None = None) -> Any:
            # A base that renders waits up to a minute for something other platforms never show, and
            # somebody is waiting for this novel.
            raise FetchError(f"{url} was not opened in a browser")

    host = normalise_host(url)
    with PagesOnly(session=ctx.scraper.open(extract_base(url), signal=signal)) as fetcher:
        result = draft(url, fetcher, root)

    if signal is not None and signal.is_set():
        raise AbortedException()  # it ends each attempt like any other failure
    if result.host != host:
        # The bases were tried on the new address, and the novel would be read from the old one.
        logger.warning(f"{host} has moved to {result.host}. Use the address of the novel there")
        return None
    if result.base is None:
        if missed:
            raise PageMissed(str(missed[0]))
        return None

    logger.info(f"No source for {host}, but base/{result.base}.yaml reads it")
    crawler = parse_spec(root, host, result.text, root / "base" / f"{result.base}.yaml")
    # Unknown on purpose. A published definition of this site will most likely name the same base, and
    # a version to compare with would make every chapter downloaded until then look out of date.
    setattr(crawler, "version", None)
    return crawler
