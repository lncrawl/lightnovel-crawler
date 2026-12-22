"""lightnovelasia.com — Supabase-backed SPA.

Novels are served at ``/novel/<slug>``; chapters at ``/novel/<slug>/chapter/<id>``,
where ``<id>`` is the chapter row id, not its number. Excluded content:

- Chapters with ``cjk_chapter_id`` set (coin-sponsored AI translations).
- Chapters with ``coins > 0``, and novels with ``requires_coins`` or
  ``is_login_exclusive``.
"""

import logging
from typing import Iterable
from urllib.parse import quote

from lncrawl.core import Chapter, Novel, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.supabase_spa import SupabaseSPATemplate

logger = logging.getLogger(__name__)

_VISIBLE = "publish_status=eq.Published&deleted_at=is.null&is_sandbox=eq.false"
_CATALOG_COLS = "id,title,original_title,slug,cover_image,author,status,total_views"
_NOVEL_COLS = (
    "id,title,original_title,slug,author,status,genres,tags,description,cover_image,"
    "requires_coins,is_login_exclusive"
)


class LightNovelAsiaCrawler(SupabaseSPATemplate):
    base_url = ["https://lightnovelasia.com/"]
    language = "en"
    can_search = True
    chapter_table = "chapters"
    body_column = "content"

    def _novel_url(self, slug: str) -> str:
        home = self.scraper.origin.rstrip("/") + "/"
        return f"{home}novel/{quote(slug)}"

    def _result(self, n: dict) -> SearchResult:
        return SearchResult(
            title=(n.get("title") or "").strip(),
            url=self._novel_url(n["slug"]),
            info=f"{n.get('status') or 'unknown'} · {n.get('author') or 'unknown author'}",
            cover=n.get("cover_image") or None,
        )

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        pattern = quote(f"*{query.strip()}*", safe="*")
        rows = self.rest(
            "novel_catalog",
            f"select={_CATALOG_COLS}&{_VISIBLE}&title=ilike.{pattern}"
            "&order=total_views.desc,id.asc&limit=50",
        )
        return [self._result(n) for n in rows if n.get("slug")]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        slug = self.novel_slug(novel.url)
        rows = self.rest("novels", f"select={_NOVEL_COLS}&slug=eq.{quote(slug)}&{_VISIBLE}&limit=1")
        if not rows:
            raise LNException(f"Novel not found: {slug}")
        n = rows[0]
        if n.get("requires_coins") or n.get("is_login_exclusive"):
            raise LNException("Novel is paywalled or login-only on the site")

        novel.title = (n.get("title") or "").strip()
        novel.author = (n.get("author") or "").strip()
        novel.cover_url = n.get("cover_image") or ""
        novel.synopsis = (n.get("description") or "").strip()
        novel.genres = self.clean_list(n.get("genres") or [])
        novel.tags = self.clean_list(n.get("tags") or [])
        novel.status = self.parse_status(n.get("status")).value
        alt = (n.get("original_title") or "").strip()
        novel.alternative_titles = [alt] if alt and alt != novel.title else []

        rows = self.rest_all(
            "chapters",
            "select=id,chapter_number,title,coins,cjk_chapter_id"
            f"&novel_id=eq.{n['id']}&status=eq.Published&deleted_at=is.null"
            "&order=sort_order.asc,id.asc",
        )
        ai = paid = 0
        for row in rows:
            if row.get("cjk_chapter_id"):
                ai += 1
                continue
            if (row.get("coins") or 0) > 0:
                paid += 1
                continue
            number = row.get("chapter_number")
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=f"{self._novel_url(slug)}/chapter/{row['id']}",
                    title=(row.get("title") or "").strip() or f"Chapter {number}",
                    volume=1,
                    chapter_id=row["id"],
                )
            )
        if ai or paid:
            logger.info(
                f"Skipped {ai} AI-sponsored and {paid} coin-locked chapter(s) of {novel.url}"
            )
        if not novel.chapters:
            raise LNException("No free, non-AI chapters are available for this novel")
        novel.volumes = [Volume(id=1)]
