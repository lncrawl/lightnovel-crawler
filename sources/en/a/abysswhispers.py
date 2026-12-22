"""abysswhispers.in — English translations, WordPress (Lightnovel theme)."""

import logging
import re
from typing import Iterable, Optional
from urllib.parse import urlencode

from lncrawl.core import Chapter, Novel, PageSoup, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.mangastream import MangaStreamTLTemplate

logger = logging.getLogger(__name__)

_RESTRICTED = "restricted content"
_EXTRA_RE = re.compile(r"^ch\.?\s*extra\b", re.IGNORECASE)


class AbyssWhispersCrawler(MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url = ["https://abysswhispers.in/"]
    language = "en"

    def build_search_url(self, query: str) -> str:
        return f"{self.scraper.origin}novels/?{urlencode({'s': query})}"

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_summary(soup, novel)
        root = self.scraper.make_soup(novel.synopsis or "")
        paragraphs = [p.get_text(" ", strip=True) for p in root.find_all("p")]
        if not paragraphs:
            paragraphs = [root.get_text(" ", strip=True)]
        novel.synopsis = "\n".join(p for p in paragraphs if p)

    def select_chapter_tags(
        self, tag: PageSoup, novel: Novel, volume: Optional[Volume] = None
    ) -> Iterable[PageSoup]:
        skipped = 0
        for link in super().select_chapter_tags(tag, novel, volume):
            row = link.closest("li")
            if row:
                num = row.select_one(".epl-num")
                if num and _EXTRA_RE.match(num.get_text(" ", strip=True)):
                    continue
                if _RESTRICTED in row.get_text(" ", strip=True).lower():
                    skipped += 1
                    continue
            yield link
        if skipped:
            logger.info("Skipped %d restricted chapter(s) of %s", skipped, self.novel_url)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        title = soup.select_one("title")
        if title and title.text.startswith("Login"):
            raise LNException(f"login required: {chapter.url}")
        body = self.select_chapter_body(soup)
        self.parse_chapter_body(body, chapter)
        text = " ".join(
            self.scraper.make_soup(chapter.body or "").get_text(" ", strip=True).split()
        )
        if not text or text.lower() == _RESTRICTED:
            raise LNException(f"restricted content: {chapter.url}")
