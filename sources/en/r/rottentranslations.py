"""rottentranslations.com (Rotten Translations, also
rottentranslations.wordpress.com) — human fan translations of Chinese web
novels, read through the WordPress.com public API
(``public-api.wordpress.com/rest/v1.1``).

The blog HTML and the custom-domain ``wp-json`` answer the scraper with a
browser-check challenge (403), but the public API is open and serves the
site under either host (same site id; every page URL it returns is on the
mapped domain ``rottentranslations.com``, which is therefore the canonical
first ``base_url``). All traffic goes to the API; the blog host is never
fetched. ``www.`` pasted URLs keep working because the API identifier is
the bare host either way.

Chapters are WordPress *pages* (``posts/?type=page``, 229 pages, all
published and password-free); the 125 dated posts are announcements only
and are ignored. Two page shapes, discovered generically from one light
scan (titles/parents, no bodies):

- six novels nest their chapters under a parent index page (the parent is
  the novel page: author/synopsis/status/cover come from it);
- five older novels are flat pages (``<prefix>-chapter-<n>`` /
  ``<prefix>-prologue`` slugs, no parent) whose root index page is matched
  by slug, then by cleaned title, then by content links to the chapters
  (the RoWG index neither slug- nor title-matches its chapters).

There is no intermediate volume level (page depth is at most two);
``Book One``-style markers in chapter titles become volumes. Ordering is
by the chapter number in the slug/title (``menu_order`` is 0 everywhere),
prologue first. Chapter display titles drop the novel/acronym prefix and
the book marker ("Chapter 6"), which is what the site's own chapter lists
link as.

Metadata is parsed from the index page only: the Latin author name, the
synopsis after the Synopsis/Summary heading (or after the header block
when there is no heading), the translation status line (the original's
"Novel status" is *not* the translation status and is not used), the
index image as cover (Photon-converted; most index pages have none), and
the CJK original title in parentheses as an alternative title. Human
translation throughout: chapter heads credit the translator by name (the
index pages rarely restate it), "Unedited"/"Not Edited" means no proofreading pass,
and a scan of sampled bodies found no MTL disclosure — ``DISCLOSURE_RE``
is still tested on the index and on fetched bodies. Bodies drop the
bracketed Previous/TOC/Next navigation, leading byline/credit and
chapter-heading lines, and separators; translator footnotes stay.
"""

from __future__ import annotations

from decimal import Decimal
from html import unescape
import logging
import re
from typing import Any, Iterable
from urllib.parse import quote, unquote, urlparse

from slugify import slugify

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

