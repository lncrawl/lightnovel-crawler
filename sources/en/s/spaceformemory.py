"""SpaceforMemory (spaceformemory.wordpress.com) — a WordPress.com blog of
human fan translations (English) of Japanese web/light novels, read through the
public WordPress.com REST API (``public-api.wordpress.com/rest/v1.1``).

Novels are WordPress post categories (or index posts linked from the site's
Projects page) whose table-of-contents/index post lists the chapter posts.
Only on-site chapter post links are kept: several novels on the site link some
chapters to other hosts (other translation blogs, Novel Updates) and those
off-site chapters are not read. Index/meta/announcement posts are skipped.
Password-gated or locked chapter bodies are detected at download time and
skipped. The small catalog is built once per crawler instance from the
posts/categories API and kept in memory; search reads only that catalog.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, Iterable
from urllib.parse import unquote, urlparse

from bs4 import BeautifulSoup

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import html_to_lines

logger = logging.getLogger(__name__)

_HOST = "spaceformemory.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_SCAN_FIELDS = "ID,title,URL,slug,date,categories,type,content,password"
_PAGE_FIELDS = "ID,title,URL,slug,content,parent,type"
_CAT_FIELDS = "ID,name,slug,post_count,description,parent"
_MAX_PAGES = 5
_CATALOG_VERSION = 1
_MIN_CATALOG = 3

# A dated WordPress post URL on this host.
_POST_PATH_RE = re.compile(r"^/\d{4}/\d{2}/\d{2}/[^/]+/?$")

# Category slugs that are not novels (site-level non-novel buckets).
_NON_NOVEL_CAT_RE = re.compile(
    r"^(?:uncategorized|announcements?|teasers?|spoilers?|randomness|manga|"
    r"discord[- ]?memories|linked|books|novels|short[- ]?stories)$",
    re.IGNORECASE,
)

# Chapter-like marker in a post title / link label.
_CHAPTER_MARK_RE = re.compile(
    r"\b(?:chapter|ch\.?\s*\d+|part\s+\d+|prologue|epilogue|interlude|"
    r"afterword|finale|side\s+story|extra\b)\b",
    re.IGNORECASE,
)

# Split a title into (novel prefix, chapter label) at the chapter marker.
_PREFIX_SPLIT_RE = re.compile(
    r"\s*[\u2013\u2014\-:]\s*"
    r"(?=(?:volume\s+\d+\s+)?(?:chapter|ch\.?\s*\d+|part\s+\d+|prologue|epilogue|"
    r"interlude|afterword|finale|side\s+story|extra\b))",
    re.IGNORECASE,
)

# Index / TOC post title markers.
_TOC_TITLE_RE = re.compile(r"^(?:toc|table\s+of\s+contents)\s*[:：]", re.IGNORECASE)

# Obvious non-story / meta post titles.
_NON_STORY_TITLE_RE = re.compile(
    r"\b(?:announcement|spoiler\s+alert|has\s+been\s+edited\s+update|"
    r"character\s+intro(?:duction)?(?:\s+and\s+map)?)\b",
    re.IGNORECASE,
)

_VOLUME_LABEL_RE = re.compile(r"^(?:volume|arc|book|season|part)\s+\S+", re.IGNORECASE)

_BAD_COVER_RE = re.compile(
    r"logo|icon|avatar|gravatar|blavatar|placeholder|site-icon|cropped-|"
    r"header|banner|background|kofi|ko-?fi|buymeacoffee|buy-me-a-coffee|"
    r"paypal|patreon|donat(?:e|ion)|support|button|fireworks",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(r"-(\d{2,4})x(\d{2,4})(\.[a-z0-9]+)$", re.IGNORECASE)

# Synopsis / metadata parsing.
_SYN_START_RE = re.compile(
    r"^(?:synopsis|summary|description)\s*[:：]?\s*(.*)$",
    re.IGNORECASE,
)
_SYN_STOP_RE = re.compile(
    r"^(?:chapters?\b|table\s+of\s+contents|toc\b|contents\b|index\b|"
    r"links?\b|raws?\b|raw\s+link\b|translation\b|release\s+schedule\b|notes?\b|"
    r"join\s+my\s+discord|discord\b|ko-?fi\b|patreon\b|buy\s+me\s+a\s+coffee\b|"
    r"support\s+me\b|warning\b|rating\b|tags?\b|genre\b|author\b|status\b|"
    r"original\s+title\b|novelupdates\b|nu\s+link\b|information\b)\s*[:：]?",
    re.IGNORECASE,
)
_META_LINE_RE = re.compile(
    r"^(?:raws?\s*[:：]?|author\s*[:：]|translator\s*[:：]|status\s*[:：]|"
    r"genre\s*[:：]|tags?\s*[:：]|rating\s*[:：]|chapters?\s*[:：]|"
    r"name\s*[:：]|title\s*[:：]|original\s+title\s*[:：]|"
    r"alternative\s+(?:titles?|names?)\s*[:：]|alt(?:ernate)?\s+names?\s*[:：]|"
    r"associated\s+names?\s*[:：]|source\s*[:：]|novelupdates\s*[:：]?|"
    r"nu\s+link\s*[:：]?|release\s+schedule\s*[:：]|artist\s*[:：]|"
    r"wn\s*[:：]|ln\s*[:：]|raw\s+link\s*[:：]?|translated\s+by\s*[:：])",
    re.IGNORECASE,
)
_TOC_STOP_LINE_RE = re.compile(
    r"^(?:table\s+of\s+contents|toc|chapter\s+list|index|chapters?)\s*[:：]?$",
    re.IGNORECASE,
)
_STATUS_COMPLETE_RE = re.compile(r"\b(?:completed?|finished)\b", re.IGNORECASE)
_STATUS_ONGOING_RE = re.compile(r"\b(?:ongoing|updating|in\s+progress|wip)\b", re.IGNORECASE)
_STATUS_HIATUS_RE = re.compile(r"\b(?:hiatus|on\s+hold)\b", re.IGNORECASE)
_STATUS_DROPPED_RE = re.compile(
    r"\b(?:dropped|cancelled|canceled|abandoned|discontinued"
    r"|will\s+not\s+be\s+continued|won'?t\s+be\s+continued)\b",
    re.IGNORECASE,
)
_TRANSLATOR_LINE_RE = re.compile(r"^translated\s+by\s*[:：]\s*(.+)$", re.IGNORECASE)
_RAWS_LABEL_RE = re.compile(r"^~?\s*raws?\s*~?$", re.IGNORECASE)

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
_NAV_RE = re.compile(
    r"^(?:\([^)]{0,40}\)\s*)?"
    r"(?:[<«\[\(]*\s*)?"
    r"(?:(?:previous|prev|next)(?:\s+(?:chapters?(?:\(s\))?|parts?|posts?))?"
    r"|table\s+of\s+contents|toc|index)"
    r"(?:\s*[-–—|/·•]\s*"
    r"(?:(?:previous|prev|next)(?:\s+(?:chapters?(?:\(s\))?|parts?|posts?))?"
    r"|table\s+of\s+contents|toc|index)"
    r")*"
    r"(?:\s*[\]>»\)]*)?"
    r"(?:\s*\([^)]{0,40}\))?"
    r"\s*$",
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


# Site-level index pages we parse for novel discovery (not novels themselves).
_INDEX_PAGE_SLUGS = ("projects", "completed-works")


def _norm(text: str) -> str:
    text = squash_html_text(text).casefold()
    text = text.replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")
    text = re.sub(r"[‐‑‒–—―\-]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _url_path_slug(url: str) -> str:
    return unquote(urlparse(url or "").path).rstrip("/").rsplit("/", 1)[-1]


def _is_same_host(url: str) -> bool:
    try:
        host = (urlparse(url or "").hostname or "").lower()
    except ValueError:
        return False
    return host in {_HOST, "www." + _HOST}


def _is_post_url(url: str) -> bool:
    try:
        p = urlparse(url or "")
    except ValueError:
        return False
    if not _is_same_host(url):
        return False
    return bool(_POST_PATH_RE.match(p.path or ""))


def _normalize_post_url(url: str) -> str:
    p = urlparse(url or "")
    path = unquote(p.path or "/")
    if not path.endswith("/"):
        path += "/"
    return f"https://{_HOST}{path}"


def _img_url(src: str) -> str | None:
    clean = unescape((src or "").strip()).split("?")[0]
    if not clean:
        return None
    if _BAD_COVER_RE.search(clean):
        return None
    sm = _SIZE_RE.search(clean)
    if sm:
        w, h = int(sm.group(1)), int(sm.group(2))
        if w <= 200 and h <= 200:
            return None
    if re.search(r"\.(?:jpe?g|png|webp|gif)$", clean, re.IGNORECASE):
        return wp_photon_url(clean)
    return None


def _is_password(post: dict[str, Any]) -> bool:
    content = str(post.get("content") or "")
    return bool(post.get("password")) or "post-password-form" in content


def _title_of(item: dict[str, Any]) -> str:
    return squash_html_text(str(item.get("title") or ""))


def _cat_slugs(post: dict[str, Any]) -> list[str]:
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


def _word_count(html: str) -> int:
    return len(re.sub(r"<[^>]+>", " ", unescape(html or "")).split())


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
    return len(text) < 300 and bool(_SHORT_LOCK_RE.search(text))


def _strip_toc_prefix(title: str) -> str:
    title = squash_html_text(title)
    title = re.sub(
        r"^(?:toc|table\s+of\s+contents)\s*[:：]\s*",
        "",
        title,
        flags=re.IGNORECASE,
    )
    return title.strip()


def _has_chapter_marker(title: str) -> bool:
    return bool(_CHAPTER_MARK_RE.search(title or ""))


def _strip_prefix(title: str, novel_title: str) -> str:
    """Remove the novel title prefix from a chapter title."""
    raw = squash_html_text(title)
    if not raw:
        return ""
    m = _PREFIX_SPLIT_RE.search(raw)
    if m:
        rest = raw[m.end() :].strip()
        if rest:
            return rest
    m2 = _CHAPTER_MARK_RE.search(raw)
    if m2:
        start = m2.start()
        vol = re.search(r"\bvolume\s+\d+\s*$", raw[:start], re.IGNORECASE)
        if vol:
            start = vol.start()
        rest = raw[start:].strip(" -\u2013\u2014:")
        if rest:
            return rest
    # Fallback: strip the novel title literally when it prefixes the title.
    norm_title = _norm(novel_title)
    norm_raw = _norm(raw)
    if norm_title and norm_raw.startswith(norm_title):
        # Approximate cut by removing the same leading chars in raw.
        cut = len(novel_title)
        if cut < len(raw):
            rest = raw[cut:].strip(" -\u2013\u2014:")
            if rest:
                return rest
    return raw


def _chapter_sort_key(title: str, url: str, date: str) -> tuple[float, str, str]:
    """Best-effort chapter position from the title; date/URL as tiebreaker."""
    raw = squash_html_text(title)
    # Prefer an explicit chapter/part number.
    m = re.search(
        r"\b(?:chapter|ch\.?)\s*(\d+(?:\.\d+)?)",
        raw,
        re.IGNORECASE,
    )
    if m:
        num = float(m.group(1))
        pm = re.search(r"\bpart\s*(\d+(?:\.\d+)?)", raw, re.IGNORECASE)
        if pm:
            num += float(pm.group(1)) / 100.0
        return (num, date or "", url)
    # Standalone "Part N" (short stories).
    pm = re.search(r"\bpart\s*(\d+(?:\.\d+)?)", raw, re.IGNORECASE)
    if pm:
        return (float(pm.group(1)), date or "", url)
    return (10**9, date or "", url)


def _status_from_lines(lines: list[str]) -> NovelStatus | None:
    """Detect an explicit novel status from index-page lines."""
    saw_status_label = False
    for line in lines:
        low = line.casefold().strip()
        if not low:
            continue
        if low == "status" or low == "status:":
            saw_status_label = True
            continue
        if saw_status_label or low.startswith("status"):
            # "Status: COMPLETED!" or the value on the next line.
            value = re.sub(r"^status\s*[:：]\s*", "", line, flags=re.IGNORECASE).strip()
            candidate = value or line
            if _STATUS_COMPLETE_RE.search(candidate):
                return NovelStatus.completed
            if _STATUS_HIATUS_RE.search(candidate):
                return NovelStatus.hiatus
            if _STATUS_DROPPED_RE.search(candidate):
                return NovelStatus.cancelled
            if _STATUS_ONGOING_RE.search(candidate):
                return NovelStatus.ongoing
            if value:
                # A status label existed but value is unrecognized.
                saw_status_label = False
            continue
        # Standalone "Completed - 17 Chapters" style line.
        if re.match(r"^(?:completed|finished)\b", low):
            return NovelStatus.completed
        # Standalone drop/cancel signal (e.g. "WILL NOT BE CONTINUED!").
        if len(line) <= 80:
            m = _STATUS_DROPPED_RE.search(line)
            if m:
                rest = (line[: m.start()] + line[m.end() :]).strip()
                if not re.search(r"[A-Za-z]{3,}", rest):
                    return NovelStatus.cancelled
    return None


def _extract_synopsis(content: str) -> str:
    """Extract a synopsis from an index post's HTML content."""
    if not content:
        return ""
    lines = html_to_lines(content)
    if not lines:
        return ""

    start = 0
    found = False
    for i, line in enumerate(lines):
        # "CSummary" typo on one post.
        normalized = re.sub(r"^C(?=Summary\b)", "", line, flags=re.IGNORECASE)
        m = _SYN_START_RE.match(normalized)
        if m:
            found = True
            rest = (m.group(1) or "").strip()
            if rest and not _META_LINE_RE.match(rest):
                lines[i] = rest
                start = i
            else:
                start = i + 1
            break
    if not found:
        # No explicit "Summary" label: skip leading metadata/preface and take
        # the first real paragraph block.
        start = 0

    out: list[str] = []
    saw_body = False
    for line in lines[start:]:
        if _TOC_STOP_LINE_RE.match(line):
            break
        # A chapter-like line after synopsis text has started is a TOC entry.
        if out and _CHAPTER_MARK_RE.search(line) and len(line) < 180:
            break
        if _SYN_STOP_RE.match(line) and out:
            break
        if _META_LINE_RE.match(line):
            if not out:
                continue
            break
        if _RAWS_LABEL_RE.match(line):
            if out:
                break
            continue
        # Skip a bare "Status" label/value block after we have synopsis text.
        if line.casefold().strip() in {"status", "status:"} and out:
            break
        if line.casefold().startswith("status") and out and len(line) < 80:
            break
        # Skip standalone short parenthetical notes.
        if re.fullmatch(r"\([^)]{0,120}\)", line.strip()):
            continue
        # Skip obvious site-note preface when a real summary follows.
        if not out and not saw_body:
            low = line.casefold()
            if low.startswith(
                (
                    "this is for my educational purpose",
                    "i wanted to do a short story",
                    "i have another teaser",
                    "is this a teaser",
                    "will not be continued",
                )
            ):
                continue
        if not line.strip():
            continue
        out.append(line)
        saw_body = True
        if sum(len(x) for x in out) > 4000:
            break

    # Trim leading metadata remnants / translator credit lines.
    while out and (
        not out[0]
        or _META_LINE_RE.match(out[0])
        or _TRANSLATOR_LINE_RE.match(out[0])
        or re.fullmatch(r"\([^)]{0,120}\)", out[0].strip())
        or out[0].casefold().strip() in {"status", "status:"}
    ):
        out.pop(0)

    # Drop trailing "Status"/"Raws" leftovers.
    while out and (
        _RAWS_LABEL_RE.match(out[-1])
        or out[-1].casefold().strip() in {"status", "status:"}
        or re.match(r"^(?:completed|ongoing|hiatus|dropped)\b", out[-1], re.IGNORECASE)
    ):
        out.pop()

    return "\n\n".join(out).strip()[:4000]


