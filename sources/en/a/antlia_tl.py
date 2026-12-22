"""Antlia (antlia-tl.com) — English translations of Korean/Chinese web novels.

A custom Laravel/Livewire site: novels at ``/novel/<slug>``, chapters at
``/novel/<slug>/chapter-<n>`` served as static HTML. The novel page header
carries genres, title, optional original title, author ("by …"), a stats row
(Status …) and the synopsis in a ``.richtext-wrapper``; its chapter table is
paginated 25 rows per page through the ``?page=N`` query (newest first).
Rows for coin chapters carry a cost cell (a bare coin count) — those rows
are locked, are skipped here and counted, and a locked body raises
``LNException``. Search uses the site's public ``/api/novels/search``
endpoint.

Paywall tally at commissioning (free/total): Academy's Concept Couple
137/157, I Became the Priest of Blasphemy 131/151, S-Rank Lunatics 80/100,
They Are the World Destroying Witches 65/65 — four novels at >=80% free;
the paid chapters are the most recent advance window on each novel.
"""

import logging
import re
from typing import List, Set, Tuple
from urllib.parse import quote_plus, urlparse

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
    parse_status,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_MAX_CHAPTER_PAGES = 60
_CHAPTER_HREF_RE = re.compile(r"^/novel/[^/]+/chapter-\d+/?$")
_LOCKED_BODY_RE = re.compile(
    r"Premium Chapter|coins to unlock|account to unlock chapters", re.IGNORECASE
)
_PROMO_RE = re.compile(r"patreon\.com|discord\.gg|ko-fi\.com", re.IGNORECASE)


def _clean(text: str) -> str:
    return " ".join(str(text).split())


class AntliaTlCrawler(CrawlerTemplate):
    base_url = ["https://antlia-tl.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    @property
    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def initialize(self) -> None:
        self.cleaner.bad_css.update([".chapter-note"])

    # -- listings ------------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        data = self.scraper.get_json(f"{self._home}api/novels/search?q={quote_plus(query)}")
        results: List[SearchResult] = []
        if not isinstance(data, list):
            return results
        for item in data:
            if not isinstance(item, dict) or not item.get("url"):
                continue
            results.append(
                SearchResult(
                    title=_clean(str(item.get("title") or "")),
                    url=self.absolute_url(str(item["url"]), page_url=self._home),
                )
            )
        return results[:50]

    # -- novel ---------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        title_el = soup.find("h1")
        if not title_el:
            raise LNException(f"Not an Antlia novel page: {novel.url}")
        novel.title = _clean(title_el.get_text(" ", strip=True))
        novel.status = NovelStatus.unknown.value

        og_image = soup.find("meta", attrs={"property": "og:image"})
        if og_image and og_image.get("content"):
            novel.cover_url = self.absolute_url(str(og_image["content"]), page_url=novel.url)

        self._parse_header(soup, novel)
        self._parse_synopsis(soup, novel)
        self._parse_chapters(soup, novel)

    def _parse_header(self, soup: PageSoup, novel: Novel) -> None:
        # genres: the uppercase "A · B · C" line in the title box
        for el in soup.find_all("div"):
            text = _clean(el.get_text(" ", strip=True))
            if "·" in text and el.find("h1") is None and len(text) < 120:
                genres = [g.strip() for g in text.split("·") if g.strip()]
                if genres and all(len(g) < 40 for g in genres):
                    novel.genres = genres
                    novel.tags = list(genres)
                    break
        # original/alternative title: the paragraph right under the h1
        h1 = soup.find("h1")
        if h1:
            sib = h1.next_sibling
            if sib and sib.name == "p":
                alt = _clean(sib.get_text(" ", strip=True))
                if alt:
                    novel.alternative_titles.append(alt)
            # author: the "by <name>" line after the title block
            for el in soup.find_all("div"):
                text = _clean(el.get_text(" ", strip=True))
                if re.fullmatch(r"by\s+.+", text, re.IGNORECASE) and len(text) < 80:
                    novel.author = text[2:].strip()
                    break
        # status: the "Status <word>" stat cell
        for el in soup.find_all("div"):
            text = _clean(el.get_text(" ", strip=True))
            m = re.fullmatch(r"Status\s+(.+)", text, re.IGNORECASE)
            if m:
                status = parse_status(m.group(1))
                if status is not None:
                    novel.status = status
                break

    def _parse_synopsis(self, soup: PageSoup, novel: Novel) -> None:
        box = soup.select_one("div.richtext-wrapper")
        if not box:
            return
        paragraphs: List[str] = []
        for p in box.find_all("p"):
            text = _clean(p.get_text(" ", strip=True))
            if not text:
                continue
            if len(text) < 220 and _PROMO_RE.search(text):
                continue  # translator support/discord promo line, not the blurb
            paragraphs.append(text)
        if paragraphs:
            novel.synopsis = "\n\n".join(paragraphs)

    def _parse_chapters(self, first_soup: PageSoup, novel: Novel) -> None:
        rows: List[Tuple[str, str]] = []
        seen: Set[str] = set()
        locked = 0
        soup = first_soup
        for page in range(1, _MAX_CHAPTER_PAGES + 1):
            if page > 1:
                url = novel.url + ("&" if "?" in novel.url else "?") + f"page={page}"
                soup = self.scraper.get_soup(url)
            fresh = 0
            for a in soup.find_all("a", href=True):
                href = str(a["href"])
                if not _CHAPTER_HREF_RE.match(urlparse(href).path):
                    continue
                title_el = a.select_one(".chapter-title")
                if not title_el:
                    continue  # Read First/Latest and nav links have no title cell
                chapter_url = self.absolute_url(href, page_url=novel.url)
                if chapter_url in seen:
                    continue
                seen.add(chapter_url)
                fresh += 1
                if self._row_is_locked(a):
                    locked += 1
                    continue
                rows.append((chapter_url, _clean(title_el.get_text(" ", strip=True))))
            if not fresh:
                break
        if locked:
            logger.info("Skipped %d locked (coin) chapters of %s", locked, novel.url)
        rows.reverse()  # newest first on the site
        for url, title in rows:
            novel.add_chapter(id=len(novel.chapters) + 1, title=title, url=url)
        if not novel.chapters:
            logger.warning("No free chapters: %s", novel.url)

    @staticmethod
    def _row_is_locked(row: PageSoup) -> bool:
        # direct cells: [Ch.N, title, cost, date]; free rows leave cost empty
        cells = row.find_all("span", recursive=False)
        if len(cells) >= 3 and re.fullmatch(r"\d+", _clean(cells[2].get_text(" ", strip=True))):
            return True
        return bool(
            re.search(
                r"\b\d+\s*coins?\b",
                _clean(row.get_text(" ", strip=True)),
                re.IGNORECASE,
            )
        )

    # -- chapter -------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("#chapter-content")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        if _LOCKED_BODY_RE.search(_clean(body.get_text(" ", strip=True))[:2000]):
            raise LNException(f"Premium (coin) chapter, skipped: {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