DISCLOSURE_RE = re.compile(
    r"\b(?:is|was|will be)\s+(?:an?\s+)?"
    r"(?:(?!(?:not|no|never|than|unlike|without)\b)[\w-]+\s+){0,2}MTL\b"
    r"(?!\s+(?:fans?|readers?|lovers?)\b)"
    r"|(?<!\bnot )(?<!\bno )(?<!\bnot an )\bedited[- ]MTL\b",
    re.IGNORECASE,
)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_SCAN_FIELDS = "ID,title,URL,slug,date,parent"
_CONTENT_FIELDS = "ID,title,URL,slug,parent,content,status,has_password"
_MAX_SCAN_PAGES = 10
_DEFAULT_HOST = "rottentranslations.com"
_CHAPTER_SLUG_RE = re.compile(r"^(.+?)-chapter-(\d+)([a-z]?)$")
_PROLOGUE_SLUG_RE = re.compile(r"^(.+?)-prologue$")
_BARE_NUM_SLUG_RE = re.compile(r"^(.+?)-(\d+)([a-z]?)$")
_CHAPTER_MARKER_RE = re.compile(
    r"\b(Chapter\s*\d+[A-Za-z]?(?:\s*[–—:-].*)?|Prologue\b.*|Epilogue\b.*)$",
    re.IGNORECASE,
)
_CHAPTER_NUM_RE = re.compile(r"\bChapter\s+(\d+)([A-Za-z]?)", re.IGNORECASE)
_BARE_NUM_RE = re.compile(r"(\d+[A-Za-z]?)\s*$")
_WORD_NUMBERS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
}
_ROMAN_NUMBERS = {
    "i": 1,
    "ii": 2,
    "iii": 3,
    "iv": 4,
    "v": 5,
    "vi": 6,
    "vii": 7,
    "viii": 8,
    "ix": 9,
    "x": 10,
    "xi": 11,
    "xii": 12,
}
_BOOK_RE = re.compile(
    r"\b(Book|Volume)\s+(\d+|One|Two|Three|Four|Five|Six|Seven|Eight|Nine|Ten"
    r"|Eleven|Twelve|I{1,3}|IV|V|VI{1,3}|IX|X)\b",
    re.IGNORECASE,
)
_CJK_RE = re.compile(r"[⺀-䶿一-鿿豈-﫿＀-￯　-〿]")
_CJK_PAREN_RE = re.compile(r"\s*[(（]([^()]*[⺀-鿿][^()]*)[)）]\s*$")
_AUTHOR_RE = re.compile(r"^(?:Author|Written by|By)\s*[:：]?\s*(.+)$", re.IGNORECASE)
_TRANSLATOR_RE = re.compile(r"^(?:Translated by|Translator)\s*[:：]?\s*(.+)$", re.IGNORECASE)
_EDITOR_RE = re.compile(r"^(?:Edited by|Editor)\s*[:：]?\s*(.+)$", re.IGNORECASE)
_HEADER_LINE_RE = re.compile(
    r"^(?:.*\b)?(?:Author|Written by|Translated by|Edited by|Raws?|Total Chapters"
    r"|Novel status|Translation status)\b\s*[:：]",
    re.IGNORECASE,
)
_TRANSLATION_STATUS_RE = re.compile(r"^Translation status\s*[:：]\s*(\w+)", re.IGNORECASE)
_STATUS_RE = re.compile(r"^Status\s*[:：]\s*(\w+)", re.IGNORECASE)
_SYN_HEADING_RE = re.compile(
    r"^(?:Synopsis|Summary)(?:\s*[:：]\s*(.*)|\s*[:：.]?\s*)$", re.IGNORECASE
)
_SYN_SKIP_RE = re.compile(r"^Translated synopsis\b", re.IGNORECASE)
_SYN_STOP_RE = re.compile(
    r"^(?:Raws?\b|Glossary\b|Total Chapters\s*[:：]|Chapters?\s*[:.]?$"
    r"|Book\s+\w+\s*(?:[(—–:-]|$)|Volume\s+\w+\s*(?:\(|:|$)|First arc\s*:"
    r"|Prologue\s*(?:\(|$)|Chapter\s*\d+\s*(?:[:–—-]|$)"
    r"|Translations? chapters\b|Complete with \d+ chapters|Novel status\s*[:：]"
    r"|Translation status\s*[:：]|Author\s*[:：]|Written by\s*[:：])"
    r"|^\[\d+\]|^\(.*\)\s*$",
    re.IGNORECASE,
)
_SYSTEM_PAGE_RE = re.compile(
    r"(?:glossary|extras|about|projects|teasers|dropped|complete|contact)",
    re.IGNORECASE,
)
_HEAD_CREDIT_RE = re.compile(
    r"^by\s+|^written by\b|^translated by\b|translat(?:ed|or)\s+by\b"
    r"|^(?:unedited|not edited)$|^edited by\b",
    re.IGNORECASE,
)
_HEAD_TITLE_RE = re.compile(
    r"^(?:Chapter\s*\d+|Prologue\b|Epilogue\b|First chapter\b)", re.IGNORECASE
)

_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def wp_photon_url(url: str) -> str:
    clean = unescape(url or "").split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def squash_html_text(text: str | None) -> str:
    return " ".join(unescape(text or "").split())


_HEAD_VOLUME_RE = re.compile(r"^(?:Volume|Book)\s+(?:\d+|[A-Za-z]+)\b", re.IGNORECASE)
_NAV_MARKERS = ("previous", "prev", "next", "toc", "table of contents")
_COVER_BAD_RE = re.compile(r"blank|avatar|gravatar|blavatar|placeholder", re.IGNORECASE)
_STATUS_MAP = {
    "completed": NovelStatus.completed,
    "complete": NovelStatus.completed,
    "ongoing": NovelStatus.ongoing,
    "active": NovelStatus.ongoing,
    "hiatus": NovelStatus.hiatus,
    "dropped": NovelStatus.cancelled,
    "cancelled": NovelStatus.cancelled,
    "canceled": NovelStatus.cancelled,
}


