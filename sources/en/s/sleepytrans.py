"""Sleepy Translations (sleepytranslations.com) — human Korean/Chinese romance TL.

Madara/Manga WordPress theme. Everything is native: no JS challenge, so HTML is
server-rendered for series and chapter pages. The table of contents is not in
the HTML; Madara loads it with ``POST <series-url>/ajax/chapters/``.

Series pages are ``/series/<slug>/`` and chapters ``/series/<slug>/chapter-N/``.
The TOC comes back newest-first, so it is reversed before use.
"""

import logging
import re
from typing import Iterable, List
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.templates.madara import MadaraTemplate
from lncrawl.utils.source_tools import require

logger = logging.getLogger(__name__)

_STATUSES = {
    "ongoing": NovelStatus.ongoing.value,
    "on going": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "finished": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "dropped": NovelStatus.hiatus.value,
    "cancelled": NovelStatus.hiatus.value,
    "canceled": NovelStatus.hiatus.value,
}

_SERIES_LINK = re.compile(r"/series/[^/]+/?$")


class SleepyTranslations(MadaraTemplate):
    base_url = "https://sleepytranslations.com/"
    language = "en"
    can_search = True

    chapter_list_selector = "li.wp-manga-chapter a"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update(
            [
                ".wp-manga-nav",
                "#manga-chapters-holder",
                ".nav-links",
                ".c-breadcrumb",
                ".entry-header",
            ]
        )

    # -- discovery ----------------------------------------------------- #

    def build_search_url(self, query: str) -> str:
        return f"{self.scraper.origin}?s={quote_plus(query)}&post_type=wp-manga"

    @staticmethod
    def _anchor_title(anchor: PageSoup) -> str:
        title = anchor.get_text(" ", strip=True)
        if not title:
            img = anchor.find("img")
            title = str(img.get("alt") or "").strip() if img else ""
        return title

    def select_search_item_list(self, query: str) -> Iterable[PageSoup]:
        soup = self.scraper.get_soup(self.build_search_url(query))
        results: List[PageSoup] = []
        for anchor in soup.select(".c-tabs-item__content .post-title a[href]"):
            href = str(anchor.get("href") or "")
            if not _SERIES_LINK.search(href):
                continue
            if not self._anchor_title(anchor):
                continue
            results.append(anchor)
            if len(results) == 10:
                break
        return results

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        card = soup.closest(".c-tabs-item__content")
        img = card.select_one(".tab-thumb img") if card else PageSoup()
        return SearchResult(
            title=self._anchor_title(soup),
            url=self.absolute_url(soup.get("href")),
            cover=self.image_url(img) if img else "",
        )

    # -- novel metadata ------------------------------------------------ #

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(".post-title h1") or soup.select_one("h1")
        tag = require(tag, "novel title")
        novel.title = tag.get_text(" ", strip=True)

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(".summary_image img")
        if tag:
            novel.cover_url = self.image_url(tag)
            return
        og = soup.select_one('meta[property="og:image"]')
        content = og.get("content") if og else ""
        novel.cover_url = self.absolute_url(content) if content else ""

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(".author-content")
        if not tag:
            return
        names: List[str] = []
        for anchor in tag.select("a") or [tag]:
            name = anchor.get_text(" ", strip=True)
            if name and name not in names:
                names.append(name)
        if names:
            novel.author = ", ".join(names)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        # ".summary__content" leaves out the "Show more" toggle that sits
        # beside it in ".description-summary".
        tag = soup.select_one(".description-summary .summary__content")
        if not tag:
            tag = soup.select_one(".description-summary")
        novel.synopsis = self.cleaner.extract_contents(tag) if tag else ""

    @staticmethod
    def _meta(soup: PageSoup, label: str) -> PageSoup:
        for item in soup.select(".post-content_item"):
            head = item.select_one(".summary-heading")
            if not head or label.lower() not in head.get_text(strip=True).lower():
                continue
            content = item.select_one(".summary-content")
            if content:
                return content
        return PageSoup()

    def parse_alternative_titles(self, soup: PageSoup, novel: Novel) -> None:
        alternative = self._meta(soup, "Alternative")
        if alternative:
            novel.alternative_titles = [
                t.strip() for t in alternative.get_text(" ", strip=True).split(",") if t.strip()
            ]

    def parse_translators(self, soup: PageSoup, novel: Novel) -> None:
        artist = soup.select_one(".artist-content")
        if artist and artist.get_text(strip=True):
            novel.translators = [artist.get_text(" ", strip=True)]

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        status = self._meta(soup, "Status")
        if status:
            novel.status = _STATUSES.get(
                status.get_text(strip=True).lower(), NovelStatus.unknown.value
            )

    @staticmethod
    def _genre_list(soup: PageSoup) -> List[str]:
        genres: List[str] = []
        for anchor in soup.select(".genres-content a"):
            name = anchor.get_text(" ", strip=True)
            if name and name not in genres:
                genres.append(name)
        return genres

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        novel.genres = self._genre_list(soup)

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        novel.tags = []

    # -- chapters ------------------------------------------------------ #

    def parse_chapter_item(self, soup: PageSoup, chapter_id: int) -> Chapter:
        chapter = super().parse_chapter_item(soup, chapter_id)
        chapter.title = soup.get_text(" ", strip=True) or f"Chapter {chapter_id}"
        chapter.volume = 1
        return chapter

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        if novel.chapters and not novel.volumes:
            novel.add_volume(id=1)

    def download_chapter(self, chapter: Chapter) -> None:
        url = self.build_chapter_url(chapter)
        soup = self.scraper.get_soup(url)
        body = soup.select_one(".entry-content .reading-content")
        if not body:
            body = soup.select_one(".entry-content")
        body = require(body, "chapter body", chapter.url)
        # Patreon call added by the site to some chapters, not part of the text.
        for p in body.select("p"):
            if p.get_text(" ", strip=True).startswith("Want to read more chapters and support us?"):
                p.decompose()
        self.parse_chapter_body(body, chapter)
