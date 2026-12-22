"""kowebnovel.com: Lovable/Vite single-page site on Supabase.

Novels are served at ``/novel/<uuid>``; chapters at ``/novel/<uuid>/chapter/<n>``.
A novel with ``premium_enabled`` has its last ``premium_chapter_count`` chapters
locked; those are skipped and counted in the log.
"""

import logging
from typing import Iterable
from urllib.parse import quote

from lncrawl.core import Chapter, Novel, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.supabase_spa import SupabaseSPATemplate

logger = logging.getLogger(__name__)

_LIST_COLS = "id,title,author,cover_image,status"
_NOVEL_COLS = (
    "id,title,author,description,cover_image,genres,status,premium_enabled,premium_chapter_count"
)


class KowebnovelCrawler(SupabaseSPATemplate):
    base_url = ["https://kowebnovel.com/"]
    language = "en"
    can_search = True

    def _novel_url(self, n: dict) -> str:
        home = self.scraper.origin.rstrip("/") + "/"
        return f"{home}novel/{quote(str(n['id']))}"

    def _result(self, n: dict) -> SearchResult:
        return SearchResult(
            title=(n.get("title") or "").strip(),
            url=self._novel_url(n),
            info=f"{n.get('status') or 'unknown'} · {n.get('author') or 'unknown author'}",
            cover=n.get("cover_image") or None,
        )

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        q = query.lower().strip()
        rows = self.rest_all("novels", f"select={_LIST_COLS}&order=title.asc")
        hits = [
            n
            for n in rows
            if q in (n.get("title") or "").lower() or q in (n.get("author") or "").lower()
        ]
        return [self._result(n) for n in hits][:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        novel_id = self.novel_slug(novel.url)
        rows = self.rest("novels", f"select={_NOVEL_COLS}&id=eq.{quote(novel_id)}&limit=1")
        if not rows:
            raise LNException(f"Novel not found: {novel_id}")
        n = rows[0]

        novel.title = (n.get("title") or "").strip()
        novel.author = (n.get("author") or "").strip()
        novel.cover_url = n.get("cover_image") or ""
        novel.synopsis = (n.get("description") or "").strip()
        novel.genres = self.clean_list(n.get("genres") or [])
        novel.status = self.parse_status(n.get("status")).value
        novel.volumes = [Volume(id=1)]

        rows = self.rest_all(
            "chapters",
            f"select=id,chapter_number,title&novel_id=eq.{quote(novel_id)}"
            "&order=chapter_number.asc,id.asc",
        )
        locked_count = (
            int(n.get("premium_chapter_count") or 0) if n.get("premium_enabled") is True else 0
        )
        first_locked = max(len(rows) - locked_count, 0)
        for index, row in enumerate(rows):
            if index >= first_locked:
                continue
            number = row["chapter_number"]
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=f"{self._novel_url(n)}/chapter/{number}",
                    title=(row.get("title") or "").strip() or f"Chapter {number}",
                    volume=1,
                    chapter_id=row["id"],
                )
            )
        if len(rows) > first_locked:
            logger.info(f"Skipped {len(rows) - first_locked} locked chapter(s) of {novel.url}")
        if not novel.chapters:
            raise LNException("No free chapters are available for this novel")
