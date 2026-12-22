"""ReadRift (readrift.net): Chinese web novels in English, Nuxt site over a JSON API.

- Catalog: ``/api/v1/books/?format=json`` (92 books, paginated).
- Chapters: ``/api/v1/books/{id}/chapters/?format=json&page=N`` (30 per page).
  A chapter is locked when ``cost > 0`` or ``ad_unlock`` is true. Locked
  chapters are skipped before download and counted in the log. ``is_paid``
  alone is not a lock signal (paid-flagged chapters with cost 0 are free).
- Body: the API has no content. ``/book/chapter/{id}/_payload.json`` is a
  devalue-encoded Nuxt payload; the chapter object holds ``content`` (HTML).
"""

import logging
from typing import Any, Dict, List
from urllib.parse import quote

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_SITE = "https://readrift.net"
_API = f"{_SITE}/api/v1/books"
_STATUS = {
    "releasing": "Ongoing",
    "completed": "Completed",
    "publication_stopped": "Hiatus",
}


def _resolve_chapter(arr: List[Any]) -> Dict[str, Any]:
    """Decode the devalue array: a chapter object whose values are indexes into ``arr``."""
    for item in arr:
        if isinstance(item, dict) and "content" in item and "is_paid" in item:
            return {
                k: arr[v]
                if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < len(arr)
                else v
                for k, v in item.items()
            }
    return {}


class ReadRiftCrawler(CrawlerTemplate):
    base_url = [
        "https://readrift.net/",
        "https://www.readrift.net/",
    ]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog_cache: List[Dict[str, Any]] = []

    def _catalog(self) -> List[Dict[str, Any]]:
        if not self._catalog_cache:
            for page in range(1, 11):
                data = self.scraper.get_json(f"{_API}/?format=json&limit=100&page={page}")
                self._catalog_cache += data.get("results", [])
                if not data.get("next"):
                    break
        if not self._catalog_cache:
            raise LNException("ReadRift catalog is empty")
        return self._catalog_cache

    def _result(self, book: Dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=book["title"].strip(),
            url=f"{_SITE}/book/{book['slug']}",
            info=f"{book.get('status', '').title()} | {book.get('chapter_count', 0)} chapters",
            cover=book.get("photo"),
        )

    def search(self, query: str) -> List[SearchResult]:
        data = self.scraper.get_json(f"{_API}/?format=json&limit=50&search={quote(query)}")
        return [self._result(b) for b in data.get("results", [])[:50]]

    def read_novel(self, novel: Novel) -> None:
        slug = novel.url.rstrip("/").rsplit("/", 1)[-1]
        book = next((b for b in self._catalog() if b["slug"] == slug), None)
        if book is None:
            raise LNException(f"ReadRift book not in catalog: {slug}")
        book_id = book["id"]
        detail = self.scraper.get_json(f"{_API}/{book_id}/?format=json")

        novel.title = detail["title"].strip()
        novel.author = (detail.get("author") or {}).get("title", "").strip()
        novel.cover_url = detail.get("photo") or ""
        desc = detail.get("description") or ""
        soup = self.scraper.make_soup(desc)
        paras = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        novel.synopsis = "\n".join(p for p in paras if p) or soup.get_text(" ", strip=True)
        novel.status = _STATUS.get(detail.get("status"), "Unknown")
        novel.is_adult = bool(detail.get("is_adult"))
        novel.edition = (detail.get("type") or {}).get("name", "")
        novel.original_publisher = (detail.get("origin") or {}).get("title") or ""
        alt = (detail.get("alternative_titles") or "").strip()
        if alt:
            novel.alternative_titles = [alt]
        staff = (detail.get("staff") or {}).get("title", "").strip()
        if staff:
            novel.translators = [staff]
        names = [
            t["name"]
            for t in (detail.get("categories") or []) + (detail.get("tags") or [])
            if t.get("name")
        ]
        novel.tags = list(dict.fromkeys(names))

        rows: List[Dict[str, Any]] = []
        for page in range(1, 401):
            data = self.scraper.get_json(f"{_API}/{book_id}/chapters/?format=json&page={page}")
            rows += data.get("results", [])
            if not data.get("next"):
                break
        rows.sort(key=lambda r: (float(r.get("chapter_num") or 0), r["id"]))

        locked = [r for r in rows if (r.get("cost") or 0) > 0 or r.get("ad_unlock")]
        if locked:
            logger.info("%s: skipped %d locked chapters of %d", slug, len(locked), len(rows))
        novel.volumes = []
        novel.chapters = []
        volumes = sorted(
            {
                int(row["volume_num"])
                for row in rows
                if row.get("volume_num") is not None
                and not ((row.get("cost") or 0) > 0 or row.get("ad_unlock"))
            }
        )
        if not volumes:
            volumes = [1]
        for vol in volumes:
            novel.add_volume(id=vol, title=f"Volume {vol}")
        for row in rows:
            if (row.get("cost") or 0) > 0 or row.get("ad_unlock"):
                continue
            vol = row.get("volume_num")
            volume = int(vol) if vol is not None else (volumes[0] if volumes else 1)
            novel.add_chapter(
                url=f"{_SITE}/book/chapter/{row['id']}",
                title=(row.get("title") or "").strip(),
                volume=volume if volume in volumes else volumes[0],
            )

    def download_chapter(self, chapter: Chapter) -> None:
        arr = self.scraper.get_json(f"{self.absolute_url(chapter.url)}/_payload.json")
        chapter.body = _resolve_chapter(arr).get("content") or ""
