"""slimeytranslations.wordpress.com (Slimey Translations): WordPress.com blog of translated Japanese light novels.

Route: WordPress.com public API (wordpress_com). Each novel is a category; its
posts are titled "<Novel> V<n>:<chapter>", so V<n> is the volume and the rest
is the chapter title (a bare "C11" becomes "Chapter 11"). Posts titled
"Illustrations" are Google Drive pointers, not chapters, and are left out.
Browse lists the novel categories at their category URLs.

Metadata (alias, synopsis, status, cover) comes from the novel's page, read
through the wp/v2 pages listing: the page whose chapter links vote for this
novel's posts. Genres and status fallback come from the site's series list
page (the page carrying an "Alias:/Status:/Genre:" block per series). Bodies
end with Previous/Next buttons and a Credits paragraph; both are stripped.

Credits decide MTL per novel (guide §0, mixed catalog): a novel whose
MTL-credited chapters (``Mtl`ing``) are at least half of its credited
chapters (``m > 0 and 2*m >= m+t``; uncredited chapters are no evidence)
is MTL — it keeps ``has_mtl`` when read by URL and is left out of
search. Mixed backfills below that half stay listed without it.
Detection reads the raw post contents the template already fetched,
before download strips the Credits paragraphs. The catalogue (kept
novels only) is built on demand for search — one bulk scan of every post.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import urlparse

from slugify import slugify

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)

logger = logging.getLogger(__name__)

_NON_NOVEL = re.compile(r"^(?:uncategorized|no-category)$")
_NOT_CHAPTER = re.compile(r"\billustrations?\b", re.IGNORECASE)
# "<Novel> V07:C11": the volume marker and the chapter title after it.
_VOL = re.compile(r"\bV(\d+)\s*:?\s*")
_CNUM = re.compile(r"^C(\d+)\b\s*(.*)$")
_DATE_PATH = re.compile(r"/\d{4}/\d{2}/\d{2}/")
_ALIAS = re.compile(r"^Alias\s*:\s*(.+)$", re.IGNORECASE)
_STATUS = re.compile(r"^Status\s*:\s*(.+)$", re.IGNORECASE)
_GENRE = re.compile(r"^Genre\s*:\s*(.+)$", re.IGNORECASE)
_SYN_END = re.compile(
    r"^(?:Novel\s+Updates\b|Status\s*:|VOL\s+\d+\b|Table\s+of\s+Contents\b"
    r"|Manga\s+Adaptation\b|Illustrations\s*\.?$)",
    re.IGNORECASE,
)
_NAV = re.compile(r"^(?:previous|prev)\b.*\bnext\b", re.IGNORECASE)
# After cleaning, a Previous/Next button is shredded into a label paragraph
# ("Previous") followed by the linked chapter's title paragraph.
_NAV_LABEL = re.compile(
    r"^(?:previous|prev|next)\s*(?:chapter|episode|page)?\s*(?:[|»«←→])?\s*$",
    re.IGNORECASE,
)
_CREDITS = re.compile(r"^Credits\s*:", re.IGNORECASE)
_CREDIT_LINE = re.compile(r"^@[\w.-]+\s*:\s*.+", re.IGNORECASE)
_CREDIT_AT = re.compile(r"^@[^:\s][^:]*:\s*(.+)$")
_TRANSLATOR_LINE = re.compile(r"^Translator\b[^:]*:", re.IGNORECASE)
_MTL_ROLE = re.compile(r"\bmtl\b|mtl\s*[`'’]?\s*ing\b|\bmtled\b", re.IGNORECASE)
_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")
_PAREN = re.compile(r"^(.*)\(([^)]+)\)\s*$")
_STATUS_MAP = (
    (re.compile(r"complet", re.IGNORECASE), NovelStatus.completed),
    (re.compile(r"ongoing|in progress", re.IGNORECASE), NovelStatus.ongoing),
    (re.compile(r"hiatus|paused", re.IGNORECASE), NovelStatus.hiatus),
)
_CATALOG_KEY = "slimeytranslations_novels"
_MIN_KEPT_NOVELS = 5  # fewer kept novels than this is an implausibly small fetch
# "C1 Prologue" / "C1: Afterword" after the volume marker's colon.
_C_SPECIAL = re.compile(r"\bc\d+\s*[:\-–]?\s*(prologue|afterword|epilogue)s?\d*\b", re.IGNORECASE)
_SPECIAL_START = re.compile(r"(prologue|afterword|epilogue)s?\d*\b", re.IGNORECASE)
_SPECIAL_END = re.compile(r"\b(prologue|afterword|epilogue)s?\d*\s*\.?\s*$", re.IGNORECASE)


def _lines(html: str) -> list[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(r"</(?:p|h\d|li|div|figure|figcaption|ul|ol)>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    return [line for x in unescape(text).split("\n") if (line := " ".join(x.split()))]


def _credit_kinds(html: str) -> tuple[bool, bool]:
    """(MTL credit, plain translator credit) found in a post's Credits lines."""
    mtl = translator = False
    for line in _lines(html):
        at = _CREDIT_AT.match(line)
        if at:
            role = at.group(1)
            if _MTL_ROLE.search(role):
                mtl = True
            elif role.lower().startswith("translator"):
                translator = True
        elif _TRANSLATOR_LINE.match(line):
            if _MTL_ROLE.search(line):
                mtl = True
            else:
                translator = True
    return mtl, translator


