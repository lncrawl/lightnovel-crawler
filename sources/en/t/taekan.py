"""taekan.wordpress.com (Taekan) — fan translations of Japanese light/web
novels, read through the WordPress.com public API
(``public-api.wordpress.com/rest/v1.1/sites/<host>/``).

The blog host itself answers the scraper with a browser-check challenge, but
the public API is open; all traffic goes to the API and the blog host is never
fetched.

Chapters are WordPress *pages* (``/posts/?type=page``), flat (no parent), with
titles shaped like ``<Novel> - Volume N - Chapter M``. Posts are announcements
and off-site stubs, not chapters, so they are ignored. Novels are discovered
from the site's categories (WordPress post categories exposed by the API); a
page belongs to a novel when its slug/title matches that category, and the
novel index page (same slug as the category) supplies synopsis and cover.

The index page's table of contents gives the reading order. Illustration pages
and manga pages are skipped; "(Español)" pages are Spanish and are not part of
this English source. One chapter page may carry a Spanish "Volumen" label in
its title but English content — it is kept and its title is normalised.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, Iterable
from urllib.parse import unquote, urlencode, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_HOST = "taekan.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_SCAN_FIELDS = "ID,title,URL,slug,parent,date"
_PAGE_FIELDS = "ID,title,URL,content,slug,has_password"
_MAX_PAGES = 10  # 100 pages each -> 1000, well above the ~650 pages on site
# Part of the catalog cache key: bump it when the catalog shape changes.
_CATALOG_VERSION = 1
_MIN_CATALOG = 3  # the site has 8 novels

_NON_NOVEL_CAT = re.compile(r"^(?:uncategorized|annoncements?|announcements?)$", re.IGNORECASE)
_SPANISH_TITLE = re.compile(r"^\s*\((?:espa(?:ñ|n)ol)\)", re.IGNORECASE)
_SPANISH_SLUG = re.compile(r"^espanol[-_]")
_ILLUSTRATION = re.compile(r"ill+ustration", re.IGNORECASE)
_MANGA_PREFIX = re.compile(r"^\s*manga\b", re.IGNORECASE)
_VOLUME_RE = re.compile(r"\bVolumen?\s*(\d+(?:\.\d+)?)\b", re.IGNORECASE)
_VOLUME_MARKER_RE = re.compile(
    r"\s*[-\u2013\u2014]\s*\bVolumen?\s*\d+(?:\.\d+)?\b"
    r"|\s+\bVolumen?\s*\d+(?:\.\d+)?\b",
    re.IGNORECASE,
)
_SYN_HEADING_RE = re.compile(
    r"^[\s*#\-]*?(?:description|synopsis|summary)(?:\s*[:：.]|\s*\(|\s+copied\b|\s+from\b|$)",
    re.IGNORECASE,
)
_SYN_SKIP_RE = re.compile(r"^(?:description|synopsis|summary)\b|^attention\b", re.IGNORECASE)
_SYN_STOP_RE = re.compile(
    r"^(?:read online\b|link to\b|links?\b|pdf\b|epub\b|download\b|attention\b"
    r"|also[, ]|volume\s+\d|chapter\s+\d|prologue\b|epilogue\b|illustrations?\b"
    r"|table of contents\b|complete versions?\b|global folder\b)",
    re.IGNORECASE,
)
_TOC_STOP_LINE_RE = re.compile(
    r"^(?:pdf\b|epub\b|download\b|read online\b|link to\b|links?\b|mega\b"
    r"|google drive\b|complete versions?\b)",
    re.IGNORECASE,
)
_DROPPED_RE = re.compile(
    r"\b(?:dropped\b(?:\s+(?:the\s+series|this))?"
    r"|won'?t\s+translate\s+it\s+ever\s+again"
    r"|no\s+longer\s+be\s+translated\s+by\s+me)\b",
    re.IGNORECASE,
)
_COMPLETED_RE = re.compile(r"\b(?:completed?|finished)\b", re.IGNORECASE)
_BAD_IMG_RE = re.compile(r"logo|icon|avatar|gravatar|blavatar|placeholder|site-icon", re.IGNORECASE)
_CREDIT_LINE_RE = re.compile(
    r"^(?:translator|translated by|proofread(?:er)?|edited by|editor|tl|pr|ed)\s*[:：]",
    re.IGNORECASE,
)
_NAV_TEXT_RE = re.compile(
    r"^(?:previous|prev|next|table of contents|toc|index|back to\b|click here\b|<<|>>)$",
    re.IGNORECASE,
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


_CHAPTER_NUM_RE = re.compile(r"\bChapter\s+(\d+(?:\.\d+)?)\b", re.IGNORECASE)
_KIND_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^(?:another\s+)?prologue\b", re.IGNORECASE), "prologue"),
    (re.compile(r"^epilogue\b", re.IGNORECASE), "epilogue"),
    (re.compile(r"^afterword\b", re.IGNORECASE), "notice"),
    (
        re.compile(r"^(?:side\s+story|extra\b|bonus\b|ss\b|store\s+bonus\b)", re.IGNORECASE),
        "side",
    ),
]


def _norm(text: str) -> str:
    text = squash_html_text(text).casefold()
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    return re.sub(r"\s+", " ", text).strip()


def _slug(text: str) -> str:
    return unquote(urlparse(text or "").path).rstrip("/").rsplit("/", 1)[-1]


def _lines(html: str) -> list[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|h\d|li|div|figure|figcaption|ul|ol|tr|blockquote)>",
        "\n",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<[^>]+>", " ", text)
    return [line for x in unescape(text).split("\n") if (line := " ".join(x.split()))]


def _title_of(item: dict[str, Any]) -> str:
    return squash_html_text(str(item.get("title") or ""))


def _url_path(url: str) -> str:
    return unquote(urlparse(url or "").path).rstrip("/")


def _volume_num(title: str) -> float | None:
    m = _VOLUME_RE.search(title or "")
    return float(m.group(1)) if m else None


def _chapter_kind(text: str) -> str | None:
    for rx, kind in _KIND_RULES:
        if rx.match(text):
            return kind
    return None


def _chapter_num(text: str) -> float | None:
    m = _CHAPTER_NUM_RE.search(text or "")
    return float(m.group(1)) if m else None


def _is_spanish(item: dict[str, Any]) -> bool:
    title = _title_of(item)
    slug = str(item.get("slug") or "")
    return bool(_SPANISH_TITLE.match(title) or _SPANISH_SLUG.match(slug))


def _is_illustration(item: dict[str, Any]) -> bool:
    return bool(_ILLUSTRATION.search(_title_of(item)))


def _is_manga(item: dict[str, Any]) -> bool:
    return bool(_MANGA_PREFIX.match(_title_of(item)))


def _has_volume_marker(item: dict[str, Any]) -> bool:
    return bool(_VOLUME_RE.search(_title_of(item)))


def _chapter_part(title: str) -> str:
    """The chapter label after the volume marker."""
    text = squash_html_text(title)
    m = _VOLUME_RE.search(text)
    if not m:
        return text
    rest = text[m.end() :]
    rest = re.sub(r"^[\s\u2013\u2014\-:]+", "", rest).strip()
    rest = re.sub(r"\s+", " ", rest)
    if not rest:
        # "Volume 3 – Chapter 1" style failed to leave rest only when there
        # was no trailing part; fall back to the full title after prefix.
        rest = text
    return rest


def _novel_prefix(title: str) -> str | None:
    """Novel name prefix before the Volume/Volumen marker or chapter marker."""
    t = squash_html_text(title)
    m = _VOLUME_MARKER_RE.search(t)
    if m:
        return t[: m.start()].strip(" \u2013\u2014-:") or None
    m = re.match(
        r"^(.+?)\s*[-\u2013\u2014]\s*(?:Chapter|Prologue|Epilogue|Illustrations?)\b",
        t,
        re.IGNORECASE,
    )
    if m:
        return m.group(1).strip(" \u2013\u2014-:") or None
    return None


def _natural_key(item: dict[str, Any]) -> tuple[float, int, float, int]:
    """Default reading order when TOC is unavailable or incomplete."""
    title = _title_of(item)
    vol = _volume_num(title)
    vol_key = vol if vol is not None else 9999.0
    part = _chapter_part(title)
    kind = _chapter_kind(part)
    num = _chapter_num(part)
    if kind == "prologue":
        rank = 0
    elif kind == "epilogue":
        rank = 900
    elif kind == "notice":
        rank = 800
    elif kind == "side":
        rank = 700
    elif num is not None:
        rank = 100
    else:
        rank = 200
    num_key = num if num is not None else 9999.0
    item_id = item.get("ID")
    return (vol_key, rank, num_key, int(item_id) if isinstance(item_id, int) else 0)


class TaekanWordpressComCrawler(CrawlerTemplate):
    can_search = True
    base_url = ["https://taekan.wordpress.com/"]
    language = "en"

    def initialize(self) -> None:
        self._pages_cache: list[dict[str, Any]] | None = None
        self._categories_cache: list[dict[str, Any]] | None = None
        self._content_cache: dict[str, str] = {}
        self._catalog_cache: list[dict[str, Any]] | None = None

    # -- API ------------------------------------------------------------- #

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = _API + path
        if params:
            url = f"{url}?{urlencode(params)}"
        return self.scraper.get_json(url)

    def _fetch_categories(self) -> list[dict[str, Any]]:
        if self._categories_cache is None:
            data = self._get("/categories/", {"number": 100})
            cats = data.get("categories") if isinstance(data, dict) else None
            self._categories_cache = [c for c in (cats or []) if isinstance(c, dict)]
        return self._categories_cache

    def _fetch_all_pages(self) -> list[dict[str, Any]]:
        if self._pages_cache is None:
            pages: list[dict[str, Any]] = []
            seen: set[Any] = set()
            for page_no in range(1, _MAX_PAGES + 1):
                data = self._get(
                    "/posts/",
                    {
                        "type": "page",
                        "number": 100,
                        "page": page_no,
                        "order": "ASC",
                        "fields": _SCAN_FIELDS,
                    },
                )
                batch = data.get("posts") if isinstance(data, dict) else None
                if not batch:
                    if page_no == 1:
                        raise LNException(f"No pages returned by {self.base_url[0]}")
                    break
                new = 0
                for item in batch:
                    if not isinstance(item, dict):
                        continue
                    pid = item.get("ID")
                    if pid in seen:
                        continue
                    seen.add(pid)
                    pages.append(item)
                    new += 1
                if not new or len(batch) < 100:
                    break
            else:
                raise LNException(
                    f"Page listing hit the cap ({len(pages)} pages); catalog may be incomplete"
                )
            self._pages_cache = pages
        return self._pages_cache

    def _fetch_page_content(self, slug: str) -> dict[str, Any]:
        """Fetch one page by slug (content + metadata)."""
        if slug in self._content_cache:
            return {"content": self._content_cache[slug], "slug": slug}
        data = self._get(
            f"/posts/slug:{slug}",
            {"type": "page", "fields": _PAGE_FIELDS},
        )
        if not isinstance(data, dict) or not data.get("ID"):
            # Fall back to fetching by scanning the page URL via the posts endpoint.
            return {}
        content = str(data.get("content") or "")
        self._content_cache[slug] = content
        return data

    # -- novel discovery ------------------------------------------------- #

    @staticmethod
    def _is_novel_category(cat: dict[str, Any]) -> bool:
        slug = str(cat.get("slug") or "").strip().lower()
        name = str(cat.get("name") or "").strip()
        if not slug or not name:
            return False
        return not _NON_NOVEL_CAT.match(slug)

    @staticmethod
    def _category_match(page: dict[str, Any], cat: dict[str, Any]) -> str | None:
        """Return match kind ('slug', 'title', 'revprefix') or None."""
        page_slug = str(page.get("slug") or "").lower()
        cat_slug = str(cat.get("slug") or "").lower()
        title = _norm(_title_of(page))
        cat_name = _norm(str(cat.get("name") or ""))
        if not cat_slug or not cat_name:
            return None

        # Index page (exact slug) counts as a slug match.
        if page_slug == cat_slug or page_slug.startswith(cat_slug + "-"):
            return "slug"

        # Title starts with the category name.
        if title == cat_name or (
            title.startswith(cat_name)
            and (len(title) == len(cat_name) or not title[len(cat_name)].isalnum())
        ):
            return "title"

        # Reverse: the page's novel prefix is a prefix of the category name.
        # Handles "Hyouketsu Kyoukai – Volume 13 ..." matching category
        # "Hyouketsu Kyoukai no Eden".
        pref = _novel_prefix(_title_of(page))
        if pref:
            pn = _norm(pref)
            if len(pn) >= 4 and (
                cat_name == pn
                or (
                    cat_name.startswith(pn)
                    and (len(cat_name) == len(pn) or not cat_name[len(pn)].isalnum())
                )
            ):
                return "revprefix"
            ps = re.sub(r"[^a-z0-9]+", "-", pn).strip("-")
            if len(ps) >= 4 and (cat_slug == ps or cat_slug.startswith(ps + "-")):
                return "revprefix"

        return None

    @staticmethod
    def _is_index_page(page: dict[str, Any], cat: dict[str, Any]) -> bool:
        return str(page.get("slug") or "").lower() == str(cat.get("slug") or "").lower()

    @staticmethod
    def _is_chapter_page(page: dict[str, Any], cat: dict[str, Any]) -> bool:
        if TaekanWordpressComCrawler._is_index_page(page, cat):
            return False
        if _is_spanish(page) or _is_illustration(page) or _is_manga(page):
            return False
        return _has_volume_marker(page)

    def _match_kind_rank(self, kind: str) -> int:
        # Prefer human-visible title match, then slug, then reverse prefix.
        return {"title": 0, "slug": 1, "revprefix": 2}.get(kind, 9)

    def _assign_page(
        self, page: dict[str, Any], cats: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        """Pick the best-matching novel category for a page."""
        best: tuple[int, int, dict[str, Any]] | None = None
        for cat in cats:
            if not self._is_novel_category(cat):
                continue
            kind = self._category_match(page, cat)
            if kind is None:
                continue
            rank = self._match_kind_rank(kind)
            # Longer category name is more specific.
            score = (-rank, len(_norm(str(cat.get("name") or ""))))
            if best is None or score > (best[0], best[1]):
                best = (score[0], score[1], cat)
        return best[2] if best else None

    def _pages_for_category(
        self, cat: dict[str, Any], pages: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Chapter pages belonging to a category (deduped, not ordered)."""
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for page in pages:
            if not self._is_chapter_page(page, cat):
                continue
            owner = self._assign_page(page, self._fetch_categories())
            if owner is None:
                continue
            if str(owner.get("slug") or "").lower() != str(cat.get("slug") or "").lower():
                continue
            key = _url_path(str(page.get("URL") or ""))
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(page)
        return out

    def _build_catalog(self) -> list[dict[str, Any]]:
        cats = self._fetch_categories()
        pages = self._fetch_all_pages()
        novels: list[dict[str, Any]] = []
        for cat in cats:
            if not self._is_novel_category(cat):
                continue
            chapter_pages = self._pages_for_category(cat, pages)
            if not chapter_pages:
                continue
            slug = str(cat.get("slug") or "")
            novels.append(
                {
                    "title": squash_html_text(str(cat.get("name") or "")),
                    "slug": slug,
                    "url": f"{self.base_url[0]}{slug}/",
                    "category_url": f"{self.base_url[0]}category/{slug}/",
                    "chapters": len(chapter_pages),
                }
            )
        novels.sort(key=lambda r: r["title"].casefold())
        if len(novels) < _MIN_CATALOG:
            raise LNException(f"Only {len(novels)} novels on {self.base_url[0]}")
        return novels

    def _catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _catalog_results(self) -> list[SearchResult]:
        return [
            SearchResult(
                title=r["title"],
                url=r["url"],
                info=f"{r['chapters']} chapters",
            )
            for r in self._catalog()
        ]

    def search(self, query: str) -> Iterable[SearchResult]:
        terms = [t for t in query.casefold().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog_results() if all(t in r.title.casefold() for t in terms)][
            :50
        ]

    def _resolve_category(self, url: str) -> dict[str, Any]:
        cats = self._fetch_categories()
        path = unquote(urlparse(url or "").path).strip("/")
        # Category URL: /category/<slug>/
        m = re.match(r"^category/([^/]+)", path)
        if m:
            wanted = m.group(1).lower()
            for cat in cats:
                if str(cat.get("slug") or "").lower() == wanted:
                    return cat
            raise LNException(f"No category for {url}")

        slug = path.rsplit("/", 1)[-1] if path else ""
        if not slug:
            raise LNException(f"No novel for {url}")

        # Direct index-page slug == category slug.
        for cat in cats:
            if str(cat.get("slug") or "").lower() == slug.lower():
                return cat

        # Chapter page URL: find the page and its owning category.
        pages = self._fetch_all_pages()
        page = None
        for p in pages:
            if str(p.get("slug") or "").lower() == slug.lower():
                page = p
                break
        if page is None:
            # Try by URL path.
            for p in pages:
                if _url_path(str(p.get("URL") or "")) == _url_path(url):
                    page = p
                    break
        if page is not None:
            owner = self._assign_page(page, cats)
            if owner is not None:
                return owner

        raise LNException(f"No novel for {url}")

    def _index_page_content(self, cat: dict[str, Any]) -> str:
        slug = str(cat.get("slug") or "")
        if not slug:
            return ""
        data = self._fetch_page_content(slug)
        return str(data.get("content") or "") if isinstance(data, dict) else ""

    def _index_page_data(self, cat: dict[str, Any]) -> dict[str, Any]:
        slug = str(cat.get("slug") or "")
        if not slug:
            return {}
        data = self._fetch_page_content(slug)
        return data if isinstance(data, dict) else {}

    def _extract_toc_slugs(self, index_html: str) -> list[str]:
        """Ordered page slugs linked from the index page TOC."""
        if not index_html:
            return []
        slugs: list[str] = []
        seen: set[str] = set()
        for href in re.findall(r'<a[^>]+href="([^"]+)"', index_html or "", re.IGNORECASE):
            href = unescape(href).strip()
            if not href:
                continue
            path = _url_path(href)
            if not path:
                continue
            # Keep only links on this site.
            host = (urlparse(href).hostname or "").lower()
            if host and host not in {_HOST, "www." + _HOST}:
                continue
            slug = path.rsplit("/", 1)[-1].lower()
            if not slug or slug in seen:
                continue
            seen.add(slug)
            slugs.append(slug)
        return slugs

    def _volume_title_from_index(self, index_html: str, volume_num: float) -> str | None:
        # Look for a heading/line like "Volume N – Title" that is not a chapter.
        # Accept both integer and decimal volume numbers.
        n = int(volume_num) if volume_num.is_integer() else volume_num
        num_pat = re.escape(str(n))
        rx = re.compile(
            rf"^Volumen?\s*{num_pat}\s*[-\u2013\u2014:]\s*(.+)$",
            re.IGNORECASE,
        )
        not_title = re.compile(
            r"^(?:illustrations?|prologue|epilogue|chapter\b|intermission\b|afterword\b"
            r"|final\s+chapter|secret\s+chapter|empty\s+chapter|grand\s+finale"
            r"|side\s+story|extra\b|ss\b|bonus\b|store\s+bonus\b|new\s+chapter\b"
            r"|audio\s+drama\b|.*\bchapter\s*\d)",
            re.IGNORECASE,
        )
        for line in _lines(index_html):
            m = rx.match(line)
            if not m:
                continue
            rest = m.group(1).strip()
            if not rest or not_title.match(rest):
                continue
            # Avoid very long lines that are probably not volume titles.
            if len(rest) > 120:
                continue
            return squash_html_text(rest)
        return None

    def _order_chapters(
        self,
        chapter_pages: list[dict[str, Any]],
        index_html: str,
    ) -> list[dict[str, Any]]:
        by_slug = {str(p.get("slug") or "").lower(): p for p in chapter_pages}
        ordered: list[dict[str, Any]] = []
        seen: set[str] = set()
        for slug in self._extract_toc_slugs(index_html):
            page = by_slug.get(slug)
            if page is None or slug in seen:
                continue
            seen.add(slug)
            ordered.append(page)

        missing = [p for p in chapter_pages if str(p.get("slug") or "").lower() not in seen]
        missing.sort(key=_natural_key)

        if not ordered:
            return missing

        # Merge missing pages into the TOC-ordered list by natural position.
        # For a missing page, insert it before the first TOC page in the same
        # volume whose natural key is greater, else after the last page of that
        # volume, else at the end.
        for page in missing:
            pkey = _natural_key(page)
            pvol = pkey[0]
            inserted = False
            # find last index of same volume in ordered
            same_vol_indices = [i for i, o in enumerate(ordered) if _natural_key(o)[0] == pvol]
            if same_vol_indices:
                # insert before first same-volume item with a greater natural key
                for i in same_vol_indices:
                    if _natural_key(ordered[i]) > pkey:
                        ordered.insert(i, page)
                        inserted = True
                        break
                if not inserted:
                    # after last same-volume item
                    ordered.insert(same_vol_indices[-1] + 1, page)
                    inserted = True
            if not inserted:
                # no same volume in TOC: place by volume number relative to others
                place = len(ordered)
                for i, o in enumerate(ordered):
                    if _natural_key(o)[0] > pvol:
                        place = i
                        break
                ordered.insert(place, page)
        return ordered

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        self._novel_url = novel.url
        cat = self._resolve_category(self._novel_url)
        pages = self._fetch_all_pages()
        chapter_pages = self._pages_for_category(cat, pages)
        if not chapter_pages:
            raise LNException(f"No chapter pages found for {self._novel_url}")

        index_data = self._index_page_data(cat)
        index_html = str(index_data.get("content") or "") if index_data else ""
        ordered = self._order_chapters(chapter_pages, index_html)

        cat_name = squash_html_text(str(cat.get("name") or ""))
        index_title = _title_of(index_data) if index_data else ""
        # Prefer the index page title when it is the novel's own name.
        self._novel.title = index_title or cat_name or self._novel.title
        self._apply_index_metadata(cat, index_html)

        seen_urls: set[str] = set()
        vol_order: list[float] = []
        for page in ordered:
            title = _title_of(page)
            vol_num = _volume_num(title)
            if vol_num is None:
                vol_num = 1.0
            if vol_num not in vol_order:
                vol_order.append(vol_num)

        vol_ids = {v: i + 1 for i, v in enumerate(vol_order)}
        vol_titles: dict[float, str] = {}
        for v in vol_order:
            name = self._volume_title_from_index(index_html, v)
            if not name:
                # Fallback: "Volume N"
                n = int(v) if v.is_integer() else v
                name = f"Volume {n}"
            vol_titles[v] = name

        for page in ordered:
            url = str(page.get("URL") or "")
            key = _url_path(url)
            if not url or not key or key in seen_urls:
                continue
            seen_urls.add(key)

            title = _title_of(page)
            vol_num = _volume_num(title)
            if vol_num is None:
                vol_num = 1.0
            part = _chapter_part(title)
            part = re.sub(r"^Volumen\b", "Volume", part, flags=re.IGNORECASE)
            # Clean common noise.
            part = part.strip(" -\u2013\u2014:")
            if not part:
                part = title

            chapter = Chapter(
                id=len(self._novel.chapters) + 1,
                url=url,
                title=part,
                volume=vol_ids.get(vol_num, 1),
            )
            kind = _chapter_kind(part)
            if kind:
                chapter.update(kind=kind)
            self._novel.chapters.append(chapter)

        if not self._novel.chapters:
            raise LNException(f"No chapters found for {self._novel_url}")

        self._novel.volumes = [
            Volume(id=vol_ids[v], title=vol_titles.get(v, "")) for v in vol_order
        ]

    def _apply_index_metadata(self, cat: dict[str, Any], index_html: str) -> None:
        if not index_html:
            return

        lines = _lines(index_html)

        # Synopsis: only when an explicit Description/Synopsis heading exists.
        synopsis_lines: list[str] = []
        in_synopsis = False
        for line in lines:
            if not in_synopsis:
                if _SYN_HEADING_RE.match(line):
                    # The heading may carry the first sentence after ':'.
                    rest = re.sub(
                        r"^[\s*#\-]*?(?:description|synopsis|summary)\s*[:：.]?\s*",
                        "",
                        line,
                        flags=re.IGNORECASE,
                    ).strip()
                    rest = rest.strip("*#- ").strip()
                    rest = re.sub(
                        r"^\([^)]*copied[^)]*\)\s*[:：.]?\s*",
                        "",
                        rest,
                        flags=re.IGNORECASE,
                    ).strip()
                    rest = re.sub(
                        r"^copied from\b[^:：]*[:：.]?\s*",
                        "",
                        rest,
                        flags=re.IGNORECASE,
                    ).strip()
                    # Skip if it's just the "copied from novelupdates" label.
                    if rest and not re.match(r"^(?:copied from|from)\b", rest, re.IGNORECASE):
                        synopsis_lines.append(rest)
                    in_synopsis = True
                continue

            if not line:
                if synopsis_lines:
                    synopsis_lines.append("")
                continue
            if _SYN_STOP_RE.match(line):
                break
            if re.search(r"https?://", line):
                break
            if line.startswith(("<<", ">>")):
                break
            # Volume heading / TOC line.
            if _VOLUME_RE.match(line):
                break
            # Skip attribution/source lines.
            if re.match(r"^\*+.*\*+$", line):
                continue
            if re.match(
                r"^\(.*(?:novelupdates|extracted from|source\s*:).*\)\s*$",
                line,
                re.IGNORECASE,
            ):
                continue
            if re.match(r"^(?:source|translated from)\s*[:：]", line, re.IGNORECASE):
                continue
            synopsis_lines.append(line)

        # Trim trailing empty lines.
        while synopsis_lines and not synopsis_lines[-1]:
            synopsis_lines.pop()
        # If we captured the attribution line as first line, drop it.
        while synopsis_lines and re.match(
            r"^(?:\*+\s*)?(?:description|synopsis)\s+copied from\b",
            synopsis_lines[0],
            re.IGNORECASE,
        ):
            synopsis_lines.pop(0)

        synopsis = "\n".join(synopsis_lines).strip()
        synopsis = re.sub(r"\n{3,}", "\n\n", synopsis)
        if synopsis and len(synopsis) > 30:
            self._novel.synopsis = synopsis[:4000].strip()

        # Cover: first non-icon image from the index page.
        if not self._novel.cover_url:
            for src in re.findall(r'<img[^>]+src="([^"]+)"', index_html or "", re.IGNORECASE):
                src = unescape(src).strip()
                if not src:
                    continue
                clean = src.split("?")[0]
                if _BAD_IMG_RE.search(clean):
                    continue
                # Skip 1x1/tracker-like images.
                if re.search(r"(?:pixel|spacer|1x1|blank)\b", clean, re.IGNORECASE):
                    continue
                cover = wp_photon_url(src)
                if cover:
                    self._novel.cover_url = cover
                    break

        # Status from explicit translator notes (translation status on this site).
        full_text = " ".join(lines)
        if _DROPPED_RE.search(full_text):
            self._novel.status = NovelStatus.cancelled

    # -- chapter body ---------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        slug = _slug(chapter.url)
        data = self._fetch_page_content(slug)
        if not isinstance(data, dict) or not data:
            # Try direct fetch by URL-like slug endpoint anyway.
            data = self._get(
                f"/posts/slug:{slug}",
                {"type": "page", "fields": _PAGE_FIELDS},
            )
        if not isinstance(data, dict):
            data = {}
        if data.get("has_password"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        content = str(data.get("content") or "")
        if not content:
            raise LNException(f"No chapter body at {chapter.url}")

        soup = self.scraper.make_soup(content)
        body = soup.body or soup
        self._clean_body(body, chapter_title=chapter.title)
        return self.cleaner.extract_contents(body)

    @staticmethod
    def _is_nav_paragraph(text: str) -> bool:
        low = text.strip().lower()
        if not low:
            return False
        if _NAV_TEXT_RE.match(low):
            return True
        if re.match(r"^(?:go\s+back\s+to|go\s+to|back\s+to|return\s+to|continue\s+to)\b", low):
            return True
        if re.match(r"^(?:previous|next)\s*(?:chapter|part|volume)?\b", low):
            return True
        return bool(re.match(r"^(?:<<|>>|←|→)", low))

    def _clean_body(self, body: Any, chapter_title: str = "") -> None:
        # Remove WP spacers and obvious non-content.
        for tag in list(body.find_all(["script", "style", "noscript", "iframe", "form"])):
            tag.decompose()
        for tag in list(
            body.find_all(
                "div",
                class_=re.compile(r"wp-block-spacer|sharedaddy|jp-relatedposts", re.IGNORECASE),
            )
        ):
            tag.decompose()
        for tag in list(body.find_all("hr")):
            tag.decompose()

        # Remove navigation paragraphs (usually at the end, but be safe).
        for el in list(body.find_all(["p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6"])):
            if not el.parent:
                continue
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            # A paragraph that is just one or more nav links.
            links = el.find_all("a", href=True)
            if links and self._is_nav_paragraph(text):
                # Only remove if the whole paragraph is basically nav.
                non_link = " ".join(s for s in el.stripped_strings)
                if len(non_link) <= len(text) + 5 and len(text.split()) < 20:
                    el.decompose()
                    continue
            if self._is_nav_paragraph(text) and len(text.split()) < 20:
                el.decompose()

        # Remove leading duplicate chapter title.
        seen = 0
        for el in list(body.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6"])):
            if not el.parent:
                continue
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                if el.name == "p":
                    el.decompose()
                continue
            seen += 1
            if seen > 4:
                break
            # A short heading that looks like the chapter title / chapter marker.
            if (
                len(text) < 200
                and len(text.split()) <= 25
                and (
                    re.match(
                        r"^(?:Chapter|Prologue|Epilogue|Volume)\b",
                        text,
                        re.IGNORECASE,
                    )
                    or (chapter_title and text.casefold() == chapter_title.casefold())
                    or (
                        chapter_title
                        and chapter_title.casefold() in text.casefold()
                        and len(text) < len(chapter_title) + 40
                    )
                )
            ):
                el.decompose()
                continue
            # A credit line at the very top.
            if len(text) < 200 and _CREDIT_LINE_RE.match(text):
                el.decompose()
                continue
            # Once we see a substantial paragraph, stop looking.
            if len(text.split()) >= 25:
                break

        # Remove empty paragraphs left behind.
        for el in list(body.find_all(["p", "div"])):
            if not el.parent:
                continue
            if el.find(["img", "picture", "figure"]):
                continue
            if not el.get_text(" ", strip=True):
                el.decompose()
