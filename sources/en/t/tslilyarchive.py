from __future__ import annotations

import logging
import re
from typing import Any, cast
from urllib.parse import quote_plus, urljoin

from bs4 import BeautifulSoup, Tag

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)
_HOME = "https://tslilyarchive.store/"
_MAX_PAGES = 30


def _status(text: str) -> str:
    t = (text or "").lower()
    if "complete" in t:
        return "Completed"
    if "ongoing" in t:
        return "Ongoing"
    if "hiatus" in t:
        return "Hiatus"
    return "Unknown"


def _chapter_no(url: str) -> float:
    m = re.search(r"chapter-(\d+)", url)
    return int(m.group(1)) if m else float("inf")


def _make_soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html or "", "lxml")


class TSLilyArchiveCrawler(SoupTemplate):
    base_url = ["https://tslilyarchive.store/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog_cache: list[SearchResult] = []

    def _soup(self, url: str, **kwargs: object) -> BeautifulSoup:
        return BeautifulSoup(self.scraper.get(url, **kwargs).content, "lxml")

    # -- listing ------------------------------------------------------- #

    def _novel_cards(self, soup: BeautifulSoup) -> list[SearchResult]:
        out: list[SearchResult] = []
        for a in soup.select('a[href*="/novels/"]'):
            url = urljoin(_HOME, str(a.get("href", "")))
            if not re.fullmatch(re.escape(_HOME) + r"novels/[^/?#]+/", url):
                continue
            img = a.find("img", alt=True)
            title = (str(img["alt"] if img else "")).strip() or a.get_text(" ", strip=True)
            if not title:
                node = a
                for _ in range(3):
                    node = cast(Tag, node.parent)
                    if (
                        node is None
                        or len(
                            {str(x.get("href") or "") for x in node.select('a[href*="/novels/"]')}
                        )
                        > 1
                    ):
                        break
                    h = node.select_one("h1, h2, h3, h4, .title")
                    if h and h.get_text(strip=True):
                        title = h.get_text(" ", strip=True)
                        break
            out.append(SearchResult(title=title or url, url=url))
        return out

    def _catalog(self) -> list[SearchResult]:
        if self._catalog_cache:
            return self._catalog_cache
        seen: dict[str, Any] = {}
        for page in range(1, _MAX_PAGES + 1):
            url = f"{_HOME}novels/" + (f"page/{page}/" if page > 1 else "")
            new = 0
            try:
                soup = self._soup(url)
            except Exception as e:
                if page > 1 and getattr(getattr(e, "response", None), "status_code", None) == 404:
                    break
                raise
            for r in self._novel_cards(soup):
                if r.url not in seen:
                    seen[r.url] = r
                    new += 1
            if not new:
                break
        self._catalog_cache = list(seen.values())
        return self._catalog_cache

    def search(self, query: str) -> list[SearchResult]:
        soup = self._soup(f"{_HOME}?s={quote_plus(query)}&post_type=novel")
        seen: dict[str, Any] = {}
        for r in self._novel_cards(soup):
            seen.setdefault(r.url, r)
        return list(seen.values())[:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        soup = self._soup(novel.url)
        title = soup.select_one("h1.novel-title")
        if title is None:
            raise LNException(f"Novel title not found: {novel.url}")
        novel.title = title.get_text(" ", strip=True)
        novel.language = self.language

        cover = soup.select_one('img[alt="Cover"]')
        if cover is not None and cover.get("src"):
            novel.cover_url = self.absolute_url(cover["src"])

        desc = soup.select_one(".novel-description")
        if desc is not None:
            novel.synopsis = desc.get_text(" ", strip=True)

        novel.status = _status(getattr(soup.select_one(".status-seal"), "text", ""))

        tags: list[Any] = []
        for e in soup.select(".novel-tags a, .novel-tags span"):
            if "section-label" in (e.get("class") or []):
                continue
            t = e.get_text(" ", strip=True)
            if t and t not in tags:
                tags.append(t)
        novel.tags = tags

        novel.volumes.append(Volume(id=1))
        free, locked = [], 0
        for li in soup.select("#all-chapters li"):
            a = li.find_parent("a")
            if a is None or not a.get("href"):
                continue
            if li.select_one(".free-span") is None:
                locked += 1
                continue
            p = li.select_one("p")
            free.append((str(a["href"]), p.get_text(" ", strip=True) if p else ""))
        seen: set[str] = set()
        for url, chapter_title in sorted(free, key=lambda x: _chapter_no(x[0])):
            if url in seen:
                continue
            seen.add(url)
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=chapter_title,
                    url=url,
                    volume=1,
                )
            )
        if locked:
            logger.info("Skipped %d paid chapter(s) of %s", locked, novel.url)

    def download_chapter(self, chapter: Chapter) -> None:
        slug = chapter.url.rstrip("/").split("/")[-1]
        data = self.scraper.get_json(
            f"{_HOME}wp-json/wp/v2/chapter?slug={quote_plus(slug)}&_fields=content"
        )
        if not data:
            raise LNException(f"Chapter not found: {chapter.url}")
        html = data[0]["content"]["rendered"]
        if len(html) < 600 and "Premium Content" in html:
            raise LNException(f"Locked chapter: {chapter.url}")
        chapter.body = self.cleaner.extract_contents(_make_soup(html).body)
