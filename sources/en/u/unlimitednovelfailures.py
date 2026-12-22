"""Unlimited Novel Failures (unlimitednovelfailures.mangamatters.com) — self-hosted
WordPress carrying human translations of Japanese light novels.

Route: ``/wp-json/wp/v2/pages``. A novel is a top-level page (TsukiTsuki) or a
child of the Teaser index page; each volume is a child page holding the volume's
full text, segmented by ``<a id="chapterNN" href="#top">`` headings (the chapter
id is the anchor). Illustrations pages (images only) are skipped. The site states
no author or synopsis on the novel pages, and no MTL declaration anywhere; every
page is public full text (no locked chapters found in the 31-page catalog).

Measured 2026-12-15: 9 novels — TsukiTsuki (12 volumes + Specials), Shinanai
Otoko (2 volumes), Konjiki no Word Master (18 chapters), Trinity Seven
(prologue + 6), Isekai Mahou (3) and four one-chapter teasers.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, quote_plus, unquote, urlsplit

from bs4 import BeautifulSoup, Tag

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    SearchResult,
    Volume,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_HOME = "https://unlimitednovelfailures.mangamatters.com/"
_API = f"{_HOME}wp-json/wp/v2/"
_VOLUME_LIKE = re.compile(r"^(?:volume|illustrations|specials)\b", re.IGNORECASE)
_ILLUSTRATIONS = re.compile(r"^illustrations\b", re.IGNORECASE)
# Drama CD transcripts and the site's static pages are not novels.
_NON_NOVEL = re.compile(r"drama\s*cd", re.IGNORECASE)
_HEADING = re.compile(
    r"^(?:prologue|epilogue|afterword|chapter\s+\d+|side\s+story"
    r"|extra(?:\s+chapter)?)\b",
    re.IGNORECASE,
)
_PLACEHOLDER = re.compile(r"placeholder|default|no-?image", re.IGNORECASE)


def _title(rec: dict[str, Any]) -> str:
    return " ".join(unescape(rec.get("title", {}).get("rendered", "")).split())


def _make_soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html or "", "lxml")


class UnlimitedNovelFailuresCrawler(CrawlerTemplate):
    base_url = ["https://unlimitednovelfailures.mangamatters.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._pages_cache: list[dict[str, Any]] | None = None
        self._content_cache: dict[int, str] = {}
        self._menu_order: dict[str, int] | None = None

    def _soup(self, url: str, **kwargs: object) -> BeautifulSoup:
        return BeautifulSoup(self.scraper.get(url, **kwargs).content, "lxml")

    # -- page catalog ---------------------------------------------------- #

    def _pages(self) -> list[dict[str, Any]]:
        if self._pages_cache is None:
            pages: list[dict[str, Any]] = []
            for page in range(1, 4):
                data = self.scraper.get_json(
                    f"{_API}pages?per_page=100&page={page}&_fields=id,slug,title,parent,link"
                )
                if not isinstance(data, list) or not data:
                    break
                pages += [p for p in data if isinstance(p, dict)]
                if len(data) < 100:
                    break
            else:
                logger.warning(
                    "WP pages catalog hit the 3-page cap with %d records; "
                    "later pages may be missing",
                    len(pages),
                )
            self._pages_cache = pages
        return self._pages_cache

    def _novels(self) -> list[dict[str, Any]]:
        """Novel pages: pages owning volume-like children, plus the children of
        a top-level index page that owns none (the Teaser section)."""
        pages = self._pages()
        by_id = {p["id"]: p for p in pages if "id" in p}
        children: dict[Any, list[dict[str, Any]]] = {}
        for p in pages:
            children.setdefault(p.get("parent"), []).append(p)

        def volume_like(p: dict[str, Any]) -> bool:
            return bool(_VOLUME_LIKE.match(_title(p)))

        novels: list[dict[str, Any]] = []
        for p in pages:
            title = _title(p)
            if volume_like(p) or _NON_NOVEL.search(title):
                continue
            if any(volume_like(k) for k in children.get(p.get("id"), [])):
                novels.append(p)
                continue
            parent = by_id.get(p.get("parent"))
            if parent is None or p.get("parent") == 0:
                continue
            siblings = children.get(parent["id"], [])
            if siblings and not any(volume_like(s) for s in siblings):
                novels.append(p)
        return sorted(novels, key=lambda p: p.get("id", 0))

    def _children(self, page_id: Any) -> list[dict[str, Any]]:
        kids = [p for p in self._pages() if p.get("parent") == page_id]
        return sorted(kids, key=lambda p: p.get("id", 0))

    def _ordered_volumes(self, page_id: Any) -> list[dict[str, Any]]:
        """Volume children in the site menu's order (Specials sits mid-menu),
        falling back to page id for pages the menu does not list."""
        kids = [k for k in self._children(page_id) if not _ILLUSTRATIONS.match(_title(k))]
        if not kids:
            return []
        if self._menu_order is None:
            soup = self._soup(_HOME)
            order: dict[str, int] = {}
            for a in soup.find_all("a", href=True):
                order.setdefault(str(a.get("href")).rstrip("/"), len(order))
            self._menu_order = order
        order = self._menu_order or {}
        big = len(order) + 1
        return sorted(
            kids,
            key=lambda k: (
                order.get(str(k.get("link", "")).rstrip("/"), big),
                k.get("id", 0),
            ),
        )

    def _page_for_url(self, url: str) -> dict[str, Any] | None:
        slug = urlsplit(url or "").path.rstrip("/").rsplit("/", 1)[-1]
        for p in self._pages():
            if p.get("slug") == slug:
                return p
        wanted = (url or "").rstrip("/")
        return next((p for p in self._pages() if p.get("link", "").rstrip("/") == wanted), None)

    def _content(self, page_id: Any) -> str:
        if page_id not in self._content_cache:
            data = self.scraper.get_json(f"{_API}pages/{page_id}?_fields=content")
            rendered = ""
            if isinstance(data, dict):
                rendered = data.get("content", {}).get("rendered", "") or ""
            self._content_cache[page_id] = rendered
        return self._content_cache[page_id]

    # -- section splitting ------------------------------------------------ #

    def _sections(self, html: str, page_title: str) -> tuple[str, list[dict[str, str]]]:
        """Split a volume page into (prefix_html, sections) at its chapter
        headings; a page without headings is one section if it has real text."""
        soup = _make_soup(html)
        root = soup.body or soup
        prefix: list[str] = []
        raw: list[tuple[str, str, list[str]]] = []
        current: list[str] | None = None

        def emit(fragment: str) -> None:
            if not fragment.strip():
                return
            if current is None:
                prefix.append(fragment)
            else:
                current.append(fragment)

        for block in list(root.children):
            if not isinstance(block, Tag):
                continue
            anchor = next(
                (
                    a
                    for a in block.find_all("a", attrs={"id": True})
                    if a.get("href") == "#top"
                    and _HEADING.match(" ".join(a.get_text(" ", strip=True).split()))
                ),
                None,
            )
            if anchor is None:
                emit(str(block))
                continue
            before = "".join(str(s) for s in reversed(list(anchor.previous_siblings)))
            if before.strip():
                emit(f"<p>{before}</p>")
            title = " ".join(anchor.get_text(" ", strip=True).split())
            current = []
            raw.append((str(anchor.get("id", "") or ""), title, current))
            after = "".join(str(s) for s in anchor.next_siblings)
            if after.strip():
                emit(f"<p>{after}</p>")
        prefix_html = "".join(prefix)
        done = [
            {"anchor": anchor_id, "title": title, "html": "".join(parts)}
            for anchor_id, title, parts in raw
        ]
        if done:
            return prefix_html, done
        text = BeautifulSoup(html or "", "html.parser").get_text(" ", strip=True)
        if len(text) < 400:
            return prefix_html, []
        prefix_html = ""
        title = page_title
        for p in BeautifulSoup(html or "", "html.parser").find_all("p"):
            line = " ".join(p.get_text(" ", strip=True).split())
            if line and len(line) < 90 and _HEADING.match(line):
                title = line
                break
        return prefix_html, [{"anchor": "", "title": title, "html": html or ""}]

    # -- listings ---------------------------------------------------------- #

    def _result(self, rec: dict[str, Any]) -> SearchResult:
        return SearchResult(title=_title(rec), url=rec.get("link", ""))

    def search(self, query: str) -> list[SearchResult]:
        if not query.strip():
            return []
        data = self.scraper.get_json(
            f"{_API}pages?per_page=50&search={quote_plus(query)}&_fields=id,slug,title,parent,link"
        )
        if not isinstance(data, list):
            return []
        novel_ids = {p["id"] for p in self._novels()}
        return [self._result(p) for p in data if isinstance(p, dict) and p.get("id") in novel_ids][
            :50
        ]

    # -- novel ------------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        page = self._page_for_url(novel.url)
        if page is None:
            raise LNException(f"Novel page not found: {novel.url}")
        novel.title = _title(page)
        novel.language = self.language

        own_html = self._content(page["id"])
        prefix, own_sections = self._sections(own_html, novel.title)
        self._cover_and_synopsis(novel, prefix, own_sections)
        volumes: list[Volume] = []
        chapters: list[Chapter] = []
        next_id = 1

        def add_sections(page_link: str, secs: list[dict[str, str]], volume: int | None) -> None:
            nonlocal next_id
            for sec in secs:
                url = page_link
                if sec["anchor"]:
                    url = f"{page_link}#{quote(sec['anchor'], safe='')}"
                chapters.append(Chapter(id=next_id, url=url, title=sec["title"], volume=volume))
                next_id += 1

        volume_pages = self._ordered_volumes(page["id"])
        skipped = len(self._children(page["id"])) - len(volume_pages)
        if skipped:
            logger.info("Skipped %d illustrations page(s)", skipped)
        if volume_pages:
            for vpage in volume_pages:
                _, secs = self._sections(self._content(vpage["id"]), _title(vpage))
                if not secs:
                    continue
                volume_id = len(volumes) + 1
                volumes.append(
                    Volume(
                        id=volume_id,
                        title=_title(vpage),
                    )
                )
                add_sections(vpage.get("link", ""), secs, volume_id)
        elif own_sections:
            volumes = [Volume(id=1)]
            add_sections(page.get("link", ""), own_sections, 1)

        novel.volumes = volumes
        novel.chapters = chapters

    def _cover_and_synopsis(
        self, novel: Novel, prefix_html: str, sections: list[dict[str, str]]
    ) -> None:
        # The prefix before chapter 1 (or the whole novel page when its
        # chapters live on volume pages) holds the cover image; on a teaser
        # novel's own page it may also hold a blurb beside the contents list.
        # An anchorless fallback section consumed the whole page: no synopsis.
        cover_html = prefix_html or (sections[0]["html"] if sections else "")
        soup = BeautifulSoup(cover_html or "", "html.parser")
        for img in soup.find_all("img"):
            src = str(img.get("data-src") or img.get("src") or "")
            if src and not _PLACEHOLDER.search(src):
                novel.cover_url = self.absolute_url(src)
                break
        if not sections or not any(s["anchor"] for s in sections):
            return
        lines = []
        for line in soup.get_text("\n").splitlines():
            line = " ".join(line.split())
            if line and not _HEADING.match(line):
                lines.append(line)
        synopsis = "\n".join(lines).strip()
        if len(synopsis) > 20:
            novel.synopsis = synopsis

    # -- chapter body ------------------------------------------------------ #

    def download_chapter(self, chapter: Chapter) -> None:
        page = self._page_for_url(chapter.url)
        if page is None:
            raise LNException(f"Chapter page not found: {chapter.url}")
        _, sections = self._sections(self._content(page["id"]), _title(page))
        fragment = unquote(urlsplit(chapter.url or "").fragment)
        section = next((s for s in sections if s["anchor"] == fragment), None)
        if section is None and not fragment and len(sections) == 1:
            section = sections[0]
        if section is None:
            raise LNException(f"Chapter section not found: {chapter.url}")
        soup = _make_soup(f"<div>{section['html']}</div>")
        chapter.body = self.cleaner.extract_contents(soup.body or soup)
