"""Nova Translations (novatls.com) - human Korean/Chinese->English team.

Next.js (App Router) site with no anti-bot layer. The series page is fully
server-rendered:

* ``/series/<slug>``             metadata (JSON-LD ``Book``) + chapter table
* ``/series/<slug>/<number>``    chapter prose inside ``<article>``
* ``GET /api/search?q=<query>``  lightweight JSON search

The chapter table is plain ``<a class="ch-row">`` markup; readable chapters
carry a ``ch-free`` badge, paid ones a ``ch-cost`` badge, so only free chapters
are collected.
"""

import json
import logging
import re
from typing import Any, Dict, Iterable
from urllib.parse import unquote, urlencode

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.utils.source_tools import drop_matching

logger = logging.getLogger(__name__)

_STATUSES = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "finished": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "dropped": NovelStatus.hiatus.value,
    "cancelled": NovelStatus.hiatus.value,
}

# Site footer line appended to some chapters, not part of the text.
_SITE_FOOTER_RE = re.compile(r"best reading experience at\s+(www\.)?novatls\.com", re.IGNORECASE)


def _strip_footer(body: str) -> str:
    return drop_matching(body, _SITE_FOOTER_RE, max_length=200)


class NovaTlsCrawler(SoupTemplate):
    base_url = [
        "https://www.novatls.com/",
        "https://novatls.com/",
    ]
    language = "en"
    can_search = True

    novel_title_selector = "h1"
    chapter_body_selector = "article, main"

    def initialize(self) -> None:
        self.cleaner.bad_css.update({"script", "style"})

    @staticmethod
    def _book_json_ld(soup: PageSoup) -> Dict[str, Any]:
        for script in soup.select('script[type="application/ld+json"]'):
            raw = script.string or script.get_text() or ""
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("@type") == "Book":
                return data
        return {}

    @staticmethod
    def _decode_next_image(value: str) -> str:
        """``/_next/image?url=<encoded>&w=...`` -> the original image URL."""
        if not value:
            return ""
        if value.startswith("http") and "/_next/image" not in value:
            return value
        match = re.search(r"[?&]url=([^&]+)", value)
        return unquote(match.group(1)) if match else value

    def _search_result(self, item: Dict[str, Any]) -> SearchResult:
        info = " | ".join(str(value) for value in (item.get("author"), item.get("status")) if value)
        return SearchResult(
            title=(item.get("title") or "").strip(),
            url=f"{self.scraper.origin}series/{item.get('slug', '')}",
            info=info or "",
            cover=self.absolute_url(item.get("cover_image_url")),
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        data = (
            self.scraper.get_json(f"{self.scraper.origin}api/search?{urlencode({'q': query})}")
            or {}
        )
        results = data.get("results") if isinstance(data, dict) else []
        return [self._search_result(item) for item in (results or [])][:10]

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        book = self._book_json_ld(soup)
        title = book.get("name")
        if not title:
            node = soup.select_one("h1")
            title = node.get_text(" ", strip=True) if node else ""
        novel.title = (title or "").strip()

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        book = self._book_json_ld(soup)
        author = book.get("author")
        if isinstance(author, dict):
            author = author.get("name")
        novel.author = (author or "").strip()

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        book = self._book_json_ld(soup)
        novel.synopsis = (book.get("description") or "").strip()

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        book = self._book_json_ld(soup)
        genres = book.get("genre") or []
        novel.genres = [str(g).strip() for g in genres if str(g).strip()]

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        for span in soup.select("span"):
            if not span.select_one("svg.lucide-clock"):
                continue
            novel.status = _STATUSES.get(
                span.get_text(strip=True).lower(), NovelStatus.unknown.value
            )
            break

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        book = self._book_json_ld(soup)
        del book  # cover comes from the rendered page first
        cover = soup.select_one('img[alt^="Cover of"]')
        if cover:
            src = cover.get("src") or cover.get("srcset") or ""
            novel.cover_url = self._decode_next_image(str(src)) or ""
        if not novel.cover_url:
            og = soup.select_one('meta[property="og:image"]')
            if og:
                novel.cover_url = str(og.get("content") or "")

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        book = self._book_json_ld(soup)
        translator = book.get("translator")
        if isinstance(translator, dict) and translator.get("name"):
            novel.translators = [str(translator["name"]).strip()]
        if isinstance(book.get("publisher"), dict):
            name = book["publisher"].get("name") or ""
            if name:
                novel.english_publisher = str(name)

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        volume = novel.add_volume(id=1, title="Volume 1")
        seen = set()
        for row in soup.select("a.ch-row"):
            href = row.get("href") or ""
            if not href or href in seen or not row.select_one(".ch-free"):
                continue
            seen.add(href)
            node = row.select_one(".ch-title")
            title = node.get_text(" ", strip=True) if node else f"Chapter {len(novel.chapters) + 1}"
            novel.add_chapter(
                title=title or f"Chapter {len(novel.chapters) + 1}",
                url=self.absolute_url(href),
                volume=volume.id,
            )
        logger.info("Found %d free chapters for %s", len(novel.chapters), novel.title)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            chapter.body = ""
            return
        chapter.body = _strip_footer(self.cleaner.extract_contents(soup))
