"""Serene & Tranquil (sereneandtranquil.wordpress.com) — English fan
translations of Chinese web/light novels hosted on a WordPress.com blog.

Chapters are WordPress *pages* (some child pages under a novel index page,
some top-level pages) and, for some novels, dated WordPress *posts* linked
from the novel index page's table of contents. The index page TOC gives the
reading order; child/top-level chapter pages fill in gaps when the TOC is
stale or incomplete. Only on-site chapter links are followed (off-site hosts
such as fantasy-books.live / other blogs are not read). The site has no
search API, so the small catalog is built once per crawler instance from the
pages API and kept in memory; search reads only that catalog.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, Iterable
from urllib.parse import unquote, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_HOST = "sereneandtranquil.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_PAGE_FIELDS = "ID,title,URL,slug,content,parent,type,status,password"
_POST_FIELDS = "ID,title,URL,slug,content,type,status,password,date"
_MAX_PAGES = 5
_CATALOG_VERSION = 2
_MIN_CATALOG = 3

# Dated WordPress post URL on this host.
_POST_PATH_RE = re.compile(r"^/\d{4}/\d{2}/\d{2}/[^/]+/?$")

# Obvious non-novel/meta top-level pages.
_NON_NOVEL_PAGE_RE = re.compile(
    r"^(?:home|blog|about(?:-us)?|contact|masterlist|donat(?:e|ions)?|support|faq)$",
    re.IGNORECASE,
)
_NON_NOVEL_TITLE_RE = re.compile(
    r"^(?:home|blog|about\s+us|contact|masterlist|donations?)$",
    re.IGNORECASE,
)

# A page slug that looks like a chapter (not a novel index).
_CHAPTER_SLUG_RE = re.compile(
    r"(?:chapter|ch|episode|ep|prologue|epilogue|interlude|extra)[-_]?\d+",
    re.IGNORECASE,
)

# Chapter-like marker in a title/label.
_CHAPTER_MARK_RE = re.compile(
    r"\b(?:chapter|ch\.?\s*\d|episode|ep\.?\s*\d|prologue|epilogue|interlude"
    r"|afterword|finale|extra\b|part\s+\d+)\b",
    re.IGNORECASE,
)

# Metadata labels on index pages.
_ALT_LABEL_RE = re.compile(
    r"^(?:alternative\s*names?|alt(?:ernate)?\s*names?|alternative\s*name"
    r"|native\s*titles?|original\s*titles?|also\s*known\s+as)\s*[:：]?\s*(.*)$",
    re.IGNORECASE,
)
_AUTHOR_LABEL_RE = re.compile(
    r"^(?:original\s+author|author|raw\s+author)\s*[:：]?\s*(.*)$",
    re.IGNORECASE,
)
_STATUS_LABEL_RE = re.compile(r"^status\s*[:：]?\s*(.*)$", re.IGNORECASE)
_TAGS_LABEL_RE = re.compile(r"^(?:tags?|genre)\s*[:：]?\s*(.*)$", re.IGNORECASE)
_CATEGORY_LABEL_RE = re.compile(r"^category\s*[:：]?\s*(.*)$", re.IGNORECASE)
_TRANSLATOR_LABEL_RE = re.compile(
    r"^(?:translator(?:\(s\))?(?:/translation\s+group)?|translation\s+group"
    r"|translated\s+by)\s*[:：]?\s*(.*)$",
    re.IGNORECASE,
)

_SYN_START_RE = re.compile(
    r"^(?:synopsis|description|summary)\s*[:：]?\s*(.*)$",
    re.IGNORECASE,
)
_SYN_STOP_RE = re.compile(
    r"^(?:table\s+of\s+contents|toc\b|list\s+of\s+chapters|chapter['’\u02bc]?s?\s+list"
    r"|chapters?\s*list|list\s+of\s+episodes|index\b|contents\b"
    r"|pending\s+sponsored\s+chapter|sponsored\s+chapters?"
    r"|support\b|donat(?:e|ions?)\b|patreon\b|ko-?fi\b|buy\s+me\s+a\s+coffee\b"
    r"|join\s+my\s+discord|discord\b"
    r"|raws?\b|raw\s+link\b|source\b|links?\b|notes?\b"
    r"|release\s+schedule\b|schedule\b|warning\b|disclaimer\b)\s*[:：]?$",
    re.IGNORECASE,
)
_META_LINE_RE = re.compile(
    r"^(?:original\s+author|raw\s+author|author|alternative\s*names?|alt(?:ernate)?\s*names?"
    r"|native\s*titles?|original\s*titles?|also\s*known\s+as"
    r"|category|tags?|genre|status|translator(?:\(s\))?(?:/translation\s+group)?"
    r"|translation\s+group|translated\s+by|source|raws?|raw\s+link"
    r"|chapters?\s*[:：]|release\s+schedule|rating|artist|editor"
    r"|novelupdates|nu\s*[:：]|nu\s+link)\s*[:：]",
    re.IGNORECASE,
)

_STATUS_ONGOING_RE = re.compile(r"\b(?:ongoing|in\s+progress|on-?going|updating)\b", re.IGNORECASE)
_STATUS_COMPLETED_RE = re.compile(r"\b(?:completed?|finished|complete)\b", re.IGNORECASE)
_STATUS_DROPPED_RE = re.compile(
    r"\b(?:dropped|cancelled|canceled|abandoned|discontinued)\b", re.IGNORECASE
)
_STATUS_HIATUS_RE = re.compile(r"\b(?:hiatus|on\s+hold)\b", re.IGNORECASE)

_COVER_BAD_RE = re.compile(
    r"logo|icon|avatar|gravatar|blavatar|placeholder|site-icon|cropped-|"
    r"kofi|ko-fi|buymeacoffee|buy-me-a-coffee|paypal|donat(?:e|ion)"
    r"|support[-_]?button|become[-_]?a[-_]?patron|patreon[-_]?button|discord",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(r"-(\d{2,4})x(\d{2,4})(\.[a-z0-9]+)$", re.IGNORECASE)

# Announcement/stub posts (not chapter content).
_STUB_RE = re.compile(
    r"\b(?:is\s+now\s+(?:available|here|up|out|released)|now\s+available|"
    r"chapter\s+\d+\s+is\s+up|has\s+been\s+released)\b",
    re.IGNORECASE,
)

# Trailing editorial/status badges on chapter titles.
_TITLE_BADGE_RE = re.compile(
    r"\s*[\[(]\s*(?:unedited|edited|draft|wip|ongoing|completed?|dropped|hiatus"
    r"|on\s*hold|new|updated?)\s*[\])]\s*$",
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


def norm_key(text: str | None) -> str:
    return squash_html_text(text).casefold()


def _slug(text: str) -> str:
    return unquote(urlparse(text or "").path).rstrip("/").rsplit("/", 1)[-1]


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
        parsed = urlparse(url or "")
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if host not in {_HOST, "www." + _HOST}:
        return False
    return bool(_POST_PATH_RE.match(parsed.path or ""))


def _same_host(url: str) -> bool:
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return host in {_HOST, "www." + _HOST}


def _url_dedupe_key(url: str) -> str:
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return unquote(url or "").strip().lower()
    host = (parsed.hostname or "").lower()
    path = unquote(parsed.path or "/").lower()
    if not path.endswith("/"):
        path += "/"
    return f"https://{host}{path}"


def _normalize_url(url: str) -> str:
    p = urlparse(url or "")
    path = unquote(p.path or "/")
    if not path.endswith("/"):
        path += "/"
    return f"https://{_HOST}{path}"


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


def _extract_chapter_number(*parts: str) -> int | None:
    for part in parts:
        if not part:
            continue
        m = re.search(
            r"\b(?:chapter|ch|episode|ep)\.?\s*(\d+(?:\.\d+)?)\b",
            part,
            re.IGNORECASE,
        )
        if m:
            try:
                return int(float(m.group(1)))
            except ValueError:
                continue
    return None


def _slug_prefix(slug: str) -> str | None:
    """Return the slug prefix before a trailing chapter/number marker."""
    s = (slug or "").strip().lower()
    m = re.search(
        r"^(.*?)(?:chapter|ch|episode|ep|prologue|epilogue|interlude|extra)"
        r"[-_]?\d+(?:[-_].*)?$",
        s,
        re.IGNORECASE,
    )
    if m:
        prefix = m.group(1).strip("-_")
        if prefix:
            return prefix
    return None


def _is_meta_line(text: str) -> bool:
    return bool(
        re.match(
            r"^(?:original\s+author|raw\s+author|author)\s*[:：]"
            r"|^(?:alternative\s*names?|alt(?:ernate)?\s*names?|alternative\s*name"
            r"|native\s*titles?|original\s*titles?|also\s*known\s+as)\s*[:：]?"
            r"|^(?:category|tags?|genre|status)\s*[:：]"
            r"|^(?:translator(?:\(s\))?(?:/translation\s+group)?|translation\s+group|translated\s+by)\s*[:：]"
            r"|^(?:source|raws?|raw\s+link)\s*[:：]"
            r"|^(?:novelupdates|nu\s+link|nu)\s*[:：]"
            r"|^(?:release\s+schedule|rating|chapters?|editor|artist)\s*[:：]",
            text,
            re.IGNORECASE,
        )
    )


def _is_boilerplate_line(text: str) -> bool:
    low = text.casefold().strip()
    if not low:
        return True
    if low.startswith(("support us in patreon", "support us on patreon")):
        return True
    if low in {"support:", "support", "patreon"}:
        return True
    return bool(low.startswith("pending sponsored chapter"))


def _clean_chapter_title(label: str, novel_title: str = "") -> str:
    raw = squash_html_text(label)
    if not raw:
        return ""
    # Split at chapter marker, keeping the marker.
    m = re.search(
        r"(?=(?:volume\s+\d+\s+)?(?:chapter|ch\.?\s*\d|episode|ep\.?\s*\d|"
        r"prologue|epilogue|interlude|afterword|finale|extra\b|part\s+\d+))",
        raw,
        re.IGNORECASE,
    )
    if m and m.start() > 0:
        rest = raw[m.start() :].strip(" -\u2013\u2014:")
        if rest:
            raw = rest
    # If the whole thing is "<novel> - Chapter N", try stripping the novel prefix.
    if novel_title:
        nt = norm_key(novel_title)
        nr = norm_key(raw)
        if nt and nr.startswith(nt):
            # Strip by locating the chapter marker in the original.
            m2 = re.search(
                r"[\u2013\u2014\-:]\s*(?=(?:chapter|ch\.?\s*\d|episode|prologue|"
                r"epilogue|interlude|afterword|finale|extra\b|part\s+\d+))",
                raw,
                re.IGNORECASE,
            )
            if m2:
                rest = raw[m2.end() :].strip()
                if rest:
                    raw = rest
    # Remove trailing editorial badges.
    raw = _TITLE_BADGE_RE.sub("", raw).strip()
    raw = _TITLE_BADGE_RE.sub("", raw).strip()
    return raw


def _status_from_values(values: list[str]) -> NovelStatus | None:
    if not values:
        return None
    # Prefer definitive terminal states when multiple signals exist.
    has_completed = any(_STATUS_COMPLETED_RE.search(v) for v in values)
    has_dropped = any(_STATUS_DROPPED_RE.search(v) for v in values)
    has_hiatus = any(_STATUS_HIATUS_RE.search(v) for v in values)
    has_ongoing = any(_STATUS_ONGOING_RE.search(v) for v in values)
    if has_dropped:
        return NovelStatus.cancelled
    if has_completed:
        return NovelStatus.completed
    if has_hiatus:
        return NovelStatus.hiatus
    if has_ongoing:
        return NovelStatus.ongoing
    return None


def _is_locked_body(html: str) -> bool:
    """True when the post/page body is a real lock gate, not story text."""
    if not html or not html.strip():
        return False
    lower = html.lower()
    if "post-password-form" in lower or "pwbox-" in lower:
        return True
    text = squash_html_text(re.sub(r"<[^>]+>", " ", html))
    if not text:
        return False
    if re.search(r"this\s+(?:content|post)\s+is\s+password[- ]protected", text, re.IGNORECASE):
        return True
    return len(text) < 300 and bool(
        re.search(
            r"\b(?:this\s+(?:chapter|post|content)\s+is\s+(?:locked|private|for\s+members)"
            r"|members?\s+only|patreon\s+only|vip\s+only|paid\s+(?:chapter|content)"
            r"|unlock\s+(?:this|the)\s+chapter)\b",
            text,
            re.IGNORECASE,
        )
    )


def _is_stub_body(html: str) -> bool:
    """True for announcement stubs like 'Chapter X is now available!'."""
    if not html or not html.strip():
        return False
    text = squash_html_text(re.sub(r"<[^>]+>", " ", html))
    if not text:
        return False
    words = text.split()
    return len(words) < 40 and bool(_STUB_RE.search(text))


class SereneAndTranquilCrawler(CrawlerTemplate):
    can_search = True
    base_url = ["https://sereneandtranquil.wordpress.com/"]
    language = "en"

    def initialize(self) -> None:
        self._pages_cache: list[dict[str, Any]] | None = None
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._page_content_cache: dict[str, str] = {}
        self._post_content_cache: dict[str, str] = {}

    # -- API ------------------------------------------------------------- #

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = _API + path
        if params:
            from urllib.parse import urlencode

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

    def _fetch_post_content(self, url: str) -> str:
        cached = self._post_content_cache.get(url)
        if cached is not None:
            return cached
        slug = _slug(url)
        if not slug:
            raise LNException(f"Cannot resolve chapter slug: {url}")
        data = self._get(
            f"/posts/slug:{slug}",
            {"fields": _POST_FIELDS},
        )
        if not isinstance(data, dict) or not data.get("ID"):
            raise LNException(f"Chapter post not found: {url}")
        content = str(data.get("content") or "")
        self._post_content_cache[url] = content
        return content

    # -- page helpers ---------------------------------------------------- #

    @staticmethod
    def _page_id(page: dict[str, Any]) -> int | None:
        pid = page.get("ID")
        return int(pid) if isinstance(pid, int) else None

    @staticmethod
    def _parent_id(page: dict[str, Any]) -> int | None:
        par = page.get("parent")
        if isinstance(par, dict):
            pid = par.get("ID")
            return int(pid) if isinstance(pid, int) else None
        if isinstance(par, int) and par:
            return par
        return None

    def _page_by_id(self, page_id: int) -> dict[str, Any] | None:
        for page in self._fetch_pages():
            if self._page_id(page) == page_id:
                return page
        return None

    def _pages_by_slug(self, slug: str) -> list[dict[str, Any]]:
        want = (slug or "").strip().lower()
        if not want:
            return []
        return [p for p in self._fetch_pages() if str(p.get("slug") or "").lower() == want]

    def _find_page(self, url: str) -> dict[str, Any] | None:
        want = _slug(url)
        want_url = _normalize_url(url)
        # Prefer exact URL match.
        for page in self._fetch_pages():
            if _normalize_url(str(page.get("URL") or "")) == want_url:
                return page
        # Fallback: unique slug match.
        matches = self._pages_by_slug(want)
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            logger.warning("Ambiguous page slug %r (%d matches)", want, len(matches))
        # Last resort: fetch by slug as a page.
        if want:
            data = self._get(
                f"/posts/slug:{want}",
                {"type": "page", "fields": _PAGE_FIELDS},
            )
            if isinstance(data, dict) and data.get("ID"):
                return data
        return None

    def _resolve_page_by_url(self, url: str) -> dict[str, Any] | None:
        return self._find_page(url)

    # -- novel discovery ------------------------------------------------- #

    @staticmethod
    def _is_meta_page(page: dict[str, Any]) -> bool:
        slug = str(page.get("slug") or "").strip().lower()
        title = squash_html_text(str(page.get("title") or ""))
        if not slug or not title:
            return True
        return bool(_NON_NOVEL_PAGE_RE.match(slug) or _NON_NOVEL_TITLE_RE.match(title))

    @staticmethod
    def _is_chapter_like_page(page: dict[str, Any]) -> bool:
        slug = str(page.get("slug") or "")
        title = str(page.get("title") or "")
        if _CHAPTER_SLUG_RE.search(slug):
            return True
        # Title like "HH – Chapter 1" / "YMPCD - Chapter 1". Avoid false
        # positives on index pages: require the slug to look chapter-ish or the
        # title to start with an abbreviation followed by a chapter marker.
        return bool(
            re.search(
                r"(?:chapter|episode|ch\.?)\s*\d+",
                title,
                re.IGNORECASE,
            )
            and len(squash_html_text(title)) < 120
            and (
                _CHAPTER_SLUG_RE.search(slug)
                or re.match(
                    r"^[A-Za-z0-9][\w'.-]{0,20}\s*[\u2013\u2014\-:]\s*(?:chapter|episode|ch\.?)\s*\d+",
                    squash_html_text(title),
                    re.IGNORECASE,
                )
            )
        )

    def _extract_toc_links(
        self, html: str, index_page: dict[str, Any] | None = None
    ) -> list[tuple[str, str]]:
        """Return (url, label) for on-site chapter links in TOC order."""
        soup = self.scraper.make_soup(html or "")
        seen: set[str] = set()
        items: list[tuple[str, str]] = []
        index_url = ""
        index_slug = ""
        index_id = None
        if index_page:
            index_url = _normalize_url(str(index_page.get("URL") or ""))
            index_slug = str(index_page.get("slug") or "").lower()
            index_id = self._page_id(index_page)

        for a in soup.find_all("a", href=True):
            href = str(a.get("href") or "").strip()
            if not href:
                continue
            if not _same_host(href):
                continue
            norm = _normalize_url(href)
            slug = _slug(href).lower()
            if not slug:
                continue
            # Skip self / meta links.
            if norm == index_url:
                continue
            if not _is_post_url(href) and slug == index_slug:
                continue
            if _NON_NOVEL_PAGE_RE.match(slug):
                continue

            is_post = _is_post_url(href)
            canonical = norm
            if not is_post:
                # Known page?
                page_matches = self._pages_by_slug(slug)
                target_page: dict[str, Any] | None = None
                if len(page_matches) == 1:
                    target_page = page_matches[0]
                elif len(page_matches) > 1:
                    # Ambiguous slug: only accept exact URL match.
                    exact = [
                        p for p in page_matches if _normalize_url(str(p.get("URL") or "")) == norm
                    ]
                    if len(exact) == 1:
                        target_page = exact[0]
                    else:
                        continue
                else:
                    # Unknown on-site URL; skip (could be a shortlink to something else).
                    continue
                if target_page is None:
                    continue
                # Don't treat the index page as a chapter.
                if self._page_id(target_page) == index_id:
                    continue
                # Skip meta pages.
                if self._is_meta_page(target_page):
                    continue
                canonical = _normalize_url(str(target_page.get("URL") or norm))

            key = _url_dedupe_key(canonical)
            if key in seen:
                continue
            label = squash_html_text(a.get_text(" ", strip=True))
            if not label:
                continue
            # Skip obvious non-chapter labels.
            if label.casefold() in {
                "sereneandtranquil",
                "home",
                "patreon",
                "raw",
                "source",
            }:
                continue
            seen.add(key)
            items.append((canonical, label))
        return items

    def _child_chapter_pages(self, page: dict[str, Any]) -> list[dict[str, Any]]:
        pid = self._page_id(page)
        if pid is None:
            return []
        children = [p for p in self._fetch_pages() if self._parent_id(p) == pid]
        # Keep only chapter-like children (avoid accidental sub-pages).
        out = [
            p
            for p in children
            if self._is_chapter_like_page(p)
            or _CHAPTER_MARK_RE.search(squash_html_text(str(p.get("title") or "")))
        ]
        # If that filtered everything but there are children, keep children that aren't meta.
        if not out and children:
            out = [p for p in children if not self._is_meta_page(p)]
        return out

    def _is_novel_index_page(self, page: dict[str, Any]) -> bool:
        if self._parent_id(page) is not None:
            return False
        if self._is_meta_page(page):
            return False
        if self._is_chapter_like_page(page):
            return False
        content = str(page.get("content") or "")
        toc_links = self._extract_toc_links(content, page)
        if len(toc_links) >= 2:
            return True
        children = self._child_chapter_pages(page)
        return len(children) >= 2

    # -- metadata -------------------------------------------------------- #

    @staticmethod
    def _page_title(page: dict[str, Any]) -> str:
        title = squash_html_text(str(page.get("title") or ""))
        title = re.sub(
            r"\s*\((?:W\.?\s*I\.?\s*P\.?|Work\s+in\s+Progress|Ongoing|Dropped|Completed?)\)\s*$",
            "",
            title,
            flags=re.IGNORECASE,
        ).strip()
        return title

    @staticmethod
    def _parse_meta_fields(lines: list[str]) -> dict[str, list[str]]:
        """Extract labeled metadata values from index-page lines."""
        out: dict[str, list[str]] = {
            "author": [],
            "alt": [],
            "status": [],
            "tags": [],
            "translator": [],
        }
        i = 0
        while i < len(lines):
            line = lines[i]
            m_alt = _ALT_LABEL_RE.match(line)
            if m_alt:
                val = squash_html_text(m_alt.group(1))
                if val:
                    out["alt"].append(val)
                else:
                    j = i + 1
                    while j < len(lines) and j <= i + 2:
                        nxt = lines[j]
                        if (
                            not nxt
                            or _META_LINE_RE.match(nxt)
                            or _SYN_START_RE.match(nxt)
                            or _SYN_STOP_RE.match(nxt)
                        ):
                            break
                        out["alt"].append(nxt)
                        j += 1
                        break
                i += 1
                continue

            m_author = _AUTHOR_LABEL_RE.match(line)
            if m_author:
                val = squash_html_text(m_author.group(1))
                if val:
                    out["author"].append(val)
                else:
                    if i + 1 < len(lines):
                        nxt = lines[i + 1]
                        if (
                            nxt
                            and not _META_LINE_RE.match(nxt)
                            and not _SYN_START_RE.match(nxt)
                            and not _SYN_STOP_RE.match(nxt)
                        ):
                            out["author"].append(nxt)
                i += 1
                continue

            m_status = _STATUS_LABEL_RE.match(line)
            if m_status:
                val = squash_html_text(m_status.group(1))
                if val:
                    out["status"].append(val)
                else:
                    if i + 1 < len(lines):
                        nxt = lines[i + 1]
                        if (
                            nxt
                            and not _META_LINE_RE.match(nxt)
                            and not _SYN_START_RE.match(nxt)
                            and not _SYN_STOP_RE.match(nxt)
                        ):
                            out["status"].append(nxt)
                i += 1
                continue

            m_tags = _TAGS_LABEL_RE.match(line)
            if m_tags:
                val = squash_html_text(m_tags.group(1))
                if val:
                    out["tags"].append(val)
                else:
                    if i + 1 < len(lines):
                        nxt = lines[i + 1]
                        if (
                            nxt
                            and not _META_LINE_RE.match(nxt)
                            and not _SYN_START_RE.match(nxt)
                            and not _SYN_STOP_RE.match(nxt)
                        ):
                            out["tags"].append(nxt)
                i += 1
                continue

            m_tr = _TRANSLATOR_LABEL_RE.match(line)
            if m_tr:
                val = squash_html_text(m_tr.group(1))
                if val:
                    out["translator"].append(val)
                else:
                    if i + 1 < len(lines):
                        nxt = lines[i + 1]
                        if (
                            nxt
                            and not _META_LINE_RE.match(nxt)
                            and not _SYN_START_RE.match(nxt)
                            and not _SYN_STOP_RE.match(nxt)
                        ):
                            out["translator"].append(nxt)
                i += 1
                continue

            i += 1
        return out

    def _page_authors(self, meta: dict[str, list[str]]) -> list[str]:
        authors: list[str] = []
        for raw in meta.get("author", []):
            val = squash_html_text(raw)
            val = re.sub(r"^by\s+", "", val, flags=re.IGNORECASE).strip()
            if not val or val.casefold() in {"n/a", "na", "none", "unknown", "-", "?"}:
                continue
            # Split on common separators but keep single CJK names intact.
            parts = re.split(r"\s*[,/&]\s*|\s+and\s+", val)
            for part in parts:
                name = part.strip()
                if name and name.casefold() not in {
                    "n/a",
                    "na",
                    "none",
                    "unknown",
                    "-",
                    "?",
                }:
                    authors.append(name)
        # Deduplicate preserving order.
        seen: set[str] = set()
        out: list[str] = []
        for a in authors:
            k = a.casefold()
            if k not in seen:
                seen.add(k)
                out.append(a)
        return out

    def _page_alt_titles(self, meta: dict[str, list[str]], *, novel_title: str = "") -> list[str]:
        novel_norm = norm_key(novel_title)
        out: list[str] = []
        seen: set[str] = set()
        for raw in meta.get("alt", []):
            val = squash_html_text(raw)
            if not val or val.casefold() in {"n/a", "none", "unknown", "-", "?"}:
                continue
            parts = re.split(r"\s*[;|/]\s*|\s*,\s*(?=[^\d])", val)
            for part in parts:
                name = part.strip(" \t-–—:;|/")
                if not name or name.casefold() in {"n/a", "none", "unknown", "-", "?"}:
                    continue
                k = norm_key(name)
                if not k or k == novel_norm or k in seen:
                    continue
                seen.add(k)
                out.append(name)
        return out

    def _page_tags(self, meta: dict[str, list[str]]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in meta.get("tags", []):
            for part in re.split(r"\s*[,/|]\s*", squash_html_text(raw)):
                tag = part.strip()
                if not tag:
                    continue
                if tag.casefold() in {
                    "chinese novel",
                    "japanese novel",
                    "korean novel",
                    "web novel",
                    "light novel",
                    "novel",
                    "n/a",
                    "none",
                    "-",
                }:
                    continue
                k = tag.casefold()
                if k in seen:
                    continue
                seen.add(k)
                out.append(tag)
        return out

    def _page_translators(self, meta: dict[str, list[str]]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in meta.get("translator", []):
            val = squash_html_text(raw)
            if not val or val.casefold() in {"n/a", "none", "unknown", "-", "?"}:
                continue
            # Skip if it's just the site name/link text noise.
            parts = re.split(r"\s*[,/&]\s*|\s+and\s+", val)
            for part in parts:
                name = part.strip()
                if not name or name.casefold() in {"n/a", "none", "unknown", "-", "?"}:
                    continue
                k = name.casefold()
                if k in seen:
                    continue
                seen.add(k)
                out.append(name)
        return out

    def _page_status(self, meta: dict[str, list[str]], lines: list[str]) -> NovelStatus | None:
        values = list(meta.get("status", []))
        # Also scan for explicit "Status: Dropped" style lines not caught as label+value.
        for line in lines[:60]:
            m = _STATUS_LABEL_RE.match(line)
            if m and squash_html_text(m.group(1)):
                values.append(squash_html_text(m.group(1)))
        return _status_from_values(values)

    def _is_valid_cover_url(self, url: str) -> bool:
        """Reject obviously broken remote covers (best-effort)."""
        # Local Photon proxy of a non-WordPress upload is often stale.
        m = re.match(r"^https://i\d\.wp\.com/([^/]+)/(.+)$", url)
        if m and not m.group(1).lower().endswith(".wordpress.com"):
            try:
                resp = self.scraper.get(
                    url,
                    timeout=10,
                    allow_redirects=True,
                    headers={"Accept": "image/*,*/*;q=0.8"},
                )
                status = getattr(resp, "status_code", 200)
                if status >= 400:
                    return False
                content_type = str(getattr(resp, "headers", {}).get("content-type", ""))
                if content_type and content_type.lower().startswith("text/html"):
                    return False
            except Exception:  # noqa: BLE001 -- best-effort cover validation
                return False
        return True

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
            if not url:
                continue
            if not self._is_valid_cover_url(url):
                logger.info("Skipping unreachable cover image: %s", url)
                continue
            return url
        return None

    def _extract_synopsis(self, soup: Any) -> str | None:
        # Build text blocks with a simple kind marker.
        blocks: list[tuple[str, str]] = []
        for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li"]):
            text = squash_html_text(el.get_text(" ", strip=True))
            if not text:
                continue
            has_chapter_link = False
            has_any_link = False
            for a in el.find_all("a", href=True):
                has_any_link = True
                href = str(a.get("href") or "")
                if _same_host(href) and (_is_post_url(href) or self._pages_by_slug(_slug(href))):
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
                start_idx = i
                rest = squash_html_text(text[m.end() :])
                first_line = rest
                break
            if re.match(
                r"^(?:synopsis|description|summary)\s*[:：]?\s*$",
                text,
                re.IGNORECASE,
            ):
                start_idx = i
                first_line = ""
                break

        out: list[str] = []
        if start_idx is not None:
            if first_line:
                out.append(first_line)
            for kind, text in blocks[start_idx + 1 :]:
                if kind == "link":
                    break
                if kind == "linked" and _CHAPTER_MARK_RE.search(text):
                    break
                if _SYN_STOP_RE.match(text):
                    break
                if re.match(
                    r"^(?:list\s+of\s+chapters|table\s+of\s+contents)\s*[:：]?$",
                    text,
                    re.IGNORECASE,
                ):
                    break
                if re.match(r"^pending\s+sponsored\s+chapter", text, re.IGNORECASE):
                    break
                if re.match(r"^support\s*[:：]?$", text, re.IGNORECASE):
                    # "Support:" followed by patreon boilerplate is a stop.
                    break
                if _is_meta_line(text):
                    continue
                if len(text) < 2:
                    continue
                out.append(text)
                if sum(len(x) for x in out) > 4000:
                    break
        else:
            # No explicit synopsis label: take text before TOC/meta/chapters.
            seen_meta = False
            skip_alt_value = False
            for kind, text in blocks:
                if kind == "link":
                    if out:
                        break
                    continue
                if _SYN_STOP_RE.match(text):
                    if out:
                        break
                    # "Support:" / "List of Chapters:" before any synopsis means skip.
                    continue
                if re.match(r"^pending\s+sponsored\s+chapter", text, re.IGNORECASE):
                    if out:
                        break
                    continue
                if re.match(r"^support\s*[:：]?$", text, re.IGNORECASE):
                    if out:
                        break
                    continue
                if _is_meta_line(text):
                    seen_meta = True
                    if re.match(
                        r"^(?:alternative\s*names?|alt(?:ernate)?\s*names?|alternative\s*name"
                        r"|category|tags?|genre|translator(?:\(s\))?(?:/translation\s+group)?"
                        r"|translation\s+group|original\s+author|author|status|source)\s*[:：]?\s*$",
                        text,
                        re.IGNORECASE,
                    ):
                        skip_alt_value = True
                    continue
                if skip_alt_value:
                    # Value of a label-only metadata line.
                    skip_alt_value = False
                    continue
                if kind == "h1":
                    continue
                # Skip short non-synopsis noise at the top.
                if not out and not seen_meta and len(text) < 25:
                    continue
                out.append(text)
                if sum(len(x) for x in out) > 4000:
                    break

        cleaned: list[str] = []
        for line in out:
            if _is_boilerplate_line(line):
                if cleaned:
                    break
                continue
            if re.match(r"^(?:pending\s+sponsored\s+chapter)\b", line, re.IGNORECASE):
                break
            cleaned.append(line)

        result = "\n".join(cleaned).strip()
        # Remove trailing Patreon/support boilerplate that slipped through.
        result = re.sub(
            r"\n*(?:support\s*[:：]?\s*)?(?:support\s+us\s+in\s+patreon!?|patreon)\s*$",
            "",
            result,
            flags=re.IGNORECASE,
        ).strip()
        if len(result) < 10:
            return None
        return result[:4000]

    # -- catalog --------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, Any]]:
        novels: list[dict[str, Any]] = []
        for page in self._fetch_pages():
            if not self._is_novel_index_page(page):
                continue
            content = str(page.get("content") or "")
            soup = self.scraper.make_soup(content)
            title = self._page_title(page)
            if not title:
                continue
            lines = _lines_from_html(content)
            meta = self._parse_meta_fields(lines)
            status = self._page_status(meta, lines)
            authors = self._page_authors(meta)
            novels.append(
                {
                    "title": title,
                    "url": str(page.get("URL") or ""),
                    "slug": str(page.get("slug") or ""),
                    "cover": self._page_cover(soup),
                    "author": ", ".join(authors) if authors else None,
                    "status": status.value if status else None,
                }
            )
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
            out.append(
                SearchResult(
                    title=str(item["title"]),
                    url=str(item["url"]),
                    info=info,
                    cover=item.get("cover") or None,
                )
            )
        return out

    def search(self, query: str) -> Iterable[SearchResult]:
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

    @staticmethod
    def _page_chapter_number(page: dict[str, Any]) -> int | None:
        title = squash_html_text(str(page.get("title") or ""))
        slug = str(page.get("slug") or "")
        return _extract_chapter_number(title, slug)

    def _chapter_number_from_label(self, label: str) -> int | None:
        return _extract_chapter_number(label)

    def _build_pool(
        self, index_page: dict[str, Any], toc_links: list[tuple[str, str]]
    ) -> dict[str, dict[str, Any]]:
        """Pages (not posts) that belong to this novel, keyed by canonical URL."""
        pool: dict[str, dict[str, Any]] = {}
        pool_by_id: dict[int, dict[str, Any]] = {}

        def add(page: dict[str, Any]) -> None:
            pid = self._page_id(page)
            if pid is not None and pid in pool_by_id:
                return
            url = _normalize_url(str(page.get("URL") or ""))
            if not url:
                return
            pool[_url_dedupe_key(url)] = page
            if pid is not None:
                pool_by_id[pid] = page

        for p in self._child_chapter_pages(index_page):
            add(p)

        for url, _label in toc_links:
            if _is_post_url(url):
                continue
            resolved = self._resolve_page_by_url(url)
            if resolved is not None and self._page_id(resolved) != self._page_id(index_page):
                add(resolved)

        # Expand with top-level chapter pages sharing a strong slug prefix.
        prefix_counts: dict[str, int] = {}
        for p in pool.values():
            pref = _slug_prefix(str(p.get("slug") or ""))
            if pref:
                prefix_counts[pref] = prefix_counts.get(pref, 0) + 1
        strong_prefixes = {p for p, c in prefix_counts.items() if c >= 2}
        if strong_prefixes:
            index_id = self._page_id(index_page)
            for p in self._fetch_pages():
                pid = self._page_id(p)
                if pid is not None and pid in pool_by_id:
                    continue
                if pid == index_id:
                    continue
                if self._parent_id(p) is not None:
                    continue
                if self._is_meta_page(p) or not self._is_chapter_like_page(p):
                    continue
                pref = _slug_prefix(str(p.get("slug") or ""))
                if pref and pref in strong_prefixes:
                    add(p)

        return pool

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        self._novel_url = novel.url
        page = self._find_page(self._novel_url)
        if not page:
            raise LNException(f"No novel page found for {self._novel_url}")

        content = str(page.get("content") or "")
        soup = self.scraper.make_soup(content)

        title = self._page_title(page)
        if not title:
            raise LNException(f"Novel page has no title: {self._novel_url}")
        self._novel.title = title

        lines = _lines_from_html(content)
        meta = self._parse_meta_fields(lines)

        authors = self._page_authors(meta)
        if authors:
            self._novel.author = ", ".join(authors)

        cover = self._page_cover(soup)
        if cover:
            self._novel.cover_url = cover

        synopsis = self._extract_synopsis(soup)
        if synopsis:
            self._novel.synopsis = synopsis

        alts = self._page_alt_titles(meta, novel_title=title)
        if alts:
            self._novel.alternative_titles = alts

        tags = self._page_tags(meta)
        if tags:
            self._novel.tags = tags

        status = self._page_status(meta, lines)
        if status is not None:
            self._novel.status = status

        translators = self._page_translators(meta)
        if translators:
            self._novel.translators = translators

        toc_links = self._extract_toc_links(content, page)
        if not toc_links:
            # Fallback: child pages only.
            children = self._child_chapter_pages(page)
            if not children:
                raise LNException(f"No chapter links found for {self._novel_url}")
            toc_links = [
                (_normalize_url(str(p.get("URL") or "")), self._page_title(p)) for p in children
            ]

        pool = self._build_pool(page, toc_links)

        # Index pool pages by chapter number for label-based resolution.
        by_number: dict[int, list[dict[str, Any]]] = {}
        for p in pool.values():
            num = self._page_chapter_number(p)
            if num is None:
                continue
            by_number.setdefault(num, []).append(p)

        used_page_ids: set[int] = set()
        used_urls: set[str] = set()
        chapters: list[tuple[str, str]] = []  # (url, title)
        unresolved = 0

        def add_chapter(url: str, label: str) -> None:
            key = _url_dedupe_key(url)
            if key in used_urls:
                return
            used_urls.add(key)
            ch_title = _clean_chapter_title(label, novel_title=title)
            if not ch_title:
                ch_title = squash_html_text(label)
            chapters.append((url, ch_title))

        for url, label in toc_links:
            label_num = self._chapter_number_from_label(label)
            chosen_url = url
            chosen_page: dict[str, Any] | None = None

            # If the TOC points to a post, prefer a matching pool page when present.
            if _is_post_url(url):
                if label_num is not None:
                    candidates = [
                        p
                        for p in by_number.get(label_num, [])
                        if self._page_id(p) not in used_page_ids
                    ]
                    if len(candidates) == 1:
                        chosen_page = candidates[0]
            else:
                # Page URL: prefer the pool page matching the label number when the
                # linked target clearly disagrees.
                linked_page = pool.get(_url_dedupe_key(url)) or self._resolve_page_by_url(url)
                if linked_page is not None:
                    linked_num = self._page_chapter_number(linked_page)
                    if label_num is not None and linked_num is not None and linked_num != label_num:
                        candidates = [
                            p
                            for p in by_number.get(label_num, [])
                            if self._page_id(p) not in used_page_ids
                        ]
                        if len(candidates) == 1:
                            chosen_page = candidates[0]
                        else:
                            chosen_page = linked_page
                    else:
                        chosen_page = linked_page
                elif label_num is not None:
                    candidates = [
                        p
                        for p in by_number.get(label_num, [])
                        if self._page_id(p) not in used_page_ids
                    ]
                    if len(candidates) == 1:
                        chosen_page = candidates[0]

            if chosen_page is not None:
                chosen_url = _normalize_url(str(chosen_page.get("URL") or chosen_url))
                pid = self._page_id(chosen_page)
                if pid is not None:
                    used_page_ids.add(pid)

            # Skip if the resolved target is still unknown/off-site.
            if not _same_host(chosen_url):
                unresolved += 1
                continue

            add_chapter(chosen_url, label)

        # Merge pool pages not present in TOC (e.g. chapters 21-44 of Hello Heir).
        missing: list[dict[str, Any]] = []
        for p in pool.values():
            pid = self._page_id(p)
            url = _normalize_url(str(p.get("URL") or ""))
            if not url or _url_dedupe_key(url) in used_urls:
                continue
            if pid is not None and pid in used_page_ids:
                continue
            missing.append(p)

        def _chapter_sort_key(p: dict[str, Any]) -> tuple[int, str, str]:
            num = self._page_chapter_number(p)
            slug = str(p.get("slug") or "")
            title_text = squash_html_text(str(p.get("title") or ""))
            return (num if num is not None else 10**9, slug, title_text)

        missing.sort(key=_chapter_sort_key)

        # Insert missing pages by chapter number position when possible.
        def _chapter_num_from_url_title(url: str, ch_title: str) -> int | None:
            return _extract_chapter_number(ch_title, _slug(url))

        for p in missing:
            url = _normalize_url(str(p.get("URL") or ""))
            if not url or _url_dedupe_key(url) in used_urls:
                continue
            pid = self._page_id(p)
            if pid is not None and pid in used_page_ids:
                continue
            label = squash_html_text(str(p.get("title") or "")) or str(p.get("slug") or url)
            ch_title = _clean_chapter_title(label, novel_title=title) or squash_html_text(label)
            num = self._page_chapter_number(p)

            insert_at = len(chapters)
            if num is not None:
                # Place after the last chapter whose number is <= num, but only
                # when the existing list has numeric markers.
                last_le = -1
                for i, (u, t) in enumerate(chapters):
                    n = _chapter_num_from_url_title(u, t)
                    if n is not None and n <= num:
                        last_le = i
                if last_le >= 0:
                    insert_at = last_le + 1
                else:
                    # No numeric anchor found; keep TOC order by appending.
                    insert_at = len(chapters)

            key = _url_dedupe_key(url)
            if key in used_urls:
                continue
            used_urls.add(key)
            chapters.insert(insert_at, (url, ch_title))
            if pid is not None:
                used_page_ids.add(pid)

        if unresolved:
            logger.info(
                "Skipped %d unresolved/off-site TOC link(s) for %s",
                unresolved,
                self._novel_url,
            )

        if not chapters:
            raise LNException(f"No on-site chapters found for {self._novel_url}")

        for idx, (url, ch_title) in enumerate(chapters, 1):
            self._novel.chapters.append(Chapter(id=idx, url=url, title=ch_title, volume=1))

        self._novel.volumes = [Volume(id=1, title=title)]

    def _fetch_page_content(self, url: str) -> str:
        cached = self._page_content_cache.get(url)
        if cached is not None:
            return cached
        # Try cache from pages list.
        page = self._find_page(url)
        if page is not None:
            content = str(page.get("content") or "")
            # Also respect password-protected pages.
            if page.get("password"):
                raise LNException(f"Password-protected chapter: {url}")
            self._page_content_cache[url] = content
            return content
        # Fallback: fetch by slug.
        slug = _slug(url)
        if not slug:
            raise LNException(f"Cannot resolve chapter slug: {url}")
        data = self._get(f"/posts/slug:{slug}", {"type": "page", "fields": _PAGE_FIELDS})
        if isinstance(data, dict) and data.get("ID"):
            if data.get("password"):
                raise LNException(f"Password-protected chapter: {url}")
            content = str(data.get("content") or "")
            self._page_content_cache[url] = content
            return content
        raise LNException(f"Chapter page not found: {url}")

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        url = chapter.url
        if _is_post_url(url):
            content = self._fetch_post_content(url)
        else:
            content = self._fetch_page_content(url)

        if content.strip() and _is_locked_body(content):
            logger.info("Skipping locked chapter body: %s", url)
            raise LNException(url)

        if content.strip() and _is_stub_body(content):
            raise LNException(f"Stub/announcement body, no chapter content: {url}")

        if not content.strip():
            # Fallback to fetching the actual page HTML.
            soup = self.scraper.get_soup(url)
            tag = soup.select_one("div.entry-content, .wp-block-post-content, article, .entry")
            if not tag:
                raise LNException(f"No chapter body at {url}")
            if _is_locked_body(str(tag)):
                logger.info("Skipping locked chapter body: %s", url)
                raise LNException(url)
            return self.cleaner.extract_contents(tag)

        soup = self.scraper.make_soup(content)
        # API content is the post/page body HTML fragment.
        body = soup.body or soup

        # Drop common trailing promo/share junk.
        for junk in body.select(
            ".sharedaddy, .jp-relatedposts, .wpcnt, #jp-post-flair, "
            ".wp-block-buttons, .wp-block-jetpack-subscriptions, "
            ".wp-block-jetpack-like, .wp-block-post-navigation-link"
        ):
            junk.decompose()

        # Remove nav-only paragraphs (e.g. "Prev | TOC | Next").
        nav_re = re.compile(
            r"^(?:[<«\[]+\s*)?(?:prev(?:ious)?|next|toc|table\s+of\s+contents|index)"
            r"(?:\s*[|\-/]\s*(?:prev(?:ious)?|next|toc|table\s+of\s+contents|index))*"
            r"(?:\s*[>»\]]+)?\s*$",
            re.IGNORECASE,
        )
        for el in list(body.find_all(["p", "div", "span"])):
            t = squash_html_text(el.get_text(" ", strip=True))
            if t and nav_re.match(t):
                el.decompose()

        return self.cleaner.extract_contents(body)
