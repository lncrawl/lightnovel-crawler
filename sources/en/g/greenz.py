"""Greenz (greenz.com): English translations on a public JSON API.

- Catalog: ``api.greenz.com/api/v1/novels`` (one request, 77 novels). The search
  parameter is ignored by the API, so search filters the catalog locally.
- Novel: ``/novels/{id}`` gives title, author, synopsis, genres, tags, status.
- Chapters: ``/chapters?novelId=`` lists every chapter with ``isPremium``.
  Premium chapters have no body on the API (content is empty), so they are
  skipped before download and counted in the log.
- Body: ``/chapters/{id}`` returns ``content`` (HTML paragraphs).
"""

import logging
from typing import Any, Dict, Iterable, List, Optional

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult

logger = logging.getLogger(__name__)

_SITE = "https://greenz.com"
_API = "https://api.greenz.com/api/v1"
_STATUS = {
    "ONGOING": "Ongoing",
    "COMPLETED": "Completed",
    "HIATUS": "Hiatus",
}


class GreenzCrawler(CrawlerTemplate):
    base_url = [
        "https://greenz.com/",
        "https://www.greenz.com/",
    ]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog_cache: List[Dict[str, Any]] = []

    def _catalog(self) -> List[Dict[str, Any]]:
        if not self._catalog_cache:
            for page in range(1, 6):
                data = self.scraper.get_json(f"{_API}/novels?page={page}&limit=100")["data"]
                self._catalog_cache += data["items"]
                if not data["meta"]["hasNextPage"]:
                    break
        if not self._catalog_cache:
            raise ValueError("Greenz catalog is empty")
        return self._catalog_cache

    @staticmethod
    def _cover(novel: Dict[str, Any]) -> Optional[str]:
        cover = (novel.get("cover") or {}).get("url")
        return f"{_SITE}{cover}" if cover else None

    def _result(self, novel: Dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=novel["name"].strip(),
            url=f"{_SITE}/novels/{novel['slug']}",
            info=(
                f"{novel.get('status', '').title()} | "
                f"{novel.get('premiumChapterCount', 0)} premium chapters"
            ),
            cover=self._cover(novel),
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        q = query.strip().lower()
        hits = [
            n
            for n in self._catalog()
            if q in n["name"].lower() or q in (n.get("alternativeNames") or "").lower()
        ]
        return [self._result(n) for n in hits[:50]]

    def read_novel(self, novel: Novel) -> None:
        novel_id = novel.url.rstrip("/").rsplit("/", 1)[-1]
        slug = novel_id
        catalog = {n["slug"]: n for n in self._catalog()}
        if slug in catalog:
            novel_id = str(catalog[slug]["id"])
        data = self.scraper.get_json(f"{_API}/novels/{novel_id}")["data"]

        novel.title = data["name"].strip()
        novel.author = (data.get("author") or "").strip()
        novel.cover_url = self._cover(data) or ""
        novel.synopsis = (data.get("description") or "").strip()
        novel.status = _STATUS.get(data.get("status"), "Unknown")
        novel.is_adult = bool(data.get("isAgeRestricted"))
        alt = (data.get("alternativeNames") or "").strip()
        if alt and alt != novel.title:
            novel.alternative_titles = [alt]
        novel.tags = [
            t["name"] for t in data.get("genres", []) + data.get("tags", []) if t.get("name")
        ]

        rows: List[Dict[str, Any]] = []
        for page in range(1, 21):
            payload = self.scraper.get_json(
                f"{_API}/chapters?novelId={data['id']}&page={page}&limit=100"
            )["data"]
            rows += payload["items"]
            if not payload["meta"]["hasNextPage"]:
                break
        locked = [r for r in rows if r.get("isPremium")]
        if locked:
            logger.info("%s: skipped %d premium chapters of %d", slug, len(locked), len(rows))
        for row in sorted(rows, key=lambda r: r.get("position") or 0):
            if row.get("isPremium"):
                continue
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=f"{_API}/chapters/{row['id']}",
                    title=(row.get("name") or f"Chapter {row.get('chapterNumber')}").strip(),
                )
            )

    def download_chapter(self, chapter: Chapter) -> None:
        data = self.scraper.get_json(chapter.url)["data"]
        chapter.body = data.get("content") or ""
