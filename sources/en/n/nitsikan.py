"""nitsikan.com — Supabase-backed SPA.

Novels are served at ``/novel/<slug>``; chapters at ``/novel/<slug>/chapter/<n>``.
A novel with ``chapters_locked`` set is skipped, and so is any chapter with
``is_free=false``. ``publisher`` is the English publisher, ``licensor`` the
original one. ``content_rating`` "Rated R" or "Adults Only (18+)" marks a novel
adult.
"""

import logging
import re
from typing import Any, Iterable, List
from urllib.parse import quote

from lncrawl.core import Chapter, Novel, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.supabase_spa import SupabaseSPATemplate

logger = logging.getLogger(__name__)

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)
_LIST_COLS = "id,title,slug,cover_url,author_name,status,view_count"
_NOVEL_COLS = (
    "id,title,slug,synopsis,cover_url,genres,tags,status,author_name,translator,editor,"
    "publisher,licensor,content_rating,chapters_locked"
)
_ADULT_RATINGS = {"rated r", "adults only (18+)"}


class NitsikanCrawler(SupabaseSPATemplate):
    base_url = ["https://nitsikan.com/"]
    language = "en"
    can_search = True
    chapter_table = "chapters"
    body_column = "content"

    def _novel_url(self, n: dict) -> str:
        home = self.scraper.origin.rstrip("/") + "/"
        return f"{home}novel/{quote(n.get('slug') or n['id'])}"

    def _result(self, n: dict) -> SearchResult:
        return SearchResult(
            title=(n.get("title") or "").strip(),
            url=self._novel_url(n),
            info=f"{n.get('status') or 'unknown'} · {n.get('author_name') or 'unknown author'}",
            cover=n.get("cover_url") or None,
        )

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        q = query.lower().strip()
        rows = self.rest_all("novels", f"select={_LIST_COLS}&status=neq.draft&order=id.asc")
        hits = [
            n
            for n in rows
            if q in (n.get("title") or "").lower() or q in (n.get("author_name") or "").lower()
        ]
        return [self._result(n) for n in hits][:50]

    # -- novel --------------------------------------------------------- #

    def _find_novel(self, slug: str) -> dict:
        rows = self.rest("novels", f"select={_NOVEL_COLS}&slug=eq.{quote(slug)}&limit=1")
        if not rows and _UUID_RE.match(slug):
            rows = self.rest("novels", f"select={_NOVEL_COLS}&id=eq.{slug}&limit=1")
        if not rows:
            raise LNException(f"Novel not found: {slug}")
        return rows[0]

    def read_novel(self, novel: Novel) -> None:
        n = self._find_novel(self.novel_slug(novel.url))
        if n.get("chapters_locked") is True:
            raise LNException("Chapters are locked for this novel on the site")

        novel.title = (n.get("title") or "").strip()
        novel.author = (n.get("author_name") or "").strip()
        novel.cover_url = n.get("cover_url") or ""
        novel.synopsis = (n.get("synopsis") or "").strip()
        novel.genres = self.clean_list(n.get("genres") or [])
        novel.tags = self.clean_list(n.get("tags") or [])
        novel.status = self.parse_status(n.get("status")).value
        novel.translators = self.clean_list([n.get("translator")])
        novel.editors = self.clean_list([n.get("editor")])
        novel.english_publisher = (n.get("publisher") or "").strip()
        novel.original_publisher = (n.get("licensor") or "").strip()
        novel.is_adult = (n.get("content_rating") or "").strip().lower() in _ADULT_RATINGS

        volumes = self.rest_all(
            "volumes",
            f"select=number,title,chapter_start,chapter_end&novel_id=eq.{n['id']}"
            "&order=number.asc,id.asc",
        )
        novel.volumes = [
            Volume(
                id=v["number"],
                title=(v.get("title") or f"Volume {v['number']}").strip(),
                start_chapter=v.get("chapter_start"),
                final_chapter=v.get("chapter_end"),
            )
            for v in volumes
        ]
        if not novel.volumes:
            novel.volumes = [Volume(id=1)]

        rows = self.rest_all(
            "chapters",
            f"select=id,number,title,is_free&novel_id=eq.{n['id']}"
            "&status=eq.published&order=number.asc,id.asc",
        )
        locked = 0
        for row in rows:
            if row.get("is_free") is not True:
                locked += 1
                continue
            number = row["number"]
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=f"{self._novel_url(n)}/chapter/{number}",
                    title=(row.get("title") or "").strip() or f"Chapter {number}",
                    volume=self._volume_for(novel.volumes, number),
                    chapter_id=row["id"],
                )
            )
        if locked:
            logger.info(f"Skipped {locked} locked chapter(s) of {novel.url}")
        if not novel.chapters:
            raise LNException("No free chapters are available for this novel")

    @staticmethod
    def _volume_for(volumes: List[Volume], number: Any) -> int:
        try:
            num = float(number)
        except (TypeError, ValueError):
            return volumes[0].id if volumes else 1
        for v in volumes:
            start = v.get("start_chapter")
            end = v.get("final_chapter")
            if start is not None and end is not None and float(start) <= num <= float(end):
                return v.id
        return volumes[0].id if volumes else 1