def _lines(html: str) -> list[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|h\d|li|div|figure|figcaption|ul|ol|tr)>",
        "\n",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<[^>]+>", " ", text)
    return [line for x in unescape(text).split("\n") if (line := " ".join(x.split()))]


def _slug_of(url: str) -> str:
    return unquote(urlparse(url).path.rstrip("/").rsplit("/", 1)[-1])


def _slug(item: dict[str, Any]) -> str:
    return unquote(str(item.get("slug") or "")) or _slug_of(str(item.get("URL") or ""))


def _parent_id(item: dict[str, Any]) -> int | None:
    parent = item.get("parent")
    if isinstance(parent, dict) and parent.get("ID") is not None:
        return int(parent["ID"])
    return None


def _strip_cjk_paren(text: str) -> str:
    return _CJK_PAREN_RE.sub("", text).strip(" .")


def _cjk_heavy(line: str) -> bool:
    return bool(_CJK_RE.search(line)) and not re.search(r"[A-Za-z]{2}", line)


def _book_number(word: str) -> int | None:
    word = word.lower()
    if word.isdigit():
        return int(word)
    return _WORD_NUMBERS.get(word) or _ROMAN_NUMBERS.get(word)


def _flat_prefix(slug: str) -> str | None:
    m = _CHAPTER_SLUG_RE.match(slug) or _PROLOGUE_SLUG_RE.match(slug)
    return m.group(1) if m else None


def _display_title(raw_title: str) -> tuple[str, str | None, int | None, str | None]:
    """(display, volume title, site volume number, kind) from a page title."""
    text = squash_html_text(raw_title)
    vol_title: str | None = None
    vol_num: int | None = None
    m = _BOOK_RE.search(text)
    if m:
        vol_num = _book_number(m.group(2))
        if vol_num is not None:
            vol_title = f"{m.group(1).capitalize()} {m.group(2)}"
    display: str | None = None
    marker = _CHAPTER_MARKER_RE.search(text)
    if marker:
        display = marker.group(1).strip()
    else:
        bare = _BARE_NUM_RE.search(text)
        if bare and re.search(r"[A-Za-z]", text[: bare.start()]):
            display = f"Chapter {bare.group(1)}"
    if not display:
        display = text
    display = display[:1].upper() + display[1:] if display else display
    low = display.lower()
    kind = None
    if low.startswith("prologue"):
        kind = "prologue"
    elif low.startswith("epilogue"):
        kind = "epilogue"
    return display, vol_title, vol_num, kind


def _prefix_display(raw_title: str) -> str:
    """Title text before the chapter marker (the acronym/short prefix)."""
    text = squash_html_text(raw_title)
    marker = _CHAPTER_MARKER_RE.search(text)
    if marker:
        return text[: marker.start()].strip(" –—:-")
    return text


def _number_key(item: dict[str, Any]) -> tuple[int, Decimal, str, str, str]:
    """Reading-order key: prologues first, then chapter number, then date."""
    slug = _slug(item)
    date = str(item.get("date") or "")
    if slug.endswith("-prologue") or squash_html_text(
        str(item.get("title") or "")
    ).lower().endswith("prologue"):
        return (0, Decimal(0), "", date, slug)
    m = _CHAPTER_SLUG_RE.match(slug) or _BARE_NUM_SLUG_RE.match(slug)
    if m and (m.lastindex or 0) >= 2:
        return (1, Decimal(m.group(2)), m.group(3) or "", date, slug)
    m = _CHAPTER_NUM_RE.search(squash_html_text(str(item.get("title") or "")))
    if m:
        return (1, Decimal(m.group(1)), m.group(2) or "", date, slug)
    return (2, Decimal(0), "", date, slug)


def _is_nav_text(text: str) -> bool:
    low = text.lower()
    if len(low) > 200:
        return False
    markers = sum(1 for marker in _NAV_MARKERS if marker in low)
    return markers >= 2 and ("[" in text or "table of contents" in low)


