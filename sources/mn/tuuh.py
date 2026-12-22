"""TuuhMN (tuuh.mn) - Mongolian original fiction platform, static HTML.

Each story lives at /p/<id> and is a single short-story piece (genre shown as
"Өгүүллэг"). Story pages carry the full text in article.prose, so every story
is exposed as one chapter. Discovery: home page (no real pagination; ?page=N
returns the same list) and /search?q=<keyword>.
"""

import logging
import re
from typing import Iterable, List
from urllib.parse import quote

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.utils.source_tools import image_url, require

logger = logging.getLogger(__name__)

SITE = "https://tuuh.mn"
STORY_RE = re.compile(r"^/p/([a-z0-9]+)/?$")


class TuuhCrawler(SoupTemplate):
    base_url = ["https://tuuh.mn/"]
    language = "mn"
    has_mtl = False
    can_search = True

    def _story_links(self, soup: PageSoup) -> List[SearchResult]:
        """Ordered, de-duplicated SearchResults for /p/<id> story links."""
        results: List[SearchResult] = []
        seen = set()
        for a in soup.select('a[href*="/p/"]'):
            href = a.get("href", "")
            path = re.sub(r"^https?://[^/]+", "", str(href or "")).split("?")[0]
            if not STORY_RE.match(path):
                continue
            url = f"{SITE}{path.rstrip('/')}"
            if url in seen:
                continue
            seen.add(url)
            title = a.get_text(" ", strip=True) or str(a.get("title", "") or "").strip()
            results.append(
                SearchResult(
                    title=title,
                    url=url,
                    cover=image_url(self, a.select_one("img")),
                )
            )
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{SITE}/search?q={quote(query)}")
        results: List[SearchResult] = []
        for item in self._story_links(soup):
            results.append(
                SearchResult(
                    title=item.title or item.url,
                    url=item.url,
                    info="Өгүүллэг",
                    cover=item.get("cover") or "",
                )
            )
        return results

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        soup = self.scraper.get_soup(novel.url)

        def meta(prop: str) -> str:
            tag = soup.select_one(f'meta[property="{prop}"]') or soup.select_one(
                f'meta[name="{prop}"]'
            )
            return str(tag.get("content") or "").strip() if tag else ""

        title = meta("og:title")
        if not title:
            h1 = soup.select_one("h1")
            title = h1.get_text(strip=True) if h1 else ""
        title = require(title, "novel title", novel.url)
        novel.title = title

        author = meta("article:author")
        if author:
            novel.author = author

        section = meta("article:section")
        if section:
            novel.tags = [section]

        cover = meta("og:image")
        if cover:
            novel.cover_url = self.absolute_url(cover)

        desc = meta("og:description")
        if desc and desc != title:
            novel.synopsis = desc

        novel.status = NovelStatus.completed.value
        novel.add_volume(title="Volume 1")
        novel.add_chapter(url=novel.url, title=title, volume=1)
        logger.info("Story %s has %d chapter(s)", novel.url, len(novel.chapters))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        container = soup.select_one("article.prose")
        if not container:
            logger.warning("No story body found at %s", chapter.url)
            chapter.body = ""
            return
        chapter.body = self.cleaner.extract_contents(container)
