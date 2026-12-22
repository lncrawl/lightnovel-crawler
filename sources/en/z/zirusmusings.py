from __future__ import annotations

import datetime
import json
import logging
import re
from typing import Any, Optional

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_SITE = "https://zirusmusings.net"
_LISTING_HOSTS = [_SITE, "https://lewd.zirusmusings.net"]
_NEXT_DATA = re.compile(r'<script[^>]*\sid=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>', re.DOTALL)


def _next_data(page: str) -> Any:
    match = _NEXT_DATA.search(page or "")
    raw = match.group(1) if match else ""
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _released(stamp: Optional[str]) -> Optional[datetime.date]:
    """Release date of a 'MM/DD/YYYY HH:MM:SS' stamp, None when missing or unparsable."""
    try:
        return datetime.datetime.strptime((stamp or "")[:10], "%m/%d/%Y").date()
    except (TypeError, ValueError):
        return None


class ZirusMusingsCrawler(CrawlerTemplate):
    base_url = [
        "https://zirusmusings.net/",
        "https://lewd.zirusmusings.net/",
    ]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog_cache: Optional[list[dict[str, Any]]] = None

    def _page_data(self, url: str) -> dict[str, Any]:
        data = _next_data(self.scraper.get(url).text)
        page = data.get("props", {}).get("pageProps") if isinstance(data, dict) else None
        if not isinstance(page, dict):
            raise LNException(f"Page data not found: {url}")
        return page

    def _catalog(self) -> list[dict[str, Any]]:
        """Series with at least one free chapter, in listing order, deduplicated by id."""
        if self._catalog_cache is not None:
            return self._catalog_cache
        seen: dict[str, dict[str, Any]] = {}
        for host in _LISTING_HOSTS:
            for s in self._page_data(f"{host}/series").get("seriesData") or []:
                seen.setdefault(s["seriesID"], s)
        self._catalog_cache = [s for s in seen.values() if s.get("publishedChapters")]
        return self._catalog_cache

    def _result(self, s: dict[str, Any]) -> SearchResult:
        info = f"{s['publishedChapters']} chapters"
        if s.get("ongoing"):
            info = "Ongoing, " + info
        return SearchResult(
            title=(s.get("name") or "").strip(),
            url=f"{_SITE}/series/{s['seriesID']}",
            info=info,
            cover=self.absolute_url(s["cover"], page_url=_SITE) if s.get("cover") else None,
        )

    def search(self, query: str) -> list[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        hits = [
            s
            for s in self._catalog()
            if q in (s.get("name") or "").lower()
            or q in (s.get("raw") or "").lower()
            or q in (s.get("author") or "").lower()
        ]
        return [self._result(s) for s in hits]

    def read_novel(self, novel: Novel) -> None:
        page = self._page_data(novel.url)
        d = page.get("data") or {}
        if not d.get("name"):
            raise LNException(f"Series not found: {novel.url}")
        sid = d["seriesID"]

        novel.title = d["name"].strip()
        novel.language = self.language
        novel.author = (d.get("author") or "").strip()
        if d.get("raw"):
            novel.alternative_titles = [d["raw"].strip()]
        if d.get("cover"):
            novel.cover_url = self.absolute_url(d["cover"], page_url=_SITE)
        novel.synopsis = (d.get("summary") or "").strip()
        novel.edition = "Light Novel" if d.get("type") == "lightnovel" else "Web Novel"
        novel.original_publisher = d.get("source") or ""
        novel.is_adult = bool(d.get("r18"))
        if d.get("ongoing"):
            novel.status = "Ongoing"
        elif d.get("complete"):
            novel.status = "Completed"
        else:
            novel.status = "Unknown"

        today = datetime.date.today()
        translators: list[str] = []
        locked = unreleased = 0
        for vi, vol in enumerate(d.get("volumes") or [], 1):
            vol_title = (vol.get("title") or "").strip()
            added = False
            for c in vol.get("chapters") or []:
                if c.get("translator") and c["translator"] not in translators:
                    translators.append(c["translator"])
                released = _released(c.get("published"))
                if released is None:
                    unreleased += 1
                    continue
                if released > today:
                    locked += 1
                    continue
                if not added:
                    novel.volumes.append(Volume(id=vi, title=vol_title))
                    added = True
                novel.chapters.append(
                    Chapter(
                        id=len(novel.chapters) + 1,
                        url=f"{_SITE}/series/{sid}/{vol['number']}/{c['chapter']}",
                        title=(c.get("title") or "").strip(),
                        volume=vi,
                    )
                )
        novel.translators = translators
        if locked or unreleased:
            logger.info(
                "%s: skipped %d early-access and %d unreleased chapter(s)",
                sid,
                locked,
                unreleased,
            )

    def download_chapter(self, chapter: Chapter) -> None:
        page = self._page_data(chapter.url)
        if page.get("kind") != "published" or not page.get("content"):
            raise LNException(f"Chapter is not free: {chapter.url}")
        chapter.body = re.sub(
            r'src="(/[^"]*)"', lambda m: f'src="{_SITE}{m.group(1)}"', page["content"]
        )
