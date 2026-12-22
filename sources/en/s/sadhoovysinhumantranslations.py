"""sadhoovysinhumantranslations.wordpress.com (Sadhoovy's Inhuman
Translations) — a WordPress.com blog of human fan translations of Japanese
web novels, read through the public API (``type=page``).

The blog's *posts* are announcements only, so nothing is taken from them.
Novels are index pages under ``/novels/<slug>/``; their chapters are the
pages below that index (``/novels/<slug>/<chapter>/``), grouped by the
index page's own paths, never by a fixed list. Chapters that the index
page's Table of Contents does not link (a reposted duplicate chapter, a
chapter whose TOC link goes off-site) are inserted in (volume, chapter)
order from their titles; a dropped translation's lone teaser page counts
as its one chapter. Reference and illustration pages below an index are
not chapters, and a ``/novels/<slug>/`` folder with no index page (an
illustrations-only folder) is not a novel.

Metadata comes from the index page: the synopsis under its "Synopsis:"
heading, the cover image, and a dropped translation schedule marks the
novel cancelled. Chapter order is the index page's Table of Contents
order (page dates are backfills, not reading order). Volumes follow the
"V<n>" markers in chapter titles. Chapter bodies are the page content;
only the shared "Previous Chapter | T.O.C | Next Chapter" footer line
and the boilerplate patrons-thanks / "let me know" lines are cut — the
translator's notes and credits stay. Chapters hosted off the
blog (a linked Google Doc or another translator's blog) are not read.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate
from lncrawl.utils.source_tools import html_to_lines

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_FIELDS = "ID,title,URL,slug,date,content"
_MAX_PAGES = 10
# Pages below an index that are not story chapters.
_NON_CHAPTER_RE = re.compile(r"\b(?:reference|illustrations?)\b", re.IGNORECASE)
# "Previous Chapter | T.O.C | Next Chapter" footer line (links or plain text).
_NAV_RE = re.compile(
    r"^[\s|]*(?:previous chapter|next chapter|t\.?o\.?c\.?|toc)"
    r"(?:[\s|]+(?:previous chapter|next chapter|t\.?o\.?c\.?|toc))*[\s|]*$",
    re.IGNORECASE,
)
# Boilerplate lines repeated on every chapter page: the patrons thanks at
# the head (the names vary) and the "let me know" sign-off at the foot.
_BOILERPLATE_RE = re.compile(
    r"^thank you to\b.*\bfor funding my patreon!?$"
    r"|^if you (?:guys|all) notice anything wrong, please let me know!?$",
    re.IGNORECASE,
)
_VOL_RE = re.compile(r"\bV(\d+)\b", re.IGNORECASE)
_CH_NUM_RE = re.compile(r"\bChapter\s+(\d+)", re.IGNORECASE)
# Title prefixes that carry the volume/interlude marker before the chapter word.
_TITLE_VOL_RE = re.compile(r"^.*?\b(V\d+\s+(?:Interlude\s*:\s*)?Chapter\s+\d.*)$", re.IGNORECASE)
_TITLE_INTERLUDE_RE = re.compile(r"^.*?\b(Interlude\s*:\s*Chapter\s+\d.*)$", re.IGNORECASE)
_TITLE_CHAPTER_RE = re.compile(r"^.*?\b(Chapter\s+\d.*)$", re.IGNORECASE)
_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")
_SCHEDULE_RE = re.compile(r"^Translation Schedule\s*:\s*(.+)$", re.IGNORECASE)


def _segs(url: str) -> list[str]:
    return [unquote(s) for s in urlparse(url or "").path.split("/") if s]


def _photon(url: str) -> str:
    """WordPress.com uploads answer the scraper with 403; Photon serves the same file."""
    clean = (url or "").split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _vol_chapter(title: str) -> tuple[int | None, int | None]:
    vol = _VOL_RE.search(title or "")
    ch = _CH_NUM_RE.search(title or "")
    return (
        int(vol.group(1)) if vol else None,
        int(ch.group(1)) if ch else None,
    )


def _clean_title(title: str) -> str:
    text = " ".join(unescape(title or "").split())
    for pattern in (_TITLE_VOL_RE, _TITLE_INTERLUDE_RE, _TITLE_CHAPTER_RE):
        m = pattern.match(text)
        if m:
            return m.group(1).strip()
    return text


class SadhoovyInHumanTranslationsCrawler(WordPressComBlogTemplate):
    base_url = ["https://sadhoovysinhumantranslations.wordpress.com/"]
    language = "en"

    _pages_cache: list[dict[str, Any]] | None
    _catalog_cache: list[SearchResult] | None

    def initialize(self) -> None:
        super().initialize()
        self._pages_cache = None
        self._catalog_cache = None

    # -- pages ------------------------------------------------------------ #

    def _pages(self) -> list[dict[str, Any]]:
        """Every page of the blog with its content, oldest first."""
        if self._pages_cache is not None:
            return self._pages_cache
        host = urlparse(self.home_url).netloc
        out: list[dict[str, Any]] = []
        handle: str | None = None
        seen: set[str] = set()
        for _ in range(_MAX_PAGES):
            url = f"{_API}{host}/posts/?type=page&number=100&order=ASC&fields={_FIELDS}"
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url) or {}
            batch = [p for p in (data.get("posts") or []) if isinstance(p, dict)]
            out += batch
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch or handle in seen:
                break
            seen.add(handle)
        self._pages_cache = out
        return out

    def _indexes(self) -> dict[str, dict[str, Any]]:
        """Novel index pages by slug: the ``/novels/<slug>/`` pages."""
        out: dict[str, dict[str, Any]] = {}
        for page in self._pages():
            segs = _segs(str(page.get("URL") or ""))
            if len(segs) == 2 and segs[0] == "novels":
                out[segs[1]] = page
        return out

    def _is_chapter_page(self, index_slug: str, page: dict[str, Any]) -> bool:
        segs = _segs(str(page.get("URL") or ""))
        if len(segs) != 3 or segs[0] != "novels" or segs[1] != index_slug:
            return False
        return not _NON_CHAPTER_RE.search(unescape(str(page.get("title") or "")))

    def _novel_chapters(self, slug: str, index: dict[str, Any]) -> list[dict[str, Any]]:
        """Chapter pages of a novel in reading order.

        Order is the index page's Table of Contents link order; pages the
        TOC does not link are inserted by their (volume, chapter) title
        numbers, and an unlinked page that merely duplicates a linked
        chapter (same volume and number) is dropped.
        """
        children = [p for p in self._pages() if self._is_chapter_page(slug, p)]
        by_url = {str(p.get("URL") or "").split("?")[0].rstrip("/"): p for p in children}
        toc_urls: list[str] = []
        for href in re.findall(r'href="([^"]+)"', str(index.get("content") or "")):
            url = href.split("?")[0].split("#")[0].rstrip("/")
            if url in by_url and url not in toc_urls:
                toc_urls.append(url)
        ordered = [by_url[url] for url in toc_urls]
        toc_keys = {_vol_chapter(unescape(str(by_url[url].get("title") or ""))) for url in toc_urls}
        unlinked = [p for p in children if p not in ordered]
        unlinked.sort(key=lambda p: (str(p.get("date") or ""), p.get("ID") or 0))
        for page in unlinked:
            title = unescape(str(page.get("title") or ""))
            vol, ch = _vol_chapter(title)
            if vol is not None and ch is not None and (vol, ch) in toc_keys:
                continue  # a reposted duplicate of a TOC-linked chapter
            key = (vol if vol is not None else 1, ch if ch is not None else 0)
            at = len(ordered)
            for i, other in enumerate(ordered):
                ovol, och = _vol_chapter(unescape(str(other.get("title") or "")))
                if och is None:
                    continue
                if (ovol if ovol is not None else 1, och) > key and ch is not None:
                    at = i
                    break
            ordered.insert(at, page)
        return ordered

    # -- catalog ---------------------------------------------------------- #

    def _catalog(self) -> list[SearchResult]:
        if self._catalog_cache is not None:
            return self._catalog_cache
        out: list[SearchResult] = []
        for slug, index in self._indexes().items():
            chapters = self._novel_chapters(slug, index)
            if not chapters:
                continue
            out.append(
                SearchResult(
                    title=" ".join(unescape(str(index.get("title") or "")).split()),
                    url=f"{self.home_url}novels/{quote(slug, safe='')}/",
                    info=f"{len(chapters)} chapters",
                )
            )
        out.sort(key=lambda r: r.title.lower())
        self._catalog_cache = out
        return out

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][:50]

    # -- novel ------------------------------------------------------------ #

    def _novel_slug(self) -> str | None:
        segs = _segs(self.novel_url or "")
        if len(segs) >= 2 and segs[0] == "novels":
            return segs[1]
        if len(segs) == 1 and segs[0] in self._indexes():
            return segs[0]
        return segs[-1] if segs else None

    def _read_novel(self, novel: Novel) -> None:
        slug = self._novel_slug()
        index = self._indexes().get(slug or "")
        if index is None or slug is None:
            raise LNException(f"No novel index page for {self.novel_url}")
        self.novel_url = f"{self.home_url}novels/{quote(slug, safe='')}/"
        chapters = self._novel_chapters(slug, index)
        if not chapters:
            raise LNException(f"No chapters for {self.novel_url}")

        self.novel_title = " ".join(unescape(str(index.get("title") or "")).split())
        self._apply_index(index)

        # Volumes follow the "V<n>" markers in the chapter titles, in
        # reading order; a chapter without a marker belongs to the volume
        # in progress (volume 1 before the first marker).
        vol_ids: dict[int, int] = {}
        titles: dict[int, str] = {}
        current = 1
        self._bodies = {}
        for page in chapters:
            title = unescape(str(page.get("title") or ""))
            vol, _ch = _vol_chapter(title)
            if vol is not None:
                current = vol
            if current not in vol_ids:
                vol_ids[current] = len(vol_ids) + 1
                titles[current] = f"Volume {current}"
            url = str(page.get("URL") or "")
            self._bodies[url] = str(page.get("content") or "").strip()
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=url,
                    title=_clean_title(title),
                    volume=vol_ids[current],
                )
            )
        if len(vol_ids) > 1:
            self.volumes = [
                Volume(id=vol_ids[v], title=titles[v])
                for v in sorted(vol_ids, key=lambda v: vol_ids[v])
            ]
        else:
            self.volumes = [Volume(id=1)]

    def _apply_index(self, index: dict[str, Any]) -> None:
        lines = html_to_lines(
            str(index.get("content") or ""),
            block_tags=r"p|h\d|li|div|figure|figcaption",
        )
        for line in lines:
            m = _SCHEDULE_RE.match(line)
            if m and re.search(r"\bdropped\b", m.group(1), re.IGNORECASE):
                self.status = NovelStatus.cancelled
                break
        synopsis: list[str] = []
        in_synopsis = False
        for line in lines:
            if line.strip().rstrip(":").lower() == "synopsis":
                in_synopsis = True
                continue
            if in_synopsis and line.lower().startswith("table of contents"):
                break
            if in_synopsis:
                synopsis.append(line)
        if synopsis:
            self.novel_synopsis = "\n".join(synopsis)
        soup = self.make_soup(str(index.get("content") or ""))
        img = soup.select_one("img")
        url = self.image_url(img) if img else None
        if url:
            self.novel_cover = _photon(url)

    # -- chapter ---------------------------------------------------------- #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        if not soup.body:
            return html
        for p in list(soup.body.find_all("p")):
            text = " ".join(p.get_text(" ", strip=True).split())
            if text and (_NAV_RE.match(text) or _BOILERPLATE_RE.match(text)):
                p.decompose()
        return "".join(str(c) for c in soup.body.contents)
