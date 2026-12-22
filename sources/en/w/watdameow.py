"""Wat Da Meow (watdameow.wordpress.com).

WordPress.com blog hosting original English translations of Japanese web/light
novels. Novels are exposed as categories; chapters are posts inside each
category. Index/TOC pages (WordPress pages) provide metadata and reading order;
some TOCs are split across sub-pages. Data is read via the WordPress.com public
API. Chapters hosted off-site (other translator blogs / external hosts) are not
read and their links are skipped.
"""

from __future__ import annotations

from collections import defaultdict
from html import unescape
import logging
import re
from typing import Any
from urllib.parse import unquote, urlparse

from bs4 import BeautifulSoup

from lncrawl.core import (
    Chapter,
    Novel,
    NovelStatus,
    SearchResult,
    SoupTemplate,
    Volume,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import html_to_lines

logger = logging.getLogger(__name__)

_HOME = "https://watdameow.wordpress.com/"


def squash_html_text(text: str | None) -> str:
    return " ".join(unescape(text or "").split())


def norm_key(text: str | None) -> str:
    return re.sub(r"\s+", " ", squash_html_text(text)).strip().casefold()


def _make_soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html or "", "lxml")


_HOST = "watdameow.wordpress.com"
_API = f"https://public-api.wordpress.com/rest/v1.1/sites/{_HOST}"

_CAT_FIELDS = "ID,name,slug,post_count,description,parent"
_POST_FIELDS = (
    "ID,slug,title,URL,date,modified,categories,tags,type,status,password,"
    "content,excerpt,word_count,parent"
)
_PAGE_FIELDS = "ID,slug,title,URL,date,modified,type,status,password,content,parent"

_MAX_PAGES = 50
_MIN_CATALOG = 3
_CATALOG_VERSION = 1

