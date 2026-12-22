"""novelarchive.cc - REST/JSON novel aggregator.

The SPA front-end talks to a clean JSON API, so this source never parses HTML:

* ``GET /api/novels``                    browse and search (``search``)
* ``GET /api/novels/<id>``               metadata + full ``chapter_names`` list
* ``GET /api/novels/<id>/chapters/<n>``  one chapter (``content`` is plain text)
"""

import html
import logging
import re
from typing import Any, Dict, List
from urllib.parse import parse_qs, quote, urlencode, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult

logger = logging.getLogger(__name__)

_STATUSES = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "finished": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "dropped": NovelStatus.hiatus.value,
}


class NovelArchiveCrawler(CrawlerTemplate):
    base_url = ["https://novelarchive.cc/"]
    language = "en"
    can_search = True

    def initialize(self) -> None:
        self.cleaner.bad_css.update({"script", "style"})

    # -- API helpers --------------------------------------------------- #

    @property
    def _api(self) -> str:
        return f"{self.scraper.origin.rstrip('/')}/api"

    def _novel_id(self, url: str = "") -> str:
        url = url or self.novel_url
        parsed = urlparse(url)
        for key in ("id", "novel", "novel_id"):
            value = parse_qs(parsed.query).get(key)
            if value and value[0]:
                return value[0]
        match = re.search(r"/(?:novels?|book)/([A-Za-z0-9]+)", parsed.path)
        if match:
            return match.group(1)
        return parsed.path.rsplit("/", 1)[-1]

    def _search_result(self, item: Dict[str, Any]) -> SearchResult:
        info = " | ".join(
            str(value) for value in (item.get("author"), item.get("release_status")) if value
        )
        cover = item.get("cover_url") or item.get("image_url") or ""
        return SearchResult(
            title=(item.get("title") or "").strip(),
            url=f"{self.scraper.origin}novel?id={quote(str(item.get('id', '')))}",
            info=info,
            cover=self.absolute_url(cover, page_url=f"{self._api}/novels"),
        )

    # -- Crawler API --------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        params = urlencode({"search": query, "per_page": 24, "page": 1})
        data = self.scraper.get_json(f"{self._api}/novels?{params}") or {}
        novels = data.get("novels") if isinstance(data, dict) else []
        return [self._search_result(n) for n in (novels or [])][:10]

    def read_novel(self, novel: Novel) -> None:
        novel_id = self._novel_id(novel.url)
        if not novel_id:
            raise ValueError(f"Cannot determine novel id from {novel.url!r}")

        data = self.scraper.get_json(f"{self._api}/novels/{quote(novel_id)}") or {}
        record = data.get("novel", {}) if isinstance(data, dict) else {}

        novel.title = (record.get("title") or "").strip()
        novel.author = (record.get("author") or "").strip()
        novel.synopsis = (record.get("description") or "").strip()

        cover = record.get("cover_url") or record.get("image_url") or ""
        if cover:
            novel.cover_url = self.absolute_url(cover, page_url=novel.url)

        genres = [g.strip() for g in (record.get("genres") or "").split(",") if g.strip()]
        novel.genres = genres
        novel.tags = list(genres)

        alt = record.get("associated_names") or []
        if isinstance(alt, str):
            alt = [part.strip() for part in alt.split(",") if part.strip()]
        novel.alternative_titles = [str(name).strip() for name in alt if str(name).strip()]

        status = str(record.get("release_status") or record.get("ongoing") or "").lower()
        novel.status = _STATUSES.get(status, NovelStatus.unknown.value)

        names = record.get("chapter_names")
        if not isinstance(names, list):
            names = []
        try:
            total = int(record.get("total_chapters") or 0)
        except (TypeError, ValueError):
            total = 0

        novel.add_volume(id=1, title="Volume 1")
        count = max(len(names), total)
        for number in range(1, count + 1):
            title = names[number - 1] if number - 1 < len(names) else ""
            novel.add_chapter(
                id=number,
                title=(str(title).strip() or f"Chapter {number}"),
                url=f"{self._api}/novels/{quote(novel_id)}/chapters/{number}",
                volume=1,
            )
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    def download_chapter(self, chapter: Chapter) -> None:
        data = self.scraper.get_json(chapter.url) or {}
        content = (data.get("chapter") or {}).get("content", "")
        if not isinstance(content, str):
            chapter.body = ""
            return
        chapter.body = self._format_content(content)

    @staticmethod
    def _format_content(text: str) -> str:
        if "<p>" in text or "</p>" in text:
            return text.strip()
        text = html.escape(text, quote=False)
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        return "<p>" + "</p><p>".join(lines) + "</p>"
