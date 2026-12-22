"""Siren Scans (sirenscans.net, alias sirenscans.com) — mixed comics/novels
platform; only the NOVEL series are handled here (comics are dropped).

Route: server-rendered series pages; the chapter list is the
``/?_chapters_html=1`` JSON endpoint (``data-ch-label`` titles,
``data-ch-locked`` flags — locked chapters are skipped and counted), chapter
bodies are the ``#strip-reader`` block of the reader page. Search is the
``/?_ajax=suggest`` endpoint filtered to ``type == "novel"``; browse is the
site's paginated recent-chapters listing for novels. No MTL declaration or
per-novel MTL label was found anywhere on the sampled pages.

Measured 2026-12-15 (paywall tally on listing lock fields): The Abandoned
Villainess 71/71 chapters free, I'll Raise My Mom Well 20/20, Persecuted
Grand Duchess 139/144 (the 5 newest, time-locked side stories skipped).
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, Iterable
from urllib.parse import quote_plus, urlsplit

from bs4 import BeautifulSoup, Tag

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_SERIES_HREF = re.compile(r"^/[a-z0-9][a-z0-9\-]*$")
_CHAPTER_SLUG_SUFFIX = re.compile(r"-chapter-\d*$")
_CHAPTER_LABEL = re.compile(
    r"^(Chapter\s+\d+(?:\.\d+)?(?:[\s\-:]+.*?)??)"
    r"(?=\s*Chapter\s+\d+|\s+[A-Z][a-z]{2}\s+\d|\s*$)",
    re.IGNORECASE,
)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}
_RESERVED = frozenset(
    {
        "recently-updated",
        "recent",
        "browse",
        "auth",
        "login",
        "register",
        "profile",
        "library",
        "search",
    }
)


def squash_html_text(text: str | None) -> str:
    return " ".join(unescape(text or "").split())


def _slug_of(url: str) -> str:
    return urlsplit(url or "").path.rstrip("/").rsplit("/", 1)[-1]


class SirenScansCrawler(CrawlerTemplate):
    can_search = True
    base_url = [
        "https://sirenscans.net/",
        "https://sirenscans.com/",
    ]
    language = "en"

    # -- listings ------------------------------------------------------------ #

    def search(self, query: str) -> Iterable[SearchResult]:
        if not query.strip():
            return []
        data = self.scraper.get_json(
            f"{self.base_url[0]}?_ajax=suggest&q={quote_plus(query.strip())}"
        )
        items = data.get("items") if isinstance(data, dict) else None
        out: list[SearchResult] = []
        for item in items or []:
            if not isinstance(item, dict) or item.get("type") != "novel":
                continue
            url = str(item.get("url") or "")
            out.append(
                SearchResult(
                    title=squash_html_text(str(item.get("title") or "")),
                    url=self.absolute_url(url, self.base_url[0]),
                    info=squash_html_text(str(item.get("status") or "")),
                    cover=str(item.get("cover") or "") or None,
                )
            )
        return out[:50]

    def _browse_page(self, page: int) -> list[SearchResult]:
        url = f"{self.base_url[0]}?_ajax=recent-chapters&type=novel&page={page}"
        soup = self.scraper.get_soup(url)
        found: dict[str, SearchResult] = {}
        pending_cover: str | None = None
        for a in soup.find_all("a", href=True):
            img = a.find("img")
            if img:
                pending_cover = image_url(self, img) or pending_cover
            href = str(a.get("href") or "")
            if (
                not _SERIES_HREF.match(href)
                or _CHAPTER_SLUG_SUFFIX.search(href)
                or _slug_of(href) in _RESERVED
            ):
                continue
            title = squash_html_text(a.get_text(" ", strip=True))
            if not title or title.lower() == "view all":
                continue
            if href not in found:
                found[href] = SearchResult(
                    title=title, url=self.absolute_url(href, self.base_url[0]), cover=pending_cover
                )
            pending_cover = None
        return list(found.values())

    @staticmethod
    def _info_value(soup: Any, label: str) -> str:
        for el in soup.tag.find_all(string=re.compile(rf"^\s*{re.escape(label)}\s*$")):
            if not isinstance(el.parent, Tag) or el.parent.name in ("script", "style"):
                continue
            box = el.parent.parent
            if not isinstance(box, Tag):
                continue
            text = squash_html_text(box.get_text(" ", strip=True))
            if text.startswith(label) and text[len(label) :].strip():
                return text[len(label) :].strip()
            sibling = box.find_next_sibling(True)
            if isinstance(sibling, Tag):
                text = squash_html_text(sibling.get_text(" ", strip=True))
                if text:
                    return text
        return ""

    def _chapters_html(self, slug: str) -> str:
        data = self.scraper.get_json(
            f"{self.base_url[0]}?_chapters_html=1&series_uid={quote_plus(slug)}"
            f"&series_slug={quote_plus(slug)}"
        )
        if not isinstance(data, dict) or not data.get("success"):
            raise LNException(f"Chapter list request failed for {slug}")
        return str(data.get("rows_html") or "")

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        self._novel_url = novel.url
        slug = _slug_of(self._novel_url)
        soup = self.scraper.get_soup(self._novel_url)
        series_type = self._info_value(soup, "Type")
        if series_type and series_type.upper() != "NOVEL":
            raise LNException(
                f"Siren Scans comic series ({series_type}); novels only: {self._novel_url}"
            )
        h1 = soup.find("h1")
        self._novel.title = squash_html_text(h1.get_text(" ", strip=True)) if h1 else ""
        author = self._info_value(soup, "Author")
        if author:
            self._novel.author = author
        status_text = self._info_value(soup, "Status").lower()
        for key, status in _STATUS.items():
            if key in status_text:
                self._novel.status = status
                break
        if h1 and h1.parent:
            for p in h1.parent.find_all("p"):
                text = squash_html_text(p.get_text(" ", strip=True))
                if "·" in text:
                    self._novel.alternative_titles = [
                        t.strip() for t in text.split("·") if t.strip()
                    ]
                    break
        synopsis_p = soup.select_one("p.line-clamp-3")
        if synopsis_p:
            self._novel.synopsis = synopsis_p.get_text("\n", strip=True)
        meta = soup.find("meta", attrs={"property": "og:image"})
        if meta:
            self._novel.cover_url = str(meta.get("content") or "")
        self._novel.genres = list(
            dict.fromkeys(
                squash_html_text(a.get_text(" ", strip=True))
                for a in soup.find_all("a", href=True)
                if "tag%5B%5D" in str(a.get("href") or "")
            )
        )
        rows = BeautifulSoup(self._chapters_html(slug), "html.parser").select("a.chapter-row")
        chapters: list[Chapter] = []
        locked = 0
        for row in reversed(rows):
            if row.get("data-ch-locked") == "1":
                locked += 1
                continue
            href = str(row.get("href") or "")
            title = squash_html_text(str(row.get("data-ch-label") or ""))
            if not title:
                full = row.select_one(".ch-title-full")
                title = squash_html_text(full.get_text(" ", strip=True)) if full else ""
            if not title:
                m = _CHAPTER_LABEL.search(squash_html_text(row.get_text(" ", strip=True)))
                title = m.group(1).strip() if m else href.rsplit("-", 1)[-1]
            chapters.append(
                Chapter(
                    id=len(chapters) + 1,
                    url=self.absolute_url(href, self.base_url[0]),
                    title=title,
                    volume=1,
                )
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, slug)
        self._novel.volumes = [Volume(id=1)]
        self._novel.chapters = chapters

    # -- chapter body -------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        soup = self.scraper.get_soup(chapter.url)
        strip = soup.select_one("#strip-reader")
        if not strip:
            raise LNException(f"No reader content (locked?): {chapter.url}")
        body = self.cleaner.extract_contents(strip)
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body)).strip()
        if len(text) < 50 and re.search(r"unlock|coins|purchase|locked", text, re.IGNORECASE):
            raise LNException(f"Locked chapter: {chapter.url}")
        return body
