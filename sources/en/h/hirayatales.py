"""hirayatales.com (Hiraya Tales) — English novels, mostly Boys' Love.

Custom server-rendered site. Novels are at ``/series/<slug>/``; chapter URLs are
opaque, the human route is the anchor on the novel page. Search is ``/series?q=``.
Listing cards carry ``data-type`` (``novel``/``manga``), ``data-status`` and a
JSON ``tags`` attribute; manga cards are dropped.

The novel page shows no author. Tags come from the ``keywords`` meta tag
(minus genres); ``is_adult`` is checked over genres plus tags. Chapters hosted
behind the paywall are skipped and counted.
"""

import logging
import re
from typing import Iterable, List, Optional
from urllib.parse import urlencode

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume, parse_status
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_BG_URL = re.compile(r"url\(([^)]+)\)")
_ADULT_TERMS = {"adult", "mature", "smut", "r18", "r-18", "r19", "18+"}


class HirayaTalesCrawler(SoupTemplate):
    base_url = ["https://hirayatales.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    _max_pages = 20

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}series?{urlencode({'q': query})}")
        return self._parse_cards(soup)[:20]

    def _parse_cards(self, soup: PageSoup) -> List[SearchResult]:
        out: List[SearchResult] = []
        for button in soup.select("#searched_series_page button[data-type]"):
            if button.get("data-type") != "novel":
                continue
            a = button.select_one("a[href]")
            if not a or not a.get("href"):
                continue
            heading = a.select_one("div.font-bold")
            title = (
                str(a.get("title") or "").strip()
                or (heading.get_text(separator=" ", strip=True) if heading else "")
                or str(button.get("title") or "").strip()
            )
            if not title:
                continue
            out.append(
                SearchResult(
                    title=title,
                    url=self.absolute_url(a.get("href")),
                    info=str(button.get("data-status") or "").strip(),
                    cover=self._card_cover(button),
                )
            )
        return out

    def _card_cover(self, button: PageSoup) -> Optional[str]:
        for div in button.find_all("div", style=True):
            match = _BG_URL.search(str(div.get("style") or ""))
            if match:
                url = match.group(1).strip(" \"'")
                return self.absolute_url(url) or None
        return None

    @staticmethod
    def _field_value(soup: PageSoup, label: str) -> str:
        wanted = label.lower()
        for span in soup.find_all("span"):
            if span.get_text(separator=" ", strip=True).lower() != wanted:
                continue
            head = span.parent
            grid = head.parent if head else None
            if not grid:
                continue
            divs = grid.find_all("div", recursive=False)
            if len(divs) >= 2:
                return divs[1].get_text(separator=" ", strip=True)
        return ""

    @staticmethod
    def _alternative_titles(soup: PageSoup) -> List[str]:
        for div in soup.select("div.font-medium"):
            if div.get_text(separator=" ", strip=True).lower() != "alternative titles":
                continue
            grid = div.parent
            if not grid:
                return []
            out: List[str] = []
            for span in grid.find_all("span"):
                value = span.get_text(separator=" ", strip=True)
                if value and value.lower() != "no alternative titles.":
                    out.append(value)
            return out
        return []

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        title_tag = soup.select_one("h1")
        if not title_tag or not title_tag.text:
            raise LNException(f"Not a Hiraya Tales series page: {novel.url}")
        novel.title = title_tag.get_text(separator=" ", strip=True)

        og = soup.select_one('meta[property="og:image"]')
        novel.cover_url = self.absolute_url(str(og.get("content") or "")) if og else ""

        genres: List[str] = []
        for a in soup.select('a[href*="?genre="]'):
            value = a.text.rstrip(",").strip()
            if value and value not in genres:
                genres.append(value)
        novel.genres = genres

        tags: List[str] = []
        keywords = soup.select_one('meta[name="keywords"]')
        if keywords:
            for part in str(keywords.get("content") or "").split(","):
                value = part.strip()
                if value and value not in genres and value not in tags:
                    tags.append(value)
        novel.tags = tags
        if any(t.lower() in _ADULT_TERMS for t in [*genres, *tags]):
            novel.is_adult = True

        novel.status = parse_status(self._field_value(soup, "Status")) or "Unknown"
        novel.alternative_titles = self._alternative_titles(soup)

        synopsis = soup.select_one("#expand_content")
        novel.synopsis = self.cleaner.extract_contents(synopsis) if synopsis else ""

        panel = soup.select_one("#chapters_panel")
        entries: List[tuple] = []
        locked = 0
        seen = set()
        anchors = panel.select("a.chapter-el") if panel else []
        for a in anchors:
            href = str(a.get("href") or "").strip()
            if not href:
                continue
            url = self.absolute_url(href)
            text = a.get_text(separator=" ", strip=True)
            if "Public in" in text or a.select_one('img[alt="Coin"]'):
                locked += 1
                continue
            if url in seen:
                continue
            seen.add(url)
            title = str(a.get("title") or "").strip()
            if not title:
                span = a.select_one("span.text-sm.truncate")
                title = (span.text if span else "") or text
            entries.append((title, url))
        entries.reverse()
        if entries:
            novel.volumes.append(Volume(id=1, title=""))
        for title, url in entries:
            novel.chapters.append(
                Chapter(id=len(novel.chapters) + 1, title=title, url=url, volume=1)
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("#pages .tiptap")
        if not body:
            raise LNException(f"Locked chapter: {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
