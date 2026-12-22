"""inkfiles.io (Inkfiles) — publisher novels and comics on a Supabase SPA.

Novels are at ``/novel/<slug>/``, chapters at ``/novel/<slug>/<chapter-slug>``.
Chapter bodies come from the ``get_chapter_content_secured`` RPC, which returns
a preview (``preview_only``) for premium chapters the caller has not bought.
"""

from datetime import datetime, timezone
from html import escape
import logging
import re
from typing import Iterable, List
from urllib.parse import quote

from lncrawl.core import Chapter, Novel, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.supabase_spa import SupabaseSPATemplate

logger = logging.getLogger(__name__)

_LIST_COLS = "id,title,slug,author,status,cover_url,genre"
_ADULT = {"adult", "smut", "erotica", "hentai", "r18", "r-18", "18+"}
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_MD_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_MD_ITALIC_RE = re.compile(r"(?<!\*)\*([^*]+)\*(?!\*)")
_MD_HEADING_RE = re.compile(r"#{1,6}\s+(.*)", re.DOTALL)
_CHAPTER_PREFIX_RE = re.compile(r"chapter\s+\d", re.IGNORECASE)


class InkfilesCrawler(SupabaseSPATemplate):
    base_url = ["https://inkfiles.io/"]
    language = "en"
    can_search = True

    def _novel_url(self, slug: str) -> str:
        home = self.scraper.origin.rstrip("/") + "/"
        return f"{home}novel/{quote(slug)}"

    def _result(self, n: dict) -> SearchResult:
        return SearchResult(
            title=(n.get("title") or "").strip(),
            url=self._novel_url(str(n.get("slug") or "")),
            info=f"{n.get('status') or 'unknown'} · {n.get('author') or 'unknown author'}",
            cover=n.get("cover_url") or None,
        )

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        q = query.lower().strip()
        rows = self.rest_all(
            "novels",
            f"select={_LIST_COLS}&published=eq.true&order=title.asc",
        )
        hits = [
            n
            for n in rows
            if q in (n.get("title") or "").lower() or q in (n.get("author") or "").lower()
        ]
        return [self._result(n) for n in hits][:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        slug = self.novel_slug(novel.url)
        rows = self.rest(
            "novels",
            f"select=*&slug=eq.{quote(slug)}&published=eq.true&limit=1",
        )
        if not rows:
            raise LNException(f"Novel not found: {slug}")
        n = rows[0]

        novel.title = (n.get("title") or "").strip()
        novel.author = (n.get("author") or "").strip()
        novel.cover_url = n.get("cover_url") or ""
        novel.synopsis = (n.get("description") or "").strip()
        novel.genres = self.clean_list(n.get("genre") or [])
        novel.english_publisher = (n.get("imprint") or "").strip()
        novel.status = self.parse_status(n.get("status")).value
        novel.is_adult = any(g.casefold() in _ADULT for g in novel.genres)
        novel.volumes = [Volume(id=1)]

        rows = self.rest_all(
            "chapters",
            "select=id,title,slug,chapter_number,premium,publish_at"
            f"&novel_id=eq.{quote(str(n['id']))}&published=eq.true"
            "&order=chapter_number.asc,id.asc",
        )
        locked = 0
        for row in rows:
            if self._is_scheduled(row):
                continue
            if row.get("premium"):
                locked += 1
                continue
            number = row.get("chapter_number")
            chapter_slug = (row.get("slug") or "").strip() or (
                f"chapter-{number}" if number is not None else ""
            )
            title = (row.get("title") or "").strip()
            if not title:
                title = f"Chapter {number}" if number is not None else ""
            elif number is not None and not _CHAPTER_PREFIX_RE.match(title):
                title = f"Chapter {number}: {title}"
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=f"{self._novel_url(slug)}/{quote(chapter_slug)}",
                    title=title,
                    volume=1,
                    chapter_id=row["id"],
                )
            )
        if locked:
            logger.info(f"Skipped {locked} locked chapter(s) of {novel.url}")
        if not novel.chapters:
            raise LNException("No free chapters are available for this novel")

    def _is_scheduled(self, row: dict) -> bool:
        """A chapter with a future ``publish_at`` is not published yet."""
        when = self.parse_time(row.get("publish_at"))
        if when is None:
            return False
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return when > datetime.now(timezone.utc)

    # -- chapters ------------------------------------------------------ #

    def download_chapter(self, chapter: Chapter) -> None:
        row_id = self.chapter_row_id(chapter)
        if not row_id:
            raise LNException(f"No chapter id for {chapter.url}")
        data = self.rpc("get_chapter_content_secured", {"p_chapter_id": row_id})
        if not isinstance(data, dict):
            raise LNException(f"Unexpected chapter payload: {chapter.url}")
        if data.get("preview_only") or data.get("has_full_access") is False:
            raise LNException(f"Locked chapter: {chapter.url}")
        content = str(data.get("content") or "")
        if not content.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")
        chapter.body = self._markdown_body(content)

    def _markdown_body(self, content: str) -> str:
        parts: List[str] = []
        for block in re.split(r"\n\s*\n", content.replace("\xa0", " ")):
            text = block.strip()
            if not text:
                continue
            heading = _MD_HEADING_RE.match(text)
            if heading:
                text = heading.group(1).strip()
            if not text.strip("* "):
                continue
            text = " ".join(text.split())
            html = escape(text)
            html = _MD_LINK_RE.sub(r'<a href="\2">\1</a>', html)
            html = _MD_BOLD_RE.sub(r"<strong>\1</strong>", html)
            html = _MD_ITALIC_RE.sub(r"<em>\1</em>", html)
            parts.append(f"<p>{html}</p>")
        if not parts:
            raise LNException("Empty chapter body")
        return self.html_body("".join(parts))
