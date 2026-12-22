from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)
_HOME = "https://yumeneijiworks.com/"
_NAV = re.compile(r"^\W*(Previous|Prev)\b.*\bNext\b", re.IGNORECASE)
_DATED = re.compile(r"/\d{4}/\d{2}/\d{2}/[^/]+/?$")
_ALIAS = re.compile(r"^https?://yumeineijiworks\.wordpress\.com/")
_NOT_NOVEL = re.compile(r"\bindex\b|glossary|about|contact|character", re.IGNORECASE)
# Credit line some chapters end with (white text in a paragraph); not story text.
_CREDIT = re.compile(r"^\W*This is translated by Yume Neiji\b", re.IGNORECASE)


class YumeNeijiWorksCrawler(SoupTemplate):
    base_url = ["https://yumeneijiworks.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog_cache: list[SearchResult] = []

    def _soup(self, url: str, **kwargs: object) -> BeautifulSoup:
        return BeautifulSoup(self.scraper.get(url, **kwargs).content, "lxml")

    # -- listing ------------------------------------------------------- #

    def _catalog(self) -> list[SearchResult]:
        if not self._catalog_cache:
            soup = self._soup(f"{_HOME}novels/")
            seen: dict[str, SearchResult] = {}
            for a in soup.select("a[href]"):
                url = _ALIAS.sub(_HOME, urljoin(_HOME, str(a["href"]))).split("?")[0].split("#")[0]
                if not url.startswith(_HOME) or not _DATED.search(url):
                    continue
                title = a.get_text(" ", strip=True)
                if not title:
                    title = (
                        re.sub(r"^\d{4}/\d{2}/\d{2}/", "", url.split(_HOME, 1)[1])
                        .strip("/")
                        .replace("-", " ")
                        .title()
                    )
                if _NOT_NOVEL.search(title) or _NOT_NOVEL.search(url):
                    continue
                seen.setdefault(url, SearchResult(title=title, url=url))
            self._catalog_cache = list(seen.values())
        return self._catalog_cache

    def search(self, query: str) -> list[SearchResult]:
        q = query.lower()
        return [r for r in self._catalog() if q in r.title.lower()][:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        soup = self._soup(novel.url)
        title = soup.select_one("h1.entry-title, h1")
        if title is None:
            raise LNException(f"Novel title not found: {novel.url}")
        novel.title = title.get_text(" ", strip=True)
        novel.language = self.language

        body = soup.select_one(".entry-content")
        if body is None:
            raise LNException(f"Novel content not found: {novel.url}")

        cover = body.select_one("img")
        if cover is not None and cover.get("src"):
            novel.cover_url = self.absolute_url(cover["src"])

        paras: list[Any] = []
        for p in body.select("p"):
            t = p.get_text(" ", strip=True)
            if (
                len(t) < 60
                or p.select_one('a[href*="/20"]')
                or re.match(r"(Translator|Original|Author|Illustrator)", t, re.IGNORECASE)
            ):
                continue
            paras.append(t)
        novel.synopsis = "\n".join(paras[:6])

        novel.volumes.append(Volume(id=1))
        seen: set[str] = set()
        for a in body.select("a[href]"):
            url = _ALIAS.sub(_HOME, urljoin(_HOME, str(a["href"]))).split("#")[0]
            if url in seen or not _DATED.search(url) or not url.startswith(_HOME):
                continue
            seen.add(url)
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=a.get_text(" ", strip=True) or url,
                    url=url,
                    volume=1,
                )
            )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self._soup(chapter.url)
        content = soup.select_one(".entry-content")
        if content is None:
            raise LNException(f"Chapter content not found: {chapter.url}")
        for el in content.find_all(["p", "div"]):
            t = el.get_text(" ", strip=True)
            if len(t) < 120 and _NAV.search(t) or len(t) < 200 and _CREDIT.search(t):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(content)
