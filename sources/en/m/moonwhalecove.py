"""moonwhalecove.com - Laravel + Alpine reader ("cove" theme), English fan translations.

Story pages server-render the whole chapter list (one ``div.chapter-row`` per
chapter), so one request gives the table of contents. Advance chapters carry a
``span.chapter-lock`` badge ("Free on <date>" / "5 Shells") and are skipped and
counted. Bodies are plain ``<p>`` blocks inside ``article.rv-sheet``. No login.
"""

import logging
from typing import Iterable, List, Optional
from urllib.parse import quote

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate, Volume

logger = logging.getLogger(__name__)

PAGE_CAP = 30  # 18 stories per listing page; 155 stories at triage time
SEARCH_PAGE_CAP = 3

_STATUS = {
    "completed": NovelStatus.completed.value,
    "ongoing": NovelStatus.ongoing.value,
    "hiatus": NovelStatus.hiatus.value,
}


class MoonWhaleCoveCrawler(SoupTemplate):
    base_url = ["https://moonwhalecove.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    novel_title_selector = "#story-title"
    novel_cover_selector = ".story-cover img"
    novel_tags_selector = ".story-info__genres a"

    chapter_title_selector = ".chapter-row__title"
    chapter_url_selector = "a.chapter-row__link"
    chapter_body_selector = "article.rv-sheet"

    def _cards(self, soup: PageSoup) -> List[SearchResult]:
        results: List[SearchResult] = []
        for card in soup.select("article.story-row"):
            link = card.select_one("a.story-row__title")
            if not link or not link.get("href"):
                continue
            by = card.select_one("p.story-row__by")
            img = card.select_one("a.story-row__cover img")
            cover = img.get("src") if img else ""
            results.append(
                SearchResult(
                    title=link.get_text(" ", strip=True),
                    url=self.absolute_url(link.get("href")),
                    info=" ".join(by.get_text(" ").split()) if by else "",
                    cover=self.absolute_url(cover) if cover else None,
                )
            )
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        results: List[SearchResult] = []
        seen = set()
        for page in range(1, SEARCH_PAGE_CAP + 1):
            url = f"{self.scraper.origin}stories?q={quote(query)}&page={page}"
            cards = [c for c in self._cards(self.scraper.get_soup(url)) if c.url not in seen]
            if not cards:
                break
            for card in cards:
                seen.add(card.url)
            results.extend(cards)
        return results[:50]

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        by = soup.select_one("p.story-info__by")
        byline = " ".join(by.get_text(" ").split()) if by else ""
        author, _, translator = byline.partition(" · Translated by ")
        novel.author = author.strip()
        if translator.strip():
            novel.translators = [translator.strip()]

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        status = soup.select_one(".story-status")
        word = status.get_text(" ", strip=True).lstrip("✦ ").lower() if status else ""
        novel.status = _STATUS.get(word, NovelStatus.unknown.value)

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        rating = soup.select_one(".story-age-rating")
        novel.is_adult = bool(rating) and rating.get_text(strip=True).lower() in (
            "mature",
            "adult",
        )

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        novel.synopsis = "\n\n".join(
            p.get_text(" ", strip=True)
            for p in soup.select(".synopsis-body p")
            if p.get_text(strip=True)
        )

    def select_chapter_tags(
        self,
        tag: PageSoup,
        novel: Novel,
        volume: Optional[Volume] = None,
    ) -> Iterable[PageSoup]:
        seen = set()
        locked = 0
        for row in tag.select("div.chapter-row"):
            link = row.select_one("a.chapter-row__link")
            if not link or not link.get("href"):
                continue
            url = self.absolute_url(link.get("href"))
            if url in seen:
                continue
            seen.add(url)
            if row.select_one(".chapter-lock"):
                locked += 1
                continue
            yield row
        if locked:
            logger.info("moonwhalecove: %d locked advance chapters skipped", locked)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            chapter.body = ""
            return
        paras = [p for p in soup.select("p") if not p.closest(".ad-native-banner")]
        chapter.body = "".join(str(p) for p in paras)
