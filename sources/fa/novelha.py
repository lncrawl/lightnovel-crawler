"""novelha.net — Persian fan translations of Chinese/Korean/English webnovels."""

import json
import logging
import re
from typing import Any, Dict, Iterable
from urllib.parse import quote, urlencode

from lncrawl.core import Chapter, CrawlerTemplate, Novel, PageSoup, SearchResult

logger = logging.getLogger(__name__)

_STATUS_MAP = {
    "ongoing": "Ongoing",
    "completed": "Completed",
    "complete": "Completed",
    "finished": "Completed",
    "hiatus": "Hiatus",
    "dropped": "Hiatus",
    "cancelled": "Hiatus",
}


class NovelhaCrawler(CrawlerTemplate):
    base_url = ["https://novelha.net/"]
    language = "fa"
    can_search = True

    def _origin(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _slug(self, url: str = "") -> str:
        url = url or self.absolute_url(self.novel_url)
        match = re.search(r"/novels/([^/?#]+)", url)
        return match.group(1) if match else ""

    def _search_result(self, item: Dict[str, Any]) -> SearchResult:
        info = " | ".join(
            str(value)
            for value in (
                item.get("original_title"),
                item.get("translation_status"),
                f"{item.get('chapter_count')} chapters" if item.get("chapter_count") else None,
            )
            if value
        )
        return SearchResult(
            title=(item.get("title") or "").strip(),
            url=f"{self._origin()}novels/{item.get('slug', '')}",
            info=info,
            cover=self.absolute_url(item.get("cover_image")),
        )

    @staticmethod
    def _book_jsonld(soup: PageSoup) -> Dict[str, Any]:
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(script.string or "")
            except (ValueError, TypeError):
                continue
            if isinstance(data, dict) and data.get("@type") == "Book":
                return data
            if isinstance(data, list):
                for entry in data:
                    if isinstance(entry, dict) and entry.get("@type") == "Book":
                        return entry
        return {}

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        data = self.scraper.get_json(f"{self._origin()}api/search?{urlencode({'q': query})}")
        items = data.get("data") if isinstance(data, dict) else []
        return [self._search_result(x) for x in (items or [])][:10]

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        slug = self._slug(self.absolute_url(novel.url))
        if not slug:
            raise ValueError(f"Cannot determine novel slug from {novel.url!r}")

        soup = self.scraper.get_soup(f"{self._origin()}novels/{quote(slug)}")
        book = self._book_jsonld(soup)

        novel.title = (book.get("name") or "").strip()
        summary = soup.select_one('[class*="synBody"]')
        if summary:
            novel.synopsis = self.cleaner.extract_contents(summary)
        else:
            novel.synopsis = (book.get("description") or "").strip()
        novel.cover_url = self.absolute_url(book.get("image") or "")

        alternate = (book.get("alternateName") or "").strip()
        if alternate and alternate != novel.title:
            novel.alternative_titles = [alternate]

        raw_genres = book.get("genre") or []
        if isinstance(raw_genres, str):
            raw_genres = [raw_genres]
        genres = [str(g).strip() for g in raw_genres if str(g).strip()]
        novel.genres = genres
        novel.tags = list(genres)

        translator = book.get("translator") or {}
        if isinstance(translator, dict) and translator.get("name"):
            novel.translators = [str(translator["name"]).strip()]

        publisher = book.get("publisher") or {}
        if (
            isinstance(publisher, dict)
            and publisher.get("name")
            and "novelha" not in (publisher.get("url") or "")
        ):
            novel.original_publisher = str(publisher["name"]).strip()

        state = soup.select_one("[data-state]")
        novel.status = _STATUS_MAP.get(
            str(state.get("data-state") or "").strip().lower() if state else "",
            "Unknown",
        )

        novel.is_rtl = True
        self._read_chapter_list(slug, novel)

    def _read_chapter_list(self, slug: str, novel: Novel) -> None:
        first = (
            self.scraper.get_json(
                f"{self._origin()}api/novels/{quote(slug)}/chapters?page=1&sort=newest&range=&q="
            )
            or {}
        )
        items = list(first.get("items") or [])
        page_count = int(first.get("pageCount") or 1)

        for page in range(2, page_count + 1):
            data = (
                self.scraper.get_json(
                    f"{self._origin()}api/novels/{quote(slug)}/chapters"
                    f"?page={page}&sort=newest&range=&q="
                )
                or {}
            )
            items.extend(data.get("items") or [])

        volume = novel.add_volume(title="Volume 1")
        for item in items:
            number = item.get("num")
            if number is None:
                continue
            title = (item.get("title") or "").strip()
            novel.add_chapter(
                title=f"چپتر {number}: {title}".strip(),
                url=f"{self._origin()}novels/{slug}/{number}",
                volume=volume.id,
            )
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        body = (
            soup.select_one('[class*="page_content"]')
            or soup.select_one('[class*="protectedContent"]')
            or soup.find("article")
        )
        if not body:
            chapter.body = ""
            return
        for tag in body.select('i[style*="transparent"], i[style*="1px"]'):
            tag.decompose()
        for tag in body.select('[class*="decoyText"]'):
            tag.decompose()
        chapter.body = self.cleaner.extract_contents(body)
