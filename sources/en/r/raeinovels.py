"""RAEI Novels (raeinovels.com) — human Korean→English fan translation group.

Vite SPA backed by a clean JSON API on ``api.raeinovels.com``; this source
never parses HTML.

* ``GET /novels?search=<q>``              search (also ``page``/``limit``)
* ``GET /novels/{titleId}?public=true``   metadata
* ``GET /novels/{titleId}/chapters``      table of contents
      ``?public=true&status=posted&page=<n>&limit=200``
* ``GET /novels/{titleId}/chapters/{n}?public=true``   chapter content

Only posted (free) chapters are collected: subscriber "tiers" unlock chapters
ahead of the last posted number, and those are the paid ones.
"""

import logging
import re
from typing import Any, Dict, List
from urllib.parse import quote, urlencode

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_API = "https://api.raeinovels.com"

_STATUSES = {
    "ongoing": "Ongoing",
    "completed": "Completed",
    "complete": "Completed",
    "finished": "Completed",
    "hiatus": "Hiatus",
    "dropped": "Hiatus",
    "cancelled": "Hiatus",
}


class RaeiNovelsCrawler(CrawlerTemplate):
    base_url = "https://raeinovels.com/"
    language = "en"
    can_search = True

    # -- helpers ------------------------------------------------------- #

    def _title_id(self, url: str = "") -> str:
        url = url or ""
        match = re.search(r"/(?:novel|series)/([^/?#]+)", url)
        if match:
            return match.group(1)
        return url.rstrip("/").rsplit("/", 1)[-1]

    def _search_result(self, item: Dict[str, Any]) -> SearchResult:
        info = " | ".join(
            str(value) for value in (item.get("novelAuthor"), item.get("novelStatus")) if value
        )
        return SearchResult(
            title=(item.get("novelTitle") or "").strip(),
            url=f"{self.scraper.origin}novel/{quote(str(item.get('novelTitleId', '')))}",
            info=info,
            cover=self.absolute_url(item.get("coverUrl") or ""),
        )

    # -- Crawler API --------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        params = urlencode({"search": query, "limit": 24})
        data = self.scraper.get_json(f"{_API}/novels?{params}") or {}
        payload = data.get("data", data) if isinstance(data, dict) else {}
        novels = payload.get("novels") or []
        return [self._search_result(n) for n in novels][:10]

    def read_novel(self, novel: Novel) -> None:
        title_id = self._title_id(novel.url)
        if not title_id:
            raise LNException(f"Cannot determine novel id from {novel.url!r}")

        data = self.scraper.get_json(f"{_API}/novels/{quote(title_id)}?public=true") or {}
        book = data.get("data", data) if isinstance(data, dict) else {}

        novel.title = (book.get("novelTitle") or "").strip()
        novel.author = (book.get("novelAuthor") or "").strip()
        novel.synopsis = (book.get("novelSummary") or "").strip()
        novel.cover_url = book.get("coverUrl") or ""

        if book.get("translatorUsername"):
            novel.translators = [book["translatorUsername"]]

        source_title = (book.get("sourceTitle") or "").strip()
        if source_title and source_title != novel.title:
            novel.alternative_titles = [source_title]

        genres = [str(g).strip() for g in (book.get("genre") or []) if str(g).strip()]
        tags: List[str] = []
        adult = False
        for key in ("novelTags", "nuTags"):
            for tag in book.get(key) or []:
                text = str(tag).strip()
                # "R-18" is a content rating, not a tag
                if text.upper() == "R-18":
                    adult = True
                elif text and text.lower() not in (t.lower() for t in tags):
                    tags.append(text)
        novel.genres = genres
        novel.tags = list(dict.fromkeys(genres + tags))
        novel.is_adult = adult

        status = str((book.get("raeiNovels") or {}).get("novelStatus") or "").lower()
        novel.status = _STATUSES.get(status, "Unknown")

        novel.volumes = []
        novel.chapters = []
        novel.add_volume(id=1, title="Volume 1")
        self._list_chapters(novel, title_id)
        logger.info("Found %d free chapters for %s", len(novel.chapters), novel.title)

    def _list_chapters(self, novel: Novel, title_id: str) -> None:
        page = 1
        seen = set()
        while page <= 100:
            params = urlencode({"public": "true", "status": "posted", "page": page, "limit": 200})
            data = self.scraper.get_json(f"{_API}/novels/{quote(title_id)}/chapters?{params}") or {}
            payload = data.get("data", data) if isinstance(data, dict) else {}
            chapters = payload.get("chapters") or []
            if not chapters:
                break

            for item in chapters:
                status = (item.get("raeiNovels") or {}).get("chapterStatus")
                number = item.get("chapterNumber")
                if status != "posted" or number is None:
                    continue
                url = f"{_API}/novels/{quote(title_id)}/chapters/{number}?public=true"
                if url in seen:
                    continue
                seen.add(url)
                title = re.sub(r"\s*\u200b?\s*$", "", item.get("chapterTitle") or "")
                novel.add_chapter(
                    title=title or f"Chapter {number}",
                    url=url,
                    volume=1,
                )

            pagination = payload.get("pagination") or {}
            if page >= int(pagination.get("pages") or 1):
                break
            page += 1

    def download_chapter(self, chapter: Chapter) -> None:
        data = self.scraper.get_json(self.absolute_url(chapter.url)) or {}
        body = data.get("data", data) if isinstance(data, dict) else {}
        html = body.get("chapterContentHtml") or ""
        if not html:
            markdown = body.get("chapterContentMarkdown") or ""
            html = "".join(
                f"<p>{line.strip()}</p>" for line in str(markdown).splitlines() if line.strip()
            )
        if not html:
            chapter.body = ""
            return
        html = re.sub(r"<p>\s*\[\[block:[^\]]+\]\]\s*</p>", "", html)
        html = re.sub(r"\[\[block:[^\]]+\]\]", "", html)
        chapter.body = html.strip()