_WP_UPLOADS_RE = re.compile(
    r"^https?://(?P<host>[^/]+)/wp-content/uploads/(?P<path>.+)$",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(r"-(\d+)x(\d+)(?=\.[a-z]{3,4}$)", re.IGNORECASE)
_COVER_BAD_RE = re.compile(
    r"(?:gravatar|emoji|icon|logo|badge|button|paypal|patreon|ko-?fi"
    r"|discord|twitter|facebook|share|banner|header|placeholder"
    r"|fireworks|default[-_]?cover|no[-_]?cover|site[-_]?icon"
    r"|wp-block-cover__image-background)",
    re.IGNORECASE,
)

# Categories that are not novels.
_NON_NOVEL_CAT_RE = re.compile(
    r"^(?:uncategorized|announcement|announcements|news|blog|misc|random"
    r"|randomness|info|site-?news|updates?)$",
    re.IGNORECASE,
)

# Page slugs/titles that are never novel indexes.
_NON_NOVEL_PAGE_RE = re.compile(
    r"^(?:about(?:-us)?|contact(?:-us)?|home|blog|privacy(?:-policy)?"
    r"|disclaimer|dmca|donate|support|shop|faq|feed|sitemap|search"
    r"|projects?|index|toc|table-?of-?contents|menu|navigation|nav"
    r"|announcements?|news|reading-?list|abandoned(?:-?novels?)?)$",
    re.IGNORECASE,
)

# Abandoned/dropped list pages.
_ABANDONED_PAGE_RE = re.compile(r"\babandon(?:ed)?\b", re.IGNORECASE)

# Non-story post title patterns (announcements, news, polls, etc.).
_NON_STORY_TITLE_RE = re.compile(
    r"\b(?:announcement|news\s*update|not\s+a\s+chapter\s+update"
    r"|chapter\s+update\s*$|poll\b|reading\s+list|giveaway|hiatus\s+notice"
    r"|status\s+update|site\s+update)\b",
    re.IGNORECASE,
)

# TOC / navigation junk lines.
_NAV_RE = re.compile(
    r"^(?:prev(?:ious)?(?:\s+chapter)?|next(?:\s+chapter)?|"
    r"table\s+of\s+contents|toc|index|home|back)\s*$",
    re.IGNORECASE,
)

# Chapter/part markers in titles.
_CHAPTER_MARK_RE = re.compile(
    r"\b(?:chapter|ch\.?|episode|ep\.?|part|prologue|epilogue|interlude"
    r"|afterword|extra|side\s*story|story|task|intro|final\s*task|result)\b",
    re.IGNORECASE,
)

# Status markers on index pages.
_STATUS_COMPLETE_RE = re.compile(r"\b(?:completed?|finished|ended|complete)\b", re.IGNORECASE)
_STATUS_HIATUS_RE = re.compile(r"\b(?:hiatus|on\s+hiatus|paused?)\b", re.IGNORECASE)
_STATUS_DROPPED_RE = re.compile(
    r"\b(?:dropped|abandon(?:ed)?|discontinued|cancelled|canceled)\b",
    re.IGNORECASE,
)
_STATUS_ONGOING_RE = re.compile(r"\b(?:ongoing|active|updating)\b", re.IGNORECASE)

# Lock-gate body patterns.
_LOCKED_BODY_RE = re.compile(
    r"\b(?:this\s+(?:chapter|post|content)\s+is\s+"
    r"(?:locked|private|for\s+patrons?|for\s+members?|password[- ]protected)"
    r"|patreon\s+only|members?\s+only|support\s+us\s+on\s+patreon\s+to\s+read"
    r"|unlock\s+(?:this|the)\s+chapter|buy\s+(?:this|the)\s+chapter"
    r"|(?:advance|early)\s+chapters?\s+(?:are\s+)?(?:on|at|available))\b",
    re.IGNORECASE,
)
_SHORT_LOCK_RE = re.compile(
    r"\b(?:password\s+required|enter\s+(?:the\s+)?password|protected\s+content)\b",
    re.IGNORECASE,
)

# Synopsis extraction boundaries.
_SYN_START_RE = re.compile(
    r"^(?:(?:author(?:'s)?|novel|story|series|short|official)\s+)?"
    r"(?:synopsis|summary|description|blurb)\s*[:：]?\s*(.*)$",
    re.IGNORECASE,
)
_META_LINE_RE = re.compile(
    r"^(?:author|raw\s*author|original\s*author|artist|illustrator|genre|tags?"
    r"|status|type|language|original\s*language|source|raws?|raw\s*link|link"
    r"|translator|translation|editor|release\s*schedule|chapters?|rating|year"
    r"|associated\s*names?|alternative\s*names?|alt(?:ernate)?\s*names?"
    r"|native\s*titles?|original\s*titles?|also\s*known\s+as|r-?15|r-?18)\s*[:：]",
    re.IGNORECASE,
)
_SYN_STOP_RE = re.compile(
    r"^(?:table\s+of\s+contents|toc|chapters?\s*[:：]?$|chapter\s+list\b"
    r"|index\b|contents?\b|raws?(?:\s*link|\s*chapters?)?\s*[:：]?$"
    r"|prologue\s+and\s+volume|web\s+novel\s+version|light\s+novel\s+version"
    r"|raito\s+noberu\s+version|ln\s+version|wn\s+version"
    r"|go\s+to\s+\S+.*\bfor\b)\b",
    re.IGNORECASE,
)
_TOC_STOP_LINE_RE = re.compile(
    r"^(?:table\s+of\s+contents|toc|chapters?|chapter\s+list|index|contents?"
    r"|project\s+\d+|volume\s+\d+)\s*[:：]?$",
    re.IGNORECASE,
)

# Image helper.
_IMG_EXT_RE = re.compile(r"\.(?:jpe?g|png|webp|gif)(?:$|[?#])", re.IGNORECASE)

# Trailing editorial/status badges on chapter titles.
_TITLE_BADGE_RE = re.compile(
    r"\s*[\[(]\s*(?:unedited|edited|draft|wip|ongoing|completed?|dropped|hiatus"
    r"|on\s*hold|new|updated?|tl|proofread|pr)\s*[\])]\s*$",
    re.IGNORECASE,
)

# A line that is just a label (used when value is on next line).
_LABEL_ONLY_RE = re.compile(
    r"^(?:synopsis|summary|description|author|raw\s*author|original\s*author"
    r"|genre|tags?|status|raws?|raw\s*link|alternative\s*names?"
    r"|associated\s*names?|translator|translation)\s*[:：]?\s*$",
    re.IGNORECASE,
)


def _slug(text: str) -> str:
    return unquote(urlparse(text or "").path).rstrip("/").rsplit("/", 1)[-1]


def _photon(url: str) -> str:
    """WordPress.com uploads may 403 on the blog host; Photon serves the same file."""
    clean = unescape(url or "").split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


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
    if _IMG_EXT_RE.search(clean):
        return _photon(clean)
    return None


def _is_same_host(url: str) -> bool:
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return host in {_HOST, "www." + _HOST}


def _is_post_url(url: str) -> bool:
    """True for a dated WordPress post permalink."""
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if host not in {_HOST, "www." + _HOST}:
        return False
    return bool(re.match(r"^/\d{4}/\d{2}/\d{2}/[^/]+/?$", parsed.path or ""))


def _is_page_like_url(url: str) -> bool:
    """True for a same-host non-post, non-category URL (could be a page)."""
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if host not in {_HOST, "www." + _HOST}:
        return False
    path = (parsed.path or "/").strip("/")
    if not path:
        return False
    if re.match(r"^\d{4}/\d{2}/\d{2}/[^/]+/?$", path):
        return False
    return not re.match(r"^(?:category|tag|feed|author|comments|wp-json)(?:/|$)", path)


def _normalize_url(url: str) -> str:
    """Normalize a same-host URL (drop query/fragment, ensure trailing slash)."""
    parsed = urlparse(url or "")
    path = unquote(parsed.path or "/")
    if not path.endswith("/"):
        path += "/"
    host = (parsed.hostname or _HOST).lower()
    if host == "www." + _HOST:
        host = _HOST
    return f"https://{host}{path}"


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


def _cat_slugs(item: dict[str, Any]) -> list[str]:
    cats = item.get("categories")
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


def _word_count_html(html: str) -> int:
    return len(re.sub(r"<[^>]+>", " ", unescape(html or "")).split())


def _post_word_count(post: dict[str, Any]) -> int:
    wc = int(post.get("word_count") or 0)
    if wc > 0:
        return wc
    return _word_count_html(str(post.get("content") or ""))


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


def _is_password(item: dict[str, Any]) -> bool:
    return bool(item.get("password")) or "post-password-form" in str(item.get("content") or "")


def _chapter_mark(text: str) -> bool:
    return bool(_CHAPTER_MARK_RE.search(text or ""))


def _extract_chapter_number(*parts: str) -> float | None:
    for part in parts:
        if not part:
            continue
        m = re.search(
            r"\b(?:chapter|ch|story|part|episode|ep|task)\.?\s*"
            r"(\d+(?:[.\-]\d+)*)\b",
            part,
            re.IGNORECASE,
        )
        if m:
            raw = m.group(1).replace("-", ".")
            try:
                pieces = [int(x) for x in raw.split(".") if x]
            except ValueError:
                continue
            if not pieces:
                continue
            num = float(pieces[0])
            for i, p in enumerate(pieces[1:], 1):
                num += p / (100.0**i)
            return num
    return None


class WatDaMeowCrawler(SoupTemplate):
    base_url = ["https://watdameow.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._categories_cache: list[dict[str, Any]] | None = None
        self._posts_cache: list[dict[str, Any]] | None = None
        self._pages_cache: list[dict[str, Any]] | None = None
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._post_by_id: dict[int, dict[str, Any]] = {}
        self._post_by_url: dict[str, dict[str, Any]] = {}
        self._page_by_id: dict[int, dict[str, Any]] = {}
        self._page_by_slug: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._body_cache: dict[str, str] = {}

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
        data = self._get("/categories/", {"number": 100, "fields": _CAT_FIELDS})
        cats = data.get("categories") if isinstance(data, dict) else None
        if not cats:
            raise LNException(f"No categories returned by {_HOME}")
        self._categories_cache = [c for c in cats if isinstance(c, dict)]
        if not self._categories_cache:
            raise LNException(f"No usable categories on {_HOME}")
        return self._categories_cache

    def _fetch_all_posts(self) -> list[dict[str, Any]]:
        if self._posts_cache is not None:
            return self._posts_cache
        posts: list[dict[str, Any]] = []
        seen_ids: set[Any] = set()
        for offset in range(0, _MAX_PAGES * 100, 100):
            data = self._get(
                "/posts/",
                {
                    "number": 100,
                    "offset": offset,
                    "order": "ASC",
                    "fields": _POST_FIELDS,
                },
            )
            batch = data.get("posts") if isinstance(data, dict) else None
            if not batch:
                if offset == 0:
                    raise LNException(f"No posts returned by {_HOME}")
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
        self._posts_cache = posts
        self._index_posts(posts)
        return posts

    def _index_posts(self, posts: list[dict[str, Any]]) -> None:
        for post in posts:
            pid = post.get("ID")
            if isinstance(pid, int):
                self._post_by_id[pid] = post
            url = str(post.get("URL") or "").strip()
            if url:
                self._post_by_url[_url_dedupe_key(url)] = post
            slug = str(post.get("slug") or "").strip().lower()
            if slug:
                # keep slug index lightweight via URL map reuse
                self._post_by_url.setdefault(f"slug:{slug}", post)

    def _fetch_pages(self) -> list[dict[str, Any]]:
        if self._pages_cache is not None:
            return self._pages_cache
        pages: list[dict[str, Any]] = []
        seen_ids: set[Any] = set()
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
            batch = data.get("posts") if isinstance(data, dict) else None
            if not batch:
                if offset == 0:
                    # Pages are optional, but this site should have them.
                    self._pages_cache = []
                    return self._pages_cache
                break
            got = 0
            for item in batch:
                if not isinstance(item, dict):
                    continue
                pid = item.get("ID")
                if pid in seen_ids:
                    continue
                seen_ids.add(pid)
                pages.append(item)
                got += 1
            found = int((data or {}).get("found") or 0)
            if got == 0 or len(pages) >= found or len(batch) < 100:
                break
        else:
            raise LNException(
                f"Page listing hit the cap ({len(pages)} pages); catalog may be incomplete"
            )
        self._pages_cache = pages
        self._index_pages(pages)
        return pages

    def _index_pages(self, pages: list[dict[str, Any]]) -> None:
        for page in pages:
            pid = page.get("ID")
            if isinstance(pid, int):
                self._page_by_id[pid] = page
            slug = str(page.get("slug") or "").strip().lower()
            if slug:
                self._page_by_slug[slug].append(page)

    def _get_page_by_slug(self, slug: str) -> dict[str, Any] | None:
        want = (slug or "").strip().lower()
        if not want:
            return None
        matches = self._page_by_slug.get(want) or []
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            # Prefer exact URL-shaped match is not available here; take first.
            return matches[0]
        # Fallback: fetch directly.
        try:
            data = self._get(f"/posts/slug:{want}", {"type": "page", "fields": _PAGE_FIELDS})
        except Exception as exc:
            if "404" in str(exc):
                return None
            raise
        if isinstance(data, dict) and data.get("ID"):
            page = data
            pid = page.get("ID")
            if isinstance(pid, int):
                self._page_by_id[pid] = page
            self._page_by_slug.setdefault(want, []).append(page)
            if self._pages_cache is not None and not any(
                p.get("ID") == pid for p in self._pages_cache
            ):
                self._pages_cache.append(page)
            return page
        return None

    def _get_post_by_url(self, url: str) -> dict[str, Any] | None:
        if not url:
            return None
        key = _url_dedupe_key(url)
        post = self._post_by_url.get(key)
        if post is not None:
            return post

        slug = _slug(url).lower()
        # Only use the slug index for actual post URLs / shortlinks.
        if slug and (_is_post_url(url) or re.search(r"(?:^|[?&])p=\d+", url)):
            post = self._post_by_url.get(f"slug:{slug}")
            if post is not None:
                return post

        # Shortlink ?p=ID
        try:
            parsed = urlparse(url)
        except ValueError:
            parsed = None
        if parsed is not None:
            qs = parsed.query or ""
            m = re.search(r"(?:^|[&?])p=(\d+)(?:&|$)", "?" + qs)
            if m:
                pid = int(m.group(1))
                found = self._post_by_id.get(pid)
                if found is not None:
                    return found
                data = self._get(f"/posts/{pid}", {"fields": _POST_FIELDS})
                if isinstance(data, dict) and data.get("ID"):
                    self._index_posts([data])
                    if self._posts_cache is not None and not any(
                        p.get("ID") == data.get("ID") for p in self._posts_cache
                    ):
                        self._posts_cache.append(data)
                    return data

        # Last resort: fetch by slug (only for dated post URLs).
        if slug and _is_post_url(url):
            try:
                data = self._get(f"/posts/slug:{slug}", {"fields": _POST_FIELDS})
            except Exception as exc:
                if "404" in str(exc):
                    return None
                raise
            if (
                isinstance(data, dict)
                and data.get("ID")
                and str(data.get("type") or "post") != "page"
            ):
                self._index_posts([data])
                if self._posts_cache is not None and not any(
                    p.get("ID") == data.get("ID") for p in self._posts_cache
                ):
                    self._posts_cache.append(data)
                return data
        return None

    def _get_page_by_url(self, url: str) -> dict[str, Any] | None:
        if not url:
            return None
        slug = _slug(url)
        return self._get_page_by_slug(slug)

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
    def _is_non_story_post(post: dict[str, Any]) -> bool:
        title = squash_html_text(str(post.get("title") or ""))
        if not title:
            return True
        if _NON_STORY_TITLE_RE.search(title):
            return True
        slugs = set(_cat_slugs(post))
        # Spoiler-only / non-story posts in otherwise novel categories.
        if slugs and slugs.issubset({"announcements", "randomness", "spoilers"}):
            return True
        return bool("spoilers" in slugs and not _chapter_mark(title))

    def _posts_for_category(
        self, cat_slug: str, posts: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        want = cat_slug.lower()
        return [p for p in posts if want in _cat_slugs(p)]

    def _real_chapter_posts(
        self, posts: list[dict[str, Any]], *, category_slug: str = ""
    ) -> list[dict[str, Any]]:
        """Posts that look like real chapter content (not news/stubs)."""
        out: list[dict[str, Any]] = []
        for post in posts:
            title = squash_html_text(str(post.get("title") or ""))
            if not title:
                continue
            if self._is_non_story_post(post):
                continue
            # Skip obvious non-chapter announcements that slipped through.
            if not _chapter_mark(title):
                # Keep only if substantial and not clearly an announcement.
                wc = _post_word_count(post)
                if wc < 200:
                    continue
            out.append(post)
        return out

    def _is_novel_category_real(self, cat: dict[str, Any]) -> bool:
        if not self._is_novel_category(cat):
            return False
        slug = str(cat.get("slug") or "").lower()
        posts = self._posts_for_category(slug, self._fetch_all_posts())
        real = self._real_chapter_posts(posts, category_slug=slug)
        # Require at least 2 real chapter-like posts to avoid lone fragments.
        return len(real) >= 2

    # -- page / TOC helpers ---------------------------------------------- #

    @staticmethod
    def _page_slug(page: dict[str, Any]) -> str:
        return str(page.get("slug") or "").strip().lower()

    @staticmethod
    def _page_title(page: dict[str, Any]) -> str:
        return squash_html_text(str(page.get("title") or ""))

    def _is_meta_page(self, page: dict[str, Any]) -> bool:
        slug = self._page_slug(page)
        title = self._page_title(page)
        if not slug or not title:
            return True
        return bool(_NON_NOVEL_PAGE_RE.match(slug) or _NON_NOVEL_PAGE_RE.match(title))

    @staticmethod
    def _extract_links(content: str) -> list[tuple[str, str]]:
        """Return (href, label) for anchors in HTML content."""
        out: list[tuple[str, str]] = []
        for m in re.finditer(
            r'<a\b[^>]*href\s*=\s*["\']([^"\']+)["\'][^>]*>(.*?)</a>',
            content or "",
            re.IGNORECASE | re.DOTALL,
        ):
            href = unescape((m.group(1) or "").strip())
            label = squash_html_text(re.sub(r"<[^>]+>", " ", m.group(2) or ""))
            if href:
                out.append((href, label))
        return out

    def _resolve_link_target(
        self, href: str
    ) -> tuple[str | None, dict[str, Any] | None, dict[str, Any] | None]:
        """Resolve a link to ('post'|'page'|None, post, page)."""
        if not _is_same_host(href):
            return None, None, None

        # ?p=ID shortlink -> post.
        if re.search(r"(?:^|[?&])p=\d+", href):
            post = self._get_post_by_url(href)
            if post is not None:
                return "post", post, None
            return None, None, None

        # Dated permalink -> post.
        if _is_post_url(href):
            post = self._get_post_by_url(href)
            if post is not None:
                return "post", post, None
            return None, None, None

        # Page-like URL -> page.
        if _is_page_like_url(href):
            page = self._get_page_by_url(href)
            if page is not None:
                return "page", None, page
            return None, None, None

        return None, None, None

    def _page_reachable_posts(
        self,
        page: dict[str, Any],
        *,
        depth: int = 1,
        seen_pages: set[int] | None = None,
    ) -> list[dict[str, Any]]:
        """Collect post dicts reachable from a page (directly or via sub-pages)."""
        if seen_pages is None:
            seen_pages = set()
        pid = page.get("ID")
        if isinstance(pid, int):
            if pid in seen_pages:
                return []
            seen_pages.add(pid)
        found: list[dict[str, Any]] = []
        for href, _label in self._extract_links(str(page.get("content") or "")):
            kind, post, subpage = self._resolve_link_target(href)
            if kind == "post" and post is not None:
                found.append(post)
            elif (
                kind == "page"
                and subpage is not None
                and depth > 0
                and not self._is_meta_page(subpage)
            ):
                # Follow only plausible TOC sub-pages.
                found.extend(
                    self._page_reachable_posts(subpage, depth=depth - 1, seen_pages=seen_pages)
                )
        return found

    def _abandoned_index_slugs(self) -> set[str]:
        """Slugs of index pages linked from an 'abandoned novels' page."""
        slugs: set[str] = set()
        for page in self._fetch_pages():
            slug = self._page_slug(page)
            title = self._page_title(page)
            if not (_ABANDONED_PAGE_RE.search(slug) or _ABANDONED_PAGE_RE.search(title)):
                continue
            for href, _label in self._extract_links(str(page.get("content") or "")):
                if not _is_same_host(href):
                    continue
                # direct page link
                if _is_page_like_url(href):
                    slugs.add(_slug(href).lower())
                # also follow one level in case it links oddly
        return slugs

    def _index_page_for_category(
        self, cat_slug: str, *, posts: list[dict[str, Any]] | None = None
    ) -> dict[str, Any] | None:
        """Find the best index/TOC page for a novel category."""
        all_posts = posts if posts is not None else self._fetch_all_posts()
        cat_post_ids = {
            int(p["ID"])
            for p in self._posts_for_category(cat_slug, all_posts)
            if isinstance(p.get("ID"), int)
        }
        if not cat_post_ids:
            return None

        best: dict[str, Any] | None = None
        best_score: tuple[int, int, int] = (-1, -1, -1)
        for page in self._fetch_pages():
            if self._is_meta_page(page):
                continue
            slug = self._page_slug(page)
            reachable = self._page_reachable_posts(page, depth=1)
            count = 0
            seen: set[int] = set()
            for post in reachable:
                pid = post.get("ID")
                if not isinstance(pid, int) or pid in seen:
                    continue
                seen.add(pid)
                if pid in cat_post_ids:
                    count += 1
            if count <= 0:
                continue
            slug_match = 1 if slug == cat_slug.lower() else 0
            # Prefer pages that are not tiny sub-TOC pages.
            content = str(page.get("content") or "")
            text_len = _word_count_html(content)
            # Sub-TOC pages tend to be very short; index pages usually have
            # a synopsis/title block. Use a soft bonus, not a hard gate.
            is_substantial = 1 if text_len >= 50 else 0
            score = (count, slug_match, is_substantial)
            if score > best_score:
                best = page
                best_score = score
        return best

    def _category_for_index_page(self, page: dict[str, Any]) -> dict[str, Any] | None:
        """Pick the best novel category for an index page."""
        cats = [c for c in self._fetch_categories() if self._is_novel_category_real(c)]
        if not cats:
            return None
        # Direct slug match wins.
        page_slug = self._page_slug(page)
        for cat in cats:
            if str(cat.get("slug") or "").lower() == page_slug:
                return cat

        reachable = self._page_reachable_posts(page, depth=1)
        if not reachable:
            return None
        counts: dict[str, int] = defaultdict(int)
        for post in reachable:
            for cslug in _cat_slugs(post):
                counts[cslug] += 1
        best: dict[str, Any] | None = None
        best_count = -1
        for cat in cats:
            cslug = str(cat.get("slug") or "").lower()
            count = counts.get(cslug, 0)
            if count > best_count:
                best = cat
                best_count = count
        return best if best_count > 0 else None

    def _toc_links_from_page(
        self,
        page: dict[str, Any],
        *,
        index_page: dict[str, Any],
        seen_pages: set[int] | None = None,
    ) -> list[tuple[str, str, dict[str, Any] | None]]:
        """Extract ordered (url, label, post_or_none) from a TOC page.

        Follows one level of sub-TOC pages (same-host WordPress pages that
        contain chapter post links).
        """
        if seen_pages is None:
            seen_pages = set()
        index_id = page.get("ID")
        if isinstance(index_id, int):
            seen_pages.add(index_id)
        index_url_key = _url_dedupe_key(str(index_page.get("URL") or ""))

        items: list[tuple[str, str, dict[str, Any] | None]] = []
        for href, label in self._extract_links(str(page.get("content") or "")):
            href = (href or "").strip()
            if not href:
                continue
            if not _is_same_host(href):
                if (
                    label
                    and _chapter_mark(label)
                    and not re.match(
                        r"^(?:raws?(?:\s+(?:link|chapters?))?|source|original)\s*$",
                        label,
                        re.IGNORECASE,
                    )
                ):
                    logger.warning("Skipped off-site chapter link in TOC: %s (%s)", href, label)
                continue
            # Resolve shortlink/post first.
            kind, post, subpage = self._resolve_link_target(href)

            if kind == "post" and post is not None:
                url = _normalize_url(str(post.get("URL") or href))
                items.append((url, label, post))
                continue

            if kind == "page" and subpage is not None:
                sub_id = subpage.get("ID")
                if isinstance(sub_id, int) and sub_id in seen_pages:
                    continue
                sub_url_key = _url_dedupe_key(str(subpage.get("URL") or href))
                if sub_url_key == index_url_key:
                    # Stale link pointing back to the index page.
                    continue
                if self._is_meta_page(subpage):
                    continue
                # Only follow sub-pages that look like TOC sub-pages.
                sub_links = self._extract_links(str(subpage.get("content") or ""))
                sub_post_count = 0
                for sub_href, _ in sub_links:
                    skind, _, _ = self._resolve_link_target(sub_href)
                    if skind == "post":
                        sub_post_count += 1
                sub_wc = _word_count_html(str(subpage.get("content") or ""))
                looks_like_toc = sub_post_count >= 2 or (sub_post_count >= 1 and sub_wc < 250)
                if looks_like_toc:
                    if isinstance(sub_id, int):
                        seen_pages.add(sub_id)
                    items.extend(
                        self._toc_links_from_page(
                            subpage, index_page=index_page, seen_pages=seen_pages
                        )
                    )
                # Otherwise it's a non-TOC page (e.g. character intro) - skip.
                continue

            # Unresolved same-host link. If it's a ?p= shortlink that didn't
            # resolve to a post, or some other unknown page, skip.
            if re.search(r"(?:^|[?&])p=\d+", href):
                logger.debug("Unresolved shortlink in TOC: %s", href)
                continue

            # Dated permalink that wasn't in cache - try to fetch by slug.
            if _is_post_url(href):
                post = self._get_post_by_url(href)
                if post is not None:
                    url = _normalize_url(str(post.get("URL") or href))
                    items.append((url, label, post))
                    continue
                logger.warning("Unresolved chapter post link in TOC: %s", href)
                continue

            # Other same-host non-post link (could be an off-site-mirrored page,
            # or a page we couldn't resolve). Skip silently unless it looked
            # chapter-ish.
            if label and _chapter_mark(label):
                logger.warning("Skipped unresolved TOC link: %s (%s)", href, label)
        return items

    def _chapter_posts_for_novel(
        self,
        *,
        category_slug: str,
        index_page: dict[str, Any] | None,
    ) -> list[tuple[dict[str, Any], str]]:
        """Return ordered (post, label) for a novel."""
        posts = self._fetch_all_posts()
        cat_posts = self._posts_for_category(category_slug, posts)
        cat_post_ids = {int(p["ID"]) for p in cat_posts if isinstance(p.get("ID"), int)}

        ordered: list[tuple[dict[str, Any], str]] = []
        seen_ids: set[int] = set()
        seen_urls: set[str] = set()

        def add_post(post: dict[str, Any], label: str) -> None:
            pid = post.get("ID")
            if isinstance(pid, int):
                if pid in seen_ids:
                    return
                seen_ids.add(pid)
            url = _normalize_url(str(post.get("URL") or ""))
            key = _url_dedupe_key(url)
            if key in seen_urls:
                return
            seen_urls.add(key)
            ordered.append((post, label))

        # 1) TOC order from index page (and sub-TOC pages).
        if index_page is not None:
            for url, label, post in self._toc_links_from_page(index_page, index_page=index_page):
                if post is None:
                    post = self._get_post_by_url(url)
                if post is None:
                    if label and _chapter_mark(label):
                        logger.warning("Skipped unresolved TOC chapter: %s", url)
                    continue
                pid = post.get("ID")
                # Only keep posts that belong to this novel category, or
                # posts that are clearly chapter-like and not from another novel.
                post_slugs = set(_cat_slugs(post))
                in_cat = isinstance(pid, int) and pid in cat_post_ids
                if not in_cat and category_slug:
                    novel_cats = {
                        str(c.get("slug") or "").lower()
                        for c in self._fetch_categories()
                        if self._is_novel_category_real(c)
                    }
                    if post_slugs & (novel_cats - {category_slug}):
                        continue
                    # Allow out-of-category only if it looks chapter-like.
                    title = squash_html_text(str(post.get("title") or ""))
                    if not _chapter_mark(title) and not _chapter_mark(label):
                        continue
                title = squash_html_text(str(post.get("title") or ""))
                if self._is_non_story_post(post) and _NON_STORY_TITLE_RE.search(title):
                    # Trust TOC, but drop obvious announcement/news posts.
                    logger.info("Skipped non-story TOC post: %s", title)
                    continue
                add_post(post, label or title)

        # 2) Orphan posts from the category not present in TOC.
        orphans: list[dict[str, Any]] = []
        for post in cat_posts:
            pid = post.get("ID")
            if isinstance(pid, int) and pid in seen_ids:
                continue
            title = squash_html_text(str(post.get("title") or ""))
            if not title:
                continue
            if self._is_non_story_post(post):
                continue
            if not _chapter_mark(title):
                # Orphans without chapter markers must be substantial.
                wc = _post_word_count(post)
                if wc < 400:
                    continue
            orphans.append(post)

        for orphan in orphans:
            pos = self._orphan_position(orphan, ordered)
            label = squash_html_text(str(orphan.get("title") or ""))
            if pos is None:
                ordered.append((orphan, label))
            else:
                ordered.insert(pos, (orphan, label))
            pid = orphan.get("ID")
            if isinstance(pid, int):
                seen_ids.add(pid)
            url = _normalize_url(str(orphan.get("URL") or ""))
            seen_urls.add(_url_dedupe_key(url))

        # 3) Fallback: if TOC gave nothing (no index page), use category posts.
        if not ordered and cat_posts:
            for post in cat_posts:
                title = squash_html_text(str(post.get("title") or ""))
                if not title or self._is_non_story_post(post):
                    continue
                if not _chapter_mark(title):
                    wc = _post_word_count(post)
                    if wc < 400:
                        continue
                add_post(post, title)

        return ordered

    def _orphan_position(
        self,
        orphan: dict[str, Any],
        ordered: list[tuple[dict[str, Any], str]],
    ) -> int | None:
        """Find insertion position for an orphan by chapter number."""
        orphan_num = _extract_chapter_number(
            squash_html_text(str(orphan.get("title") or "")),
            str(orphan.get("slug") or ""),
        )
        if orphan_num is None:
            return None
        # Only insert by number when the ordered list has numeric markers.
        has_numbers = False
        last_le = -1
        for i, (post, label) in enumerate(ordered):
            num = _extract_chapter_number(
                label,
                squash_html_text(str(post.get("title") or "")),
                str(post.get("slug") or ""),
            )
            if num is None:
                continue
            has_numbers = True
            if num <= orphan_num:
                last_le = i
            elif num > orphan_num:
                # Insert before this larger-numbered chapter.
                return i
        if not has_numbers:
            return None
        if last_le >= 0:
            return last_le + 1
        return None

    # -- metadata -------------------------------------------------------- #

    @staticmethod
    def _clean_novel_title(title: str) -> str:
        t = squash_html_text(title)
        # Remove decorative bracketed status markers.
        t = re.sub(
            r"\s*\((?:W\.?\s*I\.?\s*P\.?|Work\s+in\s+Progress|Ongoing|Dropped|"
            r"Completed?|Abandoned|Hiatus)\)\s*$",
            "",
            t,
            flags=re.IGNORECASE,
        ).strip()
        return t

    @staticmethod
    def _extract_synopsis(content: str) -> str:
        if not content:
            return ""
        lines = html_to_lines(content)
        if not lines:
            return ""

        # Find "Synopsis:" / "Summary:" start.
        start = 0
        found = False
        for i, line in enumerate(lines):
            m = _SYN_START_RE.match(line)
            if m:
                found = True
                rest = squash_html_text(m.group(1) or "")
                if rest and not _META_LINE_RE.match(rest):
                    lines[i] = rest
                    start = i
                else:
                    start = i + 1
                break

        out: list[str] = []
        saw_body = False
        for line in lines[start:]:
            low = line.casefold().strip()
            if not low:
                # keep paragraph break as marker, but avoid leading blanks
                if out and out[-1] != "":
                    out.append("")
                continue
            # Stop on TOC / section markers.
            if _TOC_STOP_LINE_RE.match(line):
                break
            if _SYN_STOP_RE.match(line) and (out or found):
                break
            # Stop when we hit obvious chapter links rendered as text.
            if (
                out
                and _CHAPTER_MARK_RE.search(line)
                and len(line) < 180
                and re.match(
                    r"^(?:chapter|ch\.?|episode|prologue|epilogue|part|task|intro"
                    r"|story\s*\d+|final\s*task|result)\b",
                    line,
                    re.IGNORECASE,
                )
            ):
                break
            # Skip meta lines.
            if _META_LINE_RE.match(line):
                if not out:
                    # skip leading metadata before synopsis body
                    continue
                # If we already have body, metadata usually means end/side info.
                # But don't break on "Tags:" in a way that loses nothing.
                break
            # Skip label-only lines.
            if _LABEL_ONLY_RE.match(line):
                continue
            # Skip site-note / project header noise before synopsis.
            if not out and not saw_body:
                if re.match(r"^\*.*\*$", line):
                    continue
                if re.match(r"^\[.+\]$", line) and len(line) < 180:
                    # Bracketed title line (often novel title / jp title).
                    continue
                if re.match(r"^[\[(（【].*[\])）】]$", line):
                    continue
                if re.match(r"^[^\w\s]*$", line):
                    continue
                # Skip lone JP/CJK/romanized title lines at top (before synopsis).
                if not found and re.search(r"[\u3040-\u30ff\u4e00-\u9fff]", line):
                    continue
                if not found and len(line) < 120 and not re.search(r"[.!?。]", line):
                    # Could be a title line; skip if we haven't found synopsis yet.
                    # But be careful not to skip real synopsis text.
                    # Heuristic: short line with no sentence punctuation before body.
                    # Only skip when it looks like a title/name.
                    pass
            # Skip translator notes that are clearly not synopsis.
            if re.match(r"^\^", line):
                continue
            if re.match(
                r"^(?:go\s+to\s+\S+\s+for\s+more|click\s+here|read\s+on)\b",
                line,
                re.IGNORECASE,
            ):
                if out:
                    break
                continue
            out.append(line)
            saw_body = True
            if sum(len(x) for x in out) > 4000:
                break

        # Trim leading junk.
        while out and not out[0].strip():
            out.pop(0)
        while out and (
            _META_LINE_RE.match(out[0])
            or _LABEL_ONLY_RE.match(out[0])
            or re.match(r"^\*.*\*$", out[0])
        ):
            out.pop(0)

        # Trim trailing junk.
        while out and not out[-1].strip():
            out.pop()
        while out and (
            _META_LINE_RE.match(out[-1])
            or _LABEL_ONLY_RE.match(out[-1])
            or re.match(r"^(?:raw\s*link|raws?|chapters?)\s*[:：]?$", out[-1], re.IGNORECASE)
        ):
            out.pop()

        # Collapse multiple blank lines.
        cleaned: list[str] = []
        prev_blank = False
        for line in out:
            if not line.strip():
                if not prev_blank and cleaned:
                    cleaned.append("")
                prev_blank = True
                continue
            prev_blank = False
            cleaned.append(line)

        result = "\n".join(cleaned).strip()
        return result[:4000]

    @staticmethod
    def _extract_cover(content: str) -> str | None:
        if not content:
            return None
        for m in re.finditer(r"<img\b[^>]*>", content, re.IGNORECASE):
            tag = m.group(0)
            # Prefer data-orig-file / data-src / src.
            src = ""
            for attr in (
                "data-orig-file",
                "data-large-file",
                "data-src",
                "data-lazy-src",
                "src",
            ):
                am = re.search(rf"""{attr}\s*=\s*["']([^"']+)["']""", tag, re.IGNORECASE)
                if am:
                    src = am.group(1)
                    break
            url = _img_url(src)
            if url:
                return url
        return None

    def _is_valid_cover_url(self, url: str) -> bool:
        """Reject obviously broken remote covers (best-effort)."""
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

    def _extract_status(
        self, page: dict[str, Any], *, abandoned_slugs: set[str] | None = None
    ) -> NovelStatus | None:
        slug = self._page_slug(page)
        if abandoned_slugs and slug in abandoned_slugs:
            return NovelStatus.cancelled

        content = str(page.get("content") or "")
        lines = html_to_lines(content)
        # Look for explicit status lines.
        for line in lines[:80]:
            low = line.casefold().strip()
            if not low:
                continue
            m = re.match(r"^status\s*[:：]\s*(.+)$", line, re.IGNORECASE)
            if m:
                value = squash_html_text(m.group(1))
                if _STATUS_COMPLETE_RE.search(value):
                    return NovelStatus.completed
                if _STATUS_DROPPED_RE.search(value):
                    return NovelStatus.cancelled
                if _STATUS_HIATUS_RE.search(value):
                    return NovelStatus.hiatus
                if _STATUS_ONGOING_RE.search(value):
                    return NovelStatus.ongoing
            # Standalone status-like line.
            if low in {"completed", "complete", "finished"}:
                return NovelStatus.completed
            if low in {"dropped", "abandoned", "cancelled", "canceled"}:
                return NovelStatus.cancelled
            if low in {"hiatus", "on hiatus"}:
                return NovelStatus.hiatus
            if low in {"ongoing"}:
                return NovelStatus.ongoing
        return None

    def _extract_alt_titles(self, content: str, *, title: str = "") -> list[str]:
        lines = html_to_lines(content or "")
        title_norm = norm_key(title)
        out: list[str] = []
        seen: set[str] = set()

        def add(val: str) -> None:
            name = squash_html_text(val).strip(" \t-–—:;|/[]()")
            if not name:
                return
            k = norm_key(name)
            if not k or k == title_norm or k in seen:
                return
            # Skip pure URLs / obvious junk.
            if name.lower().startswith("http"):
                return
            seen.add(k)
            out.append(name)

        # Look for explicit "Associated Names"/"Alternative Names" labels.
        for i, line in enumerate(lines[:120]):
            m = re.match(
                r"^(?:associated\s*names?|alternative\s*names?|alt(?:ernate)?\s*names?"
                r"|native\s*titles?|original\s*titles?|also\s*known\s+as)"
                r"\s*[:：]\s*(.*)$",
                line,
                re.IGNORECASE,
            )
            if m:
                rest = squash_html_text(m.group(1) or "")
                if rest:
                    for part in re.split(r"\s*[;|/]\s*", rest):
                        add(part)
                else:
                    # Value on next line(s).
                    for j in range(i + 1, min(i + 4, len(lines))):
                        nxt = lines[j]
                        if not nxt or _META_LINE_RE.match(nxt) or _SYN_START_RE.match(nxt):
                            break
                        add(nxt)
                        break

        # Also capture bracketed title lines near top (common on this site).
        for line in lines[:15]:
            # [English name] / [JP name] / (JP name) style.
            m = re.match(r"^[\[(]\s*(.+?)\s*[\])]$", line)
            if m:
                val = squash_html_text(m.group(1))
                # Skip if it looks like a status tag.
                if re.match(
                    r"^(?:W\.?\s*I\.?\s*P\.?|ongoing|dropped|completed?|abandoned)$",
                    val,
                    re.IGNORECASE,
                ):
                    continue
                # Skip very short or very long.
                if 2 <= len(val) <= 200:
                    add(val)
            # A CJK line near top may be the native title.
            if (
                re.search(r"[\u3040-\u30ff\u4e00-\u9fff]", line)
                and len(line) <= 120
                and not _META_LINE_RE.match(line)
                and not _SYN_START_RE.match(line)
            ):
                add(line)

        # The "Ryuu hou..." style romanized title line: first non-empty line
        # before synopsis that looks like a title variant.
        # (handled by bracketed/CJK rules above; avoid over-matching)

        return out[:10]

    @staticmethod
    def _extract_tags(content: str) -> list[str]:
        lines = html_to_lines(content or "")
        out: list[str] = []
        seen: set[str] = set()
        for line in lines[:120]:
            m = re.match(r"^tags?\s*[:：]\s*(.+)$", line, re.IGNORECASE)
            if not m:
                continue
            raw = squash_html_text(m.group(1))
            for part in re.split(r"\s*[,/|]\s*", raw):
                tag = part.strip()
                if not tag:
                    continue
                low = tag.casefold()
                if low in {
                    "n/a",
                    "none",
                    "-",
                    "novel",
                    "web novel",
                    "light novel",
                    "chinese novel",
                    "japanese novel",
                    "korean novel",
                }:
                    continue
                # Filter rating tokens (R-15, R-18 etc) from tags.
                if re.fullmatch(r"r[- ]?\d+\+?", low):
                    continue
                if low in seen:
                    continue
                seen.add(low)
                out.append(tag)
        return out

    # -- catalog --------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, Any]]:
        posts = self._fetch_all_posts()
        pages = self._fetch_pages()
        _ = pages  # ensure pages indexed
        abandoned = self._abandoned_index_slugs()

        novels: list[dict[str, Any]] = []
        seen_cat_slugs: set[str] = set()

        for cat in self._fetch_categories():
            if not self._is_novel_category_real(cat):
                continue
            cat_slug = str(cat.get("slug") or "").lower()
            if not cat_slug or cat_slug in seen_cat_slugs:
                continue

            index_page = self._index_page_for_category(cat_slug, posts=posts)
            cat_name = squash_html_text(str(cat.get("name") or ""))
            title = ""
            cover = None
            status: NovelStatus | None = None
            index_page_slug = ""

            if index_page is not None:
                index_page_slug = self._page_slug(index_page)
                title = self._clean_novel_title(self._page_title(index_page))
                cover = self._extract_cover(str(index_page.get("content") or ""))
                if cover and not self._is_valid_cover_url(cover):
                    logger.info("Skipping unreachable cover image: %s", cover)
                    cover = None
                status = self._extract_status(index_page, abandoned_slugs=abandoned)

            if not title:
                # Fall back to category name (cleaned of HTML entities).
                title = self._clean_novel_title(cat_name)
            if not title:
                continue

            # Count real chapter posts.
            chapter_posts = self._chapter_posts_for_novel(
                category_slug=cat_slug, index_page=index_page
            )
            if len(chapter_posts) < 2:
                continue

            canonical = f"{_HOME}category/{cat_slug}/"
            seen_cat_slugs.add(cat_slug)
            novels.append(
                {
                    "title": title,
                    "url": canonical,
                    "category_slug": cat_slug,
                    "index_page_slug": index_page_slug,
                    "cover": cover,
                    "status": status.value if status else None,
                    "chapters": len(chapter_posts),
                }
            )

        novels.sort(key=lambda r: str(r["title"]).casefold())
        if len(novels) < _MIN_CATALOG:
            raise LNException(f"Only {len(novels)} novels on {_HOME}")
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
            if isinstance(chapters, int) and chapters > 0:
                info = f"{chapters} chapters" + (f" · {info}" if info else "")
            out.append(
                SearchResult(
                    title=str(item["title"]),
                    url=str(item["url"]),
                    info=info,
                    cover=item.get("cover") or "",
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
        for item in self._catalog():
            hay = norm_key(str(item.get("title") or ""))
            if all(t in hay for t in tokens):
                status_val = item.get("status")
                info = ""
                if isinstance(status_val, str) and status_val:
                    try:
                        info = NovelStatus(status_val).value
                    except ValueError:
                        info = status_val
                chapters = item.get("chapters")
                if isinstance(chapters, int) and chapters > 0:
                    info = f"{chapters} chapters" + (f" · {info}" if info else "")
                results.append(
                    SearchResult(
                        title=str(item["title"]),
                        url=str(item["url"]),
                        info=info,
                        cover=item.get("cover") or "",
                    )
                )
        return results

    # -- novel ----------------------------------------------------------- #

    def _resolve_category_slug(self, url: str) -> str | None:
        try:
            parsed = urlparse(url or "")
        except ValueError:
            return None
        host = (parsed.hostname or "").lower()
        if host not in {_HOST, "www." + _HOST}:
            return None
        path = unquote(parsed.path or "").strip("/")
        m = re.match(r"^category/([^/]+)(?:/.*)?$", path, re.IGNORECASE)
        if m:
            return m.group(1).lower()
        return None

    def _category_by_slug(self, slug: str) -> dict[str, Any] | None:
        want = (slug or "").lower()
        for cat in self._fetch_categories():
            if str(cat.get("slug") or "").lower() == want:
                return cat
        return None

    def _resolve_novel(self, url: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Resolve a novel URL to (category_dict, index_page_or_none)."""
        # 1) Category URL.
        cat_slug = self._resolve_category_slug(url)
        if cat_slug:
            cat = self._category_by_slug(cat_slug)
            if cat and self._is_novel_category(cat):
                index_page = self._index_page_for_category(cat_slug)
                return cat, index_page
            raise LNException(f"No novel category for {url}")

        # 2) Post URL -> find its novel category.
        if _is_post_url(url):
            post = self._get_post_by_url(url)
            if post is None:
                post = self._get_post_by_url(_normalize_url(url))
            if post is not None:
                post_cats = set(_cat_slugs(post))
                novel_cats = [
                    c
                    for c in self._fetch_categories()
                    if self._is_novel_category_real(c)
                    and str(c.get("slug") or "").lower() in post_cats
                ]
                for cat in novel_cats:
                    cslug = str(cat.get("slug") or "").lower()
                    index_page = self._index_page_for_category(cslug)
                    # Confirm the post belongs to this novel's chapter list.
                    chapter_posts = self._chapter_posts_for_novel(
                        category_slug=cslug, index_page=index_page
                    )
                    pid = post.get("ID")
                    if any(p.get("ID") == pid for p, _ in chapter_posts):
                        return cat, index_page
                # Fallback: first matching novel category.
                if novel_cats:
                    cat = novel_cats[0]
                    cslug = str(cat.get("slug") or "").lower()
                    return cat, self._index_page_for_category(cslug)
            # Try to resolve by scanning all novels.
            post = post or self._get_post_by_url(url)
            if post is not None:
                pid = post.get("ID")
                for cat in self._fetch_categories():
                    if not self._is_novel_category_real(cat):
                        continue
                    cslug = str(cat.get("slug") or "").lower()
                    index_page = self._index_page_for_category(cslug)
                    chapter_posts = self._chapter_posts_for_novel(
                        category_slug=cslug, index_page=index_page
                    )
                    if any(p.get("ID") == pid for p, _ in chapter_posts):
                        return cat, index_page
            raise LNException(f"Could not resolve novel for post URL: {url}")

        # 3) Page URL (index page or sub-TOC page).
        if _is_page_like_url(url):
            page = self._get_page_by_url(url)
            if page is None:
                raise LNException(f"No page found for {url}")
            if self._is_meta_page(page):
                raise LNException(f"Not a novel page: {url}")
            cat = self._category_for_index_page(page)
            if cat is not None:
                cslug = str(cat.get("slug") or "").lower()
                index_page = self._index_page_for_category(cslug)
                # If the resolved page is itself the index, prefer it.
                if index_page is None:
                    index_page = page
                return cat, index_page

            # Maybe it's a sub-TOC page; find which index page links to it.
            page_id = page.get("ID")
            if isinstance(page_id, int):
                for cat2 in self._fetch_categories():
                    if not self._is_novel_category_real(cat2):
                        continue
                    cslug = str(cat2.get("slug") or "").lower()
                    index_page = self._index_page_for_category(cslug)
                    if index_page is None:
                        continue
                    # Check if this page is reachable as a sub-page.
                    for href, _ in self._extract_links(str(index_page.get("content") or "")):
                        _kind, _post, subpage = self._resolve_link_target(href)
                        if _kind == "page" and subpage is not None and subpage.get("ID") == page_id:
                            return cat2, index_page
            raise LNException(f"No novel category found for page: {url}")

        raise LNException(f"Unsupported novel URL: {url}")

    @staticmethod
    def _clean_chapter_title(label: str, *, novel_title: str = "") -> str:
        raw = squash_html_text(label)
        if not raw:
            return ""
        # Strip a leading novel-title prefix when followed by a chapter marker.
        if novel_title:
            norm_title = norm_key(novel_title)
            norm_raw = norm_key(raw)
            if norm_title and norm_raw.startswith(norm_title):
                rest = raw[len(novel_title) :].strip(" \t-–—:|")
                if rest:
                    raw = rest
        # If the title starts with a long prefix before a chapter marker, trim it.
        m = re.search(
            r"[\u2013\u2014\-:|]\s*"
            r"(?=(?:chapter|ch\.?\s*\d|episode|ep\.?\s*\d|part\s*\d|prologue"
            r"|epilogue|interlude|afterword|extra\b|story\s*\d|task\s*\d|intro\b))",
            raw,
            re.IGNORECASE,
        )
        if m and m.start() > 0:
            rest = raw[m.end() :].strip()
            if rest and _chapter_mark(rest):
                raw = rest
        # Remove trailing editorial badges.
        raw = _TITLE_BADGE_RE.sub("", raw).strip()
        raw = _TITLE_BADGE_RE.sub("", raw).strip()
        return raw.strip(" -–—:")

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        self._fetch_categories()
        self._fetch_all_posts()
        self._fetch_pages()

        cat, index_page = self._resolve_novel(self.novel_url)
        cat_slug = str(cat.get("slug") or "").lower()
        if not cat_slug:
            raise LNException(f"Could not resolve category for {self.novel_url}")

        # Canonical URL.
        self.novel_url = f"{_HOME}category/{cat_slug}/"

        # Title.
        title = ""
        if index_page is not None:
            title = self._clean_novel_title(self._page_title(index_page))
        if not title:
            title = self._clean_novel_title(str(cat.get("name") or ""))
        if not title:
            raise LNException(f"Novel has no title: {self.novel_url}")
        novel.title = title
        novel.language = self.language

        content = str(index_page.get("content") or "") if index_page else ""
        abandoned = self._abandoned_index_slugs()

        # Synopsis.
        synopsis = self._extract_synopsis(content)
        if synopsis:
            novel.synopsis = synopsis

        # Cover.
        cover = self._extract_cover(content)
        if cover and not self._is_valid_cover_url(cover):
            logger.info("Skipping unreachable cover image: %s", cover)
            cover = None
        if cover:
            novel.cover_url = cover

        # Status.
        status = None
        if index_page is not None:
            status = self._extract_status(index_page, abandoned_slugs=abandoned)
        if status is not None:
            novel.status = status.value if isinstance(status, NovelStatus) else str(status)

        # Alt titles.
        alts = self._extract_alt_titles(content, title=title)
        if alts:
            novel.alternative_titles = alts

        # Tags (rare on this site, but extract if present).
        tags = self._extract_tags(content)
        if tags:
            novel.tags = tags

        # Chapters.
        chapter_posts = self._chapter_posts_for_novel(category_slug=cat_slug, index_page=index_page)
        if not chapter_posts:
            raise LNException(f"No readable chapter posts for {self.novel_url}")

        self._body_cache = {}
        seen_urls: set[str] = set()
        locked = 0

        for post, label in chapter_posts:
            url = _normalize_url(str(post.get("URL") or ""))
            if not url:
                continue
            key = _url_dedupe_key(url)
            if key in seen_urls:
                continue
            seen_urls.add(key)

            if _is_password(post):
                locked += 1
                logger.info("Skipped locked chapter: %s", url)
                continue

            post_title = squash_html_text(str(post.get("title") or ""))
            chapter_title = self._clean_chapter_title(label or post_title, novel_title=title)
            if not chapter_title:
                chapter_title = self._clean_chapter_title(post_title, novel_title=title)
            if not chapter_title:
                chapter_title = post_title

            # Cache body for download_chapter.
            body = str(post.get("content") or "")
            if body.strip():
                self._body_cache[key] = body

            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=url,
                    title=chapter_title,
                    volume=1,
                )
            )

        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)
        if not novel.chapters:
            raise LNException(f"No readable chapter posts for {self.novel_url}")

        novel.volumes = [Volume(id=1, title=title)]

    # -- chapter body ---------------------------------------------------- #

    def _fetch_post_content(self, url: str) -> str:
        post = self._get_post_by_url(url)
        if post is None:
            raise LNException(f"Chapter post not found: {url}")
        if _is_password(post):
            raise LNException(f"Password-protected chapter: {url}")
        content = str(post.get("content") or "")
        if content.strip():
            return content
        # Try fetching full post by ID if content was missing.
        pid = post.get("ID")
        if isinstance(pid, int):
            data = self._get(f"/posts/{pid}", {"fields": _POST_FIELDS})
            if isinstance(data, dict) and data.get("ID"):
                self._index_posts([data])
                if _is_password(data):
                    raise LNException(f"Password-protected chapter: {url}")
                content = str(data.get("content") or "")
                if content.strip():
                    return content
        return content

    def download_chapter(self, chapter: Chapter) -> None:
        url = _normalize_url(chapter.url)
        key = _url_dedupe_key(url)

        html = self._body_cache.pop(key, "")
        if not html:
            html = self._fetch_post_content(url)

        if _is_locked_body(html):
            logger.info("Skipping locked chapter body: %s", chapter.url)
            raise LNException(chapter.url)

        soup = _make_soup(html)
        body = soup.body or soup

        # Drop common trailing promo/share junk.
        for junk in body.select(
            ".sharedaddy, .jp-relatedposts, .wpcnt, #jp-post-flair, "
            ".wp-block-buttons, .wp-block-jetpack-subscriptions, "
            ".wp-block-jetpack-like, .wp-block-post-navigation-link, "
            "nav.post-navigation, .entry-meta, .post-meta"
        ):
            junk.decompose()

        # Remove nav-only paragraphs (Prev/Next/TOC/Index).
        for el in list(body.find_all(["p", "div", "span"])):
            text = squash_html_text(el.get_text(" ", strip=True))
            if not text:
                continue
            if _NAV_RE.match(text):
                el.decompose()
                continue
            # A paragraph that is just a link to an index/TOC page on this site.
            if el.name == "p":
                links = el.find_all("a", href=True)
                if len(links) == 1:
                    link_text = squash_html_text(el.get_text(" ", strip=True)).casefold()
                    if link_text in {"index", "toc", "table of contents", "home"}:
                        href = str(links[0].get("href") or "")
                        if _is_same_host(href):
                            el.decompose()

        chapter.body = self.cleaner.extract_contents(body)
