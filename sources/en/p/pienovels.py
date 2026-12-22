"""Pie Novels (pienovels.com) - Blogus theme (WordPress), Chinese web novels, English TL.

Catalog: the novel feed ``/novels/feed/`` (all novels, 10 per page, paged until
404). The /novels/ grid shows only part of the list and truncates titles, so it
is not used. Novel page splits chapters into a "Free Content" and a "Paid
Content" dropdown (paid = pie coins). Bodies: ``wp/v2/chapter?slug=``. Paywall
is per novel: paid chapters are skipped and counted.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, NovelStatus, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)
_MAX_PAGES = 100
_MIN_NOVELS = 5
_WEEKDAYS = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}


def _status(text: str) -> str:
    t = (text or "").lower()
    if "complete" in t:
        return NovelStatus.completed.value
    if "ongoing" in t:
        return NovelStatus.ongoing.value
    if "hiatus" in t:
        return NovelStatus.hiatus.value
    return NovelStatus.unknown.value


def _chapter_no(url: str) -> float:
    m = re.search(r"chapter-(\d+)", url)
    return int(m.group(1)) if m else float("inf")


class PieNovelsCrawler(SoupTemplate):
    base_url = ["https://pienovels.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    _catalog_cache: Optional[List[Dict[str, Any]]] = None

    def initialize(self) -> None:
        self._catalog_cache = None

    # -- listing ------------------------------------------------------- #

    def _catalog(self, build: bool = False) -> List[Dict[str, Any]]:
        if build or self._catalog_cache is None:
            self._catalog_cache = self._download_catalog()
        return self._catalog_cache

    def _download_catalog(self) -> List[Dict[str, Any]]:
        novel_re = re.escape(self.scraper.origin) + r"novels/[^/?#]+/"
        seen: Dict[str, Dict[str, Any]] = {}
        for page in range(1, _MAX_PAGES + 1):
            url = f"{self.scraper.origin}novels/feed/" + (f"?paged={page}" if page > 1 else "")
            try:
                text = self.scraper.get(url).text
            except Exception as e:
                if page > 1 and getattr(getattr(e, "response", None), "status_code", None) == 404:
                    break
                raise
            items = re.findall(r"<item>(.*?)</item>", text, re.DOTALL)
            if not items:
                break
            for item in items:
                link = re.search(r"<link>\s*(.*?)\s*</link>", item, re.DOTALL)
                title = re.search(r"<title>\s*(.*?)\s*</title>", item, re.DOTALL)
                if not link or not title or not re.fullmatch(novel_re, link.group(1)):
                    continue
                seen.setdefault(
                    link.group(1),
                    {"title": unescape(title.group(1)).strip(), "url": link.group(1)},
                )
        if len(seen) < _MIN_NOVELS:
            raise LNException("Pie Novels catalog too small; not stored")
        return list(seen.values())

    def search(self, query: str) -> List[SearchResult]:
        q = query.strip().lower()
        return [SearchResult(**r) for r in self._catalog() if q in r["title"].lower()][:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(self.absolute_url(novel.url))
        title = soup.select_one("h1.single-novel-title")
        if not title:
            raise LNException(f"Novel title not found: {novel.url}")
        novel.title = title.get_text(" ", strip=True)

        cover = soup.select_one("img.main-img-single")
        if cover and cover.get("src"):
            novel.cover_url = self.absolute_url(cover["src"])

        desc = soup.select_one(".description")
        if desc:
            novel.synopsis = desc.get_text(" ", strip=True)

        for h4 in soup.select("h4"):
            if h4.get_text(strip=True).lower() == "tl:" and h4.parent:
                name = h4.parent.select_one('a[href*="/author/"]')
                if name and name.get_text(strip=True):
                    novel.translators = [name.get_text(" ", strip=True)]
                break

        top = soup.select_one(".top-content")
        novel.status = _status(top.get_text(" ") if top else "")

        novel.tags = [
            t.get_text(" ", strip=True)
            for t in soup.select(".single-novel-tags .single-tags")
            if t.get_text(strip=True).lower() not in _WEEKDAYS
        ]

        novel.volumes = []
        novel.chapters = []
        novel.add_volume(id=1)
        free: List[Tuple[str, str]] = []
        locked = 0
        for dd in soup.select("details.dropdown"):
            summary = dd.select_one("summary")
            is_free = summary is not None and "free" in summary.get_text(" ").lower()
            for a in dd.select('a[href*="/chapters/"]'):
                if not is_free:
                    locked += 1
                    continue
                p = a.select_one("p")
                free.append(
                    (
                        self.absolute_url(a["href"]),
                        p.get_text(" ", strip=True) if p else "",
                    )
                )
        seen = set()
        for url, chap_title in sorted(free, key=lambda x: _chapter_no(x[0])):
            if url in seen:
                continue
            seen.add(url)
            novel.add_chapter(title=chap_title, url=url, volume=1)
        if locked:
            logger.info("Skipped %d paid chapter(s) of %s", locked, novel.url)

    def download_chapter(self, chapter: Chapter) -> None:
        slug = self.absolute_url(chapter.url).rstrip("/").split("/")[-1]
        data = self.scraper.get_json(
            f"{self.scraper.origin}wp-json/wp/v2/chapter?slug={quote_plus(slug)}&_fields=content"
        )
        if not data:
            raise LNException(f"Chapter not found: {chapter.url}")
        html = data[0]["content"]["rendered"]
        if len(html) < 600 and "Premium Content" in html:
            raise LNException(f"Locked chapter: {chapter.url}")
        soup = self.scraper.make_soup(html)
        chapter.body = self.cleaner.extract_contents(soup.body or soup)
