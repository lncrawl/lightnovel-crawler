from __future__ import annotations

import logging
import re
from typing import Any, cast

from bs4 import BeautifulSoup

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_HOME = "https://wuxiadreams.com/"
_STATUSES = {
    "ongoing": "Ongoing",
    "completed": "Completed",
    "hiatus": "Hiatus",
    "dropped": "Hiatus",
}


class WuxiaDreamsCrawler(SoupTemplate):
    base_url = ["https://wuxiadreams.com/"]
    language = "en"
    can_search = True

    def initialize(self) -> None:
        self.cleaner.bad_css.update(
            {
                ".not-prose",
                "[data-ad-slot-320x50]",
            }
        )

    def _soup(self, url: str, **kwargs: object) -> BeautifulSoup:
        return BeautifulSoup(self.scraper.get(url, **kwargs).content, "lxml")

    def search(self, query: str) -> list[SearchResult]:
        soup = self._soup(f"{_HOME}novels", params={"q": query})
        results: list[SearchResult] = []
        seen = set()
        for a in soup.select("a[href]"):
            href = a.get("href", "")
            if not re.match(r"^/novel/[^/]+$", str(href or "")):
                continue
            url = self.absolute_url(href)
            title = a.get_text(" ", strip=True)
            if not title or url in seen:
                continue
            seen.add(url)
            results.append(
                SearchResult(
                    title=title,
                    url=url,
                    cover=image_url(self, cast(Any, a.select_one("img"))),
                )
            )
        return results[:20]

    def read_novel(self, novel: Novel) -> None:
        soup = self._soup(novel.url)

        title = soup.select_one("h1")
        if title:
            novel.title = title.get_text(strip=True)
        logger.info("Novel title: %s", novel.title)
        novel.language = self.language

        cover = soup.select_one("img[src*='/covers/']")
        if cover:
            novel.cover_url = self.absolute_url(cover.get("src"))
        logger.info("Novel cover: %s", novel.cover_url)

        author = soup.select_one("a[href*='/author/']")
        if author:
            novel.author = author.get_text(strip=True)
        logger.info("Novel author: %s", novel.author)

        # <span>Status</span><span>completed</span>
        label = soup.find("span", string=re.compile(r"^\s*Status\s*$"))
        value = label.find_next_sibling("span") if label else None
        if value:
            novel.status = _STATUSES.get(value.get_text(strip=True).lower(), "Unknown")

        synopsis = soup.select_one(".prose")
        if synopsis:
            novel.synopsis = self.cleaner.extract_contents(synopsis)
        logger.info("Novel synopsis: %s", novel.synopsis)

        novel.genres = [
            a.get_text(strip=True)
            for a in soup.select('a[href^="/genre/"]')
            if a.get_text(strip=True)
        ]
        novel.tags = [
            a.get_text(strip=True)
            for a in soup.select('a[href^="/tag/"]')
            if a.get_text(strip=True)
        ]
        logger.info("Novel genres: %s", novel.genres)
        logger.info("Novel tags: %s", novel.tags)

        last_page = 1
        for a in soup.select('a[href*="page="]'):
            match = re.search(r"page=(\d+)", str(a.get("href", "") or ""))
            if match:
                last_page = max(last_page, int(match.group(1)))

        for page in range(1, last_page + 1):
            page_soup = (
                soup if page == 1 else self._soup(novel.url, params={"page": page, "sort": "asc"})
            )
            for a in page_soup.select('a[href*="/chapter-"]'):
                match = re.search(r"/chapter-(\d+)", str(a.get("href", "") or ""))
                if not match:
                    continue
                novel.chapters.append(
                    Chapter(
                        id=len(novel.chapters) + 1,
                        title=f"Chapter {match.group(1)}",
                        url=self.absolute_url(a["href"]),
                    )
                )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self._soup(chapter.url)
        contents = soup.select_one("article.chapter-content-container") or soup.select_one(
            "article"
        )
        chapter.body = self.cleaner.extract_contents(contents)
