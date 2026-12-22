# -*- coding: utf-8 -*-
import logging
import re
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_STATUSES = {
    "ongoing": "Ongoing",
    "completed": "Completed",
    "complete": "Completed",
    "finished": "Completed",
    "hiatus": "Hiatus",
    "dropped": "Hiatus",
    "cancelled": "Hiatus",
}


class NovelFireCrawler(SoupTemplate):
    base_url = "https://novelfire.net/"
    language = "en"
    can_search = True
    request_rate_limit = 2

    novel_title_selector = "h1.novel-title"
    novel_author_selector = ".author span[itemprop='author']"
    novel_synopsis_selector = ".summary .content"
    novel_genres_selector = ".categories a.property-item[href*='/genre-']"

    def initialize(self) -> None:
        self.cleaner.bad_css.update([".summary .content .expand"])

    def search(self, query: str) -> list[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}search?keyword={quote_plus(query)}")
        return [
            SearchResult(
                title=str(a.get("title") or a.text.strip()),
                url=self.absolute_url(str(a.get("href") or "")),
                info="",
                cover=image_url(self, a.select_one(".novel-cover img")),
            )
            for a in soup.select("ul.novel-list li.novel-item > a[href]")
        ]

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = soup.select_one("figure.cover img") or soup.select_one(".fixed-img img")
        if cover:
            novel.cover_url = self.absolute_url(str(cover.get("src") or ""))

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        summary = soup.select_one(self.novel_synopsis_selector)
        if not summary:
            return
        for btn in summary.select(".expand"):
            btn.decompose()
        novel.synopsis = self.cleaner.extract_contents(summary)

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        genres = [a.text.strip() for a in soup.select(self.novel_genres_selector) if a.text.strip()]
        novel.genres = genres
        novel.is_adult = any(g.lower() == "adult" for g in genres)

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        status = ""
        for label in soup.find_all("small"):
            if label.text.strip().lower() == "status":
                if label.tag is not None:
                    value = label.tag.find_previous_sibling("strong")
                    status = value.get_text(" ", strip=True) if value else ""
                break
        novel.status = _STATUSES.get(status.lower(), "Unknown")

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        chapters_url = self.absolute_url(novel.url).rstrip("/") + "/chapters"
        first = self.scraper.get_soup(chapters_url)
        pages = [int(p) for p in re.findall(r"chapters\?page=(\d+)", str(first))]
        page_count = max(pages) if pages else 1

        for page in range(1, page_count + 1):
            page_soup = first if page == 1 else self.scraper.get_soup(f"{chapters_url}?page={page}")
            for a in page_soup.select("ul.chapter-list li a[href]"):
                novel.chapters.append(
                    Chapter(
                        id=len(novel.chapters) + 1,
                        title=str(a.get("title") or a.text.strip()),
                        url=self.absolute_url(str(a.get("href") or "")),
                    )
                )
        logger.info("Found %d chapters", len(novel.chapters))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        contents = soup.select_one("#chapter-container #content") or soup.select_one(
            "#chapter-container"
        )
        chapter.body = self.cleaner.extract_contents(contents)
