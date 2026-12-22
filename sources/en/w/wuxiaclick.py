# -*- coding: utf-8 -*-
from __future__ import annotations

from html import escape
import json
import logging
from typing import Any, Iterable
from urllib.parse import quote

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import require

logger = logging.getLogger(__name__)
home_url = "https://wuxia.click/"
cover_url = "https://cdn.wuxiaworld.eu/"

# Search and browse pages hold 24 novels, the table of contents 100 chapters.
MAX_SEARCH_RESULTS = 50
MAX_LIST_PAGES = 100
MAX_TOC_PAGES = 100

STATUS_MAP = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}


def _next_data(soup: PageSoup) -> dict[str, Any]:
    # Every page carries its data in <script id="__NEXT_DATA__">.
    script = soup.find("script", {"id": "__NEXT_DATA__"})
    raw = (script.string or script.get_text() or "") if script else ""
    if not raw:
        raise LNException("No __NEXT_DATA__ payload")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise LNException("Invalid __NEXT_DATA__ payload")
    return data


def _cover(key: str, size: int) -> str | None:
    if not key:
        return None
    return f"{cover_url}{key}-{size}.webp"


def _novel_url(slug: str) -> str:
    return home_url + "novel/" + slug


def _info(novel: dict[str, Any]) -> str:
    parts: list[str] = []
    if novel.get("status"):
        parts.append(str(novel["status"]).capitalize())
    parts.append(f"{novel.get('chapterCount') or 0} chapters")
    if novel.get("latestChapterTitle"):
        parts.append("Latest: {}".format(novel["latestChapterTitle"]))
    return ", ".join(parts)


class WuxiaClick(CrawlerTemplate):
    base_url = ["https://wuxia.click/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def search(self, query: str) -> Iterable[SearchResult]:
        results: list[SearchResult] = []
        seen = set()
        page = 1
        total_pages = 1
        while len(results) < MAX_SEARCH_RESULTS and page <= total_pages and page <= MAX_LIST_PAGES:
            url = home_url + "search/" + quote(query, safe="")
            if page > 1:
                url += f"?page={page}"
            props = _next_data(self.scraper.get_soup(url))["props"]["pageProps"]
            result = props.get("result") or {}
            items = result.get("items") or []
            total_pages = result.get("totalPages") or 1
            if not items:
                break
            for novel in items:
                slug = novel.get("slug")
                # MTL novels are excluded from search.
                if not slug or novel.get("isMtl") or slug in seen:
                    continue
                seen.add(slug)
                results.append(
                    SearchResult(
                        title=novel.get("title") or "",
                        url=_novel_url(slug),
                        info=_info(novel),
                        cover=_cover(novel.get("coverKey"), 240),
                    )
                )
            page += 1
        return results[:MAX_SEARCH_RESULTS]

    def read_novel(self, novel: Novel) -> None:
        data = _next_data(self.scraper.get_soup(novel.url))
        props = data["props"]["pageProps"]
        novel_data = props["novel"]

        novel.title = require(novel_data["title"], "novel title", novel.url)
        logger.info("Novel title: %s", novel.title)

        novel.author = (novel_data.get("author") or {}).get("name") or ""
        logger.info("Novel author: %s", novel.author)

        novel.cover_url = _cover(novel_data.get("coverKey"), 480) or ""
        logger.info("Novel cover: %s", novel.cover_url)

        novel.synopsis = novel_data.get("description") or ""
        novel.alternative_titles = [t for t in novel_data.get("altTitles") or [] if t]
        novel.status = STATUS_MAP.get(
            (novel_data.get("status") or "").lower(), NovelStatus.unknown.value
        )
        novel.is_adult = bool(novel_data.get("isAdult"))
        if novel_data.get("isMtl"):
            novel.is_mtl = True
        novel.genres = [g["name"] for g in novel_data.get("genres") or [] if g.get("name")]
        novel.tags = [t["name"] for t in novel_data.get("tags") or [] if t.get("name")]
        logger.info("Novel tags: %s", novel.tags)

        self._read_chapter_list(
            novel,
            novel_data["slug"],
            props.get("toc") or {},
            data.get("buildId"),
        )

    def _read_chapter_list(
        self,
        novel: Novel,
        slug: str,
        toc: dict[str, Any],
        build_id: Any,
    ) -> None:
        # The first TOC page is in the novel page; the rest come from the
        # Next.js data route (100 chapters per page), HTML pages as fallback.
        chapters: dict[Any, str] = {}
        page = 1
        total_pages = len(toc.get("ranges") or []) or 1
        while True:
            added = 0
            for item in toc.get("items") or []:
                number = item.get("number")
                if number is None or number in chapters:
                    continue
                chapters[number] = item.get("title") or ""
                added += 1
            if not added or page >= total_pages or page >= MAX_TOC_PAGES:
                break
            page += 1
            toc = self._toc_page(slug, page, build_id)

        if not chapters:
            raise LNException("No chapters found in the table of contents")

        # Chapter URLs use the site chapter number, ids follow reading order.
        for index, number in enumerate(sorted(chapters), start=1):
            novel.chapters.append(
                Chapter(
                    id=index,
                    title=chapters[number],
                    url=f"{home_url}chapter/{slug}-{number}",
                )
            )
        logger.info("Found %d chapters", len(novel.chapters))

    def _toc_page(self, slug: str, page: int, build_id: Any) -> dict[str, Any]:
        if build_id:
            try:
                data = self.scraper.get_json(
                    f"{home_url}_next/data/{build_id}/novel/{slug}.json?page={page}"
                )
                toc = data["pageProps"]["toc"]
                if isinstance(toc, dict):
                    return toc
            except Exception:
                logger.debug("Next data route failed, falling back to HTML", exc_info=True)
        data = _next_data(self.scraper.get_soup(f"{home_url}novel/{slug}?page={page}"))
        toc = data["props"]["pageProps"]["toc"]
        if not isinstance(toc, dict):
            raise LNException("Invalid table of contents payload")
        return toc

    def download_chapter(self, chapter: Chapter) -> None:
        props = _next_data(self.scraper.get_soup(chapter.url))["props"]["pageProps"]
        paragraphs = ((props.get("data") or {}).get("chapter") or {}).get("paragraphs") or []
        chapter.body = "".join(
            f"<p>{escape(p.strip(), quote=False)}</p>" for p in paragraphs if p and p.strip()
        )
