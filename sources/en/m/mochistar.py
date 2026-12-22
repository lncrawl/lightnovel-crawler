"""Mochistar (mochistar.org) - WordPress, jormuntl theme, CPTs ``webnovel`` and ``chapter``.

Only ``mochistar.org`` is used. The story and chapter HTML pages sit behind a
Cloudflare challenge, so everything is read from the public WP REST API:

- Catalog: ``/wp-json/wp/v2/webnovel`` (``_embed`` gives cover, terms, etc.).
- Chapters: ``/wp-json/wp/v2/chapter``, grouped client-side by ``novel_id``.
- Body: ``chapter/<id>`` ``content.rendered``.
- Password-protected chapters (``content.protected``) are left out and counted.
"""

import html
from html import unescape
import logging
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wp_webnovel import WPWebnovelTemplate

logger = logging.getLogger(__name__)

_STATUS_MAP = {
    "ongoing": "Ongoing",
    "completed": "Completed",
    "complete": "Completed",
    "hiatus": "Hiatus",
    "on hiatus": "Hiatus",
}


class MochistarCrawler(WPWebnovelTemplate):
    base_url = ["https://mochistar.org/"]
    language = "en"
    catalog_embed = "_embed"

    def initialize(self) -> None:
        super().initialize()
        self._chapter_index: Optional[Dict[int, List[Dict[str, Any]]]] = None
        self._body_ids: Dict[str, int] = {}
        self._skipped_locked = 0

    # -- catalog ------------------------------------------------------- #

    @staticmethod
    def _term_names(w: Dict[str, Any], taxonomy: str) -> List[str]:
        names: List[str] = []
        for group in (w.get("_embedded") or {}).get("wp:term") or []:
            for term in group or []:
                if term.get("taxonomy") == taxonomy:
                    names.append(unescape(term.get("name", "")).strip())
        return [n for n in names if n]

    @staticmethod
    def _embedded_cover(rec: Dict[str, Any]) -> Optional[str]:
        try:
            url = rec["_embedded"]["wp:featuredmedia"][0]["source_url"]
        except (KeyError, IndexError, TypeError):
            return None
        return str(url) if url else None

    def _result(self, rec: Dict[str, Any]) -> SearchResult:
        status = self._term_names(rec, "novel_status")
        return SearchResult(
            title=unescape(rec.get("title", {}).get("rendered", "")).strip(),
            url=rec["link"],
            info=status[0] if status else "",
            cover=self._embedded_cover(rec),
        )

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        slug = novel.url.rstrip("/").split("/")[-1]
        recs = self.scraper.get_json(f"{self.api}webnovel?slug={quote_plus(slug)}&_embed")
        if not isinstance(recs, list) or not recs:
            raise LNException(f"No webnovel record for {novel.url}")
        w = recs[0]

        novel.title = unescape(w.get("title", {}).get("rendered", "")).strip()
        novel.cover_url = self._embedded_cover(w) or ""
        novel.synopsis = self._clean_html(w.get("content", {}).get("rendered", ""))
        novel.translators = self._term_names(w, "novel_translator")
        novel.tags = [
            t
            for t in self._term_names(w, "novel_genre") + self._term_names(w, "novel_category")
            if t.lower() != novel.title.lower()
        ]
        status = self._term_names(w, "novel_status")
        if status:
            novel.status = _STATUS_MAP.get(status[0].lower(), "Unknown")

        novel.volumes = [Volume(id=1)]
        index = self._index_for(w["id"])
        skipped = 0
        for rec in index:
            if rec["protected"]:
                skipped += 1
                continue
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    volume=1,
                    url=rec["link"],
                    title=unescape(rec["title"]).strip() or f"Chapter {rec['num']}",
                    chapter_id=rec["id"],
                )
            )
        if skipped:
            logger.info(f"Skipped {skipped} locked (password-protected) chapter(s) of {novel.url}")

    def _index_for(self, novel_id: int) -> List[Dict[str, Any]]:
        if self._chapter_index is None:
            self._chapter_index = self._load_chapter_index()
        return self._chapter_index.get(novel_id, [])

    def _load_chapter_index(self) -> Dict[int, List[Dict[str, Any]]]:
        index: Dict[int, List[Dict[str, Any]]] = {}
        fields = "id,link,novel_id,chapter_number,title,content"
        page, total = 1, 1
        while page <= total:
            resp = self.scraper.get(f"{self.api}chapter?per_page=100&page={page}&_fields={fields}")
            total = int(resp.headers.get("X-WP-TotalPages", page))
            data = resp.json()
            if not isinstance(data, list):
                break
            for e in data:
                index.setdefault(e["novel_id"], []).append(
                    {
                        "id": e["id"],
                        "link": e["link"],
                        "num": e.get("chapter_number") or 0,
                        "title": (e.get("title") or {}).get("rendered", ""),
                        "protected": bool((e.get("content") or {}).get("protected")),
                    }
                )
            page += 1
        for recs in index.values():
            recs.sort(key=lambda r: r["num"])
        return index

    # -- body ---------------------------------------------------------- #

    def _clean_html(self, rendered: str) -> str:
        soup = self.scraper.make_soup(f"<div>{rendered}</div>")
        root = soup.select_one("div") or soup
        paras = [p.text for p in root.select("p") if p.text]
        if not paras and root.text:
            paras = [root.text]
        return "\n".join(f"<p>{html.escape(t)}</p>" for t in paras)

    def download_chapter(self, chapter: Chapter) -> None:
        chapter_id = chapter.get("chapter_id") or self._body_ids.get(chapter.url)
        if chapter_id is None:
            raise LNException(f"Unknown chapter id for {chapter.url}")
        data = self.scraper.get_json(f"{self.api}chapter/{chapter_id}?_fields=id,content")
        content = data.get("content") or {}
        if content.get("protected"):
            raise LNException(f"Locked (password-protected) chapter: {chapter.url}")
        rendered = content.get("rendered") or ""
        if not rendered.strip():
            raise LNException(f"Empty chapter body at {chapter.url}")
        soup = self.scraper.make_soup(f"<div>{rendered}</div>")
        root = soup.select_one("div") or soup
        chapter.body = self.cleaner.extract_contents(root)
