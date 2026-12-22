"""Shades of Adventure Fan Pages / SOAFP (soafp.com) - WordPress, custom post type.

Catalog = the REST ``novel`` post type (every published novel, paged). Novels
are not WP categories and chapters are ``chapter`` posts with no taxonomy link
to their novel, so the chapter list is read from the novel page: grouped in
volume ``<details>`` blocks, with unpublished (``li.scheduled``) entries skipped.
"""

from __future__ import annotations

from functools import cached_property
from html import unescape
import logging
import re
from typing import Any, Iterable

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_MAX_PAGES = 20
_CREDIT_RE = re.compile(
    r"^(?:translated and edited by|translated by|translator)\s*:\s*(.+?)\.?$",
    re.IGNORECASE,
)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "cancelled": NovelStatus.cancelled,
}


class SOAFPCrawler(CrawlerTemplate):
    can_search = True
    base_url = ["https://soafp.com/"]
    language = "en"
    has_mtl = False

    @property
    def api(self) -> str:
        return f"{self.base_url[0]}wp-json/wp/v2/"

    @cached_property
    def _novels(self) -> list[dict[str, Any]]:
        # REST listing, fetched once per run.
        out: list[dict[str, Any]] = []
        seen = set()
        for page in range(1, _MAX_PAGES + 1):
            data = self.scraper.get_json(
                f"{self.api}novel?per_page=100&page={page}&orderby=date&order=desc"
                "&_fields=id,slug,link,title"
            )
            if not isinstance(data, list) or not data:
                break
            for n in data:
                if n.get("slug") and n["slug"] not in seen:
                    seen.add(n["slug"])
                    out.append(n)
            if len(data) < 100:
                break
        return out

    def _result(self, n: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=unescape(n.get("title", {}).get("rendered", "")).strip(),
            url=n.get("link") or f"{self.base_url[0]}novel/{n['slug']}/",
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        q = query.lower().strip()
        rows = [self._result(n) for n in self._novels]
        return [r for r in rows if q in r.title.lower()][:50]

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        self._novel_url = novel.url
        slug = self._novel_url.rstrip("/").split("/")[-1]
        soup = self.scraper.get_soup(self._novel_url)

        title = soup.select_one("h1")
        self._novel.title = (
            title.get_text(" ", strip=True) if title else slug.replace("-", " ").title()
        )

        # Cover: the novel's featured image (REST media). The og:image is the site's generic share card.
        article = soup.select_one("article.novel")
        post_id = None
        article_tag = article.tag if article else None
        for cls in (article_tag.get("class") if article_tag else None) or []:
            if cls.startswith("post-") and cls[5:].isdigit():
                post_id = cls[5:]
        if post_id:
            meta = self.scraper.get_json(f"{self.api}novel/{post_id}?_fields=featured_media")
            media_id = (meta or {}).get("featured_media")
            if media_id:
                media = self.scraper.get_json(f"{self.api}media/{media_id}?_fields=source_url")
                self._novel.cover_url = str((media or {}).get("source_url") or "")

        self._novel.tags = [
            a.get_text(" ", strip=True)
            for a in soup.select("#novel-genres-list a.genre-item, #novel-tags-list a.tag-item")
        ]

        synopsis = soup.select_one(".entry-synopsis")
        if synopsis:
            for junk in synopsis.select("script, style, .code-block, h1"):
                junk.decompose()
            self._novel.synopsis = synopsis.get_text("\n", strip=True)

        badge = soup.select_one("#novel-status-display .status-badge")
        if badge:
            self._novel.status = _STATUS.get(
                badge.get_text(strip=True).lower(), NovelStatus.unknown
            )

        self._novel.volumes = []
        volume_no = 0
        skipped = 0
        for details in soup.select("details"):
            label = details.select_one("summary.volume-header")
            if not label:
                continue
            volume_no += 1
            self._novel.volumes.append(
                Volume(id=volume_no, title=(str(label.get("data-volume-id") or "")).strip())
            )
            skipped += len(details.select("ul.chapter-list li.scheduled"))
            for a in details.select("ul.chapter-list li:not(.scheduled) a[href]"):
                href = str(a["href"] or "")
                name = a.select_one("span:not(.release-date)")
                self._novel.chapters.append(
                    Chapter(
                        id=len(self._novel.chapters) + 1,
                        volume=volume_no,
                        title=(
                            name.get_text(" ", strip=True) if name else a.get_text(" ", strip=True)
                        ),
                        url=href,
                    )
                )
        if not self._novel.volumes:
            self._novel.volumes = [Volume(id=1)]
        if not self._novel.chapters:
            logger.info("No chapters found on %s", self._novel_url)
        if skipped:
            logger.info(
                "Skipped %d unpublished (locked) chapters on %s",
                skipped,
                self._novel_url,
            )

        # Translator credit lines on the first chapter become the translators metadata.
        names: list[str] = []
        if self._novel.chapters:
            first = self.scraper.get_soup(self._novel.chapters[0].url)
            for p in first.select(".entry-content.chapter-content p"):
                m = _CREDIT_RE.match(p.get_text(" ", strip=True))
                if m and m.group(1).strip() not in names:
                    names.append(m.group(1).strip())
        self._novel.translators = names

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one(".entry-content.chapter-content")
        if not body:
            raise LNException(f"No chapter body (locked or removed): {chapter.url}")
        for junk in body.select("script, style, .code-block, ins, iframe"):
            junk.decompose()
        # The credit line is kept as novel metadata (translators), so it is not repeated in the body.
        for p in body.find_all("p"):
            if _CREDIT_RE.match(p.get_text(" ", strip=True)):
                p.decompose()
        return self.cleaner.extract_contents(body)
