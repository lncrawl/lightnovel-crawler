"""RPGNovels (rpgnoob.wordpress.com / rpgnovels.com) — a WordPress.com blog of
human fan translations (English) of Japanese web/light novels, read through the
public WordPress.com API (``public-api.wordpress.com/rest/v1.1/sites/<host>/``).

The blog maps the custom domain ``rpgnovels.com`` to the same WordPress.com
site; the API is addressed via ``rpgnoob.wordpress.com`` and chapter pages are
served on either host.

Novels are WordPress *pages* that act as table-of-contents/index pages and link
to the chapter *pages* (also WP pages, not dated posts). Only same-site chapter
page links are kept. A ``(Locked)`` TOC label is not trusted by itself; actual
password-gated/locked bodies are detected at download time and skipped. The site
has no search API, so the catalog is built from the pages API on demand for
search.

Chapters hosted off-site (not on this blog) are never fetched.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, Iterable
from urllib.parse import unquote, urlencode, urlparse

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
    Volume,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)


def squash_html_text(text: str | None) -> str:
    """Decode HTML entities, then collapse every whitespace run to one space."""
    return " ".join(unescape(text or "").split())


_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def wp_photon_url(url: str) -> str:
    """WordPress.com uploads may 403 on the blog host; Photon serves the same file."""
    clean = unescape(url or "").split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


_HOST = "rpgnoob.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_SITE_HOSTS = {_HOST, "www." + _HOST, "rpgnovels.com", "www.rpgnovels.com"}

_PAGE_META_FIELDS = "ID,title,URL,slug,parent,type"
_PAGE_FULL_FIELDS = "ID,title,URL,slug,content,parent,type,password"
_POST_FIELDS = "ID,title,URL,slug,content,type"

_MAX_PAGES = 15
_MIN_CATALOG = 3

# Obvious non-novel/meta pages (site-level, not novel names).
_NON_NOVEL_SLUG_RE = re.compile(
    r"^(?:about|contact|projects?|active-projects(?:-\d+)?|completed-projects"
    r"|support(?:-the-translator)?|will-work-for-food|donat(?:e|ions)?"
    r"|home|blog|list-of-revisions)$",
    re.IGNORECASE,
)
_NON_NOVEL_TITLE_RE = re.compile(
    r"^(?:about|contact|projects?|active\s+projects?|completed\s+projects?"
    r"|support\b.*|donations?|home|list\s+of\s+revisions)\s*$",
    re.IGNORECASE,
)

# A page whose title/slug clearly marks it as a chapter/content leaf, not a TOC.
_CHAPTER_TITLE_RE = re.compile(
    r"^(?:chapter|prologue|epilogue|interlude|side\s*story|extra\s*story"
    r"|afterword|foreword|appendix|glossary|volume\s+\d+\s+(?:chapter|prologue|epilogue|interlude))\b",
    re.IGNORECASE,
)
_CHAPTER_SLUG_RE = re.compile(
    r"(?:^|[_-])(?:vol\d+|ch\d+|chapter[-_]?\d+|prologue|epilogue|interlude"
    r"|afterword)(?:[_-]|$)",
    re.IGNORECASE,
)

# A page that is an illustration/setting/meta extra rather than a TOC.
_EXTRA_PAGE_RE = re.compile(
    r"\b(?:illustrations?|character\s+(?:pictures?|arts?|list|profiles?)"
    r"|characters?\s+that\s+appeared\b"
    r"|light\s+novel\s+illustrations?"
    r"|story\s+setup|novel\s+settings?|list\s+of\s+revisions)\b",
    re.IGNORECASE,
)

# Category URL: /category/<slug>/
_CATEGORY_URL_RE = re.compile(r"/category/([^/]+)/?$", re.IGNORECASE)

# TOC/link text markers.
_NON_STORY_RE = re.compile(
    r"\b(?:illustrations?|character\s+pictures?|character\s+arts?|artworks?"
    r"|light\s+novel\s+illustrations?)\b",
    re.IGNORECASE,
)
_VOLUME_LABEL_RE = re.compile(r"^(?:volume|arc|book|season|part)\s+\S+", re.IGNORECASE)
_BARE_CHAPTER_SECTION_RE = re.compile(r"^(?:chapter|volume)\s+\d+\s*$", re.IGNORECASE)

# Metadata extraction.
_BY_RE = re.compile(r"\b[Bb]y\s+([A-Z][\w'.-]*(?:\s+[A-Z][\w'.-]*){0,4})\s*\)?\s*$")
_AUTHOR_LINE_RE = re.compile(r"^(?:Raw\s+)?Author\s*[:：]\s*(.+)$", re.IGNORECASE)
_ALT_LINE_RE = re.compile(
    r"^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?)\s*[:：]?\s*$",
    re.IGNORECASE,
)
_ALT_VALUE_RE = re.compile(
    r"^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?)\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)
_STATUS_WIP_RE = re.compile(
    r"\b(?:w\.?\s*i\.?\s*p\.?|work\s+in\s+progress|ongoing)\b", re.IGNORECASE
)
_STATUS_COMPLETE_RE = re.compile(r"\b(?:completed?|finished)\b", re.IGNORECASE)
_STATUS_DROPPED_RE = re.compile(r"\b(?:dropped|cancelled|canceled|abandoned)\b", re.IGNORECASE)
_STATUS_HIATUS_RE = re.compile(r"\b(?:hiatus|on\s+hold)\b", re.IGNORECASE)

_SYN_START_RE = re.compile(
    r"^(?:synopsis|description|summary)\s*[:：]?\s*(.*)$",
    re.IGNORECASE,
)
_SYN_MAX = 4000
_SYN_STOP_RE = re.compile(
    r"^(?:chapter\s+list|table\s+of\s+contents|author['’\u02bc]?s?\s+box"
    r"|available\s+in\s+other\s+languages?"
    r"|chapters?\b|volume\s+\d+\b|read\s+online\b|links?\b|raw(?:\s+link)?\b)\s*[:：]?$",
    re.IGNORECASE,
)
_CHAPTER_ENTRY_RE = re.compile(
    r"^(?:chapter|episode|ch)\.?\s*\d+(?:\.\d+)?(?:\s*[:.)\(\-–—].*)?\s*$",
    re.IGNORECASE,
)
_TOC_STOP_LINE_RE = re.compile(
    r"^(?:chapter\s+list|table\s+of\s+contents|toc)\s*[:：]?$",
    re.IGNORECASE,
)

_COVER_BAD_RE = re.compile(
    r"logo|icon|avatar|gravatar|blavatar|placeholder|site-icon|"
    r"patreon|discord|paypal|button|kofi|ko-fi|buymeacoffee|buy-me-a-coffee"
    r"|donat(?:e|ion)|support-button|become-a-patron",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(r"-(\d{2,4})x(\d{2,4})(\.[a-z0-9]+)$", re.IGNORECASE)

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

# Content we never want in chapter bodies.
_BODY_JUNK_SELECTORS = [
    ".sharedaddy",
    ".sd-sharing-enabled",
    ".sd-like",
    ".jp-relatedposts",
    ".wpcnt",
    "#jp-post-flair",
    ".post-navigation",
    ".nav-links",
    ".wp-block-buttons",
    ".wp-block-post-navigation-link",
    ".comment-respond",
    "#comments",
    ".comments-area",
    ".entry-meta",
    ".entry-footer",
    ".site-footer",
    "#jp-relatedposts",
]


def _norm(text: str) -> str:
    text = squash_html_text(text).casefold()
    text = text.replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")
    text = re.sub(r"[‐‑‒–—―\-]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _slug(text: str) -> str:
    return unquote(urlparse(text or "").path).rstrip("/").rsplit("/", 1)[-1]


def _collision_base(slug: str) -> str | None:
    """Return the base slug without a trailing WordPress numeric collision suffix."""
    m = re.match(r"^(?P<base>.+)-(?P<n>\d{1,2})$", (slug or "").strip().lower())
    if not m:
        return None
    base = m.group("base")
    return base or None


def _resolve_known_slug(slug: str, known_slugs: set[str]) -> str | None:
    """Resolve *slug* to a known page slug (handles WP ``-2``/``-3`` suffixes)."""
    s = (slug or "").strip().lower()
    if not s:
        return None
    if s in known_slugs:
        return s
    base = _collision_base(s)
    if base and base in known_slugs:
        return base
    return None


def _is_same_site(url: str) -> bool:
    try:
        host = (urlparse(url or "").hostname or "").lower()
    except ValueError:
        return False
    return host in _SITE_HOSTS


def _normalize_page_url(url: str) -> str:
    """Normalize a same-site page URL to a canonical https URL."""
    p = urlparse(url or "")
    path = unquote(p.path or "/")
    path = re.sub(r"/+", "/", path)
    if not path.endswith("/"):
        path += "/"
    # Canonicalize to rpgnovels.com (the site's custom domain) for consistency.
    return f"https://rpgnovels.com{path}"


def _page_key(url: str) -> str:
    """Case-insensitive, percent-decoded key for deduping same-site page URLs."""
    try:
        p = urlparse(url or "")
    except ValueError:
        return (url or "").strip().casefold()
    path = unquote(p.path or "/")
    path = re.sub(r"/+", "/", path).rstrip("/").lower()
    return path or "/"


def _img_url(src: str) -> str | None:
    clean = unescape((src or "").strip()).split("?")[0]
    if not clean:
        return None
    if _COVER_BAD_RE.search(clean):
        return None
    sm = _SIZE_RE.search(clean)
    if sm:
        w, h = int(sm.group(1)), int(sm.group(2))
        if w <= 200 and h <= 200:
            return None
    if re.search(r"\.(?:jpe?g|png|webp|gif)$", clean, re.IGNORECASE):
        return wp_photon_url(clean)
    return None


def _is_password(page: dict[str, Any]) -> bool:
    content = str(page.get("content") or "")
    return bool(page.get("password")) or "post-password-form" in content.lower()


def _is_locked_body(html: str) -> bool:
    """True when the page body is a real lock gate, not story text."""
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
    return len(text) < 300 and bool(_SHORT_LOCK_RE.search(text))


def _lines_from_html(html: str) -> list[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|h\d|li|div|figure|figcaption|ul|ol|tr|blockquote)>",
        "\n",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<[^>]+>", " ", text)
    out: list[str] = []
    for raw in unescape(text).split("\n"):
        line = " ".join(raw.split())
        if line:
            out.append(line)
    return out


def _status_from_text(*parts: str) -> NovelStatus | None:
    text = " ".join(p for p in parts if p)
    if not text:
        return None
    if _STATUS_DROPPED_RE.search(text):
        return NovelStatus.cancelled
    if _STATUS_HIATUS_RE.search(text):
        return NovelStatus.hiatus
    if _STATUS_COMPLETE_RE.search(text):
        return NovelStatus.completed
    if _STATUS_WIP_RE.search(text):
        return NovelStatus.ongoing
    return None


def _is_meta_line(text: str) -> bool:
    return bool(
        re.match(
            r"^(?:Raw\s+)?Author\s*[:：]|^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?)\s*[:：]?"
            r"|^Available\s+in\s+Other\s+Languages?\s*[:：]?$|^Characters?\s*[:：]"
            r"|^Status\s*[:：]|^Genre\s*[:：]|^Tags?\s*[:：]|^Source\s*[:：]"
            r"|^Translator\s*[:：]|^Raws?\s*[:：]|^Novelupdates?\s*[:：]"
            r"|^NU\s*(?:Link)?\s*[:：]|^Original\s+Title\s*[:：]|^Name\s*[:：]"
            r"|^Illustrators?\s*[:：]|^Artists?\s*[:：]|^Cover\s+Artists?\s*[:：]"
            r"|^Original\s+Publisher\s*[:：]|^English\s+Publisher\s*[:：]",
            text,
            re.IGNORECASE,
        )
    )


def _is_boilerplate_line(text: str) -> bool:
    low = text.casefold().strip()
    if not low:
        return True
    low_norm = low.replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")
    if low_norm.startswith(("author's box", "authors box")):
        return True
    if low_norm.startswith("editor") and len(text) < 40:
        return True
    if low_norm in {"editors", "editor", "translator", "translators"}:
        return True
    if low_norm.startswith(("( website )", "( patreon )", "( discord )")):
        return True
    if low_norm.startswith("patreon") and len(text) < 120:
        return True
    if "posted an hour early" in low or "join my discord" in low:
        return True
    if "consider supporting" in low_norm and len(text) < 300:
        return True
    if low_norm.startswith(("leave a reply", "cancel reply")):
        return True
    if low_norm.startswith("turn on javascript to leave a comment"):
        return True
    return bool(low_norm.startswith("click icon"))


def _looks_like_leading_title_noise(
    text: str, novel_title: str = "", alt_titles: list[str] | None = None
) -> bool:
    t = squash_html_text(text)
    if not t:
        return True
    n = _norm(t)
    nt = _norm(novel_title)
    if nt and n:
        if n == nt:
            return True
        if len(nt) >= 8 and (nt in n or n in nt):
            return True
    for alt in alt_titles or []:
        na = _norm(alt)
        if not na:
            continue
        if n == na or (len(na) >= 8 and (na in n or n in na)):
            return True
    non_space = len(re.findall(r"\S", t))
    if non_space:
        latin = len(re.findall(r"[A-Za-z]", t))
        # Mostly non-latin (CJK/JP/KR original title line).
        if latin / max(non_space, 1) < 0.35:
            return True
    # Parenthesized original/romanized title.
    if re.match(r"^[\(（\[【].+[\)）\]】]$", t) and len(t) < 220:
        return True
    # Romanized/marketing title line: short, title-like separator, no sentence end.
    return (
        len(t) <= 140
        and bool(re.search(r"[~～]", t))
        and not re.search(r"[.!?。]\s*$", t)
        and len(t.split()) <= 20
    )


def _looks_like_possible_title_line(text: str) -> bool:
    """A short leading line that may be a romanized/alt title (no sentence punctuation)."""
    t = squash_html_text(text)
    if not t or len(t) > 140:
        return False
    return not re.search(r"[.!?。](?:\s|$)", t)


def _looks_like_meta_continuation(text: str) -> bool:
    """A short bare name/credit fragment following a skipped meta line."""
    t = squash_html_text(text)
    if not t or len(t) > 40:
        return False
    if re.search(r"[.!?。:：]", t):
        return False
    if _CHAPTER_ENTRY_RE.match(t) or _VOLUME_LABEL_RE.match(t):
        return False
    words = t.split()
    if not words or len(words) > 4:
        return False
    if len(words) == 1:
        return len(t) <= 25
    return all(w[:1].isupper() for w in words if w)


def _extract_synopsis(
    soup: Any, novel_title: str = "", alt_titles: list[str] | None = None
) -> str | None:
    blocks: list[tuple[str, str]] = []  # (kind, text)
    for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li"]):
        text = squash_html_text(el.get_text(" ", strip=True))
        if not text:
            continue
        has_same_site_link = False
        has_any_link = False
        for a in el.find_all("a", href=True):
            has_any_link = True
            href = str(a.get("href") or "")
            if _is_same_site(href):
                has_same_site_link = True
                break
        if has_same_site_link:
            kind = "site_link"
        elif has_any_link:
            kind = "linked"
        else:
            kind = str(el.name)
        blocks.append((kind, text))

    start_idx: int | None = None
    first_line: str | None = None
    for i, (kind, text) in enumerate(blocks):
        if kind == "site_link":
            continue
        m = re.search(r"(?:synopsis|description|summary)\s*[:：]\s*", text, re.IGNORECASE)
        if m:
            rest = squash_html_text(text[m.end() :])
            start_idx = i
            first_line = rest
            break
        if re.match(r"^(?:synopsis|description|summary)\s*[:：]?\s*$", text, re.IGNORECASE):
            start_idx = i
            first_line = ""
            break

    collecting = start_idx is not None
    out: list[str] = []
    if collecting and first_line and not _is_meta_line(first_line):
        out.append(first_line)

    if collecting and start_idx is not None:
        for kind, text in blocks[start_idx + 1 :]:
            if kind == "site_link":
                break
            if kind == "linked" and _CHAPTER_ENTRY_RE.match(text):
                break
            if _SYN_STOP_RE.match(text) or _TOC_STOP_LINE_RE.match(text):
                break
            if _CHAPTER_ENTRY_RE.match(text):
                break
            if _is_meta_line(text):
                if out:
                    break
                continue
            if _is_boilerplate_line(text):
                continue
            out.append(text)
            if sum(len(x) for x in out) >= _SYN_MAX:
                break
    else:
        # No explicit synopsis heading: collect leading descriptive lines
        # before the first chapter/TOC link block.
        candidates: list[str] = []
        prev_meta = False
        for kind, text in blocks:
            if kind == "site_link":
                break
            if _SYN_STOP_RE.match(text) or _TOC_STOP_LINE_RE.match(text):
                break
            if _CHAPTER_ENTRY_RE.match(text):
                break
            if _is_meta_line(text):
                prev_meta = True
                continue
            if _is_boilerplate_line(text):
                prev_meta = False
                continue
            if (
                prev_meta
                and _looks_like_meta_continuation(text)
                and (
                    not candidates
                    or all(
                        _looks_like_leading_title_noise(c, novel_title, alt_titles)
                        or _looks_like_possible_title_line(c)
                        for c in candidates
                    )
                )
            ):
                continue
            if not candidates and _looks_like_leading_title_noise(text, novel_title, alt_titles):
                prev_meta = False
                continue
            prev_meta = False
            if len(text) < 25 and not candidates:
                continue
            candidates.append(text)
            if sum(len(x) for x in candidates) >= _SYN_MAX:
                break

        # Strip leading title/alt-title noise.
        changed = True
        while candidates and changed:
            changed = False
            if _looks_like_leading_title_noise(candidates[0], novel_title, alt_titles):
                candidates.pop(0)
                changed = True
                continue
            # Romanized/unmatched title line followed by another title-noise line.
            if (
                len(candidates) > 1
                and _looks_like_possible_title_line(candidates[0])
                and _looks_like_leading_title_noise(candidates[1], novel_title, alt_titles)
            ):
                candidates.pop(0)
                changed = True
                continue
        out.extend(candidates)

    if not out:
        return None
    result = " ".join(out)
    result = re.sub(
        r"\s*(?:table\s+of\s+contents|chapter\s+list)\s*$",
        "",
        result,
        flags=re.IGNORECASE,
    ).strip()
    if len(result) < 20:
        return None
    return result[:_SYN_MAX]


class RPGNovels(CrawlerTemplate):
    base_url = [
        "https://rpgnovels.com/",
        "https://rpgnoob.wordpress.com/",
    ]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._pages_meta_cache: list[dict[str, Any]] | None = None
        self._page_by_slug: dict[str, dict[str, Any]] | None = None
        self._page_content_cache: dict[int, dict[str, Any]] = {}
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._status_by_page_id: dict[int, NovelStatus] | None = None

    # -- API ------------------------------------------------------------- #

    def _api_get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = _API + path
        if params:
            url = f"{url}?{urlencode(params)}"
        return self.scraper.get_json(url) or {}

    def _fetch_all_pages_meta(self) -> list[dict[str, Any]]:
        if self._pages_meta_cache is not None:
            return self._pages_meta_cache
        pages: list[dict[str, Any]] = []
        for offset in range(0, _MAX_PAGES * 100, 100):
            data = self._api_get(
                "/posts/",
                {
                    "type": "page",
                    "number": 100,
                    "offset": offset,
                    "order": "ASC",
                    "orderby": "ID",
                    "fields": _PAGE_META_FIELDS,
                },
            )
            batch = [p for p in (data.get("posts") or []) if isinstance(p, dict) and p.get("URL")]
            if not batch and offset == 0:
                raise LNException(f"No pages on {_HOST}")
            pages.extend(batch)
            found = int(data.get("found") or 0)
            if not batch or len(pages) >= found or len(batch) < 100:
                break
        else:
            raise LNException(f"More than {_MAX_PAGES * 100} pages on {_HOST}")
        if not pages:
            raise LNException(f"No pages on {_HOST}")
        self._pages_meta_cache = pages
        return pages

    def _known_pages_by_slug(self) -> dict[str, dict[str, Any]]:
        if self._page_by_slug is not None:
            return self._page_by_slug
        out: dict[str, dict[str, Any]] = {}
        for page in self._fetch_all_pages_meta():
            slug = str(page.get("slug") or "").strip().lower()
            if slug and slug not in out:
                out[slug] = page
        self._page_by_slug = out
        return out

    def _fetch_page_by_id(self, page_id: int) -> dict[str, Any]:
        cached = self._page_content_cache.get(page_id)
        if cached is not None:
            return cached
        data = self._api_get(
            f"/posts/{int(page_id)}",
            {"type": "page", "fields": _PAGE_FULL_FIELDS},
        )
        if not isinstance(data, dict) or not data.get("ID"):
            raise LNException(f"Page not found: {page_id}")
        self._page_content_cache[int(data["ID"])] = data
        return data

    def _fetch_page_by_slug(self, slug: str) -> dict[str, Any]:
        slug = (slug or "").strip().lower()
        if not slug:
            raise LNException("Empty page slug")
        known = self._known_pages_by_slug().get(slug)
        if known and known.get("ID"):
            return self._fetch_page_by_id(int(known["ID"]))
        data = self._api_get(
            f"/posts/slug:{slug}",
            {"type": "page", "fields": _PAGE_FULL_FIELDS},
        )
        if not isinstance(data, dict) or not data.get("ID"):
            raise LNException(f"Page not found: {slug}")
        self._page_content_cache[int(data["ID"])] = data
        return data

    def _fetch_category_posts_meta(
        self, category_slug: str, *, number: int = 10
    ) -> list[dict[str, Any]]:
        data = self._api_get(
            "/posts/",
            {
                "category": category_slug,
                "number": max(1, min(number, 100)),
                "page": 1,
                "order": "ASC",
                "fields": _POST_FIELDS,
            },
        )
        posts = data.get("posts") or []
        return [p for p in posts if isinstance(p, dict)]

    def _fetch_category_name(self, category_slug: str) -> str:
        data = self._api_get(
            "/categories/slug:" + category_slug,
            {"fields": "ID,name,slug"},
        )
        if isinstance(data, dict):
            name = squash_html_text(str(data.get("name") or ""))
            if name:
                return name
        return ""

    # -- TOC / page classification -------------------------------------- #

    @staticmethod
    def _is_meta_page(meta: dict[str, Any]) -> bool:
        slug = str(meta.get("slug") or "").strip().lower()
        title = squash_html_text(str(meta.get("title") or ""))
        if not slug or not title:
            return True
        if _NON_NOVEL_SLUG_RE.match(slug):
            return True
        if _NON_NOVEL_TITLE_RE.match(title):
            return True
        return bool(_EXTRA_PAGE_RE.search(title) or _EXTRA_PAGE_RE.search(slug))

    @staticmethod
    def _is_chapter_like_meta(meta: dict[str, Any]) -> bool:
        slug = str(meta.get("slug") or "").strip().lower()
        title = squash_html_text(str(meta.get("title") or ""))
        if _CHAPTER_SLUG_RE.search(slug):
            return True
        return bool(_CHAPTER_TITLE_RE.match(title))

    def _is_toc_candidate(self, meta: dict[str, Any]) -> bool:
        if self._is_meta_page(meta):
            return False
        return not self._is_chapter_like_meta(meta)

    def _extract_chapter_links_from_html(
        self,
        html: str,
        known_slugs: set[str],
        *,
        self_page_slug: str = "",
    ) -> list[tuple[str, str, str | None, str]]:
        """Return (url, label, volume_label, slug) in TOC order."""
        soup = self.scraper.make_soup(html or "")
        # Remove comment/embed blocks so quoted links are not picked up.
        for selector in (
            "#respond",
            ".comment-respond",
            "#comments",
            ".comments-area",
            ".wp-block-comments",
            ".wp-block-comment-template",
            "[class*='wp-block-comment']",
            "iframe",
        ):
            for el in soup.select(selector):
                el.decompose()

        known_pages: dict[str, dict[str, Any]] = {}
        if known_slugs:
            try:
                known_pages = self._known_pages_by_slug()
            except LNException:
                known_pages = {}
        seen: set[str] = set()
        items: list[tuple[str, str, str | None, str]] = []
        current_volume: str | None = None

        for el in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "div"]):
            a_tags = el.find_all("a", href=True)
            text = squash_html_text(el.get_text(" ", strip=True))
            if not a_tags and text:
                if (_VOLUME_LABEL_RE.match(text) or _BARE_CHAPTER_SECTION_RE.match(text)) and len(
                    text
                ) <= 80:
                    current_volume = text
                continue

            # Only harvest links from leaf-ish containers, not generic divs,
            # to avoid double-counting links already yielded by nested p/li.
            if str(el.name) == "div":
                continue

            for a in a_tags:
                href = str(a.get("href") or "").strip()
                if not href or not _is_same_site(href):
                    continue
                # Skip comment/reply/feed links.
                if "#" in href and "comment" in href.lower():
                    continue
                if "/comment-page-" in href.lower() or "replytocom=" in href.lower():
                    continue
                if "/feed/" in href.lower():
                    continue
                slug = _slug(href).lower()
                if not slug or slug == self_page_slug:
                    continue
                if slug not in known_slugs:
                    resolved = _resolve_known_slug(slug, known_slugs)
                    if resolved and resolved != slug:
                        logger.info(
                            "Resolved stale TOC slug %s -> %s (%s)",
                            slug,
                            resolved,
                            href,
                        )
                        slug = resolved
                        href = _normalize_page_url(f"/{slug}/")
                    else:
                        logger.warning("Skipped unknown TOC slug: %s (%s)", slug, href)
                        continue
                # Skip links to meta pages or other TOC/index pages.
                target_meta = known_pages.get(slug)
                if target_meta:
                    if self._is_meta_page(target_meta):
                        continue
                    # A TOC-candidate slug ending with _toc is an index page, not a chapter.
                    if str(slug).endswith("_toc") and self._is_toc_candidate(target_meta):
                        continue
                key = _page_key(href)
                if key in seen:
                    continue
                label = squash_html_text(a.get_text(" ", strip=True))
                if not label:
                    continue
                if _NON_STORY_RE.search(label):
                    continue
                # Skip links that are clearly navigation/meta labels.
                if label.casefold() in {
                    "table of contents",
                    "toc",
                    "home",
                    "about",
                    "contact",
                }:
                    continue
                seen.add(key)
                items.append((_normalize_page_url(href), label, current_volume, slug))
        return items

    def _toc_chapter_links(
        self, page: dict[str, Any], known_slugs: set[str]
    ) -> list[tuple[str, str, str | None, str]]:
        content = str(page.get("content") or "")
        if not content.strip():
            return []
        self_slug = str(page.get("slug") or "").strip().lower()
        return self._extract_chapter_links_from_html(content, known_slugs, self_page_slug=self_slug)

    def _is_toc_page(self, page: dict[str, Any], known_slugs: set[str]) -> bool:
        links = self._toc_chapter_links(page, known_slugs)
        return len(links) >= 5

    # -- metadata extraction --------------------------------------------- #

    @staticmethod
    def _page_title(page: dict[str, Any]) -> str:
        title = squash_html_text(str(page.get("title") or ""))
        title = re.sub(r"\s*\[[^\]]+\]\s*$", "", title).strip()
        return title

    @staticmethod
    def _page_author(page: dict[str, Any], soup: Any) -> str | None:
        # Try explicit "Author:" lines in content.
        for line in _lines_from_html(str(page.get("content") or ""))[:40]:
            m = _AUTHOR_LINE_RE.match(line)
            if m:
                name = squash_html_text(m.group(1))
                # Strip trailing parenthesized romanization only if there is a
                # non-latin name before it? Keep as-is, just clean.
                name = re.sub(r"\s+", " ", name).strip(" -–—:")
                if name and len(name) < 120:
                    return name
        # Fallback: "By <Name>" near the top.
        for line in _lines_from_html(str(page.get("content") or ""))[:20]:
            m = _BY_RE.search(line)
            if m:
                name = squash_html_text(m.group(1))
                if name and len(name) < 80:
                    return name
        return None

    @staticmethod
    def _page_cover(soup: Any) -> str | None:
        for img in soup.find_all("img"):
            src = str(
                img.get("data-src")
                or img.get("data-lazy-src")
                or img.get("data-orig-file")
                or img.get("src")
                or ""
            )
            picked = _img_url(src)
            if picked:
                return picked
        return None

    @staticmethod
    def _page_alt_titles(page: dict[str, Any], novel_title: str) -> list[str]:
        lines = _lines_from_html(str(page.get("content") or ""))
        out: list[str] = []
        seen: set[str] = set()
        norm_title = _norm(novel_title)

        def add(val: str) -> None:
            v = squash_html_text(val).strip(" -–—:|")
            if not v:
                return
            nv = _norm(v)
            if not nv or nv == norm_title or nv in seen:
                return
            # Avoid adding chapter-like lines.
            if _CHAPTER_ENTRY_RE.match(v):
                return
            if len(v) > 200:
                return
            seen.add(nv)
            out.append(v)

        # Explicit "Alternative Titles/Names:" lines.
        for i, line in enumerate(lines[:60]):
            m = _ALT_VALUE_RE.match(line)
            if m:
                rest = m.group(1).strip()
                if rest:
                    for part in re.split(r"\s*[|/;]\s*|\s*,\s*(?=[^\s])", rest):
                        add(part)
                else:
                    # Values may follow on next lines.
                    for nxt in lines[i + 1 : i + 6]:
                        if _is_meta_line(nxt) or _SYN_STOP_RE.match(nxt):
                            break
                        if _CHAPTER_ENTRY_RE.match(nxt):
                            break
                        add(nxt)
                continue
            if _ALT_LINE_RE.match(line):
                for nxt in lines[i + 1 : i + 6]:
                    if _is_meta_line(nxt) or _SYN_STOP_RE.match(nxt):
                        break
                    if _CHAPTER_ENTRY_RE.match(nxt):
                        break
                    add(nxt)

        # Heuristic: early lines that look like original/foreign titles
        # (contain CJK or are in parens) before synopsis/chapters.
        for line in lines[:15]:
            if _CHAPTER_ENTRY_RE.match(line) or _VOLUME_LABEL_RE.match(line):
                break
            if _is_meta_line(line) or _SYN_STOP_RE.match(line):
                continue
            if _is_boilerplate_line(line):
                continue
            nv = _norm(line)
            if not nv or nv == norm_title:
                continue
            # A line that is mostly non-latin (CJK etc.) is likely an original title.
            latin = len(re.findall(r"[A-Za-z]", line))
            non_space = len(re.findall(r"\S", line))
            if non_space and latin / max(non_space, 1) < 0.35:
                add(line)
                continue
            # Parenthesized original title line.
            m = re.match(r"^[\(（](.+)[\)）]$", line)
            if m:
                inner = m.group(1).strip()
                if inner and _norm(inner) != norm_title:
                    add(inner)

        return out[:10]

    # -- status ---------------------------------------------------------- #

    def _build_status_map(self) -> dict[int, NovelStatus]:
        if self._status_by_page_id is not None:
            return self._status_by_page_id
        status_map: dict[int, NovelStatus] = {}
        known = self._known_pages_by_slug()

        for meta in self._fetch_all_pages_meta():
            title = squash_html_text(str(meta.get("title") or ""))
            title_norm = _norm(title)
            status: NovelStatus | None = None
            if title_norm == "completed projects":
                status = NovelStatus.completed
            elif title_norm == "active projects":
                status = NovelStatus.ongoing
            else:
                continue
            page_id = int(meta.get("ID") or 0)
            if not page_id:
                continue
            page = self._fetch_page_by_id(page_id)
            content = str(page.get("content") or "")
            for href in re.findall(r"""href\s*=\s*["']([^"']+)["']""", content, re.IGNORECASE):
                if not _is_same_site(href):
                    continue
                slug = _slug(href).lower()
                target = known.get(slug)
                if target and target.get("ID"):
                    status_map.setdefault(int(target["ID"]), status)

        self._status_by_page_id = status_map
        return status_map

    def _status_for_page(self, page: dict[str, Any], soup: Any) -> NovelStatus:
        # Site-structure signal from Projects pages.
        status_map = self._build_status_map()
        page_id = int(page.get("ID") or 0)
        if page_id and page_id in status_map:
            return status_map[page_id]
        # Fallback: explicit status line in page content.
        for line in _lines_from_html(str(page.get("content") or ""))[:60]:
            if re.match(r"^status\s*[:：]", line, re.IGNORECASE):
                parsed = _status_from_text(line)
                if parsed is not None:
                    return parsed
        return NovelStatus.unknown

    # -- catalog / TOC discovery ---------------------------------------- #

    def _all_known_slugs(self) -> set[str]:
        return set(self._known_pages_by_slug().keys())

    def _discover_toc_pages(self) -> list[dict[str, Any]]:
        """Return full page dicts for all TOC/index pages."""
        known = self._known_pages_by_slug()
        known_slugs = set(known.keys())
        candidates: list[dict[str, Any]] = []
        for meta in self._fetch_all_pages_meta():
            if self._is_toc_candidate(meta):
                candidates.append(meta)

        logger.info(
            "Scanning %d TOC candidate pages out of %d total pages on %s",
            len(candidates),
            len(known),
            self.base_url[0],
        )

        toc_pages: list[dict[str, Any]] = []
        for meta in candidates:
            page_id = int(meta.get("ID") or 0)
            if not page_id:
                continue
            page = self._fetch_page_by_id(page_id)
            if self._is_toc_page(page, known_slugs):
                toc_pages.append(page)
        return toc_pages

    def _catalog_entry_from_page(self, page: dict[str, Any]) -> dict[str, Any] | None:
        known_slugs = self._all_known_slugs()
        links = self._toc_chapter_links(page, known_slugs)
        if len(links) < 5:
            return None
        title = self._page_title(page)
        if not title:
            return None
        status = self._status_for_page(page, self.scraper.make_soup(str(page.get("content") or "")))
        cover = self._page_cover(self.scraper.make_soup(str(page.get("content") or "")))
        return {
            "id": int(page.get("ID") or 0),
            "slug": str(page.get("slug") or ""),
            "title": title,
            "url": str(page.get("URL") or _normalize_page_url(f"/{page.get('slug', '')}/")),
            "status": status.value if status else None,
            "chapters": len(links),
            "cover": cover,
        }

    def _build_catalog(self) -> list[dict[str, Any]]:
        toc_pages = self._discover_toc_pages()
        novels: list[dict[str, Any]] = []
        for page in toc_pages:
            entry = self._catalog_entry_from_page(page)
            if entry:
                novels.append(entry)
        # Deduplicate by page id / slug.
        seen_ids: set[int] = set()
        seen_slugs: set[str] = set()
        deduped: list[dict[str, Any]] = []
        for item in novels:
            pid = int(item.get("id") or 0)
            slug = str(item.get("slug") or "").lower()
            if pid and pid in seen_ids:
                continue
            if slug and slug in seen_slugs:
                continue
            if pid:
                seen_ids.add(pid)
            if slug:
                seen_slugs.add(slug)
            deduped.append(item)
        novels = deduped
        novels.sort(key=lambda r: str(r.get("title") or "").casefold())
        if len(novels) < _MIN_CATALOG:
            raise LNException(f"Only {len(novels)} novels on {self.base_url[0]}")
        return novels

    def _catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _catalog_results(self) -> list[SearchResult]:
        out: list[SearchResult] = []
        for item in self._catalog():
            info = ""
            status_val = item.get("status")
            if isinstance(status_val, str) and status_val:
                try:
                    info = NovelStatus(status_val).value
                except ValueError:
                    info = status_val
            chapters = item.get("chapters")
            if chapters:
                chap_info = f"{chapters} chapters"
                info = f"{info} | {chap_info}" if info else chap_info
            out.append(
                SearchResult(
                    title=str(item.get("title") or ""),
                    url=str(item.get("url") or ""),
                    info=info,
                    cover=item.get("cover") or None,
                )
            )
        return out

    def search(self, query: str) -> Iterable[SearchResult]:
        q = _norm(query)
        if not q:
            return []
        tokens = [t for t in q.split() if t]
        if not tokens:
            return []
        results: list[SearchResult] = []
        for item in self._catalog_results():
            hay = _norm(item.title)
            if all(t in hay for t in tokens):
                results.append(item)
        return results[:50]

    # -- URL resolution -------------------------------------------------- #

    @staticmethod
    def _category_slug_from_url(url: str) -> str | None:
        try:
            path = unquote(urlparse(url or "").path or "")
        except ValueError:
            return None
        m = _CATEGORY_URL_RE.search(path)
        if not m:
            return None
        slug = (m.group(1) or "").strip().lower()
        return slug or None

    def _chapter_slugs_from_category(self, category_slug: str) -> list[str]:
        slugs: list[str] = []
        try:
            posts = self._fetch_category_posts_meta(category_slug, number=20)
        except LNException:
            logger.debug("Failed to fetch category posts for %s", category_slug)
            return slugs
        seen: set[str] = set()
        for post in posts:
            content = str(post.get("content") or "")
            for href in re.findall(r"""href\s*=\s*["']([^"']+)["']""", content, re.IGNORECASE):
                if not _is_same_site(href):
                    continue
                slug = _slug(href).lower()
                if not slug or slug in seen:
                    continue
                seen.add(slug)
                slugs.append(slug)
        return slugs

    def _resolve_toc_for_category(self, category_slug: str) -> dict[str, Any]:
        category_name = self._fetch_category_name(category_slug)
        chapter_slugs = self._chapter_slugs_from_category(category_slug)
        chapter_slug_set = set(chapter_slugs)

        known = self._known_pages_by_slug()
        known_slugs = set(known.keys())
        candidates = [m for m in self._fetch_all_pages_meta() if self._is_toc_candidate(m)]

        def score(meta: dict[str, Any]) -> tuple[int, int, int]:
            slug = str(meta.get("slug") or "").lower()
            title = _norm(str(meta.get("title") or ""))
            cat = _norm(category_name)
            s = 0
            if slug.endswith("_toc"):
                s += 2
            if cat and cat in title:
                s += 5
            # Token overlap with category name.
            if cat:
                cat_tokens = [t for t in cat.split() if len(t) > 2]
                if cat_tokens and all(t in title for t in cat_tokens):
                    s += 4
            # Slug overlap with category slug.
            cat_slug_norm = category_slug.lower().replace("-", " ").replace("_", " ")
            title_norm = title.replace("-", " ").replace("_", " ")
            if cat_slug_norm and cat_slug_norm in title_norm:
                s += 4
            # If we know chapter slugs, prefer candidates whose slug shares prefix.
            if chapter_slugs:
                for cs in chapter_slugs[:3]:
                    prefix = re.split(r"[_-]", cs)[0]
                    if prefix and len(prefix) >= 3 and prefix in slug:
                        s += 3
                        break
            return (s, 1 if slug.endswith("_toc") else 0, -len(slug))

        candidates.sort(key=score, reverse=True)

        # Try candidates in order; fetch content and check.
        for meta in candidates:
            page_id = int(meta.get("ID") or 0)
            if not page_id:
                continue
            try:
                page = self._fetch_page_by_id(page_id)
            except LNException:
                logger.debug("Failed to fetch candidate page %s", page_id)
                continue
            if not self._is_toc_page(page, known_slugs):
                continue
            # If we have chapter slugs from the category, confirm match.
            if chapter_slug_set:
                links = self._toc_chapter_links(page, known_slugs)
                linked_slugs = {slug for _, _, _, slug in links}
                if linked_slugs & chapter_slug_set:
                    return page
                # No overlap - but maybe keep looking.
                continue
            # No chapter slugs to match against; use name match only.
            title = _norm(str(page.get("title") or ""))
            cat = _norm(category_name)
            if cat and (cat in title or all(t in title for t in cat.split() if len(t) > 2)):
                return page

        # Fallback: if we found chapter slugs but no TOC contained them,
        # try matching by category name alone among TOC pages.
        if chapter_slug_set:
            for meta in candidates:
                # We may have already fetched content; _fetch_page_by_id is cached.
                page_id = int(meta.get("ID") or 0)
                if not page_id:
                    continue
                cached_page = self._page_content_cache.get(page_id)
                if cached_page is None:
                    continue
                if not self._is_toc_page(cached_page, known_slugs):
                    continue
                title = _norm(str(cached_page.get("title") or ""))
                cat = _norm(category_name)
                if cat and (cat in title or all(t in title for t in cat.split() if len(t) > 2)):
                    return cached_page

        # Last resort: if exactly one TOC page matches name, use it.
        raise LNException(
            f"Could not resolve category '{category_slug}' to a TOC page on {self.base_url[0]}"
        )

    def _resolve_novel_page(self, url: str) -> dict[str, Any]:
        # Category URL (e.g. /category/bucket-helm/).
        category_slug = self._category_slug_from_url(url)
        if category_slug:
            return self._resolve_toc_for_category(category_slug)

        slug = _slug(url).lower()
        if not slug:
            raise LNException(f"No page slug in URL: {url}")

        # Direct page URL: try known page by slug (ID-based fetch).
        known = self._known_pages_by_slug()
        meta = known.get(slug)
        if meta and meta.get("ID"):
            page = self._fetch_page_by_id(int(meta["ID"]))
            known_slugs = set(known.keys())
            if self._is_toc_page(page, known_slugs):
                return page
            # It might be a chapter page; try to resolve to its TOC.
            toc = self._resolve_toc_from_chapter_page(page, known_slugs)
            if toc is not None:
                return toc
            # Fall back: maybe it's a TOC with few links? treat as toc anyway.
            return page

        # Unknown slug: fetch by slug.
        page = self._fetch_page_by_slug(slug)
        known_slugs = self._all_known_slugs()
        if self._is_toc_page(page, known_slugs):
            return page
        toc = self._resolve_toc_from_chapter_page(page, known_slugs)
        if toc is not None:
            return toc
        return page

    def _resolve_toc_from_chapter_page(
        self, page: dict[str, Any], known_slugs: set[str]
    ) -> dict[str, Any] | None:
        """If the page is a chapter, try to find its TOC/index page."""
        content = str(page.get("content") or "")
        # 1) Look for an explicit ToC link in the chapter body.
        for href, text in re.findall(
            r"""href\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""",
            content,
            re.IGNORECASE | re.DOTALL,
        ):
            label = squash_html_text(re.sub(r"<[^>]+>", " ", text))
            if not re.search(r"\b(?:table\s+of\s+contents|toc|index)\b", label, re.IGNORECASE):
                continue
            if not _is_same_site(href):
                continue
            toc_slug = _slug(href).lower()
            if not toc_slug:
                continue
            known = self._known_pages_by_slug()
            meta = known.get(toc_slug)
            try:
                if meta and meta.get("ID"):
                    toc_page = self._fetch_page_by_id(int(meta["ID"]))
                else:
                    toc_page = self._fetch_page_by_slug(toc_slug)
            except LNException:
                logger.debug("Failed to fetch TOC page for slug %s", toc_slug)
                continue
            if self._is_toc_page(toc_page, known_slugs or set(known.keys())):
                return toc_page

        # 2) Fallback: scan TOC candidates for one that links to this chapter.
        chapter_slug = str(page.get("slug") or "").lower()
        if not chapter_slug:
            return None
        candidates = [m for m in self._fetch_all_pages_meta() if self._is_toc_candidate(m)]
        # Prefer _toc slugs.
        candidates.sort(
            key=lambda m: (
                1 if str(m.get("slug") or "").lower().endswith("_toc") else 0,
                -len(str(m.get("slug") or "")),
            ),
            reverse=True,
        )
        for meta in candidates:
            page_id = int(meta.get("ID") or 0)
            if not page_id:
                continue
            try:
                candidate = self._fetch_page_by_id(page_id)
            except LNException:
                logger.debug("Failed to fetch candidate page %s", page_id)
                continue
            if not self._is_toc_page(candidate, known_slugs):
                continue
            links = self._toc_chapter_links(candidate, known_slugs)
            if any(slug == chapter_slug for _, _, _, slug in links):
                return candidate
        return None

    # -- chapter title cleanup ------------------------------------------ #

    @staticmethod
    def _clean_chapter_title(title: str) -> str:
        t = squash_html_text(title)
        # Strip trailing editorial/status badges like (unedited), (recruitment call).
        t = re.sub(
            r"\s*[\(\[]\s*(?:unedited|edited|draft|recruitment\s+call|recruiting|"
            r"temporary|temp|on\s+hold|hiatus|dropped)\s*[\)\]]\s*$",
            "",
            t,
            flags=re.IGNORECASE,
        )
        # Strip trailing locked markers (stale labels should not leak into titles).
        t = re.sub(r"\s*[\(\[]\s*locked\s*[\)\]]\s*$", "", t, flags=re.IGNORECASE)
        # Normalize whitespace/dashes.
        t = re.sub(r"\s+", " ", t).strip(" -–—:|")
        return t

    @staticmethod
    def _strip_novel_prefix(title: str, novel_title: str) -> str:
        t = squash_html_text(title)
        nt = squash_html_text(novel_title)
        if not t or not nt:
            return t
        # Direct prefix match (case-insensitive), tolerant of separators.
        pattern = re.compile(
            r"^" + re.escape(nt) + r"\s*[\-–—:|]\s*",
            re.IGNORECASE,
        )
        stripped = pattern.sub("", t).strip()
        if stripped and stripped != t:
            return stripped
        # Try normalized comparison for minor punctuation differences.
        norm_t = _norm(t)
        norm_nt = _norm(nt)
        if norm_nt and norm_t.startswith(norm_nt):
            # Remove by finding the separator after the prefix in the original.
            # Fallback: cut roughly at prefix length and trim separators.
            rest = t[len(nt) :].strip() if len(t) >= len(nt) else t
            rest = re.sub(r"^[\s\-–—:|]+", "", rest).strip()
            if rest:
                return rest
        return t

    # -- novel ----------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        page = self._resolve_novel_page(novel.url)
        content = str(page.get("content") or "")
        if not content.strip():
            # Refetch with content if we somehow got a bare meta.
            pid = int(page.get("ID") or 0)
            if pid:
                page = self._fetch_page_by_id(pid)
                content = str(page.get("content") or "")
        if not content.strip():
            raise LNException(f"Empty TOC page: {novel.url}")

        soup = self.scraper.make_soup(content)
        known_slugs = self._all_known_slugs()
        links = self._toc_chapter_links(page, known_slugs)
        if not links:
            raise LNException(f"No chapter links found in {novel.url}")

        novel.title = self._page_title(page)

        author = self._page_author(page, soup)
        if author:
            novel.author = author

        cover = self._page_cover(soup)
        if cover:
            novel.cover_url = cover

        alt_titles = self._page_alt_titles(page, novel.title)
        if alt_titles:
            novel.alternative_titles = alt_titles

        synopsis = _extract_synopsis(soup, novel.title, alt_titles)
        if synopsis:
            novel.synopsis = synopsis

        novel.status = self._status_for_page(page, soup).value

        # Canonicalize to the TOC page URL.
        novel.url = str(page.get("URL") or novel.url)

        known = self._known_pages_by_slug()
        volumes: dict[str, int] = {}
        vol_id = 0
        seen: set[str] = set()
        unresolved = 0
        non_story = 0

        for url, label, volume_label, slug in links:
            key = _page_key(url)
            if key in seen:
                continue

            # Resolve to known page when possible (ID-based fetch later).
            target = known.get(slug.lower())
            if target is None:
                # WordPress collision suffix: stale TOC slug foo-2 when foo exists.
                resolved_slug = _resolve_known_slug(slug, set(known.keys()))
                if resolved_slug and resolved_slug != slug.lower():
                    target = known.get(resolved_slug)
                    if target is not None:
                        logger.info("Resolved stale TOC slug %s -> %s", slug, resolved_slug)
                        slug = resolved_slug
                        url = _normalize_page_url(f"/{resolved_slug}/")
            if target is None:
                # Stale/unknown slug: try to resolve by slug via API.
                try:
                    target = self._fetch_page_by_slug(slug)
                except LNException:
                    target = None
                if target is None:
                    base = _collision_base(slug)
                    if base and base != slug.lower():
                        try:
                            target = self._fetch_page_by_slug(base)
                        except LNException:
                            target = None
                        if target and target.get("ID"):
                            logger.info("Resolved stale TOC slug %s -> %s", slug, base)
                            slug = base
                            url = _normalize_page_url(f"/{base}/")
                if not target or not target.get("ID"):
                    unresolved += 1
                    logger.info("Skipped unresolved TOC link: %s", url)
                    continue
                # Cache resolved page.
                self._page_content_cache[int(target["ID"])] = target
                known[str(target.get("slug") or slug).lower()] = target

            # Skip non-story labels (illustrations, etc.).
            if _NON_STORY_RE.search(label):
                non_story += 1
                logger.info("Skipped non-story TOC link: %s (%s)", label, url)
                continue

            seen.add(key)

            # Volume assignment.
            vol_name = (volume_label or "").strip()
            if vol_name:
                if vol_name not in volumes:
                    vol_id += 1
                    volumes[vol_name] = vol_id
                    novel.volumes.append(Volume(id=vol_id, title=vol_name))
                chap_vol = volumes[vol_name]
            else:
                if not volumes:
                    vol_id = 1
                    volumes[""] = vol_id
                    novel.volumes.append(Volume(id=vol_id))
                chap_vol = volumes.get("", vol_id)

            title = squash_html_text(label)
            # Strip novel title prefix from chapter title when present.
            title = self._strip_novel_prefix(title, novel.title)
            # Strip trailing editorial/status badges.
            title = self._clean_chapter_title(title)

            chapter_id = len(novel.chapters) + 1
            chap = Chapter(
                id=chapter_id,
                url=_normalize_page_url(url),
                title=title,
                volume=chap_vol,
                page_id=int(target["ID"]),
                slug=str(target.get("slug") or slug),
            )
            novel.chapters.append(chap)

        if unresolved:
            logger.info("Skipped %d unresolved TOC link(s) of %s", unresolved, novel.url)
        if non_story:
            logger.info("Skipped %d non-story TOC link(s) of %s", non_story, novel.url)
        if not novel.chapters:
            raise LNException(f"No readable chapter pages for {novel.url}")

        if not novel.volumes:
            novel.volumes = [Volume(id=1)]

    def _clean_chapter_soup(self, soup: Any) -> None:
        # Remove obvious junk containers.
        for selector in (
            "script",
            "style",
            "noscript",
            "iframe",
            "form",
            "hr",
            ".sharedaddy",
            ".sd-sharing-enabled",
            ".sd-like",
            ".jp-relatedposts",
            "#jp-relatedposts",
            "#jp-post-flair",
            ".wpcnt",
            ".post-navigation",
            ".nav-links",
            ".wp-block-buttons",
            ".wp-block-post-navigation-link",
            ".comment-respond",
            "#respond",
            "#comments",
            ".comments-area",
            ".commentlist",
            ".wp-block-comments",
            ".wp-block-comment-template",
            ".wp-block-comments-title",
            ".wp-block-post-comments-form",
            "[class*='wp-block-comment']",
            ".entry-meta",
            ".entry-footer",
            ".site-info",
            ".site-footer",
            ".widget-area",
            "#secondary",
            ".jetpack-lazy-image",
        ):
            for el in soup.select(selector):
                el.decompose()

        # Remove nav links (Prev/Next/ToC) and their empty containers.
        nav_text_re = re.compile(
            r"^(?:previous\s+chapter|next\s+chapter|table\s+of\s+contents|toc|"
            r"prev(?:ious)?|next|index)\s*$",
            re.IGNORECASE,
        )
        for a in list(soup.find_all("a")):
            label = squash_html_text(a.get_text(" ", strip=True))
            if not nav_text_re.match(label):
                continue
            parent = a.parent
            a.decompose()
            # If parent is now just whitespace / empty nav container, remove it.
            if parent is not None and parent.name in {"p", "div", "span", "nav"}:
                remaining = squash_html_text(parent.get_text(" ", strip=True))
                if not remaining:
                    parent.decompose()

        # Remove support/donation/ko-fi/patreon begging blocks.
        support_re = re.compile(
            r"(?:please\s+consider\s+supporting|support\s+me\s+on\s+patreon|"
            r"buy\s+me\s+a\s+ko-?fi|ko-?fi\.com|patreon\.com|"
            r"turn\s+off\s+adblock|leave\s+a\s+reply|cancel\s+reply|"
            r"turn\s+on\s+javascript\s+to\s+leave\s+a\s+comment)",
            re.IGNORECASE,
        )
        for el in list(soup.find_all(["p", "div", "section", "aside"])):
            text = squash_html_text(el.get_text(" ", strip=True))
            if not text:
                continue
            if support_re.search(text) and len(text) < 500:
                # Don't remove if it contains lots of story-like text.
                # Support blocks are short.
                el.decompose()

        # Remove comment thread headers like "One response to ..." / "N responses to ..."
        for el in list(soup.find_all(["h2", "h3", "h4", "p", "div"])):
            text = squash_html_text(el.get_text(" ", strip=True))
            if re.match(r"^\d+\s+responses?\s+to\b", text, re.IGNORECASE):
                # Remove this and everything after it in the same parent context.
                for sib in list(el.find_all_next()):
                    sib.decompose()
                el.decompose()
                break
            if re.match(r"^one\s+response\s+to\b", text, re.IGNORECASE):
                for sib in list(el.find_all_next()):
                    sib.decompose()
                el.decompose()
                break

        # Remove leftover comment metadata lines.
        for el in list(soup.find_all(["p", "div", "li", "span"])):
            text = squash_html_text(el.get_text(" ", strip=True))
            if not text:
                continue
            if (
                re.match(r"^(?:name|email|website)\s*$", text, re.IGNORECASE)
                or re.match(r"^reply\s*$", text, re.IGNORECASE)
                and len(text) < 10
            ):
                el.decompose()

        # Remove gravatar/avatar images.
        for img in list(soup.find_all("img")):
            src = str(img.get("src") or img.get("data-src") or img.get("data-lazy-src") or "")
            if re.search(r"gravatar\.com|wp\.com/.*avatar", src, re.IGNORECASE):
                img.decompose()

    def download_chapter(self, chapter: Chapter) -> None:
        page_id = 0
        raw_id = chapter.get("page_id")
        if isinstance(raw_id, int):
            page_id = raw_id
        elif isinstance(raw_id, str) and raw_id.isdigit():
            page_id = int(raw_id)

        page: dict[str, Any] | None = None
        if page_id:
            page = self._fetch_page_by_id(page_id)
        else:
            slug = str(chapter.get("slug") or "").strip() or _slug(chapter.url or "")
            if not slug:
                raise LNException(f"No chapter page id/slug: {chapter.url}")
            known = self._known_pages_by_slug().get(slug.lower())
            if known and known.get("ID"):
                page = self._fetch_page_by_id(int(known["ID"]))
            else:
                page = self._fetch_page_by_slug(slug)

        if not page or not page.get("ID"):
            raise LNException(f"Chapter page not found: {chapter.url}")

        if _is_password(page):
            raise LNException(f"Password-protected chapter: {chapter.url}")

        html = str(page.get("content") or "")
        if _is_locked_body(html):
            raise LNException(f"Locked chapter: {chapter.url}")

        soup = self.scraper.make_soup(html)
        self._clean_chapter_soup(soup)

        body = soup.select_one("body") or soup
        # Remove leading/trailing nav paragraphs that survived.
        for el in list(body.find_all(["p", "div"], limit=3)):
            text = squash_html_text(el.get_text(" ", strip=True))
            if not text:
                continue
            if re.fullmatch(
                r"(?:previous\s+chapter|next\s+chapter|table\s+of\s+contents|toc|"
                r"prev(?:ious)?|next|index)(?:\s+(?:previous\s+chapter|next\s+chapter|"
                r"table\s+of\s+contents|toc|prev(?:ious)?|next|index))*",
                text,
                re.IGNORECASE,
            ):
                el.decompose()
            else:
                break
        # Trailing nav/support remnants.
        for el in list(body.find_all(["p", "div"]))[-5:]:
            text = squash_html_text(el.get_text(" ", strip=True))
            if not text:
                el.decompose()
                continue
            if re.fullmatch(
                r"(?:previous\s+chapter|next\s+chapter|table\s+of\s+contents|toc|"
                r"prev(?:ious)?|next|index)(?:\s+(?:previous\s+chapter|next\s+chapter|"
                r"table\s+of\s+contents|toc|prev(?:ious)?|next|index))*",
                text,
                re.IGNORECASE,
            ):
                el.decompose()
                continue
            if (
                re.search(
                    r"please\s+consider\s+supporting|patreon\.com|ko-?fi\.com",
                    text,
                    re.IGNORECASE,
                )
                and len(text) < 500
            ):
                el.decompose()

        chapter.body = self.cleaner.extract_contents(body)
