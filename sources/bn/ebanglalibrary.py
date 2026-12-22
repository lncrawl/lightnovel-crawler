"""eBanglalibrary (ebanglalibrary.com) — free Bengali books read online."""

import logging
import re
from typing import Iterable, List, Set
from urllib.parse import quote

from lncrawl.core import Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_TITLE_SPLIT_RE = re.compile(r"\s+[–—-]\s+")


class EBanglaLibraryCrawler(SoupTemplate):
    base_url = [
        "https://www.ebanglalibrary.com/",
        "https://ebanglalibrary.com/",
    ]
    language = "bn"
    can_search = True

    chapter_body_selector = ".entry-content-single, .entry-content"

    @staticmethod
    def _meta(soup: PageSoup, name: str) -> str:
        tag = soup.select_one(f'meta[property="{name}"]')
        return str(tag.get("content") or "").strip() if tag else ""

    def _book_results(self, soup: PageSoup, limit: int = 10) -> List[SearchResult]:
        results: List[SearchResult] = []
        seen: Set[str] = set()
        for a in soup.select('a[href*="/books/"]'):
            url = self.absolute_url(a.get("href"))
            title = a.get_text(" ", strip=True)
            if not title or url in seen or url.rstrip("/").endswith("/books"):
                continue
            seen.add(url)
            card = next(a.parents("article"), PageSoup())
            cover = image_url(self, card.select_one("img") if card else PageSoup())
            results.append(SearchResult(title=title, url=url, info="", cover=cover))
            if len(results) >= limit:
                break
        return results

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        soup = self.scraper.get_soup(self.absolute_url(novel.url))

        heading = soup.select_one("h1.entry-title") or soup.select_one("h1")
        title = heading.get_text(" ", strip=True) if heading else ""
        if not title:
            title = self._meta(soup, "og:title")

        author = ", ".join(
            a.get_text(" ", strip=True)
            for a in soup.select(".entry-terms-authors a")
            if a.get_text(strip=True)
        )

        parts = _TITLE_SPLIT_RE.split(title, maxsplit=1)
        translators: List[str] = []
        if len(parts) == 2:
            title, suffix = parts[0].strip(), parts[1].strip()
            if suffix.startswith("অনুবাদ"):
                translators = [re.sub(r"^অনুবাদ\s*:?\s*", "", suffix).strip()]
                if not author:
                    author = translators[0]
            elif not author:
                author = suffix
        novel.title = title
        novel.author = author
        novel.translators = translators
        logger.info("Novel title: %s | author: %s", novel.title, novel.author)

        novel.cover_url = self._meta(soup, "og:image")

        genres = [
            a.get_text(" ", strip=True)
            for a in soup.select(".entry-terms-ld_course_category a")
            if a.get_text(strip=True)
        ]
        novel.genres = genres
        novel.tags = list(genres)

        series = [
            a.get_text(" ", strip=True)
            for a in soup.select('a[href*="/series/"]')
            if a.get_text(strip=True)
        ]
        if series:
            novel.tags = list(dict.fromkeys(series))

        content = soup.select_one(".entry-content-single") or soup.select_one(".entry-content")
        if content:
            clone = self.scraper.make_soup(str(content))
            for bad in clone.select(
                ".ld-item-list, .ebang-before-content, .ebang-random-paragraph"
            ):
                bad.decompose()
            novel.synopsis = re.sub(r"\s+", " ", clone.get_text(" ", strip=True)).strip()

        chapter_links = soup.select('.ld-item-list-items a[href*="/lessons/"]')
        if not chapter_links:
            chapter_links = soup.select('a[href*="/lessons/"]')
        seen: Set[str] = set()
        for a in chapter_links:
            url = self.absolute_url(a.get("href"))
            if not url or url in seen:
                continue
            seen.add(url)
            parts = _TITLE_SPLIT_RE.split(a.get_text(" ", strip=True), maxsplit=1)
            chapter_title = parts[0].strip()
            if len(parts) == 2 and chapter_title == novel.title:
                chapter_title = parts[1].strip()
            novel.add_chapter(
                title=chapter_title or f"অধ্যায় {len(novel.chapters) + 1}",
                url=url,
            )
        logger.info("Found %d chapters", len(novel.chapters))

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin.rstrip('/')}/?s={quote(query)}")
        return self._book_results(soup)
