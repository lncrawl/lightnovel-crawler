"""terminustranslations.wordpress.com (Terminus Translations) — a
WordPress.com blog of human fan translations of Japanese light novels,
read through the public API (``type=page``).

The blog's *posts* are short announcement stubs linking to the chapter
pages, so nothing is taken from them. Novels are the top-level page
groups: each group's index page (``/<slug>/``) carries the title,
synopsis, author and cover, and its chapter pages below it are grouped
into volumes by their ``volume-*`` path segment when the site has one.
A top-level group whose pages carry no story text (placeholder volume
and chapter shells) is not a novel, and illustration pages are not
chapters. A lone top-level page whose body is a chapter (a single
trail chapter) is a one-chapter novel.

Chapter bodies are the page content; translator/editor notes in them
stay. The stub posts' warnings about unedited drafts referred to part
releases since superseded by the assembled chapter pages.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

from lncrawl.core.models import Chapter, Novel, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate
from lncrawl.utils.source_tools import html_to_lines

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_FIELDS = "ID,title,URL,slug,date,content"
_MAX_PAGES = 10
# A page under an index needs this much text to be a story chapter;
# volume shells and illustration pages fall well below it.
_MIN_CHAPTER_WORDS = 250
# A lone top-level page needs a full chapter's text to stand as a novel.
_MIN_SINGLE_WORDS = 1000
_ILLUSTRATIONS_RE = re.compile(r"\billustrations?\b", re.IGNORECASE)
_VOLUME_SEG_RE = re.compile(r"^volume[-_]", re.IGNORECASE)
_CH_NUM_RE = re.compile(r"(?:chapter|story)[-_]?0*(\d+)", re.IGNORECASE)
_TITLE_CH_NUM_RE = re.compile(r"\bChapter\s+0*(\d+)\b", re.IGNORECASE)
_CH_HEADING_RE = re.compile(r"^Chapter\s+\d+\b.*$", re.IGNORECASE)
_PROLOGUE_RE = re.compile(r"\bprologue\b", re.IGNORECASE)
_EPILOGUE_RE = re.compile(r"\bepilogue\b", re.IGNORECASE)
_SUMMARY_RE = re.compile(r"^(?:summary|story synopsis)\s*:?\s*(.*)$", re.IGNORECASE)
_AUTHOR_RE = re.compile(r"^(?:written by|authors?)\s*[:：]?\s+(.+)$", re.IGNORECASE)
_SYNOPSIS_STOP_RE = re.compile(
    r"^(?:character introductions?:|volume\b|written by\b|illustrated by\b"
    r"|authors?\s*[:：]|table of contents)",
    re.IGNORECASE,
)
_TEASER_RE = re.compile(r"\s*\*teaser\b.*$", re.IGNORECASE)
_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")
_NAV_WORDS = {
    "previous",
    "next",
    "prev",
    "toc",
    "table",
    "of",
    "contents",
    "chapter",
    "home",
    "index",
    "main",
    "list",
}


def _segs(url: str) -> list[str]:
    return [unquote(s) for s in urlparse(url or "").path.split("/") if s]


def _words(html: str) -> int:
    return len(" ".join(html_to_lines(html, block_tags=r"p|h\d|li|div|figure|figcaption")).split())


def _title(page: dict[str, Any]) -> str:
    return " ".join(unescape(str(page.get("title") or "")).split())


def _photon(url: str) -> str:
    """WordPress.com uploads answer the scraper with 403; Photon serves the same file."""
    clean = (url or "").split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _is_nav_only(text: str) -> bool:
    if len(text) > 120:
        return False
    toks = re.findall(r"[a-z]+", text.lower())
    return bool(toks) and all(t in _NAV_WORDS for t in toks)


def _chapter_order(page: dict[str, Any]) -> tuple[int, str | None]:
    """Reading-order key within a volume, and the chapter kind if marked."""
    segs = _segs(str(page.get("URL") or ""))
    slug = segs[-1] if segs else ""
    title = _title(page)
    joined = f"{slug} {title}"
    if _PROLOGUE_RE.search(joined):
        return 0, "prologue"
    if _EPILOGUE_RE.search(joined):
        return 999, "epilogue"
    m = _CH_NUM_RE.search(slug) or _TITLE_CH_NUM_RE.search(title)
    if m:
        return int(m.group(1)), None
    return 500, None


def _clean_chapter_title(page: dict[str, Any]) -> str:
    title = _title(page)
    # A lone page that is its own first chapter takes the heading in its body.
    if len(_segs(str(page.get("URL") or ""))) == 1:
        for line in html_to_lines(
            str(page.get("content") or ""), block_tags=r"p|h\d|li|div|figure|figcaption"
        )[:5]:
            if _CH_HEADING_RE.match(line):
                title = line.rstrip(":").strip()
                break
    return _TEASER_RE.sub(" (Teaser)", title).strip()


class TerminusTranslationsCrawler(WordPressComBlogTemplate):
    base_url = ["https://terminustranslations.wordpress.com/"]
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

    def _groups(self) -> dict[str, dict[str, Any]]:
        """Novel groups by top path segment: index page plus chapter pages.

        Chapters are story pages below the index that are not containers
        of other pages (volume shells, section pages) and are not
        illustration pages. A group with no story page is not a novel;
        a lone top-level story page is a one-chapter novel.
        """
        pages = self._pages()
        paths = {tuple(_segs(str(p.get("URL") or ""))) for p in pages}
        by_top: dict[str, list[dict[str, Any]]] = {}
        for page in pages:
            segs = _segs(str(page.get("URL") or ""))
            if segs:
                by_top.setdefault(segs[0], []).append(page)

        out: dict[str, dict[str, Any]] = {}
        for top, group in by_top.items():
            index = next(
                (p for p in group if len(_segs(str(p.get("URL") or ""))) == 1),
                None,
            )
            chapters: list[dict[str, Any]] = []
            for page in group:
                segs = _segs(str(page.get("URL") or ""))
                if len(segs) < 2:
                    continue
                if any(len(p2) > len(segs) and p2[: len(segs)] == tuple(segs) for p2 in paths):
                    continue  # a container page (volume shell, section page)
                title = _title(page)
                if _ILLUSTRATIONS_RE.search(f"{segs[-1]} {title}"):
                    continue
                if _words(str(page.get("content") or "")) >= _MIN_CHAPTER_WORDS:
                    chapters.append(page)
            if not chapters and index is not None:
                body = str(index.get("content") or "")
                if _words(body) >= _MIN_SINGLE_WORDS and any(
                    _CH_HEADING_RE.match(line)
                    for line in html_to_lines(body, block_tags=r"p|h\d|li|div|figure|figcaption")[
                        :5
                    ]
                ):
                    chapters = [index]
            if chapters:
                out[top] = {"index": index, "chapters": chapters}
        return out

    def _ordered_chapters(
        self, group: dict[str, Any]
    ) -> tuple[
        list[tuple[dict[str, Any], str, str | None]],
        list[tuple[str, str, str | None]],
    ]:
        """Chapters in reading order with volume keys and volume titles."""
        pages: list[dict[str, Any]] = group["chapters"]
        vol_title: dict[str, str] = {}
        vol_cover: dict[str, str] = {}
        vol_first_date: dict[str, str] = {}
        index = group.get("index")
        top = _segs(str((index or pages[0]).get("URL") or ""))[0]
        for page in self._pages():
            segs = _segs(str(page.get("URL") or ""))
            if len(segs) < 2 or segs[0] != top:
                continue
            for seg in segs[1:]:
                if _VOLUME_SEG_RE.match(seg):
                    date = str(page.get("date") or "")
                    if seg not in vol_first_date or date < vol_first_date[seg]:
                        vol_first_date[seg] = date
            seg = segs[-1]
            if _VOLUME_SEG_RE.match(seg) and seg not in vol_title:
                raw = _title(page)
                vol_title[seg] = " ".join(raw.replace("“", "").replace("”", "").split())
                soup = self.make_soup(str(page.get("content") or ""))
                img = soup.select_one("img")
                url = self.image_url(img, str(page.get("URL") or ""))
                if url and "blank" not in url:
                    vol_cover[seg] = _photon(url)

        def vol_key(page: dict[str, Any]) -> str:
            for seg in _segs(str(page.get("URL") or ""))[1:-1]:
                if _VOLUME_SEG_RE.match(seg):
                    return seg
            return ""

        keys: list[str] = []
        for page in pages:
            key = vol_key(page)
            if key and key not in keys:
                keys.append(key)
        keys.sort(key=lambda k: vol_first_date.get(k, ""))

        decorated: list[tuple[tuple[str, int, str, str], dict[str, Any], str, str | None]] = []
        for page in pages:
            order, kind = _chapter_order(page)
            key = vol_key(page)
            rank = keys.index(key) if key in keys else -1
            decorated.append(
                (
                    (
                        f"{rank:03d}",
                        order,
                        str(page.get("date") or ""),
                        str(page.get("URL") or ""),
                    ),
                    page,
                    key,
                    kind,
                )
            )
        decorated.sort(key=lambda item: item[0])
        volumes = [(k, vol_title.get(k, ""), vol_cover.get(k)) for k in keys]
        if any(not k for _s, _p, k, _kind in decorated):
            volumes.insert(0, ("", "", None))
        return [(p, k, kind) for _s, p, k, kind in decorated], volumes

    # -- catalog ---------------------------------------------------------- #

    def _catalog(self) -> list[SearchResult]:
        if self._catalog_cache is not None:
            return self._catalog_cache
        out: list[SearchResult] = []
        for group in self._groups().values():
            index = group.get("index") or group["chapters"][0]
            out.append(
                SearchResult(
                    title=_title(index),
                    url=str(index.get("URL") or ""),
                    info=f"{len(group['chapters'])} chapters",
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

    def _read_novel(self, novel: Novel) -> None:
        segs = _segs(self.novel_url or "")
        top = segs[0] if segs else ""
        group = self._groups().get(top)
        if group is None:
            raise LNException(f"No novel pages for {self.novel_url}")
        index = group.get("index")
        head = index or group["chapters"][0]
        self.novel_title = _title(head)
        if index is not None and not (
            len(group["chapters"]) == 1 and group["chapters"][0] is index
        ):
            self.novel_url = str(index.get("URL") or self.novel_url)
            self._apply_index(index, group["chapters"][0])

        ordered, volumes = self._ordered_chapters(group)
        vol_ids = {key: i + 1 for i, (key, _t, _c) in enumerate(volumes)}
        self._bodies = {}
        for page, vol_key, kind in ordered:
            url = str(page.get("URL") or "")
            self._bodies[url] = str(page.get("content") or "").strip()
            chapter = Chapter(
                id=len(self.chapters) + 1,
                url=url,
                title=_clean_chapter_title(page),
                volume=vol_ids.get(vol_key, 1),
            )
            if kind:
                chapter.update(kind=kind)
            self.chapters.append(chapter)
        self.volumes = [
            Volume(id=vol_ids[key], title=title, cover_url=cover) for key, title, cover in volumes
        ] or [Volume(id=1)]

    def _apply_index(self, index: dict[str, Any], first_chapter: dict[str, Any]) -> None:
        lines = html_to_lines(
            str(index.get("content") or ""),
            block_tags=r"p|h\d|li|div|figure|figcaption",
        )
        synopsis = self._synopsis(lines)
        if synopsis:
            self.novel_synopsis = synopsis
        author = self._author(lines) or self._author(
            html_to_lines(
                str(first_chapter.get("content") or ""),
                block_tags=r"p|h\d|li|div|figure|figcaption",
            )[:6]
        )
        if author:
            self.novel_author = author
        soup = self.make_soup(str(index.get("content") or ""))
        img = soup.select_one("img")
        url = self.image_url(img) if img else None
        if url and "blank" not in url:
            self.novel_cover = _photon(url)

    def _synopsis(self, lines: list[str]) -> str:
        start: int | None = None
        inline = ""
        for i, line in enumerate(lines):
            m = _SUMMARY_RE.match(line)
            if m:
                start = i + 1
                inline = m.group(1).strip()
                break
        out: list[str] = [inline] if inline else []
        for line in lines[start:] if start is not None else lines:
            if start is None and (
                _AUTHOR_RE.match(line)
                or re.match(r"^Illustrated by\b", line, re.IGNORECASE)
                or line == self.novel_title
            ):
                continue
            if _SYNOPSIS_STOP_RE.match(line):
                break
            if re.match(r"^Volume\s+\d+\s+Volume\s+\d+", line):
                break
            out.append(line)
        return "\n".join(out).strip()

    def _author(self, lines: list[str]) -> str:
        for line in lines:
            m = _AUTHOR_RE.match(line)
            if not m:
                continue
            value = m.group(1).strip()
            value = re.split(r"\s*,\s+(?:no you|illustrated)\b", value)[0]
            value = value.split(" Illustrated by")[0].strip()
            if 0 < len(value) <= 200 and re.search(r"[A-Za-z]", value):
                return value.rstrip(",.").strip()
        return ""

    # -- chapter ---------------------------------------------------------- #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        cached = getattr(self, "_bodies", {}).get(chapter.url, "")
        if cached:
            soup = self.make_soup(cached)
            html = self.cleaner.extract_contents(soup.body or soup)
        else:
            html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        if not soup.body:
            return html
        for p in list(soup.body.find_all("p")):
            text = " ".join(p.get_text(" ", strip=True).split())
            if text and _is_nav_only(text):
                p.extract()
        return "".join(str(c) for c in soup.body.contents)
