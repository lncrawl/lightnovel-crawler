"""Reading a site that has no definition with a base that other sites already use.

A mirror, or another site on a known platform, needs nothing but a definition that names the base. This
finds out which one by letting each of them read the novel. It is what drafting a source does for an
administrator, except that nothing is saved: a match was checked against one novel only, so it is not a
source and is never registered as one.
"""

from __future__ import annotations

import logging
from typing import Any

from scraper import extract_base

from ...context import ctx
from ...core import Crawler
from .spec_tier import available, parse_spec

logger = logging.getLogger(__name__)

__all__ = ["match_base"]


def match_base(url: str) -> type[Crawler] | None:
    """A crawler for the site of the novel at *url*, or None when no base reads its chapters.

    Raises what the scraper raises when the page itself cannot be had.
    """
    root = ctx.config.crawler.spec_sources
    if root is None or not available():
        return None

    from sourcelib.net.protocol import FetchError  # type: ignore[import-not-found]
    from sourcelib.net.scraper import ScraperFetcher  # type: ignore[import-not-found]
    from sourcelib.repository import normalise_host  # type: ignore[import-not-found]
    from sourcelib.tools.draft import draft  # type: ignore[import-not-found]

    class PagesOnly(ScraperFetcher):
        def render(self, url: str, *, wait_for: str | None = None) -> Any:
            # A base that renders waits up to a minute for something other platforms never show, and
            # somebody is waiting for this novel.
            raise FetchError(f"{url} was not opened in a browser")

    host = normalise_host(url)
    with PagesOnly(session=ctx.scraper.open(extract_base(url))) as fetcher:
        result = draft(url, fetcher, root)

    if result.host != host:
        # The bases were tried on the new address, and the novel would be read from the old one.
        logger.warning(f"{host} has moved to {result.host}. Use the address of the novel there")
        return None
    if result.base is None:
        return None

    logger.info(f"No source for {host}, but base/{result.base}.yaml reads it")
    crawler = parse_spec(root, host, result.text, root / "base" / f"{result.base}.yaml")
    # Unknown on purpose. A published definition of this site will most likely name the same base, and
    # a version to compare with would make every chapter downloaded until then look out of date.
    setattr(crawler, "version", None)
    return crawler