class RottenTranslationsCrawler(CrawlerTemplate):
    can_search = True
    base_url = [
        "https://rottentranslations.com/",
        "https://rottentranslations.wordpress.com/",
    ]
    language = "en"

    _scan: list[dict[str, Any]] | None
    _content_cache: dict[int, dict[str, Any]]

    def initialize(self) -> None:
        self._scan = None
        self._content_cache = {}

    # -- API ------------------------------------------------------------ #

    def _api_host(self) -> str:
        host = urlparse(self.base_url[0] or "").netloc or _DEFAULT_HOST
        return host.removeprefix("www.")

    def _scan_pages(self) -> list[dict[str, Any]]:
        """Every page's title record (no bodies), oldest first."""
        if self._scan is not None:
            return self._scan
        host = self._api_host()
        out: list[dict[str, Any]] = []
        handle: str | None = None
        seen: set[str] = set()
        for _ in range(_MAX_SCAN_PAGES):
            url = f"{_API}{host}/posts/?type=page&number=100&fields={_SCAN_FIELDS}&order=ASC"
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.scraper.get_json(url) or {}
            batch = [p for p in (data.get("posts") or []) if isinstance(p, dict) and p.get("URL")]
            out += batch
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch or handle in seen:
                break
            seen.add(handle)
        else:
            logger.warning(
                "Stopped after %d scan pages of %s: later pages not read",
                _MAX_SCAN_PAGES,
                host,
            )
        self._scan = out
        return out

    def _fetch_by_id(self, page_id: int) -> dict[str, Any]:
        """One page with its content, by numeric ID (cached per instance)."""
        if page_id in self._content_cache:
            return self._content_cache[page_id]
        host = self._api_host()
        data = self.scraper.get_json(f"{_API}{host}/posts/{page_id}?fields={_CONTENT_FIELDS}") or {}
        item = data if isinstance(data, dict) else {}
        self._content_cache[page_id] = item
        return item

    def _page_id_for_slug(self, slug: str) -> int:
        """Resolve a chapter slug to its numeric page ID from the scan."""
        slug = unquote(slug)
        scan = self._scan
        if scan is None:
            scan = self._scan_pages()
        for page in scan:
            if _slug(page) == slug:
                page_id = page.get("ID")
                if page_id is not None:
                    return int(page_id)
        raise LNException(f"No page ID for slug: {slug}")

    # -- grouping ------------------------------------------------------- #

    def _groups(
        self, pages: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], dict[int, dict[str, Any]], list[dict[str, Any]]]:
        """(groups, by_id, non-chapter pages) from the light scan.

        A group is ``{key, chapters, parent_id, prefix}``: parented
        chapters group under their parent page (``parent_id`` set), flat
        chapters under their slug prefix.
        """
        by_id = {int(p["ID"]): p for p in pages if p.get("ID") is not None}
        by_key: dict[tuple[str, Any], dict[str, Any]] = {}
        non_chapters: list[dict[str, Any]] = []
        for page in pages:
            slug = _slug(page)
            parent_id = _parent_id(page)
            if parent_id is not None and parent_id in by_id:
                key: tuple[str, Any] = ("parent", parent_id)
                group = by_key.setdefault(
                    key,
                    {
                        "key": key,
                        "chapters": [],
                        "parent_id": parent_id,
                        "prefix": _slug(by_id[parent_id]),
                    },
                )
            elif (prefix := _flat_prefix(slug)) is not None:
                key = ("flat", prefix)
                group = by_key.setdefault(
                    key,
                    {"key": key, "chapters": [], "parent_id": None, "prefix": prefix},
                )
            else:
                non_chapters.append(page)
                continue
            group["chapters"].append(page)
        groups = list(by_key.values())
        return groups, by_id, non_chapters

    def _candidates(self, non_chapters: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Index-page candidates: non-chapter pages minus site listings."""
        return [
            p
            for p in non_chapters
            if not _SYSTEM_PAGE_RE.search(_slug(p))
            and not _SYSTEM_PAGE_RE.search(squash_html_text(str(p.get("title") or "")))
        ]

    def _safe_content(self, page_id: int) -> str:
        """Fetched page content, or "" when the ID does not resolve."""
        try:
            return str(self._fetch_by_id(page_id).get("content") or "")
        except Exception:  # noqa: BLE001 -- a dead candidate page must not kill the scan
            return ""

    def _link_hits(self, content: str, slugs: set[str]) -> int:
        return sum(1 for href in re.findall(r'href="([^"]+)"', content) if _slug_of(href) in slugs)

    def _index_for(
        self,
        group: dict[str, Any],
        by_id: dict[int, dict[str, Any]],
        non_chapters: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        """The group's index page: parent, slug/title match, or content links."""
        if group["parent_id"] is not None:
            return by_id.get(group["parent_id"])
        candidates = self._candidates(non_chapters)
        prefix = str(group["prefix"])
        for page in candidates:
            if _slug(page) == prefix:
                return page
        for page in candidates:
            cleaned = _strip_cjk_paren(squash_html_text(str(page.get("title") or "")))
            cleaned = re.sub(r"\s+:\s+", ": ", cleaned)
            if slugify(cleaned) == prefix:
                return page
        slugs = {_slug(c) for c in group["chapters"]}
        best: dict[str, Any] | None = None
        best_hits = 0
        for page in candidates:
            page_id = page.get("ID")
            if page_id is None:
                continue
            hits = self._link_hits(self._safe_content(int(page_id)), slugs)
            if hits > best_hits:
                best, best_hits = page, hits
            if best_hits >= len(slugs) and slugs:
                break
        return best if best_hits >= 1 else None

    def _group_title(self, group: dict[str, Any], index: dict[str, Any] | None) -> str:
        if index is not None:
            return _novel_title(str(index.get("title") or ""))
        chapters = sorted(group["chapters"], key=_number_key)
        return _prefix_display(str(chapters[0].get("title") or "")) if chapters else ""

    def _catalog(self) -> list[SearchResult]:
        pages = self._scan_pages()
        if not pages:
            return []
        groups, by_id, non_chapters = self._groups(pages)
        out: list[SearchResult] = []
        for group in groups:
            index = self._index_for(group, by_id, non_chapters)
            url = (
                str(index.get("URL") or "")
                if index is not None
                else str(group["chapters"][0].get("URL") or "")
            )
            out.append(
                SearchResult(
                    title=self._group_title(group, index),
                    url=url,
                    info=f"{len(group['chapters'])} chapters",
                )
            )
        out.sort(key=lambda r: r.title.lower())
        return out

    def search(self, query: str) -> Iterable[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][:50]

    def _resolve(
        self,
        pages: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """(group, index item) for the pasted novel/chapter/index URL."""
        groups, by_id, non_chapters = self._groups(pages)
        path = unquote(urlparse(self._novel_url or "").path).rstrip("/")
        by_path = {unquote(urlparse(str(p.get("URL") or "")).path).rstrip("/"): p for p in pages}
        by_slug = {_slug(p): p for p in pages}
        page = by_path.get(path) or by_slug.get(_slug_of(self._novel_url or ""))
        if page is None:
            raise LNException(f"No novel for {self._novel_url}")
        page_id = page.get("ID")
        for group in groups:
            if group["parent_id"] is not None and group["parent_id"] == page_id:
                return group, page
            if any(c.get("ID") == page_id for c in group["chapters"]):
                return group, self._index_for(group, by_id, non_chapters)
        # A pasted index page: cheap slug/title matches first, then the
        # chapters its own content links to.
        for group in groups:
            if group["parent_id"] is not None:
                continue
            prefix = str(group["prefix"])
            cleaned = _strip_cjk_paren(squash_html_text(str(page.get("title") or "")))
            cleaned = re.sub(r"\s+:\s+", ": ", cleaned)
            if _slug(page) == prefix or slugify(cleaned) == prefix:
                return group, page
        page_id = page.get("ID")
        content = self._safe_content(int(page_id)) if page_id is not None else ""
        best_group: dict[str, Any] | None = None
        best_hits = 0
        for group in groups:
            hits = self._link_hits(content, {_slug(c) for c in group["chapters"]})
            if hits > best_hits:
                best_group, best_hits = group, hits
        if best_group is not None and best_hits >= 1:
            return best_group, page
        raise LNException(f"No novel for {self._novel_url}")

    # -- novel ---------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        self._novel_url = novel.url
        pages = self._scan_pages()
        if not pages:
            raise LNException(f"No pages found for {self._novel_url}")
        group, index = self._resolve(pages)
        if index is None:
            _groups, by_id, non_chapters = self._groups(pages)
            index = self._index_for(group, by_id, non_chapters)
        self._novel.title = self._group_title(group, index)
        items = sorted(group["chapters"], key=_number_key)
        parsed = []
        for item in items:
            display, vol_title, vol_num, kind = _display_title(str(item.get("title") or ""))
            parsed.append((item, display, vol_title, vol_num, kind))
        # Volumes in first-appearance order; a chapter without a marker
        # keeps the previous chapter's volume (prologues before "Book
        # One" therefore land in volume 1).
        vol_order: list[int] = []
        vol_titles: dict[int, str] = {}
        current = 1
        assigned: list[int] = []
        for _item, _display, vol_title, vol_num, _kind in parsed:
            site_vol = vol_num if vol_num is not None else current
            current = site_vol
            if site_vol not in vol_order:
                vol_order.append(site_vol)
            if vol_title and site_vol not in vol_titles:
                vol_titles[site_vol] = vol_title
            assigned.append(site_vol)
        renumbered = {site_vol: i + 1 for i, site_vol in enumerate(vol_order)}
        seen_urls: set[str] = set()
        rows = sorted(
            zip(parsed, assigned, strict=True),
            key=lambda pair: (renumbered[pair[1]], _number_key(pair[0][0])),
        )
        for (item, display, _vt, _vn, kind), site_vol in rows:
            url = str(item.get("URL") or "")
            key_url = urlparse(url).path.rstrip("/")
            if not url or key_url in seen_urls:
                continue
            seen_urls.add(key_url)
            chapter = Chapter(
                id=len(self._novel.chapters) + 1,
                url=url,
                title=display,
                volume=renumbered[site_vol],
            )
            if kind:
                chapter.update(kind=kind)
            self._novel.chapters.append(chapter)
        if not self._novel.chapters:
            raise LNException(f"No chapters for {self._novel_url}")
        self._novel.volumes = [
            Volume(id=renumbered[site_vol], title=vol_titles.get(site_vol, ""))
            for site_vol in vol_order
        ] or [Volume(id=1)]
        if index is not None:
            self._apply_index(index)
        if not self._novel.translators:
            self._apply_translators_from_first_chapter()

    def _apply_index(self, index: dict[str, Any]) -> None:
        page_id = index.get("ID")
        if page_id is None:
            return
        content = str(self._fetch_by_id(int(page_id)).get("content") or "")
        if not content:
            return
        lines = _lines(content)
        text = " ".join(squash_html_text(re.sub(r"<[^>]+>", " ", content)).split())
        if DISCLOSURE_RE.search(text):
            self._novel.is_mtl = True
        title = self._novel.title
        alternatives: list[str] = []
        m = _CJK_PAREN_RE.search(squash_html_text(str(index.get("title") or "")))
        if m and m.group(1).strip():
            alternatives.append(m.group(1).strip())
        for line in lines[:3]:
            if _HEADER_LINE_RE.match(line):
                continue
            paren = _CJK_PAREN_RE.search(line)
            if paren and paren.group(1).strip() not in alternatives:
                alternatives.append(paren.group(1).strip())
            elif _cjk_heavy(line) and line not in alternatives:
                alternatives.append(line)
        alternatives = [a for a in alternatives if a and slugify(a) != slugify(title or "")]
        if alternatives:
            self._novel.alternative_titles = alternatives
        for line in lines[:10]:
            m = _AUTHOR_RE.match(line)
            if m:
                author = _strip_cjk_paren(m.group(1))
                if author and re.search(r"[A-Za-z]{2}", author):
                    self._novel.author = author
                break
        for line in lines[:10]:
            m = _TRANSLATOR_RE.match(line)
            if m:
                names = _names(m.group(1))
                if names:
                    self._novel.translators = names
                break
        for line in lines[:10]:
            m = _EDITOR_RE.match(line)
            if m:
                names = _names(m.group(1))
                if names:
                    self._novel.editors = names
                break
        for line in lines[:15]:
            m = _TRANSLATION_STATUS_RE.match(line) or _STATUS_RE.match(line)
            if m:
                status = _STATUS_MAP.get(m.group(1).lower())
                if status is not None:
                    self._novel.status = status
                break
        synopsis = _synopsis(lines)
        if synopsis:
            self._novel.synopsis = synopsis
        soup = self.scraper.make_soup(content)
        cover: str | None = None
        fallback: str | None = None
        for img in soup.find_all("img"):
            src = str(img.get("data-orig-file") or img.get("data-src") or img.get("src") or "")
            if not src or _COVER_BAD_RE.search(src):
                continue
            url = wp_photon_url(src)
            if fallback is None:
                fallback = url
            if "cover" in src.lower():
                cover = url
                break
        self._novel.cover_url = cover or fallback or ""

    def _apply_translators_from_first_chapter(self) -> None:
        """Fill translators from the first chapter's head when the index omits them."""
        if not self._novel.chapters or self._novel.translators:
            return
        try:
            page_id = self._page_id_for_slug(_slug_of(self._novel.chapters[0].url))
            content = str(self._fetch_by_id(page_id).get("content") or "")
        except Exception:  # noqa: BLE001 -- translator is optional metadata
            return
        if not content:
            return
        for line in _lines(content)[:15]:
            m = _TRANSLATOR_RE.match(line)
            if m:
                names = _names(m.group(1))
                if names:
                    self._novel.translators = names
                return

    # -- chapter -------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        page_id = self._page_id_for_slug(_slug_of(chapter.url))
        item = self._fetch_by_id(page_id)
        if item.get("has_password"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        content = str(item.get("content") or "")
        if content:
            soup = self.scraper.make_soup(content)
            body = soup.body or soup
            self._clean_body(body)
            return self.cleaner.extract_contents(body)
        soup = self.scraper.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        tag = soup.select_one("div.entry-content")
        if not tag:
            raise LNException(f"No chapter body at {chapter.url}")
        self._clean_body(tag)
        return self.cleaner.extract_contents(tag)

    def _clean_body(self, body: Any) -> None:
        for hr in list(body.find_all("hr")):
            hr.decompose()
        # Leading bylines, credits, book/volume lines and the chapter
        # heading itself, up to the first substantial story block.
        seen_blocks = 0
        for el in list(body.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li"])):
            if not el.parent:
                continue
            if seen_blocks >= 8:
                break
            seen_blocks += 1
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                if el.name in ("p", "li"):
                    el.decompose()
                continue
            low = text.lower()
            if (
                _is_nav_text(text)
                or (_HEAD_CREDIT_RE.search(text) and len(text) < 200)
                or (_HEAD_TITLE_RE.match(text) and len(text) < 160)
                or (_HEAD_VOLUME_RE.match(text) and len(text) < 160)
                or ("first part of the chapter" in low and "translat" in low)
            ):
                el.decompose()
                continue
            if len(text.split()) >= 40:
                break
        # Navigation lines sit at both ends; bracketed nav never is story.
        for el in list(body.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li"])):
            if not el.parent:
                continue
            text = " ".join(el.get_text(" ", strip=True).split())
            if text and _is_nav_text(text):
                el.decompose()
                continue
            if (
                el.name in ("p", "li")
                and not el.find("img")
                and not re.search(r"[A-Za-z0-9]", text)
            ):
                el.decompose()
        if DISCLOSURE_RE.search(" ".join(body.get_text(" ", strip=True).split())):
            self._novel.is_mtl = True


def _novel_title(raw_title: str) -> str:
    title = _strip_cjk_paren(squash_html_text(raw_title))
    title = re.sub(r"\s+:\s+", ": ", title)
    return " ".join(title.split()).strip()


def _names(value: str) -> list[str]:
    out = []
    for part in re.split(r"\s*[,;]\s*|\s+and\s+", value):
        name = _strip_cjk_paren(part.strip()).strip(" .")
        if name and re.search(r"[A-Za-z]{2}", name):
            out.append(name)
    return out


def _chapter_list_line(line: str) -> bool:
    return len(re.findall(r"\bChapter\s*\d+\b", line, re.IGNORECASE)) >= 2


def _synopsis(lines: list[str]) -> str:
    start: int | None = None
    seed = ""
    for i, line in enumerate(lines[:15]):
        m = _SYN_HEADING_RE.match(line)
        if m:
            start = i + 1
            seed = (m.group(1) or "").strip()
            break
    if start is None:
        # No heading: prose follows the header block (author/raws/total
        # lines), as on the Night Emperor index.
        head = -1
        for i, line in enumerate(lines[:10]):
            if _HEADER_LINE_RE.match(line):
                head = i
        if head < 0:
            return ""
        start = head + 1
        while start < len(lines) and _cjk_heavy(lines[start]):
            start += 1
    else:
        while start < len(lines) and (_SYN_SKIP_RE.match(lines[start]) or _cjk_heavy(lines[start])):
            start += 1
    out: list[str] = [seed] if seed else []
    for line in lines[start:]:
        if _SYN_STOP_RE.match(line) or _chapter_list_line(line):
            break
        out.append(line)
        if len(out) >= 25:
            break
    return "\n".join(out).strip()
