# -*- coding: utf-8 -*-
from html import unescape
import logging
from typing import Any, Iterable, List
from urllib.parse import quote_plus

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
    Volume,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_PAGE_SIZE = 10
_MAX_PAGES = 40
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}


class Shanghaifantasy(CrawlerTemplate):
    base_url = ["https://shanghaifantasy.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self.cleaner.bad_css.update({'[class*="ai-viewport"]', '[class*="ai-insert"]'})

    @property
    def api(self) -> str:
        return f"{self.base_url[0]}wp-json/fiction/v1/"

    def _novels(self, page: int, query: str = "") -> List[Any]:
        q = f"&query={quote_plus(query)}" if query else ""
        data = self.scraper.get_json(f"{self.api}novels/?page={page}{q}")
        return data if isinstance(data, list) else []

    def _result(self, n: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=unescape(str(n.get("title") or "")).strip(),
            url=str(n.get("permalink") or ""),
            info=str(n.get("novelStat") or ""),
            cover=n.get("novelImage") or None,
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        out: List[SearchResult] = []
        for page in range(1, 6):
            items = self._novels(page, query)
            out += [self._result(n) for n in items if isinstance(n, dict)]
            if len(items) < _PAGE_SIZE:
                break
        return out[:50]

    def _field(self, soup: PageSoup, label: str) -> str:
        for span in soup.select("p > span.font-bold"):
            if span.text.strip().rstrip(":") == label:
                parent = span.parent
                text = parent.get_text(" ", strip=True) if parent else ""
                return text[len(span.text.strip()) :].strip()
        return ""

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        chapter_list = soup.select_one("#chapterList")
        if not chapter_list or not chapter_list.get("data-cat"):
            raise LNException(f"No chapter list on {novel.url}")
        cat = str(chapter_list.get("data-cat"))

        title_tag = soup.select_one('p[class*="text-lg"][class*="font-bold"]')
        novel.title = unescape(title_tag.text.strip()) if title_tag else ""
        img = soup.select_one('img[class*="aspect-"]')
        novel.cover_url = self.absolute_url(str(img.get("src"))) if img and img.get("src") else ""
        novel.author = self._field(soup, "Author")
        raw = self._field(soup, "Raw Title")
        novel.alternative_titles = [raw] if raw else []
        translator = self._field(soup, "Translator")
        novel.translators = [translator] if translator else []
        novel.tags = [
            a.text.strip() for a in soup.select('a[href*="/library/?genre="]') if a.text.strip()
        ]
        pill = soup.select_one('a[href*="/library/?status="]')
        novel.status = (
            _STATUS.get(pill.text.strip().lower(), NovelStatus.unknown.value)
            if pill
            else NovelStatus.unknown.value
        )
        syn = soup.select_one('div[x-show*="Synopsis"]')
        novel.synopsis = syn.get_text("\n", strip=True) if syn else ""

        rows: List[Any] = []
        for page in range(1, _MAX_PAGES + 1):
            data = self.scraper.get_json(
                f"{self.api}chapters?category={cat}&order=asc&page={page}&per_page=100"
            )
            if not isinstance(data, list) or not data:
                break
            rows += data
            if len(data) < 100:
                break

        locked, seen = 0, set()
        novel.volumes = [Volume(id=1)]
        for row in rows:
            if not isinstance(row, dict):
                continue
            url = str(row.get("permalink") or "")
            if row.get("locked"):
                locked += 1
                continue
            if not url or url in seen:
                continue
            seen.add(url)
            title = unescape(str(row.get("title") or "")).strip()
            if novel.title and title.lower().startswith(novel.title.lower()):
                rest = title[len(novel.title) :].lstrip(" -:–—")
                title = rest or title
            novel.chapters.append(
                Chapter(id=len(novel.chapters) + 1, title=title, url=url, volume=1)
            )
        logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        body = soup.select_one("div.contenta")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
