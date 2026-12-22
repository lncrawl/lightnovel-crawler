"""SainoKanTLS (sainokantls.com) - English light/web novel translations.

A custom Laravel site, not a common CMS.  Chapter text is not in the DOM as
text: the body is split into empty ``<span class="cdh-chunk">`` elements whose
``data-content`` holds a base64 fragment of the real text, interleaved with
lorem-ipsum decoy tags (``[aria-hidden="true"]``).  The body is rebuilt by
decoding every chunk in order and dropping the decoys.
"""

from __future__ import annotations

import base64
import logging
from typing import Any, Iterable, Optional
from urllib.parse import quote_plus

from lncrawl.core import (
    Chapter,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
    SoupTemplate,
    Volume,
    parse_status,
)
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)


class SainoKanTLSCrawler(SoupTemplate):
    can_search = True
    base_url = [
        "https://sainokantls.com/",
        "https://www.sainokantls.com/",
    ]
    language = "en"

    chapter_body_selector = "#chapter-content"

    def _parse_cards(self, soup: Any) -> list[SearchResult]:
        results: list[SearchResult] = []
        seen: set[str] = set()
        for a in soup.select("main .grid a[href*='/novel/']"):
            url = self.absolute_url(a["href"])
            if url in seen:
                continue
            title = a.select_one("h3")
            if not title:
                continue
            seen.add(url)
            author = a.select_one("p")
            results.append(
                SearchResult(
                    title=title.get_text(strip=True),
                    url=url,
                    info=author.get_text(strip=True) if author else "",
                    cover=image_url(self, a.select_one("img")),
                )
            )
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(
            f"{self.base_url[0].rstrip('/')}/novels?search={quote_plus(query)}"
        )
        return self._parse_cards(soup)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = soup.find("h1")
        if title:
            novel.title = title.get_text(strip=True)

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = soup.select_one("img[src*='/storage/covers/']")
        if cover:
            novel.cover_url = self.absolute_url(cover["src"])

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        author_icon = soup.select_one("i.fa-user")
        icon_tag = author_icon.tag if author_icon else None
        span = icon_tag.find_next_sibling("span") if icon_tag else None
        if span:
            novel.author = span.get_text(strip=True)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        for heading in soup.find_all("h3"):
            if heading.get_text(strip=True).lower() == "synopsis":
                heading_tag = heading.tag
                para = heading_tag.find_next_sibling("p") if heading_tag else None
                if para:
                    text = para.get_text(" ", strip=True)
                    # Novels without a blurb repeat the title in this slot.
                    if text != novel.title:
                        novel.synopsis = self.cleaner.extract_contents(para)
                break

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        status_icon = soup.select_one("i.fa-signal")
        icon_tag = status_icon.tag if status_icon else None
        status = icon_tag.find_next_sibling("span") if icon_tag else None
        if status:
            novel.status = parse_status(status.get_text(strip=True).lower()) or NovelStatus.unknown

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        novel.tags = [a.get_text(strip=True) for a in soup.select("a[href*='category=']")]

    def select_chapter_tags(
        self, tag: PageSoup, novel: Novel, volume: Optional[Volume] = None
    ) -> Iterable[PageSoup]:
        chapters_heading = next(
            (h for h in tag.find_all("h2") if h.get_text(strip=True) == "Chapters"),
            None,
        )
        card = chapters_heading.closest("div.card") if chapters_heading else None
        if not card:
            return
        for a in card.select("a[href]"):
            # Paid or members-only chapters have no link, only a single "Login to Read".
            if "/login" in str(a.get("href") or ""):
                continue
            yield a

    def parse_chapter_title(self, soup: PageSoup, chapter: Chapter) -> None:
        chapter.title = soup.get_text(" ", strip=True)

    def parse_chapter_url(self, soup: PageSoup, chapter: Chapter) -> None:
        chapter.url = self.absolute_url(str(soup.get("href") or ""))

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            chapter.body = ""
            return

        for decoy in soup.select("[aria-hidden='true']"):
            decoy.decompose()

        for chunk in soup.select(".cdh-chunk"):
            try:
                text = base64.b64decode(str(chunk.get("data-content") or "")).decode("utf-8")
            except ValueError:
                text = ""
            chunk.replace_with(text)

        chapter.body = self.cleaner.extract_contents(soup)
