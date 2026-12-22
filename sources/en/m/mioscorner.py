"""Mio's Corner (mioscorner.com) — English fan translations of Korean and
Chinese web/light novels, read through the public WordPress.com REST API
(``public-api.wordpress.com/rest/v1.1/sites/mioscorner.com/``).

Novels are WordPress *categories* and chapters are their *posts*, listed in
oldest-first (reading) order. Per-novel index pages (WP pages) provide metadata
(synopsis, author, cover, alternative titles, tags/genres). Category URLs are the
canonical novel URLs (``/category/<slug>/``).

Mixed MTL: some novels are edited-MTL (e.g. "I Will Be The Matriarch in This
Life" declares MTL-edited chapters on its index page). Those novels are marked
``novel.is_mtl`` and excluded from search. Off-site links in chapter bodies
(discord/ko-fi) are not followed; only on-site chapter posts are read.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional, Set
from urllib.parse import quote, unquote, urlparse

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
)
from lncrawl.exceptions import LNException

_SITE_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def _wp_photon_url(url: str) -> str:
    clean = unescape(url or "").split("?")[0]
    m = _SITE_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def squash_html_text(text: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", text or "")).split())


logger = logging.getLogger(__name__)

_HOST = "mioscorner.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_SCAN_FIELDS = "ID,title,URL,slug,date,categories,type,content,password"
_CAT_FIELDS = "ID,name,slug,post_count,description"
_PAGE_FIELDS = "ID,title,URL,slug,content,parent,type"
_MAX_POST_PAGES = 10
_MAX_CAT_PAGES = 3
_CATALOG_VERSION = 1
_MIN_CATALOG = 5

_NON_NOVEL_CAT_RE = re.compile(
    r"^(?:uncategorized|announcements?|novels?|pilot[- ]?novels?)$",
    re.IGNORECASE,
)

# Chapter-like marker in a post title.
_CHAPTER_MARK_RE = re.compile(
    r"\b(?:chapter|ch\.?\s*\d+|prologue|epilogue|interlude|afterword|finale"
    r"|part\s+\d+|side\s+story|extra\b)\b",
    re.IGNORECASE,
)

# Split a title into (novel prefix, chapter label) at the chapter marker.
_PREFIX_SPLIT_RE = re.compile(
    r"\s*[\u2013\u2014\-:]\s*"
    r"(?=(?:volume\s+\d+\s+)?(?:chapter|ch\.?\s*\d+|prologue|epilogue|interlude"
    r"|afterword|finale|part\s+\d+|side\s+story|extra\b))",
    re.IGNORECASE,
)

_MTL_RE = re.compile(
    r"\b(?:MTL|machine[\s-]*translat(?:ed|ion)?|google\s+translat(?:e|ion)|"
    r"edited\s+MTL|AI[\s-]*translat(?:ed|ion)?)\b",
    re.IGNORECASE,
)

_BAD_COVER_RE = re.compile(
    r"logo|icon|avatar|gravatar|blavatar|placeholder|site-icon|cropped-|"
    r"kofi|ko-fi|buymeacoffee|buy-me-a-coffee|paypalobjects|donat(?:e|ion)|"
    r"support-button|become-a-patron|output-onlinepngtools",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(r"-(\d{2,4})x(\d{2,4})(\.[a-z0-9]+)$", re.IGNORECASE)

_SYN_START_RE = re.compile(
    r"^(?:synopsis|description|summary)(?:\s*[:：]\s*(.*)|\s*)$",
    re.IGNORECASE,
)
_SYN_STOP_RE = re.compile(
    r"^(?:chapters?\b|table\s+of\s+contents|toc\b|contents\b|index\b|"
    r"links?\b|raws?\b|translation\b|release\s+schedule\b|notes?\b|"
    r"join\s+my\s+discord|discord\b|ko-?fi\b|patreon\b|buy\s+me\s+a\s+coffee\b|"
    r"support\s+me\b|warning\b|rating\b|tags?\b|genre\b|author\b|status\b|"
    r"original\s+title\b|novelupdates\b|nu\s+link\b|updates?\s*[:：]|"
    r"full\s+pdf|pdf\s*/\s*epub)\s*[:：]?",
    re.IGNORECASE,
)
_META_LINE_RE = re.compile(
    r"^(?:raws?\s*[:：]?|author\s*[:：]|translator\s*[:：]|status\s*[:：]|"
    r"genre\s*[:：]|tags?\s*[:：]|rating\s*[:：]|chapters?\s*[:：]|"
    r"name\s*[:：]|title\s*[:：]|original\s+title\s*[:：]|alternative\s+names?\s*[:：]|"
    r"associated\s+names?\s*[:：]|source\s*[:：]|description\s+from\b|"
    r"novelupdates\s*[:：]?|nu\s*[:：]?|nu\s+link\s*[:：]?|"
    r"total\s+number\s+of\s+chapters\s*[:：]|"
    r"release\s+schedule\s*[:：]|artist\s*[:：]|"
    r"wn\s*[:：]|ln\s*[:：]|raw\s+link\s*[:：]|"
    r"updates?\s*[:：]|full\s+pdf\b|character\s+index\b)",
    re.IGNORECASE,
)
_ALT_TITLE_RE = re.compile(
    r"^(?:alternative\s+names?|alt\.?\s*names?|associated\s+names?|"
    r"also\s+known\s+as|aka\b|other\s+names?|native\s+titles?|"
    r"original\s+(?:titles?|names?))\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)
_TOC_STOP_LINE_RE = re.compile(
    r"^(?:table\s+of\s+contents|toc|chapter\s+list|index)\s*[:：]?$",
    re.IGNORECASE,
)
# Lines that are chapter/volume TOC entries on index pages (not synopsis).
_TOC_ENTRY_RE = re.compile(
    r"^(?:ch(?:apter)?\.?\s*\d+|volume\s+\d+\b|part\s+\d+\b|"
    r"prologue\b|epilogue\b|interlude\b|afterword\b|extra\b|"
    r"chapter\s+\d+\s*[-–—]\s*\d+)\b",
    re.IGNORECASE,
)
_NUMERIC_TOC_RE = re.compile(
    r"^\d+\s*(?:[–—\-:]\s*\S.*)?$",
)

_NON_NOVEL_PAGE_RE = re.compile(
    r"^(?:home|about|faq.*|contact|donat.*|ongoing.*|completed.*|dropped.*|"
    r"pilot[- ]?novels?|novels?|advanced[- ]chapters.*|toc|announcements?)$",
    re.IGNORECASE,
)

_LOCKED_BODY_RE = re.compile(
    r"this\s+(?:content|post)\s+is\s+password[- ]protected",
    re.IGNORECASE,
)
_SHORT_LOCK_RE = re.compile(
    r"\b(?:this\s+(?:chapter|post|content)\s+is\s+(?:locked|private|for\s+members)"
    r"|members?\s+only|patreon\s+only|vip\s+only|paid\s+(?:chapter|content)"
    r"|unlock\s+(?:this|the)\s+chapter)\b",
    re.IGNORECASE,
)

# Status hints on status pages / meta text.
_STATUS_COMPLETE_RE = re.compile(r"\b(?:completed?|finished)\b", re.IGNORECASE)
_STATUS_DROPPED_RE = re.compile(r"\b(?:dropped|cancelled|canceled|abandoned)\b", re.IGNORECASE)
_STATUS_HIATUS_RE = re.compile(r"\b(?:hiatus|on\s+hold)\b", re.IGNORECASE)
_STATUS_ONGOING_RE = re.compile(
    r"\b(?:ongoing|updating|weekly|daily|monthly|sporadic)\b", re.IGNORECASE
)


def _norm(text: str) -> str:
    text = squash_html_text(text).casefold()
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = text.replace("\u02bc", "'").replace("\uff07", "'")
    text = re.sub(r"[‐‑‒–—―\-]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _url_path_slug(url: str) -> str:
    return unquote(urlparse(url or "").path).rstrip("/").rsplit("/", 1)[-1]


def _normalize_post_url(url: str) -> str:
    """Normalize a chapter URL for dedupe (case-insensitive percent-encoding)."""
    try:
        p = urlparse(url or "")
    except ValueError:
        return (url or "").strip()
    host = (p.hostname or "").lower()
    path = unquote(p.path or "/")
    # normalize case-insensitive percent-encoding and path case for dedupe key
    # but keep canonical form as lowercase host + decoded path.
    segments: List[str] = []
    for seg in path.split("/"):
        # re-quote with safe chars; keep decoded form stable
        segments.append(quote(unquote(seg), safe=""))
    norm_path = "/".join(segments)
    if not norm_path.endswith("/"):
        norm_path += "/"
    norm_path = re.sub(r"/{2,}", "/", norm_path)
    scheme = (p.scheme or "https").lower()
    return f"{scheme}://{host}{norm_path}"


def _word_count(html: str) -> int:
    return len(re.sub(r"<[^>]+>", " ", unescape(html or "")).split())


def _lines(html: str) -> List[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|h\d|li|div|figure|figcaption|ul|ol|tr|blockquote|pre)>",
        "\n",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<[^>]+>", " ", text)
    out: List[str] = []
    for raw in unescape(text).split("\n"):
        line = " ".join(raw.split())
        if line:
            out.append(line)
    return out


def _img_url(src: str) -> Optional[str]:
    clean = unescape((src or "").strip())
    if not clean:
        return None
    # Prefer the original upload URL (drop resize query) but keep it absolute.
    base = clean.split("?")[0]
    if _BAD_COVER_RE.search(base):
        return None
    sm = _SIZE_RE.search(base)
    if sm:
        w, h = int(sm.group(1)), int(sm.group(2))
        if w <= 200 and h <= 200:
            return None
    if not re.search(r"\.(?:jpe?g|png|webp|gif)$", base, re.IGNORECASE):
        return None
    return _wp_photon_url(base)


def _is_banner_img(img: Any) -> bool:
    """Reject obvious decorative banners/dividers (not book covers)."""
    try:
        w = int(str(img.get("width") or "0"))
        h = int(str(img.get("height") or "0"))
    except (TypeError, ValueError):
        w, h = 0, 0
    if w > 0 and h > 0:
        if h < 120 and w > h * 2:
            return True
        if w > 0 and h > 0 and (w / max(h, 1)) > 3.0:
            return True
    return False


def _is_password(post: Dict[str, Any]) -> bool:
    content = str(post.get("content") or "")
    return bool(post.get("password")) or "post-password-form" in content.lower()


def _title_of(item: Dict[str, Any]) -> str:
    return squash_html_text(str(item.get("title") or ""))


def _cat_slugs(post: Dict[str, Any]) -> List[str]:
    cats = post.get("categories")
    if isinstance(cats, dict):
        return [
            str(c.get("slug") or "").lower()
            for c in cats.values()
            if isinstance(c, dict) and c.get("slug")
        ]
    if isinstance(cats, list):
        return [
            str(c.get("slug") or "").lower() for c in cats if isinstance(c, dict) and c.get("slug")
        ]
    return []


def _has_chapter_marker(title: str) -> bool:
    return bool(_CHAPTER_MARK_RE.search(title or ""))


def _is_toc_entry_line(line: str) -> bool:
    s = (line or "").strip()
    if not s:
        return False
    if _TOC_ENTRY_RE.match(s):
        return True
    # Numeric chapter-only lines like "201 202 203" or "1 2 3" are TOC, but
    # don't mistake a normal sentence that starts with a year/number.
    if re.fullmatch(r"\d{1,4}(?:\s+\d{1,4}){0,40}", s):
        return True
    # "1 — Becoming..." / "1 - Becoming..." style TOC entries.
    return bool(re.match(r"^\d+\s*[–—\-:]\s+\S", s) and len(s) < 180)


def _is_index_post(post: Dict[str, Any]) -> bool:
    """A TOC/synopsis/meta post, not a chapter."""
    title = _title_of(post)
    if not title:
        return True
    if re.search(
        r"\b(?:table\s+of\s+contents|character\s+intro(?:duction)?|"
        r"characters?\s*$)\b|\[(?:wn|ln)\]|\((?:wn|ln)\)\s*$",
        title,
        re.IGNORECASE,
    ):
        return True
    # No chapter marker => index/about/meta post (chapters on this site carry one).
    return not _has_chapter_marker(title)


def _is_locked_body(html: str) -> bool:
    """True when the post body is a real lock gate, not story text."""
    if not html or not html.strip():
        return False
    lower = html.lower()
    if "post-password-form" in lower or "pwbox-" in lower:
        return True
    text = squash_html_text(re.sub(r"<[^>]+>", " ", html))
    if not text:
        return False
    if _LOCKED_BODY_RE.search(text):
        return True
    # Short gated notice (no real story content).
    return len(text) < 300 and bool(_SHORT_LOCK_RE.search(text))


def _strip_prefix(title: str, novel_title: str) -> str:
    """Remove a novel/abbreviation prefix from a chapter title."""
    raw = squash_html_text(title)
    if not raw:
        return ""
    # Try splitting at the chapter marker separator.
    m = _PREFIX_SPLIT_RE.search(raw)
    if m:
        rest = raw[m.end() :].strip()
        if rest:
            return rest
    # Try normalized novel-title prefix match.
    norm_title = _norm(novel_title)
    norm_raw = _norm(raw)
    if norm_title and norm_raw.startswith(norm_title):
        # Strip by locating the chapter marker after the title-like prefix.
        pass
    # Fallback: drop everything before the chapter marker.
    m2 = _CHAPTER_MARK_RE.search(raw)
    if m2:
        start = m2.start()
        # keep "Volume N Chapter M" together if present
        vol = re.search(r"\bvolume\s+\d+\s*$", raw[:start], re.IGNORECASE)
        if vol:
            start = vol.start()
        rest = raw[start:].strip(" -\u2013\u2014:")
        if rest:
            return rest
    return raw


class MiosCornerCrawler(CrawlerTemplate):
    base_url = ["https://mioscorner.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._categories_cache: Optional[List[Dict[str, Any]]] = None
        self._all_posts_cache: Optional[List[Dict[str, Any]]] = None
        self._pages_cache: Optional[List[Dict[str, Any]]] = None
        self._status_map: Optional[Dict[str, NovelStatus]] = None
        self._tags_map: Optional[Dict[str, List[str]]] = None
        self._bodies: Dict[str, str] = {}

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    # -- API ------------------------------------------------------------- #

    def _get_json_api(self, path: str) -> Any:
        return self.scraper.get_json(_API + path)

    def _fetch_categories(self) -> List[Dict[str, Any]]:
        if self._categories_cache is None:
            data = self._get_json_api(f"/categories/?number=100&fields={_CAT_FIELDS}")
            cats = data.get("categories") if isinstance(data, dict) else None
            if not cats:
                raise LNException(f"No categories returned by {self._home()}")
            self._categories_cache = [c for c in (cats or []) if isinstance(c, dict)]
        return self._categories_cache

    def _fetch_all_posts(self) -> List[Dict[str, Any]]:
        if self._all_posts_cache is not None:
            return self._all_posts_cache
        posts: List[Dict[str, Any]] = []
        seen_ids: Set[Any] = set()
        for page_no in range(1, _MAX_POST_PAGES + 1):
            data = self._get_json_api(
                f"/posts/?number=100&page={page_no}&order=ASC&fields={_SCAN_FIELDS}"
            )
            batch = data.get("posts") if isinstance(data, dict) else None
            if not batch:
                if page_no == 1:
                    raise LNException(f"No posts returned by {self._home()}")
                break
            got = 0
            for item in batch:
                if not isinstance(item, dict):
                    continue
                pid = item.get("ID")
                if pid in seen_ids:
                    continue
                seen_ids.add(pid)
                posts.append(item)
                got += 1
            found = int((data or {}).get("found") or 0)
            if got == 0 or len(posts) >= found or len(batch) < 100:
                break
        else:
            raise LNException(
                f"Post listing hit the cap ({len(posts)} posts); catalog may be incomplete"
            )
        self._all_posts_cache = posts
        return posts

    def _fetch_posts_for_category(self, cat_slug: str) -> List[Dict[str, Any]]:
        posts: List[Dict[str, Any]] = []
        seen_ids: Set[Any] = set()
        encoded = quote(cat_slug, safe="")
        for page_no in range(1, _MAX_POST_PAGES + 1):
            data = self._get_json_api(
                f"/posts/?category={encoded}&number=100&page={page_no}"
                f"&order=ASC&fields={_SCAN_FIELDS}"
            )
            batch = data.get("posts") if isinstance(data, dict) else None
            if not batch:
                if page_no == 1:
                    return []
                break
            got = 0
            for item in batch:
                if not isinstance(item, dict):
                    continue
                pid = item.get("ID")
                if pid in seen_ids:
                    continue
                seen_ids.add(pid)
                posts.append(item)
                got += 1
            found = int((data or {}).get("found") or 0)
            if got == 0 or len(posts) >= found or len(batch) < 100:
                break
        else:
            raise LNException(
                f"Category {cat_slug!r} post listing hit the cap ({len(posts)} posts)"
            )
        return posts

    def _fetch_pages(self) -> List[Dict[str, Any]]:
        if self._pages_cache is not None:
            return self._pages_cache
        pages: List[Dict[str, Any]] = []
        for offset in range(0, _MAX_CAT_PAGES * 100, 100):
            data = self._get_json_api(
                f"/posts/?type=page&number=100&offset={offset}&order=ASC&fields={_PAGE_FIELDS}"
            )
            batch = [
                p for p in ((data or {}).get("posts") or []) if isinstance(p, dict) and p.get("URL")
            ]
            if not batch and offset == 0:
                # Pages are optional metadata source; don't hard-fail.
                self._pages_cache = []
                return self._pages_cache
            pages.extend(batch)
            found = int((data or {}).get("found") or 0)
            if not batch or len(pages) >= found or len(batch) < 100:
                break
        self._pages_cache = pages
        return pages

    # -- classification -------------------------------------------------- #

    @staticmethod
    def _is_novel_category(cat: Dict[str, Any]) -> bool:
        slug = str(cat.get("slug") or "").strip().lower()
        name = str(cat.get("name") or "").strip()
        if not slug or not name:
            return False
        if _NON_NOVEL_CAT_RE.match(slug) or _NON_NOVEL_CAT_RE.match(name):
            return False
        return int(cat.get("post_count") or 0) > 0

    @staticmethod
    def _is_real_chapter(post: Dict[str, Any]) -> bool:
        if _is_password(post):
            return False
        if _is_index_post(post):
            return False
        # A real on-site chapter has substantial text.
        return _word_count(str(post.get("content") or "")) >= 200

    def _category_by_slug(self, slug: str) -> Optional[Dict[str, Any]]:
        want = slug.lower()
        for cat in self._fetch_categories():
            if str(cat.get("slug") or "").lower() == want:
                return cat
        return None

    def _chapter_posts_for_category(
        self, cat_slug: str, posts: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        want = cat_slug.lower()
        out: List[Dict[str, Any]] = []
        for post in posts:
            if want not in _cat_slugs(post):
                continue
            if self._is_real_chapter(post):
                out.append(post)
        # Sort by date then ID (oldest first = reading order).
        out.sort(key=lambda p: (str(p.get("date") or ""), int(p.get("ID") or 0)))
        return out

    def _is_mtl_novel(
        self, posts: List[Dict[str, Any]], index_page: Optional[Dict[str, Any]] = None
    ) -> bool:
        # Check chapter bodies.
        for post in posts:
            content = str(post.get("content") or "")
            text = " ".join(_lines(content))
            if _MTL_RE.search(text):
                return True
        # Check index page (site sometimes declares MTL/edited-MTL there).
        if index_page:
            content = str(index_page.get("content") or "")
            text = " ".join(_lines(content))
            if _MTL_RE.search(text):
                return True
        return False

    # -- page matching --------------------------------------------------- #

    @staticmethod
    def _is_meta_page(page: Dict[str, Any]) -> bool:
        slug = str(page.get("slug") or "").strip().lower()
        title = squash_html_text(str(page.get("title") or "")).lower()
        if not slug:
            return True
        # Percent-encoded "dropped" slug like %ea%92%b0-dropped-%ea%92%b1
        decoded_slug = unquote(slug).lower()
        if "dropped" in decoded_slug or "dropped" in title:
            return True
        if _NON_NOVEL_PAGE_RE.match(slug) or _NON_NOVEL_PAGE_RE.match(title):
            return True
        # Home page has empty title / numeric-ish slug
        return bool(not title and re.fullmatch(r"\d[\d-]*", slug))

    @staticmethod
    def _page_tokens(value: str) -> Set[str]:
        norm = _norm(value)
        # drop very common filler words for matching
        stop = {
            "a",
            "an",
            "the",
            "in",
            "on",
            "of",
            "to",
            "for",
            "and",
            "s",
            "is",
            "my",
            "i",
            "be",
            "as",
            "at",
            "by",
            "it",
        }
        return {t for t in re.findall(r"[a-z0-9]+", norm) if len(t) > 1 and t not in stop}

    def _match_index_page(self, cat: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        cat_slug = str(cat.get("slug") or "").strip().lower()
        cat_name = str(cat.get("name") or "").strip()
        if not cat_slug:
            return None

        best: Optional[Dict[str, Any]] = None
        best_score = -1.0
        cat_tokens = self._page_tokens(cat_name) or self._page_tokens(cat_slug)
        for page in self._fetch_pages():
            if self._is_meta_page(page):
                continue
            page_slug = str(page.get("slug") or "").strip().lower()
            page_title = squash_html_text(str(page.get("title") or ""))
            score = 0.0
            # Exact slug match.
            if page_slug == cat_slug:
                score += 100.0
            # Suffix variant like -2.
            if page_slug.rstrip("-0123456789") == cat_slug.rstrip("-0123456789") and page_slug:
                score += 20.0
            # Token overlap.
            page_tokens = self._page_tokens(page_title) or self._page_tokens(page_slug)
            if cat_tokens and page_tokens:
                overlap = len(cat_tokens & page_tokens)
                union = len(cat_tokens | page_tokens)
                if union:
                    score += 10.0 * overlap / union
                # Strong containment bonus.
                if cat_tokens <= page_tokens or page_tokens <= cat_tokens:
                    score += 3.0
            # Small slug normalization bonus.
            if _norm(page_slug) == _norm(cat_slug):
                score += 50.0
            if score > best_score:
                best_score = score
                best = page

        # Require a reasonable match (avoid random wrong page).
        if best is None or best_score < 5.0:
            return None
        return best

    def _pick_novel_title(self, cat_title: str, index_page: Optional[Dict[str, Any]]) -> str:
        """Pick the fuller page title when it clearly names the same work."""
        title = squash_html_text(str(cat_title or ""))
        if not index_page:
            return title
        page_title = squash_html_text(str(index_page.get("title") or ""))
        page_title = re.sub(r"^\s*꒰\s*|\s*꒱\s*$", "", page_title).strip()
        if not page_title:
            return title
        page_norm = _norm(page_title)
        title_norm = _norm(title)
        if not page_norm or page_norm == title_norm:
            return title
        contained = title_norm in page_norm or page_norm in title_norm
        not_shorter = len(page_title) >= len(title)
        if not_shorter and (
            contained or len(self._page_tokens(page_title) & self._page_tokens(title)) >= 2
        ):
            return page_title
        return title

    def _build_status_map(self) -> Dict[str, NovelStatus]:
        """Map index-page slug (lowercase) to status from status pages."""
        if self._status_map is not None:
            return self._status_map

        status_map: Dict[str, NovelStatus] = {}
        for page in self._fetch_pages():
            slug = unquote(str(page.get("slug") or "")).lower()
            title = squash_html_text(str(page.get("title") or "")).lower()
            content = str(page.get("content") or "")

            status: Optional[NovelStatus] = None
            if "dropped" in slug or "dropped" in title:
                status = NovelStatus.cancelled
            elif "completed" in slug or "completed" in title:
                status = NovelStatus.completed
            elif slug == "novels" or "ongoing" in title:
                status = NovelStatus.ongoing
            elif "hiatus" in slug or "hiatus" in title:
                status = NovelStatus.hiatus
            if status is None:
                continue

            # This is a status listing page: map linked index pages.
            soup = self.scraper.make_soup(content)
            for a in soup.find_all("a", href=True):
                href = str(a.get("href") or "").strip()
                try:
                    p = urlparse(href)
                except ValueError:
                    continue
                host = (p.hostname or "").lower()
                if host not in {_HOST, "www." + _HOST}:
                    continue
                page_slug = _url_path_slug(href).lower()
                if not page_slug or page_slug in {
                    "novels",
                    "completed",
                    "about",
                    "faq-corner",
                }:
                    continue
                # Don't override a more specific status with ongoing.
                existing = status_map.get(page_slug)
                if existing is None or status in {
                    NovelStatus.cancelled,
                    NovelStatus.completed,
                }:
                    status_map[page_slug] = status

        self._status_map = status_map
        return status_map

    # -- metadata extraction --------------------------------------------- #

    def _extract_synopsis(self, content: str) -> str:
        if not content:
            return ""
        lines = _lines(content)
        if not lines:
            return ""

        # Find synopsis start.
        start = 0
        found = False
        for i, line in enumerate(lines):
            m = _SYN_START_RE.match(line)
            if m:
                found = True
                rest = (m.group(1) or "").strip()
                # Skip bare parenthetical notes like "(Rough)" / "(From ...)".
                if rest and not re.fullmatch(r"\([^)]{0,120}\)", rest):
                    lines[i] = rest
                    start = i
                else:
                    start = i + 1
                break

        if not found:
            # No explicit "Synopsis:" label; skip metadata lines and take the
            # first paragraph-like block.
            start = 0

        out: List[str] = []
        for line in lines[start:]:
            low = line.strip().casefold()
            if low.startswith("kofiwidget") or "kofiwidget2.init" in low:
                continue
            if _TOC_STOP_LINE_RE.match(line):
                break
            # A chapter-like TOC line after synopsis text has started means TOC.
            if out and _is_toc_entry_line(line):
                break
            if out and _SYN_STOP_RE.match(line):
                break
            if _META_LINE_RE.match(line):
                # Skip metadata; don't stop if we haven't started collecting.
                if not out:
                    continue
                # If we already have synopsis text, a metadata line means we
                # wandered into another section.
                break
            # Skip bare link-label / nav lines.
            if low in {
                "raws",
                "raw",
                "raw link",
                "wn",
                "ln",
                "nu",
                "here",
                "novel updates link",
                "novelupdates link",
                "link",
                "character index & melon log",
                "character index and melon log",
                "[ / / / ]",
                "[///]",
                "full pdf/epub",
                "pdf/epub",
            }:
                continue
            # Stop at reading-guide / translator-note style headers.
            if re.match(
                r"^\[?\s*(?:reading guide|translator'?s? notes?|tl notes?|editor'?s? notes?|notes?)\s*\]?$",
                line.strip(),
                re.IGNORECASE,
            ):
                if out:
                    break
                continue
            # Skip standalone short parenthetical notes / separators.
            if re.fullmatch(r"[\(\[][^)\]]{0,120}[\)\]]", line.strip()):
                inner = line.strip()[1:-1].strip().casefold()
                if inner in {"", "/", "//", "/ / /", "wn", "ln"} or len(inner) < 4:
                    continue
                # Skip navigation-like bracketed markers.
                if re.fullmatch(r"[\/\s]+", inner):
                    continue
            # Skip decorative title lines like "꒰  title  ꒱"
            if re.fullmatch(r"[꒰\[\(].{0,200}[꒱\]\)]", line.strip()) and not out:
                continue
            # Skip CJK-only original title line near the top (handled as alt title).
            if (
                not out
                and re.search(r"[\u4e00-\u9fff\uac00-\ud7af\u3040-\u30ff]", line)
                and len(line) < 120
                and not re.search(r"[.!?]", line)
            ):
                continue
            out.append(line)
            if sum(len(x) for x in out) > 4000:
                break

        # Trim leading empties/meta remnants.
        while out and (
            not out[0]
            or _META_LINE_RE.match(out[0])
            or re.fullmatch(r"[\(\[][^)\]]{0,120}[\)\]]", out[0].strip())
        ):
            out.pop(0)
        # Trim trailing junk.
        while out:
            last = out[-1].strip().casefold()
            if last.startswith("kofiwidget") or "kofiwidget2.init" in last:
                out.pop()
                continue
            if last in {"full pdf/epub", "pdf/epub"}:
                out.pop()
                continue
            break

        result = "\n\n".join(out).strip()[:4000]
        return result

    def _extract_cover(self, content: str) -> Optional[str]:
        if not content:
            return None
        soup = self.scraper.make_soup(content)
        for img in soup.find_all("img"):
            if _is_banner_img(img):
                continue
            src = str(
                img.get("data-orig-file")
                or img.get("data-src")
                or img.get("data-lazy-src")
                or img.get("src")
                or ""
            )
            url = _img_url(src)
            if url:
                return url
        return None

    def _extract_author(self, content: str) -> Optional[str]:
        if not content:
            return None
        for line in _lines(content):
            m = re.match(r"^author\s*[:：]\s*(.+)$", line, re.IGNORECASE)
            if not m:
                continue
            author = squash_html_text(m.group(1))
            author = re.sub(r"^by\s+", "", author, flags=re.IGNORECASE).strip()
            if not author:
                continue
            if author.casefold() in {"n/a", "unknown", "-", "?", "none", "null"}:
                continue
            # Don't accept absurdly long "author" values.
            if len(author) > 120:
                continue
            return author
        return None

    def _extract_alternative_titles(self, content: str, *, novel_title: str = "") -> List[str]:
        if not content:
            return []
        novel_norm = _norm(novel_title) if novel_title else ""
        out: List[str] = []
        seen: Set[str] = set()

        def _add(value: str) -> None:
            val = squash_html_text(value).strip(" \t-–—:;|/[]()")
            if not val or val.casefold() in {
                "n/a",
                "unknown",
                "-",
                "?",
                "none",
                "null",
            }:
                return
            norm = _norm(val)
            if not norm or (novel_norm and norm == novel_norm):
                return
            if norm in seen:
                return
            seen.add(norm)
            out.append(val)

        lines = _lines(content)
        # Explicit "Alternative names:" style lines.
        for line in lines:
            m = _ALT_TITLE_RE.match(line)
            if not m:
                continue
            raw = squash_html_text(m.group(1))
            for part in re.split(r"\s*[;|]\s*|\s+/\s+", raw):
                _add(part)

        # Original-language title line near top (CJK line before author/synopsis).
        for line in lines[:20]:
            if _META_LINE_RE.match(line) or _SYN_START_RE.match(line):
                break
            # Skip decorative title line.
            if re.fullmatch(r"[꒰\[\(].{0,200}[꒱\]\)]", line.strip()):
                continue
            # A short CJK-heavy line is likely the original title.
            if (
                re.search(r"[\u4e00-\u9fff\uac00-\ud7af\u3040-\u30ff]", line)
                and len(line) <= 120
                and not re.search(r"[.!?]{2,}", line)
                and not re.search(r"\b(?:synopsis|author|chapter)\b", line, re.IGNORECASE)
            ):
                _add(line)
                continue
            # Also catch "Original Title:" inline without standard label.
        return out

    def _extract_tags(self, content: str) -> List[str]:
        if not content:
            return []
        tags: List[str] = []
        seen: Set[str] = set()
        lines = _lines(content)
        for i, line in enumerate(lines):
            m = re.match(r"^(?:tags?|genres?)\s*[:：]\s*(.+)$", line, re.IGNORECASE)
            value = ""
            if m:
                value = squash_html_text(m.group(1))
            elif re.match(r"^(?:tags?|genres?)\s*[:：]?$", line, re.IGNORECASE) and i + 1 < len(
                lines
            ):
                # Value on next line.
                nxt = lines[i + 1].strip()
                if nxt and not _META_LINE_RE.match(nxt) and not _SYN_START_RE.match(nxt):
                    value = squash_html_text(nxt)
            if not value:
                continue
            for part in re.split(r"\s*[,/|;]\s*", value):
                tag = squash_html_text(part).strip(" -–—")
                if not tag:
                    continue
                if len(tag) > 50:
                    continue
                norm = tag.casefold()
                if norm in {"n/a", "none", "null", "unknown"}:
                    continue
                if norm in seen:
                    continue
                seen.add(norm)
                tags.append(tag)
        return tags

    def _status_from_page(self, index_page: Optional[Dict[str, Any]]) -> NovelStatus:
        if not index_page:
            return NovelStatus.unknown
        slug = str(index_page.get("slug") or "").lower()
        status_map = self._build_status_map()
        mapped = status_map.get(slug)
        if mapped is not None:
            return mapped
        # Also try unquoted slug.
        mapped = status_map.get(unquote(slug).lower())
        if mapped is not None:
            return mapped
        return NovelStatus.unknown

    # -- catalog --------------------------------------------------------- #

    def _build_catalog(self) -> List[Dict[str, Any]]:
        cats = self._fetch_categories()
        posts = self._fetch_all_posts()
        self._fetch_pages()
        # Build a quick page lookup for MTL checks.
        page_by_cat: Dict[str, Dict[str, Any]] = {}
        for cat in cats:
            if not self._is_novel_category(cat):
                continue
            matched = self._match_index_page(cat)
            if matched:
                page_by_cat[str(cat.get("slug") or "").lower()] = matched

        novels: List[Dict[str, Any]] = []
        for cat in cats:
            if not self._is_novel_category(cat):
                continue
            cat_slug = str(cat.get("slug") or "").lower()
            chapters = self._chapter_posts_for_category(cat_slug, posts)
            if not chapters:
                continue
            index_page = page_by_cat.get(cat_slug)
            title = self._pick_novel_title(str(cat.get("name") or ""), index_page)
            has_mtl = self._is_mtl_novel(chapters, index_page)
            novels.append(
                {
                    "title": title,
                    "slug": cat_slug,
                    "url": f"{self._home()}category/{cat_slug}/",
                    "chapters": len(chapters),
                    "has_mtl": has_mtl,
                }
            )

        novels.sort(key=lambda r: str(r["title"]).casefold())
        if len(novels) < _MIN_CATALOG:
            raise LNException(f"Only {len(novels)} novels on {self._home()}")
        return novels

    def _catalog(self) -> List[Dict[str, Any]]:
        return self._build_catalog()

    def _catalog_results(self) -> List[SearchResult]:
        out: List[SearchResult] = []
        for r in self._catalog():
            if r.get("has_mtl"):
                continue
            out.append(
                SearchResult(
                    title=str(r["title"]),
                    url=str(r["url"]),
                    info=f"{int(r.get('chapters') or 0)} chapters",
                )
            )
        return out

    def search(self, query: str) -> List[SearchResult]:
        terms = [t for t in query.casefold().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog_results() if all(t in r.title.casefold() for t in terms)][
            :50
        ]

    # -- novel ----------------------------------------------------------- #

    def _resolve_category_slug(self, url: str) -> str:
        path = unquote(urlparse(url or "").path).strip("/")
        # /category/<slug>/...
        m = re.match(r"^category/([^/]+)", path, re.IGNORECASE)
        if m:
            return m.group(1).lower()

        # /YYYY/MM/DD/<post-slug>/ -> find which novel category it belongs to.
        m = re.match(r"^\d{4}/\d{2}/\d{2}/([^/]+)", path)
        if m:
            post_slug = m.group(1).lower()
            return self._category_slug_for_post_slug(post_slug)

        # Fallback: maybe the slug is a category slug.
        slug = path.rsplit("/", 1)[-1].lower() if path else ""
        if slug:
            cat = self._category_by_slug(slug)
            if cat and self._is_novel_category(cat):
                return slug
        raise LNException(f"No novel category in URL: {url}")

    def _category_slug_for_post_slug(self, post_slug: str) -> str:
        # Try to fetch the post directly and read its categories.
        data = self._get_json_api(
            f"/posts/slug:{quote(post_slug, safe='')}?fields=ID,title,URL,slug,categories,type"
        )
        if isinstance(data, dict) and data.get("ID"):
            novel_cats = {
                str(c.get("slug") or "").lower()
                for c in self._fetch_categories()
                if self._is_novel_category(c)
            }
            for s in _cat_slugs(data):
                if s in novel_cats:
                    return s
        # Fallback: scan cached/all posts if available.
        posts = self._fetch_all_posts()
        novel_cats = {
            str(c.get("slug") or "").lower()
            for c in self._fetch_categories()
            if self._is_novel_category(c)
        }
        for post in posts:
            if str(post.get("slug") or "").lower() != post_slug.lower():
                continue
            for s in _cat_slugs(post):
                if s in novel_cats:
                    return s
            break
        raise LNException(f"No novel category for post: {post_slug}")

    def read_novel(self, novel: Novel) -> None:
        cat_slug = self._resolve_category_slug(novel.url)
        cat = self._category_by_slug(cat_slug)
        if not cat or not self._is_novel_category(cat):
            raise LNException(f"No novel category for {novel.url}")

        posts = self._fetch_posts_for_category(cat_slug)
        chapters = [p for p in posts if self._is_real_chapter(p)]
        chapters.sort(key=lambda p: (str(p.get("date") or ""), int(p.get("ID") or 0)))

        if not chapters:
            raise LNException(f"No readable chapter posts for {novel.url}")

        index_page = self._match_index_page(cat)
        novel_title = self._pick_novel_title(str(cat.get("name") or ""), index_page)
        novel.title = novel_title

        index_content = str((index_page or {}).get("content") or "")
        synopsis = self._extract_synopsis(index_content)
        if synopsis:
            novel.synopsis = synopsis

        cover = self._extract_cover(index_content)
        if cover:
            novel.cover_url = cover

        author = self._extract_author(index_content)
        if author:
            novel.author = author

        alternative_titles = self._extract_alternative_titles(
            index_content, novel_title=novel_title
        )
        if alternative_titles:
            novel.alternative_titles = alternative_titles

        tags = self._extract_tags(index_content)
        if tags:
            novel.tags = tags

        novel.is_mtl = self._is_mtl_novel(chapters, index_page)
        status = self._status_from_page(index_page)
        novel.status = status.value

        # Cache bodies for download.
        for post in chapters:
            url = str(post.get("URL") or "").strip()
            if url:
                self._bodies[_normalize_post_url(url)] = str(post.get("content") or "")

        # Build chapter list (dedupe by normalized URL).
        seen_urls: Set[str] = set()
        novel.add_volume(id=1, title="Chapters")
        for post in chapters:
            raw_url = str(post.get("URL") or "").strip()
            if not raw_url:
                continue
            norm_url = _normalize_post_url(raw_url)
            if norm_url in seen_urls:
                continue
            seen_urls.add(norm_url)

            post_title = _title_of(post)
            chapter_title = _strip_prefix(post_title, novel_title)
            # Keep original if stripping produced nothing useful.
            if not chapter_title:
                chapter_title = post_title

            novel.add_chapter(
                volume=1,
                url=norm_url,
                title=chapter_title,
            )

        if not novel.chapters:
            raise LNException(f"No chapters found for {novel.url}")

    # -- chapter body ---------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        url = _normalize_post_url(str(chapter.url or ""))
        body = self._bodies.get(url)
        if body is None:
            slug = _url_path_slug(url)
            if not slug:
                raise LNException(f"Cannot resolve chapter slug: {url}")
            data = self._get_json_api(
                f"/posts/slug:{quote(slug, safe='')}?fields=ID,title,URL,content,slug,type,password"
            )
            if not isinstance(data, dict) or not data.get("ID"):
                raise LNException(f"Chapter post not found: {url}")
            if _is_password(data):
                raise LNException(f"Chapter is password-protected: {url}")
            body = str(data.get("content") or "")
            self._bodies[url] = body

        if _is_locked_body(body):
            raise LNException(f"Chapter is locked: {url}")
        if not body.strip():
            raise LNException(f"Empty chapter body: {url}")

        soup = self.scraper.make_soup(body)
        root = soup.body or soup
        # Remove WP chrome / share / embed junk.
        for junk in root.select(
            ".sharedaddy, .jp-relatedposts, .wpcnt, #jp-post-flair, "
            ".wp-block-buttons, .wp-block-jetpack-subscriptions, "
            ".wp-block-navigation, nav, script, style, iframe, form"
        ):
            junk.decompose()
        # Remove simple nav labels (TOC / prev-next) that are not story content.
        for el in list(root.find_all(["p", "div", "span", "h2", "h3", "h4"])):
            t = squash_html_text(el.get_text(" ", strip=True)).casefold()
            if not t:
                continue
            if t in {"table of contents", "toc", "previous chapter", "next chapter"}:
                el.decompose()
                continue
            if re.fullmatch(
                r"(?:[<«]+\s*)?(?:previous|prev|next)(?:\s*(?:chapter)?)?"
                r"(?:\s*[|/]\s*(?:previous|prev|next)(?:\s*(?:chapter)?)?)*"
                r"(?:\s*[>»]+)?",
                t,
                re.IGNORECASE,
            ):
                el.decompose()
                continue
            # Repeated translator credit/promo lines (not story content).
            if re.match(
                r"^(?:this chapter is brought to you by\b.*|"
                r"as translator,? proofreader and editor!?|"
                r"translated by\b.*|edited by\b.*|proofread by\b.*)$",
                t,
                re.IGNORECASE,
            ):
                el.decompose()
                continue
            # Repeated anti-piracy/watermark lines.
            if (
                "do not share this anywhere" in t
                or "this translation has been stolen" in t
                or "pls only read there" in t
                or "please only read" in t
                and "mioscorner" in t
            ):
                el.decompose()
        chapter.body = str(self.cleaner.extract_contents(root))
