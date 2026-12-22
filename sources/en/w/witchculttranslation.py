from __future__ import annotations

import logging
import re

from bs4 import BeautifulSoup

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate

logger = logging.getLogger(__name__)

TOC_URL = "https://witchculttranslation.com/table-of-content/"


class WitchCultTranslationsCrawler(SoupTemplate):
    base_url = ["https://witchculttranslation.com/"]
    language = "en"
    can_search = True

    def _soup(self, url: str, **kwargs: object) -> BeautifulSoup:
        return BeautifulSoup(self.scraper.get(url, **kwargs).content, "lxml")

    def search(self, query: str) -> list[SearchResult]:
        return [SearchResult(title="Re:Zero - Starting Life in Another World", url=TOC_URL)]

    def read_novel(self, novel: Novel) -> None:
        soup = self._soup(TOC_URL)

        novel.title = "Re:Zero - Starting Life in Another World"
        novel.author = "Tappei Nagatsuki"
        novel.cover_url = ""
        novel.synopsis = ""
        novel.language = self.language

        seen = set()
        for a in soup.select(".entry-content a[href]"):
            url = a.get("href", "")
            if not re.match(r"^https?://[^/]+/\d{4}/\d{2}/\d{2}/", str(url or "")):
                continue
            title = " ".join(a.get_text(" ", strip=True).split())
            if not title or url in seen:
                continue
            if title.lower() == "here":
                # Side-content link, not a chapter
                continue
            seen.add(url)
            novel.chapters.append(
                Chapter(id=len(novel.chapters) + 1, title=title, url=self.absolute_url(url))
            )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self._soup(chapter.url)
        contents = soup.select_one(".entry-content") or soup.select_one("article")
        chapter.body = self.cleaner.extract_contents(contents)
