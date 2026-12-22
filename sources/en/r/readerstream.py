"""Reader Stream (readerstream.wordpress.com) — a WordPress.com blog of English
fan translations (human-translated) of Korean and Chinese web/light novels, read
through the public WordPress.com API (``public-api.wordpress.com/rest/v1.1``).

Novels are WordPress *pages* under ``/translation/<language>/<novel>/`` whose
table of contents links to chapter *posts* (dated). Only same-host chapter post
links that resolve to real posts are kept; off-site links (raws, other hosts,
aggregators) and stale/unresolvable links are skipped and counted. Some TOC
links are ``?p=<id>`` shortlinks or malformed URLs, so links are resolved by
post ID / slug against a scanned post index.

A few novels carry a per-novel MTL disclosure (e.g. ``mtl-ed`` in the
translator note); those novels are marked ``is_mtl`` and excluded from search.
Password-protected chapters (e.g. R19 extras) are detected at download time and
skipped. The small catalog is built once from the pages API and cached in memory.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import unquote, urlencode, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import require

logger = logging.getLogger(__name__)

_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def squash_html_text(text: Any) -> str:
    return " ".join(unescape(str(text or "")).split())


def norm_key(text: Any) -> str:
    return squash_html_text(text).casefold()


def wp_photon_url(url: str) -> str:
    clean = unescape(url or "").split("?")[0]
    match = _WP_UPLOADS_RE.match(clean)
    if match is None:
        return url
    return f"https://i0.wp.com/{match.group(1)}/wp-content/uploads/{match.group(2)}?ssl=1"


_HOST = "readerstream.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_PAGE_FIELDS = "ID,title,URL,slug,content,parent,type"
_POST_SCAN_FIELDS = "ID,title,URL,slug,date,type,categories,password"
_MAX_PAGES = 5
_MIN_CATALOG = 3
_SLUG_FALLBACK_MAX = 60
_SLUG_FALLBACK_MISS_MAX = 10

# A dated WordPress post URL on this host.
_POST_PATH_RE = re.compile(r"^/\d{4}/\d{2}/\d{2}/[^/]+/?$")

# Obvious non-novel/meta pages (site-level, not novel names).
_NON_NOVEL_PAGE_RE = re.compile(
    r"^(?:home|about(?:-us)?|contact|donat(?:e|ions)?|others?|translation"
    r"|manga|posted|stuff|dropped|coming-?soon|advis(?:or|ory.*)"
    r"|original-?novel|novels?|announcement|announcements?"
    r"|guide|glossary|faq|terms|privacy|disclaimer"
    r"|characters?-?profiles?|side-?story)$",
    re.IGNORECASE,
)
_NON_NOVEL_TITLE_RE = re.compile(
    r"^(?:home|about\s+us|donations?|others?|translation|manga|posted|stuff"
    r"|dropped|coming\s+soon|original\s+novel|welcome\b.*"
    r"|characters?\s+profiles?|side\s+story)$",
    re.IGNORECASE,
)

# Obvious non-chapter/meta post slugs/titles (announcements, notices, schedules).
_META_SLUG_RE = re.compile(
    r"^(?:re-?)?announcement(?:$|[-_])"
    r"|(?:^|[-_])(?:drop-the-series|new-release-schedule|release-schedule"
    r"|site-update|hiatus-notice)(?:$|[-_])",
    re.IGNORECASE,
)
_META_TITLE_RE = re.compile(
    r"^\s*\[(?:re-?\s*)?(?:announcement|notice|site\s+update|schedule)\]",
    re.IGNORECASE,
)

# TOC/link text markers.
_NON_STORY_RE = re.compile(
    r"\b(?:illustrations?|character\s+pictures?|character\s+arts?|artworks?)\b",
    re.IGNORECASE,
)
_VOLUME_LABEL_RE = re.compile(r"^(?:volume|arc|book|season|part)\s+\S+", re.IGNORECASE)
_SECTION_LABEL_RE = re.compile(
    r"^(?:main\s+story|side\s+stor(?:y|ies)\b.*|extra\s+stor(?:y|ies)\b.*"
    r"|gaiden\b.*|specials?\b.*|bonus\b.*)$",
    re.IGNORECASE,
)
_BARE_CHAPTER_SECTION_RE = re.compile(r"^(?:chapter|volume)\s+\d+\s*$", re.IGNORECASE)

# Metadata extraction.
_AUTHOR_LINE_RE = re.compile(r"^(?:Raw\s+)?Author(?:\(s\))?\s*[:：]\s*(.+)$", re.IGNORECASE)
_ALT_LINE_RE = re.compile(
    r"^(?:Alternative\s+(?:Names?|Titles?)|Alt(?:ernate)?\s+Names?"
    r"|Associated\s+Names?|Also\s+Known\s+As|Raw\s+Title)\s*[:：]?\s*$",
    re.IGNORECASE,
)
_ALT_VALUE_RE = re.compile(
    r"^(?:Alternative\s+(?:Names?|Titles?)|Alt(?:ernate)?\s+Names?"
    r"|Associated\s+Names?|Also\s+Known\s+As|Raw\s+Title)\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)
_STATUS_WIP_RE = re.compile(
    r"\b(?:w\.?\s*i\.?\s*p\.?|work\s+in\s+progress|ongoing)\b", re.IGNORECASE
)
_STATUS_COMPLETE_RE = re.compile(r"\b(?:completed?|finished)\b", re.IGNORECASE)
_STATUS_DROPPED_RE = re.compile(r"\b(?:dropped|cancelled|canceled|abandoned)\b", re.IGNORECASE)
_STATUS_HIATUS_RE = re.compile(r"\b(?:hiatus|on\s+hold)\b", re.IGNORECASE)
_TRANSLATOR_RE = re.compile(r"^(?:Co-?Translator|Translator)\s*[:：]\s*(.+)$", re.IGNORECASE)
_EDITOR_RE = re.compile(
    r"^(?:Editor/?Proofreader|Proofreader|Editor)\s*[:：]\s*(.+)$", re.IGNORECASE
)

_SYN_START_RE = re.compile(r"^(?:synopsis|description|summary)\s*[:：]?\s*(.*)$", re.IGNORECASE)
_SYN_MAX = 4000
_SYN_STOP_RE = re.compile(
    r"^(?:chapter\s+list|table\s+of\s+contents|toc|contents\b"
    r"|main\s+story|side\s+story|extra\s+story|gaiden\b"
    r"|available\s+in\s+other\s+languages?"
    r"|chapters?\b|volume\s+\d+\b|read\s+online\b|links?\b|raw(?:\s+link)?\b"
    r"|re-?translated\s*[:：]?|translator['’\u02bc]?s?\s+note\b)\s*[:：]?$",
    re.IGNORECASE,
)
# Numbered TOC entry (including decimals/colon titles) used as a synopsis stop.
_CHAPTER_ENTRY_RE = re.compile(
    r"^(?:chapter|episode|ch)\.?\s*\d+(?:\.\d+)?(?:\s*[:.)\(\-–—].*)?\s*$",
    re.IGNORECASE,
)
_TOC_STOP_LINE_RE = re.compile(
    r"^(?:chapter\s+list|table\s+of\s+contents|toc)\s*[:：]?$", re.IGNORECASE
)

_MTL_RE = re.compile(
    r"\b(?:MTL|machine[\s-]*translat(?:ed|ion)?|google\s+translat(?:e|ion)|"
    r"edited\s+MTL|AI[\s-]*translat(?:ed|ion)?)\b|"
    r"\bmtl[- ]?ed\b",
    re.IGNORECASE,
)

_COVER_BAD_RE = re.compile(
    r"logo|icon|avatar|gravatar|blavatar|placeholder|site-icon|"
    r"patreon|discord|paypal|button|kofi|ko-fi|buymeacoffee|buy-me-a-coffee|"
    r"donat(?:e|ion)|fireworks",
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

# Footer/nav promo lines to strip from chapter bodies (evidence-based, generic).
_FOOTER_LINE_RE = re.compile(
    r"^(?:thank\s+you\s+for\s+(?:following|reading).{0,120}$"
    r"|(?:we\s+have\s+)?(?:a\s+)?discord\s+server\b.{0,120}$"
    r"|(?:please\s+)?support\s+(?:the\s+)?author\b.{0,160}$"
    r"|(?:please\s+)?(?:join|visit)\s+(?:our|my)\s+discord\b.{0,120}$"
    r"|read\s+(?:it\s+)?on\s+(?:the\s+)?official\s+website\b.{0,120}$"
    r"|you\s+can\s+read\s+(?:them\s+)?free\b.{0,160}$"
    r"|click\s+here\s+to\s+join\b.{0,80}$)",
    re.IGNORECASE,
)
_NAV_LINE_RE = re.compile(
    r"^(?:[<«]+\s*)?(?:previous|prev|next|table\s+of\s+contents|toc|index)"
    r"(?:\s*(?:chapter|part))?"
    r"(?:\s*[|/»>]+\s*(?:previous|prev|next|table\s+of\s+contents|toc|index)"
    r"(?:\s*(?:chapter|part))?)*"
    r"(?:\s*[>»]+)?\s*$",
    re.IGNORECASE,
)


def _norm_apos(text: str) -> str:
    """Normalize common Unicode apostrophes to ASCII for matching."""
    return text.replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")


def _slug_from_url(url: str) -> str:
    return unquote(urlparse(url or "").path).rstrip("/").rsplit("/", 1)[-1]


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


def _is_post_url(url: str) -> bool:
    try:
        p = urlparse(url or "")
    except ValueError:
        return False
    host = (p.hostname or "").lower()
    if host not in {_HOST, "www." + _HOST}:
        return False
    return bool(_POST_PATH_RE.match(p.path or ""))


def _normalize_post_url(url: str) -> str:
    p = urlparse(url or "")
    path = p.path or "/"
    if not path.endswith("/"):
        path += "/"
    return f"https://{_HOST}{path}"


def _post_id_from_href(href: str) -> int | None:
    """Extract a numeric WordPress post ID from a ``?p=ID`` link."""
    try:
        p = urlparse(href or "")
    except ValueError:
        return None
    host = (p.hostname or "").lower()
    if host and host not in {_HOST, "www." + _HOST}:
        return None
    # Match ?p=123 or &p=123
    m = re.search(r"(?:^|[?&])p=(\d+)(?:&|$)", p.query or "")
    if m:
        return int(m.group(1))
    # Some shortlinks may be just ?p=ID with no host (relative)
    if not host:
        m = re.search(r"(?:^|[?&])p=(\d+)(?:&|$)", href or "")
        if m:
            return int(m.group(1))
    return None


def _slug_from_malformed_href(href: str) -> str | None:
    """Best-effort slug extraction from a malformed chapter link.

    Handles cases like ``http://im-the-villains-constellation-but-im-broke-14``
    where the slug ended up as the hostname, or other broken URL shapes.
    """
    raw = (href or "").strip()
    if not raw:
        return None
    try:
        p = urlparse(raw)
    except ValueError:
        return None
    host = (p.hostname or "").lower()
    # If it's a readerstream URL but not a dated post, try the last path segment.
    if host in {_HOST, "www." + _HOST}:
        slug = _slug_from_url(raw)
        return slug or None
    # Malformed: "http://some-slug-like-this" (slug became the hostname).
    if host and "." not in host and len(host) > 8:
        return host
    # Malformed: host looks like a slug-ish token (no real TLD-like domain)
    # e.g. http://im-the-villains-constellation-but-im-broke-14
    if host and host.count(".") == 0:
        return host
    # If the hostname contains no dot it can't be a real external host.
    # Also try last path segment when host is clearly not a domain.
    if host and not re.search(r"\.[a-z]{2,}$", host):
        return host
    return None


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
            r"^(?:Raw\s+)?Author(?:\(s\))?\s*[:：]"
            r"|^(?:Alternative\s+(?:Names?|Titles?)|Alt(?:ernate)?\s+Names?"
            r"|Associated\s+Names?|Also\s+Known\s+As|Raw\s+Title)\s*[:：]?"
            r"|^Available\s+in\s+Other\s+Languages?\s*[:：]?$"
            r"|^Characters?\s*[:：]"
            r"|^Status(?:\s+in\s+COO)?\s*[:：]"
            r"|^Genre\s*[:：]|^Tags?\s*[:：]|^Source\s*[:：]"
            r"|^Translator\s*[:：]|^Editor/?Proofreader\s*[:：]"
            r"|^Raws?\s*[:：]|^Year\s*[:：]|^Original\s+Publisher\s*[:：]?"
            r"|^Language\s*[:：]|^Manhwa\s*[:：]|^Warning\s*[:：]?"
            r"|^Translator['’\u02bc]?s?\s+Note\s*[:：]?"
            r"|^Re-?translated\s*[:：]?",
            text,
            re.IGNORECASE,
        )
    )


def _is_boilerplate_line(text: str) -> bool:
    low = text.casefold().strip()
    if not low:
        return True
    low_norm = _norm_apos(low)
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
    return bool(low_norm.startswith("click icon"))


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


def _is_meta_post(post: dict[str, Any]) -> bool:
    """True for obvious site/meta posts (announcements, notices) — not chapters."""
    cats = post.get("categories") or {}
    if isinstance(cats, dict):
        for cat in cats.values():
            if not isinstance(cat, dict):
                continue
            slug = str(cat.get("slug") or "").strip().lower()
            name = str(cat.get("name") or "").strip().lower()
            if slug == "announcement" or name == "announcement":
                return True
    slug = str(post.get("slug") or "").strip()
    if slug and _META_SLUG_RE.search(slug):
        return True
    title = squash_html_text(str(post.get("title") or ""))
    return bool(title and _META_TITLE_RE.search(title))


def _extract_synopsis(soup: Any) -> str | None:
    blocks: list[tuple[str, str]] = []  # (kind, text)
    for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li"]):
        text = squash_html_text(el.get_text(" ", strip=True))
        if not text:
            continue
        has_chapter_link = False
        has_any_link = False
        for a in el.find_all("a", href=True):
            has_any_link = True
            href = str(a.get("href") or "")
            if _is_post_url(href) or _post_id_from_href(href) is not None:
                has_chapter_link = True
                break
        if has_chapter_link:
            kind = "link"
        elif has_any_link:
            kind = "linked"
        else:
            kind = str(el.name)
        blocks.append((kind, text))

    start_idx: int | None = None
    first_line: str | None = None
    for i, (kind, text) in enumerate(blocks):
        if kind == "link":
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
    if collecting and first_line:
        out.append(first_line)

    if start_idx is not None:
        for kind, text in blocks[start_idx + 1 :]:
            if kind == "link":
                break
            if kind == "linked" and _CHAPTER_ENTRY_RE.match(text):
                break
            if _SYN_STOP_RE.match(text) or _TOC_STOP_LINE_RE.match(text):
                break
            if _CHAPTER_ENTRY_RE.match(text):
                break
            if _VOLUME_LABEL_RE.match(text) and len(text) < 60:
                break
            if _SECTION_LABEL_RE.match(text) and len(text) < 60:
                break
            if _BARE_CHAPTER_SECTION_RE.match(text):
                break
            if _is_boilerplate_line(text):
                low = _norm_apos(text.casefold())
                if (
                    low.startswith(
                        (
                            "author's box",
                            "authors box",
                            "( website",
                            "( patreon",
                            "( discord",
                        )
                    )
                    or "patreon" in low
                ):
                    break
                continue
            if _is_meta_line(text):
                continue
            if len(text) < 2:
                continue
            out.append(text)
            if sum(len(x) for x in out) > _SYN_MAX:
                break
    else:
        seen_meta = False
        skip_alt_value = False
        for kind, text in blocks:
            if kind == "link":
                if out:
                    break
                continue
            if kind == "linked" and _CHAPTER_ENTRY_RE.match(text):
                if out:
                    break
                continue
            if _TOC_STOP_LINE_RE.match(text) or _SYN_STOP_RE.match(text):
                if out:
                    break
                continue
            if _CHAPTER_ENTRY_RE.match(text):
                if out:
                    break
                continue
            if _VOLUME_LABEL_RE.match(text) and len(text) < 60:
                if out:
                    break
                continue
            if _SECTION_LABEL_RE.match(text) and len(text) < 60:
                if out:
                    break
                continue
            if _BARE_CHAPTER_SECTION_RE.match(text):
                if out:
                    break
                continue
            if _is_boilerplate_line(text):
                if out:
                    break
                continue
            if _is_meta_line(text):
                seen_meta = True
                if re.match(
                    r"^(?:Alternative\s+(?:Names?|Titles?)|Alt(?:ernate)?\s+Names?"
                    r"|Associated\s+Names?|Also\s+Known\s+As|Raw\s+Title"
                    r"|Available\s+in\s+Other\s+Languages?)\s*[:：]?\s*$",
                    text,
                    re.IGNORECASE,
                ):
                    skip_alt_value = True
                continue
            if skip_alt_value:
                skip_alt_value = False
                continue
            if kind == "h1":
                continue
            if len(text) < 25 and not seen_meta and not out:
                continue
            if re.match(
                r"^\((?:W\.?\s*I\.?\s*P\.?|Ongoing|Completed|Dropped|Hiatus)\)\s*$",
                text,
                re.IGNORECASE,
            ):
                continue
            out.append(text)
            if sum(len(x) for x in out) > _SYN_MAX:
                break

    cleaned: list[str] = []
    for line in out:
        line = re.sub(
            r"^\((?:W\.?\s*I\.?\s*P\.?|Ongoing|Completed|Dropped|Hiatus)\)\s*",
            "",
            line,
            flags=re.IGNORECASE,
        ).strip()
        if not line:
            continue
        if _is_boilerplate_line(line):
            if cleaned:
                break
            continue
        cleaned.append(line)

    result = "\n".join(cleaned).strip()
    result = re.sub(
        r"\n*(?:Author['’\u02bc]?s?\s+Box|Editors?)\s*$",
        "",
        result,
        flags=re.IGNORECASE,
    ).strip()
    if len(result) < 10:
        return None
    return result[:_SYN_MAX]


class ReaderStreamCrawler(CrawlerTemplate):
    base_url = ["https://readerstream.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._pages_cache: list[dict[str, Any]] | None = None
        self._posts_cache: list[dict[str, Any]] | None = None
        self._posts_by_id: dict[int, dict[str, Any]] | None = None
        self._posts_by_slug: dict[str, dict[str, Any]] | None = None
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._post_body_cache: dict[str, str] = {}
        self._post_id_by_url: dict[str, int] = {}
        self._allow_slug_fallback = False
        self._slug_api_cache: dict[str, dict[str, Any] | None] = {}
        self._id_api_cache: dict[int, dict[str, Any] | None] = {}
        self._slug_api_calls = 0
        self._slug_api_misses = 0

    # -- API ------------------------------------------------------------- #

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = _API + path
        if params:
            url = f"{url}?{urlencode(params)}"
        return self.scraper.get_json(url) or {}

    def _fetch_pages(self) -> list[dict[str, Any]]:
        if self._pages_cache is not None:
            return self._pages_cache
        pages: list[dict[str, Any]] = []
        for offset in range(0, _MAX_PAGES * 100, 100):
            data = self._get(
                "/posts/",
                {
                    "type": "page",
                    "number": 100,
                    "offset": offset,
                    "order": "ASC",
                    "fields": _PAGE_FIELDS,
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
        self._pages_cache = pages
        return pages

    def _fetch_posts_meta(self) -> list[dict[str, Any]]:
        if self._posts_cache is not None:
            return self._posts_cache
        posts: list[dict[str, Any]] = []
        seen_ids: set[int] = set()
        for offset in range(0, _MAX_PAGES * 100, 100):
            data = self._get(
                "/posts/",
                {
                    "number": 100,
                    "offset": offset,
                    "order": "ASC",
                    "fields": _POST_SCAN_FIELDS,
                },
            )
            batch = [p for p in (data.get("posts") or []) if isinstance(p, dict) and p.get("URL")]
            if not batch and offset == 0:
                raise LNException(f"No posts on {_HOST}")
            for item in batch:
                pid = item.get("ID")
                if isinstance(pid, int):
                    if pid in seen_ids:
                        continue
                    seen_ids.add(pid)
                posts.append(item)
            found = int(data.get("found") or 0)
            if not batch or len(posts) >= found or len(batch) < 100:
                break
        else:
            raise LNException(f"More than {_MAX_PAGES * 100} posts on {_HOST}")
        self._posts_cache = posts
        return posts

    def _ensure_post_indexes(self) -> None:
        if self._posts_by_id is not None and self._posts_by_slug is not None:
            return
        by_id: dict[int, dict[str, Any]] = {}
        by_slug: dict[str, dict[str, Any]] = {}
        for post in self._fetch_posts_meta():
            pid = post.get("ID")
            if isinstance(pid, int):
                by_id[pid] = post
            slug = str(post.get("slug") or "").strip().lower()
            if slug:
                # Keep first occurrence (stable) to avoid random slug collisions.
                by_slug.setdefault(slug, post)
        self._posts_by_id = by_id
        self._posts_by_slug = by_slug

    def _post_by_id(self, post_id: int) -> dict[str, Any] | None:
        self._ensure_post_indexes()
        posts = require(self._posts_by_id, "post index")
        post = posts.get(post_id)
        if post is not None:
            return post
        return self._post_by_id_api(post_id)

    def _fetch_post_api(self, url: str, *, slug_hint: str = "") -> dict[str, Any] | None:
        """GET a WP.com post endpoint; return post, locked sentinel, or None."""
        try:
            resp = self.scraper.get(url, timeout=20)
        except LNException as e:
            logger.debug("Post API fallback failed for %s: %s", slug_hint or url, e)
            return None

        if resp.status_code == 200:
            try:
                got = resp.json()
            except ValueError:
                return None
            if isinstance(got, dict) and got.get("ID"):
                self._remember_post(got)
                if self._posts_by_id is not None:
                    pid = got.get("ID")
                    if isinstance(pid, int):
                        self._posts_by_id[pid] = got
                if self._posts_by_slug is not None:
                    s = str(got.get("slug") or "").strip().lower()
                    if s:
                        self._posts_by_slug.setdefault(s, got)
                return got
            return None

        if resp.status_code == 403:
            body = (resp.text or "").lower()
            if "password" in body and "protected" in body:
                logger.info(
                    "Post is password-protected (API 403): %s",
                    slug_hint or url,
                )
                return {"_locked": True, "slug": slug_hint}

        if resp.status_code == 404:
            logger.debug("Post not found (API 404): %s", slug_hint or url)
            return None

        logger.debug(
            "Post API fallback returned %s for %s",
            resp.status_code,
            slug_hint or url,
        )
        return None

    def _post_by_id_api(self, post_id: int) -> dict[str, Any] | None:
        """Bounded fallback: fetch a post by numeric ID when missing from index."""
        if not self._allow_slug_fallback:
            return None
        cache = self._id_api_cache
        if post_id in cache:
            return cache[post_id]
        if self._slug_api_calls >= _SLUG_FALLBACK_MAX:
            logger.warning(
                "Post API fallback cap reached (%s); leaving ?p=%s unresolved",
                _SLUG_FALLBACK_MAX,
                post_id,
            )
            return None
        if self._slug_api_misses >= _SLUG_FALLBACK_MISS_MAX:
            logger.debug(
                "Skipping post API fallback after %s misses: ?p=%s",
                self._slug_api_misses,
                post_id,
            )
            return None
        self._slug_api_calls += 1
        url = f"{_API}/posts/{post_id}?{urlencode({'fields': _POST_SCAN_FIELDS})}"
        post = self._fetch_post_api(url, slug_hint=f"?p={post_id}")
        cache[post_id] = post
        if post is None:
            self._slug_api_misses += 1
        else:
            self._slug_api_misses = 0
        if isinstance(post, dict) and post.get("slug") and not post.get("_locked"):
            slug = str(post["slug"]).strip().lower()
            if slug:
                self._slug_api_cache.setdefault(slug, post)
        return post

    def _post_by_slug_api(self, slug: str) -> dict[str, Any] | None:
        """Bounded fallback: resolve a missing slug via the WP.com posts API."""
        if not self._allow_slug_fallback:
            return None
        key = (slug or "").strip().lower()
        if not key:
            return None
        cache = self._slug_api_cache
        if key in cache:
            return cache[key]
        if self._slug_api_calls >= _SLUG_FALLBACK_MAX:
            logger.warning(
                "Post API fallback cap reached (%s); leaving slug %r unresolved",
                _SLUG_FALLBACK_MAX,
                key,
            )
            return None
        if self._slug_api_misses >= _SLUG_FALLBACK_MISS_MAX:
            logger.debug(
                "Skipping post API fallback after %s misses: %s",
                self._slug_api_misses,
                key,
            )
            return None
        self._slug_api_calls += 1
        url = f"{_API}/posts/slug:{key}?{urlencode({'fields': _POST_SCAN_FIELDS})}"
        post = self._fetch_post_api(url, slug_hint=key)
        cache[key] = post
        if post is None:
            self._slug_api_misses += 1
        else:
            self._slug_api_misses = 0
        return post

    def _post_by_slug(self, slug: str) -> dict[str, Any] | None:
        self._ensure_post_indexes()
        posts = require(self._posts_by_slug, "post index")
        return posts.get((slug or "").strip().lower())

    def _remember_post(self, post: dict[str, Any]) -> None:
        url = str(post.get("URL") or "")
        pid = post.get("ID")
        if url and isinstance(pid, int):
            self._post_id_by_url[_normalize_post_url(url)] = pid

    def _fetch_post_content(self, url: str) -> str:
        cached = self._post_body_cache.get(url)
        if cached is not None:
            return cached

        norm = _normalize_post_url(url) if _is_post_url(url) else url
        pid = self._post_id_by_url.get(norm)
        data: dict[str, Any] | None = None

        if isinstance(pid, int):
            try:
                got = self._get(f"/posts/{pid}", {"fields": "ID,URL,slug,content,password"})
                if isinstance(got, dict) and got.get("ID"):
                    data = got
            except LNException as e:
                logger.debug("Post by ID %s failed: %s", pid, e)

        if data is None:
            slug = _slug_from_url(url)
            if not slug:
                raise LNException(f"Cannot resolve chapter slug: {url}")
            try:
                got = self._get(
                    f"/posts/slug:{slug}",
                    {"fields": "ID,URL,slug,content,password"},
                )
            except LNException as e:
                # API may 403 for password-protected posts.
                self._raise_if_locked_html(url, e)
                raise
            if isinstance(got, dict) and got.get("ID"):
                data = got

        if data is None:
            raise LNException(f"Chapter post not found: {url}")

        content = str(data.get("content") or "")
        # Password field or lock marker in content.
        if data.get("password") or _is_locked_body(content):
            raise LNException(url)

        resolved_url = str(data.get("URL") or norm)
        self._post_body_cache[url] = content
        self._post_body_cache[resolved_url] = content
        self._remember_post(data)
        return content

    def _raise_if_locked_html(self, url: str, cause: Exception) -> None:
        """If the chapter URL is a password-gated WP page, raise LNException."""
        try:
            resp = self.scraper.get(url, timeout=20)
        except LNException:
            return
        if "post-password-form" in (resp.text or "").lower():
            raise LNException(url) from cause

    # -- page / novel helpers -------------------------------------------- #

    def _is_novel_page(self, page: dict[str, Any]) -> bool:
        slug = str(page.get("slug") or "").strip().lower()
        title = squash_html_text(str(page.get("title") or ""))
        if not slug or not title:
            return False
        if _NON_NOVEL_PAGE_RE.match(slug) or _NON_NOVEL_TITLE_RE.match(title):
            return False
        content = str(page.get("content") or "")
        if len(squash_html_text(self.scraper.make_soup(content).get_text(" ", strip=True))) < 20:
            return False
        links = self._extract_chapter_links(content)
        if not links:
            logger.info(
                "Excluding %s (%s): no resolvable chapter posts",
                title,
                str(page.get("URL") or slug),
            )
            return False
        return True

    def _resolve_chapter_link(
        self,
        href: str,
        label: str,
    ) -> dict[str, Any] | None:
        # 1) ?p=ID shortlink (same-host or relative)
        post_id = _post_id_from_href(href)
        if post_id is not None:
            post = self._post_by_id(post_id)
            if post is not None:
                return post

        # 2) Same-host dated post URL.
        if _is_post_url(href):
            slug = _slug_from_url(href)
            post = self._post_by_slug(slug)
            if post is not None:
                return post
            # Slug missing from the posts index (deleted or password-protected).
            # A bounded API fallback can confirm locked posts (403) or recover
            # posts absent from the listing.
            return self._post_by_slug_api(slug)

        # 3) Malformed URL: try to extract a slug token.
        bad_slug = _slug_from_malformed_href(href)
        if bad_slug:
            post = self._post_by_slug(bad_slug)
            if post is not None:
                logger.debug(
                    "Resolved malformed chapter link %r (%s) via slug %r",
                    label,
                    href,
                    bad_slug,
                )
                return post
            return self._post_by_slug_api(bad_slug)

        return None

    def _extract_chapter_links(self, html: str) -> list[tuple[str, str, str | None]]:
        """Return (url, title, volume_label) in TOC order.

        Only links that resolve to real same-host posts are returned.
        """
        soup = self.scraper.make_soup(html or "")
        seen_urls: set[str] = set()
        items: list[tuple[str, str, str | None]] = []
        current_volume: str | None = None
        skipped_unresolved = 0
        skipped_offsite = 0
        skipped_locked = 0
        skipped_meta = 0

        for el in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li"]):
            a_tags = el.find_all("a", href=True)
            text = squash_html_text(el.get_text(" ", strip=True))

            if not a_tags and text:
                if (
                    len(text) <= 80
                    and (
                        _VOLUME_LABEL_RE.match(text)
                        or _SECTION_LABEL_RE.match(text)
                        or _BARE_CHAPTER_SECTION_RE.match(text)
                    )
                    and not _TOC_STOP_LINE_RE.match(text)
                ):
                    current_volume = text
                continue

            for a in a_tags:
                href = str(a.get("href") or "").strip()
                label = squash_html_text(a.get_text(" ", strip=True))
                if not href or not label:
                    continue
                if _NON_STORY_RE.search(label):
                    continue

                post = self._resolve_chapter_link(href, label)
                if post is None:
                    # Count unresolved chapter-like links; ignore obvious nav/external refs.
                    if self._looks_like_chapter_ref(href, label):
                        # Off-site or truly unresolved?
                        try:
                            host = (urlparse(href).hostname or "").lower()
                        except ValueError:
                            host = ""
                        if host and host not in {_HOST, "www." + _HOST}:
                            # Could be a malformed slug-host (no dot) — already tried.
                            if "." in host:
                                skipped_offsite += 1
                            else:
                                skipped_unresolved += 1
                        else:
                            skipped_unresolved += 1
                    continue

                # Password-protected post confirmed by API (403) but not resolvable.
                if post.get("_locked"):
                    skipped_locked += 1
                    logger.info(
                        "Skipping locked chapter (password-protected): %r (%s)",
                        label,
                        href,
                    )
                    continue

                if _is_meta_post(post):
                    skipped_meta += 1
                    logger.info(
                        "Skipping non-chapter/meta post %r (%s)",
                        squash_html_text(str(post.get("title") or label)),
                        str(post.get("URL") or href),
                    )
                    continue

                post_url = str(post.get("URL") or "")
                if not post_url:
                    continue
                post_url = _normalize_post_url(post_url) if _is_post_url(post_url) else post_url
                if post_url in seen_urls:
                    continue

                # Skip password-protected posts (marked in API metadata).
                if post.get("password"):
                    skipped_locked += 1
                    logger.info(
                        "Skipping locked chapter (password-protected): %r (%s)",
                        label,
                        post_url,
                    )
                    continue

                seen_urls.add(post_url)
                self._remember_post(post)
                items.append((post_url, label, current_volume))

        if skipped_locked:
            logger.info(
                "Skipped %s locked chapter links on %s",
                skipped_locked,
                self.novel_url or _HOST,
            )
        if skipped_unresolved:
            logger.info(
                "Skipped %s unresolved chapter links on %s",
                skipped_unresolved,
                self.novel_url or _HOST,
            )
        if skipped_offsite:
            logger.info(
                "Skipped %s off-site chapter links on %s",
                skipped_offsite,
                self.novel_url or _HOST,
            )
        if skipped_meta:
            logger.info(
                "Skipped %s non-chapter/meta posts on %s",
                skipped_meta,
                self.novel_url or _HOST,
            )
        return items

    def _looks_like_chapter_ref(self, href: str, label: str) -> bool:
        """True when a link looks like it was meant to be a chapter entry."""
        if not href:
            return False
        if _CHAPTER_ENTRY_RE.match(label):
            return True
        low = label.casefold()
        if re.search(r"\b(?:chapter|part|episode|prologue|epilogue|side\s+story|extra)\b", low):
            return True
        # ?p= links on same host are almost always chapter refs in this site.
        if _post_id_from_href(href) is not None:
            return True
        # Dated same-host URL.
        if _is_post_url(href):
            return True
        # Malformed slug-like URL.
        bad = _slug_from_malformed_href(href)
        return bool(bad and re.search(r"\d", bad))

    def _page_title(self, page: dict[str, Any]) -> str:
        title = squash_html_text(str(page.get("title") or ""))
        title = re.sub(r"\s*\[[^\]]+\]\s*$", "", title).strip()  # trailing [DROPPED] etc.
        title = re.sub(
            r"\s*\((?:W\.?\s*I\.?\s*P\.?|Work\s+in\s+Progress)\)\s*$",
            "",
            title,
            flags=re.IGNORECASE,
        ).strip()
        return title

    def _page_cover(self, soup: Any) -> str | None:
        for img in soup.find_all("img"):
            src = str(
                img.get("data-src")
                or img.get("data-lazy-src")
                or img.get("data-orig-file")
                or img.get("src")
                or ""
            )
            url = _img_url(src)
            if url:
                return url
        return None

    def _page_author(self, page: dict[str, Any], soup: Any) -> str | None:
        lines = _lines_from_html(str(page.get("content") or ""))
        for i, line in enumerate(lines[:80]):
            m = _AUTHOR_LINE_RE.match(line)
            if m:
                value = squash_html_text(m.group(1))
                value = re.sub(r"^by\s+", "", value, flags=re.IGNORECASE).strip()
            elif re.match(r"^(?:Raw\s+)?Author(?:\(s\))?\s*[:：]?\s*$", line, re.IGNORECASE):
                # Label on its own line; value is on the next line.
                value = ""
                for nxt in lines[i + 1 : i + 3]:
                    nxt_clean = squash_html_text(nxt)
                    if not nxt_clean:
                        continue
                    if _is_meta_line(nxt_clean) or _SYN_START_RE.match(nxt_clean):
                        break
                    value = nxt_clean
                    break
            else:
                continue
            if value and value.casefold() not in {
                "n/a",
                "na",
                "none",
                "unknown",
                "-",
                "?",
            }:
                return value
        return None

    def _page_translators(self, page: dict[str, Any]) -> list[str]:
        lines = _lines_from_html(str(page.get("content") or ""))
        out: list[str] = []
        for line in lines[:80]:
            m = _TRANSLATOR_RE.match(line)
            if not m:
                continue
            raw = squash_html_text(m.group(1))
            if not raw or raw.casefold() in {"n/a", "na", "none", "unknown", "-"}:
                continue
            parts = re.split(r"\s*[&,/]\s+|\s+&\s+|\s+/\s+", raw)
            for part in parts:
                name = squash_html_text(part).strip()
                if name and name.casefold() not in {
                    "n/a",
                    "na",
                    "none",
                    "unknown",
                    "-",
                }:
                    out.append(name)
        seen: set[str] = set()
        uniq: list[str] = []
        for name in out:
            k = name.casefold()
            if k not in seen:
                seen.add(k)
                uniq.append(name)
        return uniq

    def _page_editors(self, page: dict[str, Any]) -> list[str]:
        lines = _lines_from_html(str(page.get("content") or ""))
        out: list[str] = []
        for line in lines[:80]:
            m = _EDITOR_RE.match(line)
            if not m:
                continue
            raw = squash_html_text(m.group(1))
            if not raw or raw.casefold() in {"n/a", "na", "none", "unknown", "-"}:
                continue
            parts = re.split(r"\s*[&,/]\s+|\s+&\s+|\s+/\s+", raw)
            for part in parts:
                name = squash_html_text(part).strip()
                if name and name.casefold() not in {
                    "n/a",
                    "na",
                    "none",
                    "unknown",
                    "-",
                }:
                    out.append(name)
        seen: set[str] = set()
        uniq: list[str] = []
        for name in out:
            k = name.casefold()
            if k not in seen:
                seen.add(k)
                uniq.append(name)
        return uniq

    def _page_status(self, page: dict[str, Any]) -> NovelStatus | None:
        lines = _lines_from_html(str(page.get("content") or ""))
        # Explicit translator-drop signal takes precedence (translation status).
        head = " ".join(lines[:60])
        if re.search(r"\b(?:DROP|DROPPED)\s*!", head) or re.search(
            r"\btranslator['’\u02bc]?s?\s+note\b[^.]{0,60}\b(?:drop|dropped)\b",
            head,
            re.IGNORECASE,
        ):
            return NovelStatus.cancelled

        # Prefer explicit "Status..." lines.
        for line in lines[:80]:
            m = re.match(r"^Status(?:\s+in\s+COO)?\s*[:：]\s*(.+)$", line, re.IGNORECASE)
            if m:
                status = _status_from_text(m.group(1))
                if status is not None:
                    return status
        # Fall back to title markers like [DROPPED].
        title = squash_html_text(str(page.get("title") or ""))
        return _status_from_text(title)

    def _page_alt_titles(self, soup: Any) -> list[str]:
        lines = _lines_from_html(str(soup))
        alts: list[str] = []
        for i, line in enumerate(lines):
            m = _ALT_VALUE_RE.match(line)
            if m:
                value = squash_html_text(m.group(1))
                if value and value.casefold() not in {"n/a", "na", "none", "-"}:
                    alts.extend(
                        [
                            squash_html_text(x)
                            for x in re.split(r"\s*/\s*|\s*;\s*|\s*\n\s*", value)
                            if squash_html_text(x)
                        ]
                    )
                continue
            if _ALT_LINE_RE.match(line):
                for nxt in lines[i + 1 : i + 8]:
                    if not nxt:
                        continue
                    if (
                        _is_meta_line(nxt)
                        or _SYN_START_RE.match(nxt)
                        or _TOC_STOP_LINE_RE.match(nxt)
                    ):
                        break
                    if _CHAPTER_ENTRY_RE.match(nxt) or _VOLUME_LABEL_RE.match(nxt):
                        break
                    if len(nxt) > 250:
                        break
                    # Stop if this looks like a normal paragraph.
                    if len(nxt) > 80 and not re.search(r"[\u3000-\u9fff\uac00-\ud7af]", nxt):
                        # Long latin line is probably not an alt title.
                        # But allow CJK titles.
                        pass
                    alts.extend(
                        [
                            squash_html_text(x)
                            for x in re.split(r"\s*/\s*|\s*;\s*", nxt)
                            if squash_html_text(x)
                        ]
                    )
                break

        seen: set[str] = set()
        out: list[str] = []
        for a in alts:
            a = a.strip(" -–—:")
            if not a or len(a) > 200:
                continue
            k = a.casefold()
            if k in {"n/a", "na", "none", "-"}:
                continue
            if k not in seen:
                seen.add(k)
                out.append(a)
        return out

    def _page_is_mtl(self, page: dict[str, Any]) -> bool:
        content = str(page.get("content") or "")
        # Scan visible text (not raw HTML tags) for MTL disclosures.
        text = " ".join(_lines_from_html(content))
        return bool(_MTL_RE.search(text))

    # -- catalog --------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, Any]]:
        novels: list[dict[str, Any]] = []
        for page in self._fetch_pages():
            if not self._is_novel_page(page):
                continue
            soup = self.scraper.make_soup(str(page.get("content") or ""))
            title = self._page_title(page)
            if not title:
                continue
            status = self._page_status(page)
            has_mtl = self._page_is_mtl(page)
            novels.append(
                {
                    "title": title,
                    "url": str(page.get("URL") or ""),
                    "cover": self._page_cover(soup),
                    "status": status.value if status else "",
                    "has_mtl": has_mtl,
                }
            )

        if len(novels) < _MIN_CATALOG:
            raise LNException(f"Only {len(novels)} novels found on {_HOST}")
        return novels

    def _catalog(self, *, build: bool = False) -> list[dict[str, Any]]:
        if build or self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _catalog_results(self, *, include_mtl: bool = False) -> list[SearchResult]:
        out: list[SearchResult] = []
        for item in self._catalog():
            if not include_mtl and item.get("has_mtl"):
                continue
            info = ""
            status_val = item.get("status")
            if isinstance(status_val, str) and status_val:
                try:
                    info = NovelStatus(status_val).value
                except ValueError:
                    info = status_val
            out.append(
                SearchResult(
                    title=str(item["title"]),
                    url=str(item["url"]),
                    info=info,
                    cover=item.get("cover") or None,
                )
            )
        return out

    def search(self, query: str) -> list[SearchResult]:
        q = norm_key(query)
        if not q:
            return []
        tokens = [t for t in q.split() if t]
        if not tokens:
            return []
        results: list[SearchResult] = []
        for item in self._catalog_results():
            hay = norm_key(item.title)
            if all(t in hay for t in tokens):
                results.append(item)
        return results

    # -- novel / chapters ------------------------------------------------ #

    def _find_page(self, url: str) -> dict[str, Any] | None:
        want = _slug_from_url(url)
        want_url = url.rstrip("/")
        for page in self._fetch_pages():
            page_url = str(page.get("URL") or "").rstrip("/")
            page_slug = str(page.get("slug") or "")
            if page_url == want_url or page_slug == want:
                return page
        # Try fetching directly by slug as a page.
        if want:
            try:
                data = self._get(
                    f"/posts/slug:{want}",
                    {"type": "page", "fields": _PAGE_FIELDS},
                )
            except LNException:
                data = None
            if isinstance(data, dict) and data.get("ID"):
                return data
        return None

    def read_novel(self, novel: Novel) -> None:
        page = self._find_page(novel.url)
        if not page:
            raise LNException(f"No novel page found for {novel.url}")

        content = str(page.get("content") or "")
        soup = self.scraper.make_soup(content)

        title = self._page_title(page)
        if not title:
            raise LNException(f"Novel page has no title: {novel.url}")
        novel.title = title
        novel.author = self._page_author(page, soup) or ""
        novel.cover_url = self._page_cover(soup) or ""
        novel.synopsis = _extract_synopsis(soup) or ""

        alts = self._page_alt_titles(soup)
        if alts:
            novel.alternative_titles = alts

        translators = self._page_translators(page)
        if translators:
            novel.translators = translators

        editors = self._page_editors(page)
        if editors:
            novel.editors = editors

        status = self._page_status(page)
        if status is not None:
            novel.status = status.value

        if self._page_is_mtl(page):
            novel.is_mtl = True

        # Ensure post indexes exist for link resolution.
        self._ensure_post_indexes()
        # Allow bounded slug/ID API fallback only when reading a specific novel.
        # Catalog probing (_is_novel_page) stays index-only to avoid network spam.
        self._allow_slug_fallback = True
        links = self._extract_chapter_links(content)
        if not links:
            raise LNException(f"No on-site chapter links found for {novel.url}")

        novel.volumes = []
        novel.chapters = []

        # Build volumes in order of first appearance.
        vol_ids: dict[str, int] = {}

        def ensure_volume(label: str | None) -> int:
            key = label or "__default__"
            if key in vol_ids:
                return vol_ids[key]
            vid = len(novel.volumes) + 1
            vol_ids[key] = vid
            vol_title = label if label else novel.title
            novel.add_volume(id=vid, title=vol_title)
            return vid

        for url, ch_title, vol_label in links:
            vid = ensure_volume(vol_label)
            novel.add_chapter(url=url, title=ch_title, volume=vid)

    def download_chapter(self, chapter: Chapter) -> None:
        try:
            content = self._fetch_post_content(chapter.url)
        except LNException:
            # Fall back to fetching the actual page HTML.
            content = ""

        if content.strip() and _is_locked_body(content):
            logger.info("Skipping locked chapter body: %s", chapter.url)
            raise LNException(chapter.url)

        if not content.strip():
            # Fallback to fetching the actual page HTML.
            resp = None
            try:
                resp = self.scraper.get(chapter.url, timeout=30)
            except LNException as e:
                self._raise_if_locked_html(chapter.url, e)
                raise LNException(f"Failed to fetch chapter: {chapter.url}") from e
            html = resp.text or ""
            if _is_locked_body(html):
                logger.info("Skipping locked chapter body: %s", chapter.url)
                raise LNException(chapter.url)
            soup = self.scraper.get_soup(chapter.url)
            tag = soup.select_one(
                "div.entry-content, .wp-block-post-content, article, .post-content"
            )
            if tag is None:
                raise LNException(f"No chapter body at {chapter.url}")
            if _is_locked_body(str(tag)):
                logger.info("Skipping locked chapter body: %s", chapter.url)
                raise LNException(chapter.url)
            chapter.body = self.cleaner.extract_contents(tag)
            return

        soup = self.scraper.make_soup(content)
        body = soup.body or soup

        # Drop common trailing promo/share junk.
        for junk in body.select(
            ".sharedaddy, .jp-relatedposts, .wpcnt, #jp-post-flair, "
            ".wp-block-buttons, .wp-block-jetpack-subscriptions, "
            ".wp-block-group.is-layout-constrained"
        ):
            junk.decompose()

        # Remove promo/nav/author-note tail blocks.
        for el in list(body.find_all(["p", "h2", "h3", "h4", "div", "hr"])):
            text = squash_html_text(el.get_text(" ", strip=True))
            if not text:
                continue
            low = text.casefold()
            low_norm = _norm_apos(low)

            # Stop at "Table of Contents / Next Chapter / Previous Chapter" nav block
            # when it appears near the end as a navigation cluster.
            if _NAV_LINE_RE.match(text):
                # If it's a pure nav line, remove it; don't break the whole body
                # unless it's clearly a footer nav.
                el.decompose()
                continue

            # Repeated promo footer lines (evidence-based).
            if _FOOTER_LINE_RE.match(text):
                # Remove this and following siblings (usually footer tail).
                for sib in list(el.tag.find_all_next()) if el.tag is not None else []:
                    sib.decompose()
                el.decompose()
                break

            # "T/N:" / "NOTE:" / "TC:" blocks are translator notes; keep them
            # unless they are followed only by promo/footer. We only strip the
            # explicit promo lines above.

            # Author's box / editor / patreon/discord tail blocks.
            if low_norm.startswith(("author's box", "authors box")):
                for sib in list(el.tag.find_all_next()) if el.tag is not None else []:
                    sib.decompose()
                el.decompose()
                break
            if "join our discord" in low or "join my discord" in low:
                # Often a promo line; remove it and following promo siblings.
                for sib in list(el.tag.find_all_next()) if el.tag is not None else []:
                    sib.decompose()
                el.decompose()
                break

        # Remove nav-only paragraphs left behind.
        for el in list(body.find_all(["p", "div", "span"])):
            t = squash_html_text(el.get_text(" ", strip=True))
            if t and _NAV_LINE_RE.match(t):
                el.decompose()

        # Remove empty links to discord/patreon that may remain.
        for a in list(body.find_all("a", href=True)):
            href = str(a.get("href") or "")
            if re.search(
                r"discord\.gg|patreon\.com|ko-fi\.com|buymeacoffee\.com",
                href,
                re.IGNORECASE,
            ):
                text = squash_html_text(a.get_text(" ", strip=True))
                if not text or len(text) < 60:
                    # Remove the link but keep surrounding text if meaningful.
                    parent = a.parent
                    a.decompose()
                    if (
                        parent is not None
                        and parent.name in {"p", "div", "span"}
                        and not squash_html_text(parent.get_text(" ", strip=True))
                    ):
                        parent.decompose()

        chapter.body = self.cleaner.extract_contents(body)