def _is_mtl(m: int, t: int) -> bool:
    """MTL-credited chapters are at least half of the credited chapters.

    ``m``/``t`` count MTL-credited / translator-credited chapters;
    uncredited chapters are no evidence either way.
    """
    return m > 0 and 2 * m >= m + t


def _special_kind(rest: str, *, has_volume: bool) -> str | None:
    """Chapter kind for a prologue/afterword title, however it is written.

    Covers "C1 Prologue" (``rest`` is the part after the volume marker),
    a leading "Prologue"/"Afterword", and — when there is no volume
    marker, so ``rest`` is the whole post title — a bare or trailing
    "Prologue"/"Afterword" ("Prologue", "<Novel> Prologue").
    """
    text = rest.strip(" :–-")
    m = _C_SPECIAL.search(text) or _SPECIAL_START.match(text)
    if m is None and not has_volume:
        m = _SPECIAL_END.search(text)
    if m is None:
        return None
    return "prologue" if m.group(1).lower().startswith("pro") else "epilogue"


def _photon(url: str) -> str:
    """WordPress.com uploads answer the scraper with 403; Photon serves the same file."""
    clean = url.split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _path(url: str) -> str:
    return urlparse(url).path.rstrip("/")


def _status_of(text: str) -> NovelStatus | None:
    for rx, status in _STATUS_MAP:
        if rx.search(text or ""):
            return status
    return None


def _alias_keys(value: str) -> set[str]:
    """Slugs an Alias value answers to: the whole value and its parenthesised short name."""
    keys = {slugify(value)}
    m = _PAREN.match(value.strip())
    if m:
        keys.update({slugify(m.group(1)), slugify(m.group(2))})
    return {k for k in keys if k}


class SlimeyTranslationsCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://slimeytranslations.wordpress.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL

    def _page_for(self, cat: dict[str, Any], pages: dict[str, str]) -> str:
        """Novels are listed at their category URL, which is what chapters are read by."""
        return f"{self.home_url}category/{cat['slug']}/"

    # -- catalog: built on demand for search --------------------------------- #

    def _fetch_all_posts(self) -> list[dict[str, Any]]:
        """Every post on the blog, fetched through the template's posts flow."""
        saved = self.novel_url
        self.novel_url = self.home_url
        try:
            return self._posts()
        finally:
            self.novel_url = saved

    def _build_catalog(self) -> list[dict[str, Any]]:
        """Kept catalogue rows: novel categories minus MTL-flagged novels.

        One bulk scan of every post (cheaper than per-novel credit scans),
        classified by Credits lines, plus the categories call. Raises on
        an empty, truncated or implausibly small fetch so a partial scan
        is never stored as the catalogue (guide §4b).
        """
        posts = self._fetch_all_posts()
        if not posts:
            raise LNException("Slimey Translations catalog scan returned no posts; not stored")
        counts: dict[str, list[int]] = {}
        for post in posts:
            if _NOT_CHAPTER.search(unescape(post.get("title") or "")):
                continue
            if self._is_locked(post):
                continue
            mtl, translator = _credit_kinds(post.get("content") or "")
            if not mtl and not translator:
                continue
            for term in (post.get("categories") or {}).values():
                slug = term.get("slug") or ""
                if not slug or _NON_NOVEL.match(slug):
                    continue
                pair = counts.setdefault(slug, [0, 0])
                pair[0] += int(mtl)
                pair[1] += int(translator)
        excluded = {s for s, (m, t) in counts.items() if _is_mtl(m, t)}
        categories = super()._categories()
        if not categories:
            raise LNException("Slimey Translations catalog scan returned no categories; not stored")
        expected = sum(int(c.get("post_count") or 0) for c in categories)
        if expected and len(posts) < expected * 0.9:
            raise LNException(
                f"Slimey Translations catalog incomplete: fetched {len(posts)} "
                f"of {expected} posts; not stored"
            )
        rows = [
            {
                "title": unescape(c["name"]).strip(),
                "url": self._page_for(c, {}),
                "info": self.catalog_info,
            }
            for c in categories
            if c.get("slug") not in excluded
        ]
        if len(rows) < _MIN_KEPT_NOVELS:
            raise LNException(
                f"Slimey Translations catalog implausibly small: "
                f"{len(rows)} kept novel(s); not stored"
            )
        if excluded:
            logger.info(
                "Catalog excludes %d MTL-flagged novel(s): %s",
                len(excluded),
                ", ".join(sorted(excluded)),
            )
        return rows

    def _catalog_rows(self, build: bool = False) -> list[dict[str, Any]]:
        return self._build_catalog()

    def _catalog(self) -> list[SearchResult]:
        """Kept novels, built on demand for search."""
        return [
            SearchResult(title=r["title"], url=r["url"], info=r.get("info") or "")
            for r in self._catalog_rows()
        ]

    def novel_key(self, post: dict[str, Any]) -> str | None:
        if _NOT_CHAPTER.search(unescape(post.get("title") or "")):
            return None
        for c in (post.get("categories") or {}).values():
            if not _NON_NOVEL.match(c.get("slug", "")):
                return unescape(c["name"]).strip()
        return None

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        self._detect_mtl()
        self._clean_titles()
        self._read_novel_page()

    def _detect_mtl(self) -> None:
        """has_mtl when MTL-credited chapters are at least half of credited ones.

        Same predicate as the catalogue filter (``_is_mtl``). Scans the
        raw post contents already fetched into ``_bodies``, before
        download strips the Credits paragraphs from the bodies.
        """
        mtl = translator = 0
        for html in getattr(self, "_bodies", {}).values():
            is_mtl, is_translator = _credit_kinds(html)
            mtl += int(is_mtl)
            translator += int(is_translator)
        if _is_mtl(mtl, translator):
            self._n.has_mtl = True
            logger.info(
                "'%s' is MTL-flagged (%d MTL-credited vs %d translator-credited "
                "chapters); has_mtl set",
                self.novel_title,
                mtl,
                translator,
            )

    def _clean_titles(self) -> None:
        """Split "<Novel> V<n>:<chapter>" into volume n and the chapter title.

        Prologue/afterword kinds are set however the post is titled:
        with a volume marker ("V1:Prologue", "V1:C1 Prologue"), or bare
        with no volume marker at all ("Prologue", "<Novel> Afterword").
        """
        for ch in self.chapters:
            title = " ".join(ch.title.split())
            m = _VOL.search(title)
            if m:
                ch.volume = int(m.group(1))
                rest = title[m.end() :].strip(" :–-")
            else:
                rest = title
            kind = _special_kind(rest, has_volume=bool(m))
            cm = _CNUM.match(rest) if m else None
            if cm:
                rest = f"Chapter {int(cm.group(1))}"
                if cm.group(2).strip():
                    rest += f" {cm.group(2).strip()}"
                ch.title = rest or title
            elif m:
                ch.title = rest or title
            if kind:
                ch.update(kind=kind)
        volumes = sorted({c.volume for c in self.chapters if c.volume})
        if volumes:
            self.volumes = [Volume(id=v, title=f"Volume {v}") for v in volumes]

    # -- novel page metadata ---------------------------------------------- #

    def _pages(self) -> list[dict[str, Any]]:
        cached: list[dict[str, Any]] | None = getattr(self, "_pages_cache", None)
        if cached is not None:
            return cached
        host = urlparse(self.home_url).netloc or "slimeytranslations.wordpress.com"
        pages: list[dict[str, Any]] = []
        for number in range(1, 6):
            data = self.get_json(
                "https://public-api.wordpress.com/wp/v2/sites/"
                f"{host}/pages?per_page=100&page={number}"
                "&_fields=slug,link,title,content,parent,featured_media"
            )
            if not isinstance(data, list) or not data:
                break
            pages += data
            if len(data) < 100:
                break
        self._pages_cache = pages
        return pages

    def _novel_page(self, pages: list[dict[str, Any]]) -> dict[str, Any] | None:
        """The page whose chapter links point at this novel's posts (most votes wins)."""
        mine = {_path(c.url) for c in self.chapters}
        best: dict[str, Any] | None = None
        best_key: tuple[int, int] | None = None
        for page in pages:
            html = (page.get("content") or {}).get("rendered") or ""
            links = {_path(h) for h in re.findall(r'href="([^"]+)"', html) if _DATE_PATH.search(h)}
            votes = len(links & mine)
            if not votes:
                continue
            depth = len([s for s in urlparse(page.get("link") or "").path.split("/") if s])
            key = (votes, -depth)
            if best_key is None or key > best_key:
                best, best_key = page, key
        return best

    def _series_entry(self, pages: list[dict[str, Any]]) -> dict[str, Any]:
        """This novel's Alias/Status/Genre block on the series list page."""
        want = slugify(self.novel_title)
        # The series list is the page carrying the most Genre: blocks.
        series_lines: list[str] = []
        series_genres = 0
        for page in pages:
            lines = _lines((page.get("content") or {}).get("rendered") or "")
            genres = sum(1 for ln in lines if _GENRE.match(ln))
            if genres > series_genres:
                series_genres = genres
                series_lines = lines
        entry: dict[str, Any] = {}
        current: str | None = None
        for ln in series_lines:
            am = _ALIAS.match(ln)
            if am:
                current = am.group(1).strip()
                continue
            if current is None or want not in _alias_keys(current):
                continue
            sm = _STATUS.match(ln)
            gm = _GENRE.match(ln)
            if sm:
                entry["status"] = sm.group(1).strip()
            elif gm:
                entry["genres"] = [g.strip() for g in gm.group(1).split(",") if g.strip()]
                break
        return entry

    def _read_novel_page(self) -> None:
        pages = self._pages()
        entry = self._series_entry(pages)
        if entry.get("genres"):
            self.genres = entry["genres"]
        page = self._novel_page(pages)
        if page is None:
            logger.info("No novel page found for %s", self.novel_title)
            status: NovelStatus | None = _status_of(str(entry.get("status") or ""))
            if status is not None:
                self.status = status
            return
        html = (page.get("content") or {}).get("rendered") or ""
        lines = _lines(html)
        # Categories are short aliases; the novel page carries the full title.
        # Promote it and demote the category name to alternative_titles. This
        # runs after _series_entry, which matches on the short name.
        short = self.novel_title
        full = " ".join(unescape((page.get("title") or {}).get("rendered") or "").split())
        alternatives: list[str] = []
        alias_idx = next((i for i, ln in enumerate(lines) if _ALIAS.match(ln)), None)
        if alias_idx is not None:
            m = _ALIAS.match(lines[alias_idx])
            if m:
                value = m.group(1).strip()
                pm = _PAREN.match(value)
                romaji = pm.group(1).strip() if pm else value
                if romaji and slugify(romaji) not in {slugify(short), slugify(full)}:
                    alternatives.append(romaji)
        if full and slugify(full) != slugify(short):
            self.novel_title = full
            alternatives.append(short)
        if alternatives:
            self.alternative_titles = alternatives
        start = alias_idx + 1 if alias_idx is not None else 0
        syn: list[str] = []
        for ln in lines[start:]:
            if _SYN_END.match(ln):
                break
            syn.append(ln)
        text = "\n".join(syn).strip()
        if text:
            self.novel_synopsis = text
        status = None
        for ln in lines:
            sm = _STATUS.match(ln)
            if sm:
                status = _status_of(sm.group(1))
                if status is not None:
                    break
        if status is None:
            status = _status_of(str(entry.get("status") or ""))
        if status is not None:
            self.status = status
        self._parse_cover(page, html)

    def _parse_cover(self, page: dict[str, Any], html: str) -> None:
        soup = self.make_soup(html)
        media = str(page.get("featured_media") or "")
        images = soup.find_all("img")
        ordered = [
            img
            for img in images
            if media not in ("", "0") and str(img.get("data-attachment-id") or "") == media
        ] or images
        for img in ordered:
            src = str(img.get("data-orig-file") or img.get("src") or "")
            low = src.lower()
            if "/wp-content/uploads/" not in src:
                continue
            if "announcement" in low or "gravatar" in low or "blavatar" in low:
                continue
            self.novel_cover = _photon(src) or None
            return

    # -- chapter body ------------------------------------------------------ #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        if not soup.body:
            return html
        skip_title = False
        for el in list(soup.body.find_all(["div", "p", "h2", "h3", "h4"])):
            if not el.parent:
                continue
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text or len(text) > 300:
                continue
            if _CREDITS.match(text) or _CREDIT_LINE.match(text):
                el.decompose()
                continue
            if _NAV_LABEL.match(text):
                el.decompose()
                skip_title = True
                continue
            if skip_title:
                # The title paragraph of the button whose label was just dropped.
                skip_title = False
                if len(text) < 200:
                    el.decompose()
                    continue
            if _NAV.match(text):
                el.decompose()
        return "".join(str(c) for c in soup.body.contents)
