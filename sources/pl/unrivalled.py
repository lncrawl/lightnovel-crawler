"""Unrivalled Stories (pl) - WordPress + Fictioneer theme, server rendered.

Story pages (``/story/<slug>/``) expose the metadata and the whole chapter
list, grouped by arc, in static HTML. Chapters live at ``/chapter/<slug>/``
with the text inside ``.chapter__content``. Search serves the Fictioneer
``.card`` markup.
"""

import logging
from typing import Iterable, List
from urllib.parse import quote

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_STATUS_MAP = {
    "ongoing": "Ongoing",
    "completed": "Completed",
    "complete": "Completed",
    "hiatus": "Hiatus",
    "on hold": "Hiatus",
    "on-hold": "Hiatus",
    "canceled": "Cancelled",
    "cancelled": "Cancelled",
}


class UnrivalledStoriesCrawler(SoupTemplate):
    base_url = "https://unrivalled.site/"
    language = "pl"
    can_search = True

    def _parse_cards(self, soup: PageSoup) -> List[SearchResult]:
        results: List[SearchResult] = []
        for a in soup.select(".card__title a[href*='/story/']"):
            card = a.closest(".card") or a
            results.append(
                SearchResult(
                    title=a.get_text(" ", strip=True),
                    url=self.absolute_url(a["href"]),
                    cover=image_url(self, card.select_one(".card__image img")),
                )
            )
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}?s={quote(query)}&post_type=fcn_story")
        return self._parse_cards(soup)

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        soup = self.scraper.get_soup(novel.url)

        title_tag = soup.select_one("h1.story__identity-title") or soup.select_one("h1")
        novel.title = title_tag.get_text(" ", strip=True) if title_tag else ""
        logger.info("Novel title: %s", novel.title)

        cover_a = soup.select_one(".story__thumbnail a[data-lightbox]")
        cover_img = soup.select_one(".story__thumbnail img")
        if cover_a and cover_a.get("href"):
            novel.cover_url = self.absolute_url(cover_a["href"], page_url=novel.url)
        elif cover_img:
            src = cover_img.get("data-src") or cover_img.get("src") or ""
            novel.cover_url = self.absolute_url(src, page_url=novel.url)
        logger.info("Novel cover: %s", novel.cover_url)

        authors = [
            a.get_text(" ", strip=True)
            for a in soup.select(".story__identity-meta a.author")
            if a.get_text(strip=True)
        ]
        if authors:
            novel.author = ", ".join(dict.fromkeys(authors))
        logger.info("Novel author: %s", novel.author)

        novel.genres = [
            a.get_text(" ", strip=True) for a in soup.select(".story__taxonomies a._taxonomy-genre")
        ]
        novel.tags = [
            a.get_text(" ", strip=True)
            for a in soup.select(
                ".story__taxonomies a._taxonomy-post_tag, .story__taxonomies a._taxonomy-fandom"
            )
        ]

        status_tag = soup.select_one(".story__status")
        if status_tag:
            novel.status = _STATUS_MAP.get(
                status_tag.get_text(" ", strip=True).strip().lower(), "Unknown"
            )

        summary = soup.select_one(".story__summary")
        if summary:
            novel.synopsis = self.cleaner.extract_contents(summary)
        logger.info("Novel synopsis: %d chars", len(novel.synopsis or ""))

        for group in soup.select(".chapter-group"):
            name_tag = group.select_one("button.chapter-group__name, .chapter-group__name")
            volume_title = name_tag.get_text(" ", strip=True) if name_tag else ""
            volume = Volume(id=len(novel.volumes) + 1, title=volume_title)
            novel.volumes.append(volume)
            for a in group.select(".chapter-group__list a.chapter-group__list-item-link[href]"):
                novel.add_chapter(
                    url=self.absolute_url(a["href"], page_url=novel.url),
                    title=a.get_text(" ", strip=True),
                    volume=volume.id,
                )
        logger.info("Found %d chapters", len(novel.chapters))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one(".chapter__content")
        chapter.body = self.cleaner.extract_contents(body) if body else ""