def _extract_cover(content: str) -> str | None:
    if not content:
        return None
    soup = BeautifulSoup(content, "html.parser")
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


class SpaceForMemoryCrawler(CrawlerTemplate):
    can_search = True
    base_url = ["https://spaceformemory.wordpress.com/"]
    language = "en"
    has_mtl = False

    def initialize(self) -> None:
        self._categories_cache: list[dict[str, Any]] | None = None
        self._all_posts_cache: list[dict[str, Any]] | None = None
        self._pages_cache: dict[str, dict[str, Any]] | None = None
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._body_cache: dict[str, str] = {}
        self._post_by_id: dict[int, dict[str, Any]] = {}
        self._post_by_url: dict[str, dict[str, Any]] = {}

    # -- API ------------------------------------------------------------- #

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = _API + path
        if params:
            from urllib.parse import urlencode

            url = f"{url}?{urlencode(params)}"
        return self.scraper.get_json(url) or {}

    def _fetch_categories(self) -> list[dict[str, Any]]:
        if self._categories_cache is not None:
            return self._categories_cache
        data = self._get(
            "/categories/",
            {"number": 100, "fields": _CAT_FIELDS},
        )
        cats = data.get("categories") if isinstance(data, dict) else None
        if not cats:
            raise LNException(f"No categories returned by {self.base_url[0]}")
        self._categories_cache = [c for c in cats if isinstance(c, dict)]
        if not self._categories_cache:
            raise LNException(f"No usable categories on {self.base_url[0]}")
        return self._categories_cache

    def _fetch_all_posts(self) -> list[dict[str, Any]]:
        if self._all_posts_cache is not None:
            return self._all_posts_cache
        posts: list[dict[str, Any]] = []
        seen_ids: set[Any] = set()
        for offset in range(0, _MAX_PAGES * 100, 100):
            data = self._get(
                "/posts/",
                {
                    "number": 100,
                    "offset": offset,
                    "order": "ASC",
                    "fields": _SCAN_FIELDS,
                },
            )
            batch = data.get("posts") if isinstance(data, dict) else None
            if not batch:
                if offset == 0:
                    raise LNException(f"No posts returned by {self.base_url[0]}")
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
        self._index_posts(posts)
        return posts

    def _index_posts(self, posts: list[dict[str, Any]]) -> None:
        for post in posts:
            pid = post.get("ID")
            if isinstance(pid, int):
                self._post_by_id[pid] = post
            url = str(post.get("URL") or "").strip()
            if url:
                self._post_by_url[_normalize_post_url(url)] = post

    def _fetch_page(self, slug: str) -> dict[str, Any] | None:
        if self._pages_cache is None:
            self._pages_cache = {}
        if slug in self._pages_cache:
            return self._pages_cache[slug]
        data = self._get(
            f"/posts/slug:{slug}",
            {"type": "page", "fields": _PAGE_FIELDS},
        )
        if isinstance(data, dict) and data.get("ID"):
            self._pages_cache[slug] = data
            return data
        return None

    # -- classification -------------------------------------------------- #

    @staticmethod
    def _is_novel_category(cat: dict[str, Any]) -> bool:
        slug = str(cat.get("slug") or "").strip().lower()
        name = str(cat.get("name") or "").strip()
        if not slug or not name:
            return False
        if _NON_NOVEL_CAT_RE.match(slug):
            return False
        return int(cat.get("post_count") or 0) > 0

    @staticmethod
    def _is_toc_title(title: str) -> bool:
        return bool(_TOC_TITLE_RE.match(squash_html_text(title)))

    def _is_index_post(self, post: dict[str, Any]) -> bool:
        title = _title_of(post)
        if not title:
            return False
        if self._is_toc_title(title):
            return True
        if _NON_STORY_TITLE_RE.search(title):
            return False
        if _has_chapter_marker(title):
            return False
        content = str(post.get("content") or "")
        return self._has_chapter_section(content)

    @staticmethod
    def _has_chapter_section(content: str) -> bool:
        if not content:
            return False
        # A chapter section heading or at least a few chapter-like links.
        if re.search(
            r">\s*(?:chapters?|table\s+of\s+contents|toc)\s*[:：]?\s*<",
            content,
            re.IGNORECASE,
        ):
            return True
        # Fallback: "Chapters" line in plain text near links.
        lines = html_to_lines(content)
        return any(_TOC_STOP_LINE_RE.match(line) for line in lines[:60])

    @staticmethod
    def _is_non_story_post(post: dict[str, Any]) -> bool:
        title = _title_of(post)
        if not title:
            return True
        if _NON_STORY_TITLE_RE.search(title):
            return True
        slugs = set(_cat_slugs(post))
        if slugs and slugs.issubset({"announcements", "randomness", "spoilers", "manga"}):
            return True
        # Spoiler posts are not chapters.
        return "spoilers" in slugs and not _has_chapter_marker(title)

    def _category_by_slug(self, slug: str) -> dict[str, Any] | None:
        want = slug.lower()
        want_unquoted = unquote(want)
        for cat in self._fetch_categories():
            cat_slug = str(cat.get("slug") or "").lower()
            if cat_slug == want or unquote(cat_slug) == want_unquoted:
                return cat
        return None

    def _posts_for_category(
        self, cat_slug: str, posts: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        want = cat_slug.lower()
        out: list[dict[str, Any]] = []
        for post in posts:
            if want in _cat_slugs(post):
                out.append(post)
        return out

    # -- index / chapter extraction -------------------------------------- #

    def _post_by_normalized_url(self, url: str) -> dict[str, Any] | None:
        if not url:
            return None
        norm = _normalize_post_url(url)
        post = self._post_by_url.get(norm)
        if post is not None:
            return post
        # Fallback: match by slug (handles minor URL drift).
        slug = _url_path_slug(url)
        if not slug:
            return None
        for candidate in self._all_posts_cache or []:
            if str(candidate.get("slug") or "") == slug:
                return candidate
        return None

    def _chapter_links_from_index(
        self,
        index_post: dict[str, Any],
        *,
        category_slug: str = "",
    ) -> list[dict[str, Any]]:
        """Return ordered chapter post dicts linked from an index post."""
        content = str(index_post.get("content") or "")
        if not content:
            return []
        soup = self.scraper.make_soup(content)
        index_url = _normalize_post_url(str(index_post.get("URL") or ""))
        category_posts = (
            {
                int(p["ID"])
                for p in self._posts_for_category(category_slug, self._all_posts_cache or [])
                if isinstance(p.get("ID"), int)
            }
            if category_slug
            else set()
        )

        seen: set[str] = set()
        items: list[dict[str, Any]] = []
        for a in soup.find_all("a", href=True):
            href = str(a.get("href") or "").strip()
            if not _is_post_url(href):
                continue
            url = _normalize_post_url(href)
            if url == index_url or url in seen:
                continue
            post = self._post_by_normalized_url(url)
            if post is None:
                continue
            if self._is_toc_title(_title_of(post)):
                continue
            title = _title_of(post)
            if _NON_STORY_TITLE_RE.search(title):
                continue
            # Skip posts that are clearly spoilers-only / announcement-only.
            post_slugs = set(_cat_slugs(post))
            if post_slugs and post_slugs.issubset({"announcements", "randomness"}):
                continue
            if "spoilers" in post_slugs and not _has_chapter_marker(title):
                continue
            # When the novel has a category, prefer posts in that category.
            # (Do not require it strictly: some posts may be miscategorized.)
            if category_slug and category_posts:
                post_id = post.get("ID")
                in_cat = isinstance(post_id, int) and post_id in category_posts
                # Allow out-of-category only if it clearly belongs by title marker
                # and is not in a different novel category.
                if not in_cat:
                    novel_cats = self._novel_category_slugs()
                    if post_slugs & (novel_cats - {category_slug}):
                        continue
                    # keep if it's a chapter-like post with no conflicting novel cat
                    if not _has_chapter_marker(title):
                        continue
            seen.add(url)
            items.append(post)
        return items

    def _novel_category_slugs(self) -> set[str]:
        return {
            str(c.get("slug") or "").lower()
            for c in self._fetch_categories()
            if self._is_novel_category(c)
        }

    def _pick_index_post_for_category(
        self,
        cat_slug: str,
        posts: list[dict[str, Any]],
        *,
        preferred_urls: set[str] | None = None,
    ) -> dict[str, Any] | None:
        cat_posts = self._posts_for_category(cat_slug, posts)
        if not cat_posts:
            return None
        preferred_urls = preferred_urls or set()

        def score(post: dict[str, Any]) -> tuple[int, int, int, int]:
            title = _title_of(post)
            url = _normalize_post_url(str(post.get("URL") or ""))
            is_toc = 1 if self._is_toc_title(title) else 0
            is_index = 1 if self._is_index_post(post) else 0
            preferred = 1 if url in preferred_urls else 0
            # Count chapter links that land in this category.
            links = self._chapter_links_from_index_for_score(post, cat_slug)
            return (preferred, is_toc, links, is_index)

        candidates: list[dict[str, Any]] = []
        for post in cat_posts:
            title = _title_of(post)
            if _NON_STORY_TITLE_RE.search(title):
                continue
            # Must have at least one on-site chapter-like link.
            if (
                self._is_toc_title(title) or self._is_index_post(post)
            ) and self._count_same_host_chapter_links(post) > 0:
                candidates.append(post)
        if not candidates:
            return None
        candidates.sort(key=score, reverse=True)
        return candidates[0]

    def _count_same_host_chapter_links(self, post: dict[str, Any]) -> int:
        content = str(post.get("content") or "")
        if not content:
            return 0
        count = 0
        for href in re.findall(r"""href\s*=\s*["']([^"']+)["']""", content, re.IGNORECASE):
            if _is_post_url(href):
                count += 1
        return count

    def _chapter_links_from_index_for_score(self, post: dict[str, Any], cat_slug: str) -> int:
        """Count on-site chapter links from post that resolve to same-category posts."""
        content = str(post.get("content") or "")
        if not content:
            return 0
        category_ids = {
            int(p["ID"])
            for p in self._posts_for_category(cat_slug, self._all_posts_cache or [])
            if isinstance(p.get("ID"), int)
        }
        count = 0
        seen: set[str] = set()
        for href in re.findall(r"""href\s*=\s*["']([^"']+)["']""", content, re.IGNORECASE):
            if not _is_post_url(href):
                continue
            url = _normalize_post_url(href)
            if url in seen:
                continue
            seen.add(url)
            target = self._post_by_normalized_url(url)
            if target is None:
                continue
            if self._is_toc_title(_title_of(target)):
                continue
            tid = target.get("ID")
            if isinstance(tid, int) and tid in category_ids:
                count += 1
        return count

    # -- catalog --------------------------------------------------------- #

    def _projects_index_urls(self) -> list[str]:
        urls: list[str] = []
        for page_slug in _INDEX_PAGE_SLUGS:
            page = self._fetch_page(page_slug)
            if not page:
                continue
            content = str(page.get("content") or "")
            if not content:
                continue
            soup = self.scraper.make_soup(content)
            for a in soup.find_all("a", href=True):
                href = str(a.get("href") or "").strip()
                if not href:
                    continue
                if _is_post_url(href):
                    urls.append(_normalize_post_url(href))
                elif _is_same_host(href):
                    # Could be a category URL; keep it too.
                    urls.append(href.rstrip("/") + "/")
        # Dedupe while preserving order.
        seen: set[str] = set()
        out: list[str] = []
        for url in urls:
            key = url.rstrip("/").lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(url)
        return out

    def _novel_category_for_index(self, index_post: dict[str, Any]) -> dict[str, Any] | None:
        """Pick the best novel category for an index post."""
        post_slugs = set(_cat_slugs(index_post))
        novel_cats = [
            c
            for c in self._fetch_categories()
            if self._is_novel_category(c) and str(c.get("slug") or "").lower() in post_slugs
        ]
        if not novel_cats:
            return None
        if len(novel_cats) == 1:
            return novel_cats[0]
        # Prefer the category whose other posts overlap most with this index's links.
        best: dict[str, Any] | None = None
        best_score = -1
        for cat in novel_cats:
            score = self._chapter_links_from_index_for_score(index_post, str(cat.get("slug") or ""))
            if score > best_score:
                best = cat
                best_score = score
        return best

    def _build_catalog(self) -> list[dict[str, Any]]:
        posts = self._fetch_all_posts()
        self._fetch_categories()

        preferred_urls = set(self._projects_index_urls())
        novels: list[dict[str, Any]] = []
        seen_index_urls: set[str] = set()
        seen_novel_keys: set[str] = set()

        def add_novel(index_post: dict[str, Any], category: dict[str, Any] | None) -> None:
            index_url = _normalize_post_url(str(index_post.get("URL") or ""))
            if index_url in seen_index_urls:
                return
            cat_slug = str((category or {}).get("slug") or "").lower()
            cat_name = str((category or {}).get("name") or "")
            novel_key = cat_slug or index_url
            if novel_key in seen_novel_keys:
                return

            title = self._novel_title_for_index(index_post, category)
            if not title:
                return

            chapter_posts = self._chapter_posts_for_novel(index_post, cat_slug, posts)
            if not chapter_posts:
                return

            # Canonical URL: category URL when there is a dedicated category,
            # else the index post URL.
            if cat_slug:
                canonical = f"{self.base_url[0]}category/{cat_slug}/"
            else:
                canonical = index_url

            cover = _extract_cover(str(index_post.get("content") or ""))
            # Try a linked landing page for extra metadata (e.g. cover).
            if not cover:
                cover = self._cover_from_linked_page(index_post, title)

            status = self._status_for_novel(index_post)
            author = self._author_for_novel(index_post, title)

            seen_index_urls.add(index_url)
            seen_novel_keys.add(novel_key)
            novels.append(
                {
                    "title": title,
                    "url": canonical,
                    "index_url": index_url,
                    "index_post_id": int(index_post.get("ID") or 0),
                    "category_slug": cat_slug,
                    "category_name": cat_name,
                    "cover": cover,
                    "author": author,
                    "status": status.value if status else None,
                    "chapters": len(chapter_posts),
                }
            )

        # 1) Projects / Completed Works page links.
        for url in self._projects_index_urls():
            if not _is_post_url(url):
                continue
            post = self._post_by_normalized_url(url)
            if post is None:
                continue
            # Accept non-index-looking posts only if they still have chapter links.
            if (
                not self._is_index_post(post)
                and not self._is_toc_title(_title_of(post))
                and self._count_same_host_chapter_links(post) == 0
            ):
                continue
            cat = self._novel_category_for_index(post)
            add_novel(post, cat)

        # 2) Novel-specific categories not already covered.
        for cat in self._fetch_categories():
            if not self._is_novel_category(cat):
                continue
            cat_slug = str(cat.get("slug") or "").lower()
            if cat_slug in seen_novel_keys:
                continue
            index_post = self._pick_index_post_for_category(
                cat_slug, posts, preferred_urls=preferred_urls
            )
            if index_post is None:
                continue
            add_novel(index_post, cat)

        novels.sort(key=lambda r: str(r["title"]).casefold())
        if len(novels) < _MIN_CATALOG:
            raise LNException(f"Only {len(novels)} novels on {self.base_url[0]}")
        return novels

    def _catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _novel_title_for_index(
        self, index_post: dict[str, Any], category: dict[str, Any] | None
    ) -> str:
        title = _strip_toc_prefix(_title_of(index_post))
        # For the long "( ´_ゝ`)" novel, prefer the full ToC title over the
        # emoticon category name.
        if title:
            # Remove trailing decorative markers that aren't part of the name.
            title = re.sub(r"\s*[~～]+\s*$", "", title).strip()
            # If the stripped title is just an emoticon/very short, prefer category name.
            if len(title) < 4 and category:
                cat_name = squash_html_text(str(category.get("name") or ""))
                if cat_name:
                    return cat_name
            return title
        if category:
            return squash_html_text(str(category.get("name") or ""))
        return ""

    def _status_for_novel(self, index_post: dict[str, Any]) -> NovelStatus | None:
        content = str(index_post.get("content") or "")
        lines = html_to_lines(content)
        return _status_from_lines(lines)

    def _author_for_novel(self, index_post: dict[str, Any], novel_title: str) -> str | None:
        # Check the index post and any linked landing page.
        for post in [index_post, *self._linked_meta_posts(index_post, novel_title)]:
            content = str(post.get("content") or "")
            for line in html_to_lines(content):
                m = re.match(r"^(?:raw\s+)?author\s*[:：]\s*(.+)$", line, re.IGNORECASE)
                if m:
                    value = squash_html_text(m.group(1))
                    value = re.sub(r"^by\s+", "", value, flags=re.IGNORECASE).strip()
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

    def _translators_for_novel(self, index_post: dict[str, Any], novel_title: str) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for post in [index_post, *self._linked_meta_posts(index_post, novel_title)]:
            content = str(post.get("content") or "")
            for line in html_to_lines(content):
                m = _TRANSLATOR_LINE_RE.match(line)
                if not m:
                    continue
                value = squash_html_text(m.group(1))
                if not value:
                    continue
                for part in re.split(r"\s*[,/&]\s*|\s+and\s+", value):
                    name = part.strip(" .")
                    if not name or name.casefold() in {
                        "n/a",
                        "na",
                        "none",
                        "unknown",
                        "-",
                        "?",
                    }:
                        continue
                    key = _norm(name)
                    if key in seen:
                        continue
                    seen.add(key)
                    out.append(name)
        return out

    def _cover_from_linked_page(self, index_post: dict[str, Any], novel_title: str) -> str | None:
        for post in self._linked_meta_posts(index_post, novel_title):
            cover = _extract_cover(str(post.get("content") or ""))
            if cover:
                return cover
        return None

    def _linked_meta_posts(
        self, index_post: dict[str, Any], novel_title: str
    ) -> list[dict[str, Any]]:
        """Same-host linked posts that look like a landing page for this novel."""
        content = str(index_post.get("content") or "")
        if not content:
            return []
        soup = self.scraper.make_soup(content)
        index_url = _normalize_post_url(str(index_post.get("URL") or ""))
        novel_norm = _norm(novel_title)
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for a in soup.find_all("a", href=True):
            href = str(a.get("href") or "").strip()
            if not _is_post_url(href):
                continue
            url = _normalize_post_url(href)
            if url == index_url or url in seen:
                continue
            post = self._post_by_normalized_url(url)
            if post is None:
                continue
            title = _title_of(post)
            if not title or self._is_toc_title(title):
                continue
            if _has_chapter_marker(title) or _NON_STORY_TITLE_RE.search(title):
                continue
            # Only accept if the title is clearly the same novel.
            title_norm = _norm(_strip_toc_prefix(title))
            if not title_norm or not novel_norm:
                continue
            if (
                title_norm == novel_norm
                or title_norm.startswith(novel_norm)
                or novel_norm.startswith(title_norm)
            ):
                seen.add(url)
                out.append(post)
        return out

    def _chapter_posts_for_novel(
        self,
        index_post: dict[str, Any],
        category_slug: str,
        posts: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        linked = self._chapter_links_from_index(index_post, category_slug=category_slug)
        selected: list[dict[str, Any]] = []
        seen_ids: set[int] = set()

        def add(post: dict[str, Any]) -> None:
            pid = post.get("ID")
            if not isinstance(pid, int) or pid in seen_ids:
                return
            seen_ids.add(pid)
            selected.append(post)

        for post in linked:
            add(post)

        # Add orphan chapter posts in the same category that were not linked.
        if category_slug:
            orphans: list[dict[str, Any]] = []
            index_id = index_post.get("ID")
            novel_cats = self._novel_category_slugs()
            for post in self._posts_for_category(category_slug, posts):
                pid = post.get("ID")
                if not isinstance(pid, int) or pid in seen_ids or pid == index_id:
                    continue
                title = _title_of(post)
                if not title:
                    continue
                if self._is_toc_title(title):
                    continue
                if _NON_STORY_TITLE_RE.search(title):
                    continue
                post_slugs = set(_cat_slugs(post))
                # Skip posts that belong to another novel category.
                if post_slugs & (novel_cats - {category_slug}):
                    # but allow if it's also in this category and is chapter-like
                    # (already in this category by construction). Still risky; skip.
                    continue
                if post_slugs and post_slugs.issubset({"announcements", "randomness", "spoilers"}):
                    continue
                if "spoilers" in post_slugs and not _has_chapter_marker(title):
                    continue
                if not _has_chapter_marker(title):
                    # Only accept obvious chapter-like or same-prefix posts.
                    continue
                # Password-locked posts are skipped at download time, not here.
                orphans.append(post)

            # Place orphans by chapter number relative to existing chapters.
            for orphan in orphans:
                pos = self._orphan_position(orphan, selected)
                if pos is None:
                    # Unknown position: append at end (but before nothing special
                    # here; we have no epilogue detection beyond title).
                    selected.append(orphan)
                else:
                    selected.insert(pos, orphan)
                pid = orphan.get("ID")
                if isinstance(pid, int):
                    seen_ids.add(pid)

        return selected

    @staticmethod
    def _chapter_number(title: str) -> float | None:
        raw = squash_html_text(title)
        m = re.search(
            r"\b(?:chapter|ch\.?)\s*(\d+(?:\.\d+)?)",
            raw,
            re.IGNORECASE,
        )
        if not m:
            return None
        num = float(m.group(1))
        pm = re.search(r"\bpart\s*(\d+(?:\.\d+)?)", raw, re.IGNORECASE)
        if pm:
            num += float(pm.group(1)) / 100.0
        return num

    def _orphan_position(
        self, orphan: dict[str, Any], selected: list[dict[str, Any]]
    ) -> int | None:
        orphan_num = self._chapter_number(_title_of(orphan))
        if orphan_num is None:
            return None
        # Find the first selected chapter whose number is greater.
        last_num: float | None = None
        for i, post in enumerate(selected):
            num = self._chapter_number(_title_of(post))
            if num is None:
                continue
            if num > orphan_num:
                return i
            last_num = num
        if last_num is not None and orphan_num >= last_num:
            return len(selected)
        return None

    # -- search / browse ------------------------------------------------- #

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
            if isinstance(chapters, int) and chapters > 0:
                info = f"{chapters} chapters" + (f" · {info}" if info else "")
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
        return results

    def _resolve_category_slug(self, url: str) -> str | None:
        raw_path = (urlparse(url or "").path or "").strip("/")
        m = re.match(r"^category/([^/]+)", raw_path, re.IGNORECASE)
        if m:
            return m.group(1).lower()
        path = unquote(raw_path)
        m = re.match(r"^category/([^/]+)", path, re.IGNORECASE)
        if m:
            return m.group(1).lower()
        return None

    def _resolve_index_post(self, url: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Resolve a novel URL to (index_post, category_or_none)."""
        cat_slug = self._resolve_category_slug(url)
        posts = self._fetch_all_posts()
        self._fetch_categories()

        if cat_slug:
            cat = self._category_by_slug(cat_slug)
            if cat and self._is_novel_category(cat):
                index_post = self._pick_index_post_for_category(cat_slug, posts)
                if index_post is None:
                    raise LNException(f"No index post found for category: {url}")
                return index_post, cat
            # Maybe a non-novel category (e.g. teasers) - but still try.
            if cat:
                index_post = self._pick_index_post_for_category(cat_slug, posts)
                if index_post is not None:
                    return index_post, cat
            raise LNException(f"No novel category for {url}")

        # Post URL: find the post.
        post = self._post_by_normalized_url(url)
        if post is None:
            slug = _url_path_slug(url)
            if slug:
                post = self._fetch_post_by_slug(slug)
        if post is None:
            raise LNException(f"No post found for {url}")

        # If it's an index post, use it.
        if self._is_toc_title(_title_of(post)) or self._is_index_post(post):
            cat = self._novel_category_for_index(post)
            return post, cat

        # It's a chapter post: find its novel by category or by index link.
        post_slugs = set(_cat_slugs(post))
        novel_cats = [
            c
            for c in self._fetch_categories()
            if self._is_novel_category(c) and str(c.get("slug") or "").lower() in post_slugs
        ]
        for cat in novel_cats:
            cat_slug2 = str(cat.get("slug") or "").lower()
            index_post = self._pick_index_post_for_category(cat_slug2, posts)
            if index_post is None:
                continue
            # Confirm this post belongs to that index.
            chapter_posts = self._chapter_posts_for_novel(index_post, cat_slug2, posts)
            post_id = post.get("ID")
            if any(p.get("ID") == post_id for p in chapter_posts):
                return index_post, cat

        # Fallback: scan all novel categories.
        for cat in self._fetch_categories():
            if not self._is_novel_category(cat):
                continue
            cat_slug2 = str(cat.get("slug") or "").lower()
            index_post = self._pick_index_post_for_category(cat_slug2, posts)
            if index_post is None:
                continue
            chapter_posts = self._chapter_posts_for_novel(index_post, cat_slug2, posts)
            post_id = post.get("ID")
            if any(p.get("ID") == post_id for p in chapter_posts):
                return index_post, cat

        # Last resort: scan Projects-page indexes.
        for index_url in self._projects_index_urls():
            if not _is_post_url(index_url):
                continue
            index_post = self._post_by_normalized_url(index_url)
            if index_post is None:
                continue
            cat = self._novel_category_for_index(index_post)
            cat_slug2 = str((cat or {}).get("slug") or "").lower()
            chapter_posts = self._chapter_posts_for_novel(index_post, cat_slug2, posts)
            post_id = post.get("ID")
            if any(p.get("ID") == post_id for p in chapter_posts):
                return index_post, cat

        raise LNException(f"Could not resolve novel for {url}")

    def _fetch_post_by_slug(self, slug: str) -> dict[str, Any] | None:
        data = self._get(
            f"/posts/slug:{slug}",
            {"fields": _SCAN_FIELDS},
        )
        if isinstance(data, dict) and data.get("ID"):
            post = data
            self._post_by_id[int(post["ID"])] = post
            url = str(post.get("URL") or "").strip()
            if url:
                self._post_by_url[_normalize_post_url(url)] = post
            return post
        return None

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        self._novel_url = novel.url
        index_post, category = self._resolve_index_post(self._novel_url)
        cat_slug = str((category or {}).get("slug") or "").lower()

        title = self._novel_title_for_index(index_post, category)
        if not title:
            raise LNException(f"Novel index has no title: {self._novel_url}")
        self._novel.title = title

        content = str(index_post.get("content") or "")
        synopsis = _extract_synopsis(content)
        if synopsis:
            self._novel.synopsis = synopsis

        cover = _extract_cover(content)
        if not cover:
            cover = self._cover_from_linked_page(index_post, title)
        if cover:
            self._novel.cover_url = cover

        author = self._author_for_novel(index_post, title)
        if author:
            self._novel.author = author

        translators = self._translators_for_novel(index_post, title)
        if translators:
            self._novel.translators = translators

        status = self._status_for_novel(index_post)
        if status is not None:
            self._novel.status = status

        # Canonical URL.
        if cat_slug:
            self._novel_url = f"{self.base_url[0]}category/{cat_slug}/"
        else:
            self._novel_url = _normalize_post_url(str(index_post.get("URL") or ""))
        novel.url = self._novel_url

        posts = self._all_posts_cache or []
        chapter_posts = self._chapter_posts_for_novel(index_post, cat_slug, posts)
        if not chapter_posts:
            raise LNException(f"No readable chapter posts for {self._novel_url}")

        self._body_cache = {}
        seen_urls: set[str] = set()
        locked = 0
        skipped = 0
        volumes: list[Volume] = []
        vol_ids: dict[str, int] = {}

        def ensure_volume(label: str | None) -> int:
            key = label or "__default__"
            if key in vol_ids:
                return vol_ids[key]
            vid = len(volumes) + 1
            vol_ids[key] = vid
            vol_title = label or ("Chapters" if volumes else self._novel.title)
            volumes.append(Volume(id=vid, title=vol_title))
            return vid

        for post in chapter_posts:
            url = str(post.get("URL") or "").strip()
            if not url:
                continue
            norm_url = _normalize_post_url(url)
            if norm_url.casefold() in seen_urls:
                continue
            seen_urls.add(norm_url.casefold())

            if _is_password(post):
                locked += 1
                logger.info("Skipped locked chapter: %s", norm_url)
                continue

            post_title = _title_of(post)
            chapter_title = _strip_prefix(post_title, title)
            if not chapter_title:
                chapter_title = post_title

            vid = ensure_volume(None)
            body = str(post.get("content") or "")
            self._body_cache[norm_url] = body
            self._novel.chapters.append(
                Chapter(
                    id=len(self._novel.chapters) + 1,
                    url=norm_url,
                    title=chapter_title,
                    volume=vid,
                )
            )

        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self._novel_url)
        if skipped:
            logger.info("Skipped %d unresolved chapter link(s) of %s", skipped, self._novel_url)
        if not self._novel.chapters:
            raise LNException(f"No readable chapter posts for {self._novel_url}")

        # Normalize single-volume title.
        if len(volumes) == 1:
            volumes[0] = Volume(id=1, title=volumes[0].title or self._novel.title)
        self._novel.volumes = volumes

    # -- chapter body ---------------------------------------------------- #

    def _fetch_post_content_by_id(self, post_id: int) -> dict[str, Any] | None:
        data = self._get(f"/posts/{post_id}", {"fields": "ID,title,URL,content,password"})
        if isinstance(data, dict) and data.get("ID"):
            post = data
            self._post_by_id[int(post["ID"])] = post
            url = str(post.get("URL") or "").strip()
            if url:
                self._post_by_url[_normalize_post_url(url)] = post
            return post
        return None

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        url = _normalize_post_url(chapter.url)
        html = self._body_cache.pop(url, "")
        post: dict[str, Any] | None = None

        if not html:
            post = self._post_by_url.get(url)
            if post is None:
                slug = _url_path_slug(url)
                if slug:
                    # Try to resolve by slug from known posts, then by API.
                    for candidate in self._all_posts_cache or []:
                        if str(candidate.get("slug") or "") == slug:
                            post = candidate
                            break
                    if post is None:
                        post = self._fetch_post_by_slug(slug)
            if post is not None:
                if _is_password(post):
                    raise LNException(f"Password-protected chapter: {chapter.url}")
                post_id = post.get("ID")
                if isinstance(post_id, int) and not str(post.get("content") or "").strip():
                    post = self._fetch_post_content_by_id(post_id) or post
                html = str(post.get("content") or "")

        if not html:
            # Last resort: resolve by slug and fetch content by ID.
            slug = _url_path_slug(chapter.url or "")
            if not slug:
                raise LNException(f"No chapter slug in URL: {chapter.url}")
            post = self._fetch_post_by_slug(slug)
            if post is None or not post.get("ID"):
                raise LNException(f"Chapter not found: {chapter.url}")
            if _is_password(post):
                raise LNException(f"Password-protected chapter: {chapter.url}")
            post_id = post.get("ID")
            if isinstance(post_id, int):
                full = self._fetch_post_content_by_id(post_id)
                if full is not None:
                    post = full
            html = str(post.get("content") or "")

        if _is_password(post or {"content": html}):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        if html.strip() and _is_locked_body(html):
            logger.info("Skipping locked chapter body: %s", chapter.url)
            raise LNException(chapter.url)

        soup = self.scraper.make_soup(html)
        body = soup.body or soup

        # Drop common trailing promo/share junk.
        for junk in body.select(
            ".sharedaddy, .jp-relatedposts, .wpcnt, #jp-post-flair, "
            ".wp-block-buttons, .wp-block-jetpack-subscriptions, "
            ".wp-block-post-navigation-link, nav.post-navigation"
        ):
            junk.decompose()

        # Remove prev/next nav paragraphs and "Index"/TOC link lines.
        for el in list(body.find_all(["p", "div", "span"])):
            text = squash_html_text(el.get_text(" ", strip=True))
            if not text:
                continue
            if _NAV_RE.match(text):
                el.decompose()
                continue
            # A paragraph that is just a link to the index/ToC on this site.
            if el.name == "p":
                links = el.find_all("a", href=True)
                if len(links) == 1 and squash_html_text(
                    el.get_text(" ", strip=True)
                ).casefold() in {
                    "index",
                    "toc",
                    "table of contents",
                }:
                    href = str(links[0].get("href") or "")
                    if _is_same_host(href):
                        el.decompose()

        return self.cleaner.extract_contents(body)
