"""chikari.moe — light novel reader (the live successor of lightnovelworld.org).

The SPA talks to a clean REST/JSON API, so this source never parses HTML:

* ``GET /api/novels/search?q=<q>``               search (returns a list)
* ``GET /api/novels/<slug>``                     metadata + a ``chapters_head`` teaser
* ``GET /api/novels/<slug>/chapters?limit=&offset=&order=asc``  paginated TOC
* ``GET /api/novels/<slug>/chapters/<n>/read``   one chapter (``body`` is plain text)

Chapter numbers are JSON floats (``1.0``); they are normalized for URLs and the
API accepts both forms.  ``lightnovelworld.org`` is kept as an alias so old
links still resolve, but every request goes to the chikari.moe API.
"""

import html
import logging
import re
from typing import Any, Dict, List
from urllib.parse import quote, urlencode, urlparse

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

API_ORIGIN = "https://chikari.moe"

_STATUSES = {
    "releasing": NovelStatus.ongoing.value,
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "cancelled": NovelStatus.hiatus.value,
    "dropped": NovelStatus.hiatus.value,
}


class ChikariCrawler(CrawlerTemplate):
    base_url = [
        "https://chikari.moe/",
        "https://lightnovelworld.org/",
    ]
    language = "en"
    can_search = True
    request_rate_limit = 1

    # -- helpers ------------------------------------------------------- #

    @property
    def _api(self) -> str:
        return f"{API_ORIGIN}/api"

    def _slug(self, url: str = "") -> str:
        path = urlparse(url or self.novel_url).path
        parts = [part for part in path.split("/") if part]
        for index, part in enumerate(parts):
            if part in ("novels", "novel", "series") and index + 1 < len(parts):
                return parts[index + 1]
        return parts[-1] if parts else ""

    @staticmethod
    def _number(value: Any) -> str:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return str(value)
        return str(int(number)) if number.is_integer() else str(number)

    def _search_result(self, item: Dict[str, Any]) -> SearchResult:
        info = " | ".join(
            str(value) for value in (item.get("status"), item.get("chapter_count")) if value
        )
        return SearchResult(
            title=(item.get("title") or "").strip(),
            url=f"{API_ORIGIN}/novels/{item.get('slug', '')}",
            info=info,
            cover=(
                self.absolute_url(str(item.get("cover_url") or ""), page_url=API_ORIGIN + "/")
                if item.get("cover_url")
                else ""
            ),
        )

    # -- Crawler API --------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        data = self.scraper.get_json(f"{self._api}/novels/search?{urlencode({'q': query})}") or []
        return [self._search_result(item) for item in data[:10]]

    def read_novel(self, novel: Novel) -> None:
        novel.edition = "Light Novel"
        slug = self._slug(novel.url)
        if not slug:
            raise LNException(f"Cannot determine novel slug from {novel.url!r}")

        data = self.scraper.get_json(f"{self._api}/novels/{quote(slug)}") or {}
        novel.title = (data.get("title") or "").strip()
        novel.synopsis = (data.get("description") or "").strip()

        cover = data.get("cover_url")
        if cover:
            novel.cover_url = self.absolute_url(str(cover), page_url=API_ORIGIN + "/")

        authors: List[str] = []
        translators: List[str] = []
        editors: List[str] = []
        for author in data.get("authors") or []:
            name = (author.get("name") or "").strip()
            if not name:
                continue
            role = (author.get("role") or "author").lower()
            if role == "translator":
                translators.append(name)
            elif role == "editor":
                editors.append(name)
            else:
                authors.append(name)
        novel.author = ", ".join(authors)
        novel.translators = translators
        novel.editors = editors

        genres = [str(g.get("name")) for g in data.get("genres") or [] if g.get("name")]
        tags = [str(t.get("name")) for t in data.get("tags") or [] if t.get("name")]
        novel.genres = genres
        novel.tags = list(dict.fromkeys(genres + tags))

        alt = data.get("alt_titles") or []
        if isinstance(alt, str):
            alt = [part.strip() for part in alt.split(",") if part.strip()]
        novel.alternative_titles = [str(name).strip() for name in alt if str(name).strip()]

        novel.status = _STATUSES.get(
            str(data.get("status") or "").lower(), NovelStatus.unknown.value
        )

        novel.add_volume(id=1, title="Volume 1")
        limit = 500
        offset = 0
        chapter_id = 1
        while True:
            params = urlencode({"limit": limit, "offset": offset, "order": "asc"})
            page = (
                self.scraper.get_json(f"{self._api}/novels/{quote(slug)}/chapters?{params}") or {}
            )
            items = page.get("items") or []
            if not items:
                break
            for item in items:
                number = item.get("number")
                novel.add_chapter(
                    id=chapter_id,
                    title=(item.get("title") or "").strip() or f"Chapter {number}",
                    url=f"{API_ORIGIN}/novels/{quote(slug)}/{self._number(number)}",
                    volume=1,
                )
                chapter_id += 1
            offset += len(items)
            total = page.get("total")
            if total is not None and offset >= total:
                break
            if len(items) < limit:
                break

        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    def download_chapter(self, chapter: Chapter) -> None:
        slug = self._slug()
        number = chapter.url.rstrip("/").rsplit("/", 1)[-1]
        url = f"{self._api}/novels/{quote(slug)}/chapters/{self._number(number)}/read"
        data = self.scraper.get_json(url) or {}
        body = data.get("body") or ""
        if not isinstance(body, str):
            chapter.body = ""
            return
        chapter.body = self._format_content(body)

    @staticmethod
    def _format_content(text: str) -> str:
        text = text.lstrip("\ufeff").strip()
        if re.search(r"<\s*(p|br|div)[\s>/]", text, re.IGNORECASE):
            return text
        escaped = html.escape(text, quote=False)
        paragraphs = [line.strip() for line in escaped.splitlines() if line.strip()]
        if not paragraphs:
            return f"<p>{escaped}</p>" if escaped else ""
        return "".join(f"<p>{line}</p>" for line in paragraphs)
