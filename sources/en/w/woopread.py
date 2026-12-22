# -*- coding: utf-8 -*-
"""woopread.com — Next.js (SSR) translation aggregator.

Native scraping works, so no browser is used:

* ``GET /api/search?q=<q>&page=<n>``  search (JSON)
* ``GET /series/<slug>``              server-rendered metadata + full chapter list
* ``GET /series/<slug>/<chapter>``    server-rendered chapter body

The chapter list is embedded in the React Server Component payload
(``self.__next_f.push``); only the newest dozen links are in the DOM, so the
full list is read from that payload.
"""

import json
import logging
import re
from typing import Any, Iterable
from urllib.parse import quote, urlencode

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
    Volume,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_STATUSES = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "finished": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "dropped": NovelStatus.hiatus.value,
}

_EDITIONS = {
    "web novel": "Web Novel",
    "webnovel": "Web Novel",
    "wn": "Web Novel",
    "light novel": "Light Novel",
    "ln": "Light Novel",
    "lightnovel": "Light Novel",
    "raw": "Raw",
    "raw novel": "Raw",
}

_RSC_PUSH = re.compile(r'self\.__next_f\.push\(\[1,\s*"((?:[^"\\]|\\.)*)"\]\)')


class WoopReadCrawler(CrawlerTemplate):
    base_url = ["https://woopread.com/"]
    language = "en"
    can_search = True

    # -- helpers ------------------------------------------------------- #

    def _series_slug(self, url: str = "") -> str:
        url = url or self.novel_url
        match = re.search(r"/series/([^/?#]+)", url)
        return match.group(1) if match else ""

    def _search_result(self, item: dict[str, Any]) -> SearchResult:
        slug = str(item.get("slug") or "")
        info = " | ".join(
            str(value)
            for value in (
                item.get("author"),
                item.get("status") or item.get("releaseStatus"),
            )
            if value
        )
        cover = item.get("cover")
        return SearchResult(
            title=str(item.get("title") or "").strip(),
            url=f"{self.base_url[0]}series/{quote(slug)}",
            info=info,
            cover=self.absolute_url(str(cover)) if cover else None,
        )

    def _labeled(self, soup: PageSoup, label: str) -> list[str]:
        """Values of the ``<span>Label:</span> <value>`` rows on a series page."""
        values: list[str] = []
        for row in soup.select("div.mb-4"):
            span = row.find("span")
            if not span or span.tag is None:
                continue
            if span.get_text(strip=True).rstrip(":").strip().lower() != label.lower():
                continue
            for node in row.find_all(["a", "span"]):
                if node.tag is span.tag:
                    continue
                text = node.get_text(" ", strip=True)
                if text and text not in values:
                    values.append(text)
        return values

    @staticmethod
    def _rsc_chapters(soup: PageSoup) -> list[dict[str, Any]]:
        """Pull the full chapter array out of the RSC flight payload."""
        data = ""
        for script in soup.find_all("script"):
            text = script.string or script.get_text() or ""
            for raw in _RSC_PUSH.findall(text):
                try:
                    data += json.loads(f'"{raw}"')
                except ValueError:
                    continue
        if not data:
            return []

        marker = data.find('"chapters":')
        if marker < 0:
            return []
        start = data.find("[", marker)
        if start < 0:
            return []

        depth = 0
        in_string = False
        escaped = False
        for index in range(start, len(data)):
            char = data[index]
            if escaped:
                escaped = False
                continue
            if char == "\\":
                escaped = True
                continue
            if char == '"':
                in_string = not in_string
                continue
            if in_string:
                continue
            if char == "[":
                depth += 1
            elif char == "]":
                depth -= 1
                if depth == 0:
                    try:
                        parsed = json.loads(data[start : index + 1])
                    except ValueError:
                        return []
                    if isinstance(parsed, list):
                        return [item for item in parsed if isinstance(item, dict)]
                    return []
        return []

    # -- Crawler API --------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if len(query) < 3:
            return []
        params = urlencode({"q": query, "page": 1})
        data = self.scraper.get_json(f"{self.base_url[0]}api/search?{params}") or {}
        novels = data.get("novels") if isinstance(data, dict) else []
        return [self._search_result(n) for n in (novels or []) if isinstance(n, dict)][:10]

    def read_novel(self, novel: Novel) -> None:
        series_slug = self._series_slug(novel.url)
        if not series_slug:
            raise LNException(f"Cannot determine series slug from {novel.url!r}")
        series_url = f"{self.base_url[0]}series/{quote(series_slug)}"
        soup = self.scraper.get_soup(series_url)

        heading = soup.select_one("h1")
        if heading:
            novel.title = heading.get_text(" ", strip=True)

        cover = soup.select_one('meta[property="og:image"]')
        if cover and cover.get("content"):
            novel.cover_url = self.absolute_url(str(cover.get("content") or ""))

        siblings = soup.select("h1 + p")
        alt_titles = [p.get_text(" ", strip=True) for p in siblings if p.get_text(strip=True)]
        if alt_titles:
            novel.alternative_titles = alt_titles

        authors = self._labeled(soup, "Author")
        if authors:
            novel.author = ", ".join(authors)

        translators = self._labeled(soup, "Translator")
        if translators:
            novel.translators = translators

        statuses = self._labeled(soup, "Status")
        if statuses:
            novel.status = _STATUSES.get(statuses[0].lower(), NovelStatus.unknown.value)

        types = self._labeled(soup, "Type")
        edition = _EDITIONS.get(types[0].lower()) if types else None
        if edition:
            novel.edition = edition

        genres = [
            a.get_text(" ", strip=True)
            for a in soup.select('a[href*="/browse?genres="]')
            if a.get_text(strip=True)
        ]
        tags = [
            a.get_text(" ", strip=True)
            for a in soup.select('a[href*="/browse?tags="]')
            if a.get_text(strip=True)
        ]
        novel.genres = genres
        novel.tags = tags

        description = soup.select_one("#novel-description-content")
        if description:
            paragraphs = [p.get_text(" ", strip=True) for p in description.select("p")]
            novel.synopsis = "\n".join(x for x in paragraphs if x) or (
                description.get_text(" ", strip=True)
            )

        chapters = self._rsc_chapters(soup)
        if not chapters:
            # Fallback: the dozen chapter links present in the rendered DOM.
            seen = set()
            for a in soup.select('a[href*="/series/"][href*="/chapter-"]'):
                href = str(a.get("href") or "")
                if href in seen:
                    continue
                seen.add(href)
                chapters.append(
                    {
                        "title": a.get_text(" ", strip=True),
                        "slug": href.rstrip("/").rsplit("/", 1)[-1],
                        "number": len(chapters) + 1,
                    }
                )

        novel.volumes.append(Volume(id=1, title="Volume 1"))
        for item in chapters:
            slug = str(item.get("slug") or "")
            number = item.get("number") or len(novel.chapters) + 1
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=str(item.get("title") or f"Chapter {number}").strip(),
                    url=f"{series_url}/{quote(slug)}",
                    volume=1,
                )
            )
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        body = soup.select_one('div[id^="chapter-"]')
        if not body:
            chapter.body = ""
            return
        for button in body.select("button"):
            button.extract()
        chapter.body = self.cleaner.extract_contents(body)
