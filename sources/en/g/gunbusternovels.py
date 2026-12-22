"""Gunbuster Novels (gunbusternovels.wordpress.com) — English fan
translations of Japanese novelizations and related prose (Gunbuster, For The
Barrel / Gundam, Garzey's Wing, Secret Rendezvous, etc.), read via the
WordPress.com public API (public-api.wordpress.com/rest/v1.1).

Novels are WordPress categories that contain chaptered story posts. The
category post list and (when present) an in-category table-of-contents post
give the chapter order; off-site links and non-story/meta posts are skipped
and logged. Some works on the site are PDF-only or single posts with no
on-site chapter body and are not listed.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, cast
from urllib.parse import quote, unquote, urlencode, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)


def squash_html_text(text: str | None) -> str:
    return " ".join(unescape(text or "").split())


_HOST = "gunbusternovels.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST

_CAT_FIELDS = "ID,name,slug,post_count,description,parent"
_POST_FIELDS = (
    "ID,slug,title,URL,date,modified,categories,tags,type,status,"
    "password,content,excerpt,word_count,parent"
)
_MAX_POST_PAGES = 10
_MIN_CATALOG = 3

# Generic non-novel/category bucket names (no novel names).
_NON_NOVEL_CAT_RE = re.compile(
    r"^(?:uncategorized|no-category|blogging|blog|exposition|interviews?"
    r"|random[- ]?stuff|misc|news|announcements?|updates?|site[- ]?updates?"
    r"|non[- ]?gunbuster|gunbuster[- ]?adjacent|reader[- ]?discretion[- ]?advised)$",
    re.IGNORECASE,
)

# A chapter/part marker in a title.
_CHAPTER_MARK_RE = re.compile(
    r"\b(?:ch(?:apter)?\.?\s*:?\s*\d+(?:\.\d+)?|part\s*:?\s*\d+(?:\.\d+)?"
    r"|episode\s*:?\s*\d+(?:\.\d+)?|prologue|epilogue|afterword"
    r"|intermission|final\s+chapter|vol(?:ume)?\.?\s*\d+)\b"
    r"|#\s*\d+\b",
    re.IGNORECASE,
)

# Categories that indicate a post is a blog/meta post (not story content).
_META_POST_CAT_RE = re.compile(
    r"^(?:blogging|blog|exposition|news|announcements?|updates?|site[- ]?updates?|misc)$",
    re.IGNORECASE,
)

# Obvious non-story/meta post titles/slugs.
_META_SLUG_RE = re.compile(
    r"^(?:announcement|announcements?|news|site-?update|hiatus-?notice"
    r"|schedule|poll|giveaway|recruit(?:ment)?)\b",
    re.IGNORECASE,
)
_META_TITLE_RE = re.compile(
    r"^\s*\[(?:announcement|notice|site\s+update|schedule)\]",
    re.IGNORECASE,
)
_ANNOUNCEMENT_TITLE_RE = re.compile(
    r"\b(?:hiatus|announcement|recruit(?:ment|ing)?|status\s+update|"
    r"site\s+update|schedule\s+update|giveaway|poll)\b",
    re.IGNORECASE,
)

# MTL disclosure markers (generic).
_MTL_RE = re.compile(
    r"\b(?:machine[- ]translat(?:ed|ion)?|edited\s+MTL|\bMTL\b"
    r"|AI[- ]translat(?:ed|ion)?|google\s+translat(?:e|ed|ion)?"
    r"|deepl\s+translat(?:e|ed|ion)?|chatgpt|gpt[- ]?\d?)\b",
    re.IGNORECASE,
)

# Status signals.
_STATUS_RE = {
    NovelStatus.completed: re.compile(r"\b(?:completed?|finished|ended)\b", re.IGNORECASE),
    NovelStatus.cancelled: re.compile(
        r"\b(?:dropped|cancelled|canceled|discontinued|abandoned)\b",
        re.IGNORECASE,
    ),
    NovelStatus.hiatus: re.compile(r"\b(?:hiatus|on\s+hold|paused?)\b", re.IGNORECASE),
    NovelStatus.ongoing: re.compile(
        r"\b(?:ongoing|active|updating|in\s+progress)\b", re.IGNORECASE
    ),
}

# Cover/placeholder rejection.
_WP_UPLOADS_RE = re.compile(
    r"^https?://(?P<host>[^/]+)/wp-content/uploads/(?P<path>.+)$",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(r"-(\d+)x(\d+)(?=\.[a-z]{3,4}$)", re.IGNORECASE)
_COVER_BAD_RE = re.compile(
    r"(?:gravatar|wpcom-smileys|pixel\.wp\.com|emoji|s\.w\.org|"
    r"googleusercontent\.com/(?:proxy|gadgets)|"
    r"(?:^|/)(?:fireworks|placeholder|default|no-?image|logo|icon|avatar|badge"
    r"|button|site[-_]?icon)(?:[./_-]|$)|"
    r"ko-?fi|patreon|paypal|discord|buymeacoffee|buy-?me-?a-?coffee|"
    r"wp-block-cover__image-background|"
    r"[?&]w=\d{1,2}(?:&|$))",
    re.IGNORECASE,
)
_IMG_EXT_RE = re.compile(r"\.(?:jpe?g|png|webp|gif)(?:$|[?#])", re.IGNORECASE)

# Synopsis extraction.
_SYN_START_RE = re.compile(
    r"^(?:(?:short\s+|official\s+|novel\s+|story\s+)?)"
    r"(?:synopsis|summary|description|blurb)\s*[:：]?\s*(.*)$",
    re.IGNORECASE,
)
_META_LINE_RE = re.compile(
    r"^(?:author|raw\s*author|original\s*author|artist|illustrator|genre|tags?"
    r"|status|type|language|original\s*language|source|raws?|raw\s*link|link"
    r"|translator|translation|editor|release\s*schedule|chapters?|rating|year"
    r"|associated\s*names?|alternative\s*names?|alt(?:ernate)?\s*names?"
    r"|native\s*titles?|original\s*titles?|also\s+known\s+as|title\s+suggested\s+by"
    r"|manga\s*raw|mangadex\s*link|status\s+in\s+coo|original\s+novel\s+link"
    r"|please\s+support|r-?15|r-?18)\s*[:：]",
    re.IGNORECASE,
)
_SYN_STOP_RE = re.compile(
    r"^(?:table\s+of\s+contents|toc|chapters?\s*[:：]?$|chapter\s+list\b"
    r"|index\b|contents?\b|raws?(?:\s*link|\s*chapters?)?\s*[:：]?$"
    r"|associated\s*names?\s*[:：]?$|alternative\s*names?\s*[:：]?$)\b",
    re.IGNORECASE,
)

# Body cleaning.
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
_NAV_LINE_RE = re.compile(
    r"^(?:[<«←❮‹]+\s*)?(?:previous|prev|next|table\s+of\s+contents|toc|index|home)"
    r"(?:\s*(?:chapter|part|post))?"
    r"(?:\s*[|/»>→❯›\-–—]+\s*(?:previous|prev|next|table\s+of\s+contents|toc|index|home)"
    r"(?:\s*(?:chapter|part|post))?)*"
    r"(?:\s*[>»→❯›]+)?\s*$",
    re.IGNORECASE,
)
_FOOTER_LINE_RE = re.compile(
    r"^(?:thank\s+you\s+for\s+(?:following|reading).{0,140}$"
    r"|(?:please\s+)?(?:do\s+not\s+)?(?:copy|repost|steal|redistribute)\b.{0,180}$"
    r"|(?:please\s+)?support\s+(?:the\s+)?(?:author|translator)\b.{0,160}$"
    r"|(?:join|visit)\s+(?:our|my)\s+discord\b.{0,120}$"
    r"|discord\s*[:：].{0,120}$"
    r"|ko-?fi\s*[:：].{0,120}$"
    r"|patreon\s*[:：].{0,120}$"
    r"|read\s+(?:it\s+)?on(?:ly)?\s+(?:the\s+)?official\s+website\b.{0,120}$"
    r"|(?:if\s+you\s+(?:are|aren.?t|were)\s+reading\s+this).{0,260}$"
    r"|(?:this\s+has\s+been\s+reposted\s+without\s+permission).{0,260}$)",
    re.IGNORECASE,
)

# Off-site media/download links that indicate a post is a link-out, not a chapter body.
_OFFSITE_MEDIA_RE = re.compile(
    r"https?://(?:[^/]*\.)?(?:imgur\.com|mega\.nz|drive\.google\.com|photos\.app\.goo\.gl|mediafire\.com|dropbox\.com)/",
    re.IGNORECASE,
)
_PDF_LINK_RE = re.compile(r"\.pdf(?:[?#]|$)", re.IGNORECASE)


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
        host = (urlparse(url or "").hostname or "").lower()
    except ValueError:
        return False
    return host in {_HOST, "www." + _HOST}


def _is_post_url(url: str) -> bool:
    """True for a dated WordPress post permalink on this host."""
    try:
        p = urlparse(url or "")
    except ValueError:
        return False
    host = (p.hostname or "").lower()
    if host not in {_HOST, "www." + _HOST}:
        return False
    return bool(re.match(r"^/\d{4}/\d{2}/\d{2}/[^/]+/?$", p.path or ""))


def _normalize_post_url(url: str) -> str:
    p = urlparse(url or "")
    path = unquote(p.path or "/")
    if not path.endswith("/"):
        path += "/"
    return f"https://{_HOST}{path}"


def _url_dedupe_key(url: str) -> str:
    try:
        p = urlparse(url or "")
    except ValueError:
        return (url or "").strip()
    path = unquote(p.path or "/")
    if not path.endswith("/"):
        path += "/"
    return f"https://{(p.hostname or '').lower()}{path}"


def _text_len(html: str) -> int:
    text = re.sub(r"<[^>]+>", " ", html or "")
    return len(re.sub(r"\s+", " ", unescape(text)).strip())


def _post_text(html: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|h\d|li|div|figure|figcaption|blockquote)>",
        "\n",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<[^>]+>", " ", text)
    lines = [" ".join(x.split()) for x in unescape(text).split("\n")]
    return "\n".join(x for x in lines if x).strip()


def _has_chapter_marker(title: str) -> bool:
    return bool(_CHAPTER_MARK_RE.search(title or ""))


def _is_announcement_title(title: str, slug: str) -> bool:
    title = title or ""
    slug = slug or ""
    if _META_TITLE_RE.search(title):
        return True
    if _META_SLUG_RE.search(slug):
        return True
    # "Hiatus"/"Announcement" in title is meta unless it's clearly a story chapter.
    return bool(_ANNOUNCEMENT_TITLE_RE.search(title) and not _has_chapter_marker(title))


def _is_linkout_post(post: dict[str, Any]) -> bool:
    """True for posts whose on-site body is just a pointer to off-site/PDF media."""
    content = post.get("content") or ""
    tlen = _text_len(content)
    if tlen < 250:
        # Very short: if it has any off-site media/pdf link, it's a link-out.
        if _OFFSITE_MEDIA_RE.search(content) or _PDF_LINK_RE.search(content):
            return True
        # Very short with almost no text is a placeholder.
        if tlen < 120:
            return True
    if tlen < 1200 and (_OFFSITE_MEDIA_RE.search(content) or _PDF_LINK_RE.search(content)):
        # Short post whose main purpose is a download/media link.
        # Real chapters this short are extremely rare; on this site none.
        title = unescape(post.get("title") or "")
        if not _has_chapter_marker(title) or tlen < 600:
            return True
    return False


def _is_index_like_post(post: dict[str, Any], category_slug: str, cat_post_paths: set[str]) -> bool:
    """True for TOC/index/landing posts that should not be treated as chapters."""
    title = unescape(post.get("title") or "")
    slug = post.get("slug") or ""
    content = post.get("content") or ""
    if post.get("password"):
        return False

    # A post that links to many other posts in the same category is a TOC.
    links = _extract_same_host_links(content)
    same_cat_links = {p for p in links if p in cat_post_paths}
    if len(same_cat_links) >= 3:
        return True

    # Slug exactly matches the category slug and it's not a chapter.
    return bool(slug == category_slug and not _has_chapter_marker(title))


def _extract_same_host_links(html: str) -> set[str]:
    out: set[str] = set()
    for href in re.findall(r'href="([^"]+)"', html or "", re.IGNORECASE):
        href = unescape(href).strip()
        if not href:
            continue
        if href.startswith("//"):
            href = "https:" + href
        if not _is_same_host(href):
            continue
        out.add(_url_dedupe_key(href.split("#")[0]))
    return out


def _extract_toc_links(html: str) -> list[str]:
    """Ordered list of same-host post links from a TOC/index post."""
    out: list[str] = []
    seen: set[str] = set()
    for href in re.findall(r'href="([^"]+)"', html or "", re.IGNORECASE):
        href = unescape(href).strip()
        if not href:
            continue
        if href.startswith("//"):
            href = "https:" + href
        if not _is_same_host(href):
            continue
        key = _url_dedupe_key(href.split("#")[0])
        if key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out


class GunbusterNovelsCrawler(CrawlerTemplate):
    base_url = [
        "https://gunbusternovels.wordpress.com/",
    ]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._posts_cache: list[dict[str, Any]] | None = None
        self._cats_cache: list[dict[str, Any]] | None = None
        self._hub_links: set[str] | None = None
        self._catalog_cache: list[dict[str, Any]] | None = None

    # -- API helpers ------------------------------------------------------- #

    def _api_get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        url = _API + path + "?" + urlencode(params)
        data = self.scraper.get_json(url)
        if not isinstance(data, dict):
            raise LNException(f"Unexpected API response for {url}")
        return data

    def _fetch_categories(self) -> list[dict[str, Any]]:
        if self._cats_cache is not None:
            return self._cats_cache
        data = self._api_get("/categories", {"number": 100, "fields": _CAT_FIELDS})
        cats = [c for c in (data.get("categories") or []) if isinstance(c, dict)]
        self._cats_cache = cats
        return cats

    def _fetch_all_posts(self) -> list[dict[str, Any]]:
        if self._posts_cache is not None:
            return self._posts_cache
        posts: list[dict[str, Any]] = []
        for page in range(1, _MAX_POST_PAGES + 1):
            data = self._api_get(
                "/posts/",
                {
                    "number": 100,
                    "page": page,
                    "order": "ASC",
                    "orderby": "date",
                    "fields": _POST_FIELDS,
                },
            )
            batch = [p for p in (data.get("posts") or []) if isinstance(p, dict)]
            posts.extend(batch)
            found = int(data.get("found") or 0)
            if not batch or len(posts) >= found or len(batch) < 100:
                break
        else:
            logger.warning(
                "Stopped after %d post pages for %s; some posts may be missing",
                _MAX_POST_PAGES,
                _HOST,
            )
        self._posts_cache = posts
        return posts

    def _fetch_hub_links(self) -> set[str]:
        """Links from the site's translation/index hub page (not chapters)."""
        if self._hub_links is not None:
            return self._hub_links
        links: set[str] = set()
        # The translations index page is a stable site-level index (not a novel).
        try:
            data = self._api_get(
                "/posts/slug:translations",
                {"type": "page", "fields": "ID,slug,title,URL,content,type"},
            )
        except Exception as e:  # noqa: BLE001 -- hub page is optional metadata, best-effort
            logger.debug("Could not fetch translations hub page: %s", e)
            self._hub_links = links
            return links
        content = data.get("content") or ""
        links.update(_extract_same_host_links(content))
        self._hub_links = links
        return links

    # -- classification ---------------------------------------------------- #

    def _posts_for_category(self, cat_id: int, posts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for p in posts:
            for c in (p.get("categories") or {}).values():
                if c.get("ID") == cat_id:
                    out.append(p)
                    break
        out.sort(key=lambda x: (x.get("date") or "", x.get("ID") or 0))
        return out

    def _is_qualifying_chapter_post(
        self,
        post: dict[str, Any],
        *,
        hub_links: set[str],
        category_slug: str,
        cat_post_paths: set[str],
    ) -> bool:
        if post.get("password"):
            return False
        if post.get("status") and post.get("status") != "publish":
            return False

        title = unescape(post.get("title") or "")
        slug = post.get("slug") or ""
        url_key = _url_dedupe_key(post.get("URL") or "")

        # Hub landing pages are index posts, not chapters.
        # (A hub link could theoretically point to a real chapter; unlikely.)
        if url_key in hub_links and (not _has_chapter_marker(title) or _is_linkout_post(post)):
            return False

        # TOC/index posts inside the category.
        if _is_index_like_post(post, category_slug, cat_post_paths):
            # A TOC post is not a chapter (it may be a TOC). But don't
            # exclude a real chapter that happens to link to others; require
            # "many" links (>=3) or slug==category slug was already checked.
            content = post.get("content") or ""
            links = _extract_same_host_links(content)
            same_cat = {p for p in links if p in cat_post_paths}
            if len(same_cat) >= 3 or (slug == category_slug and not _has_chapter_marker(title)):
                return False

        # Obvious announcements/meta.
        if _is_announcement_title(title, slug):
            return False

        # Posts filed under a blog/meta category with no chapter marker are
        # almost always announcements or blog posts, not story chapters.
        if not _has_chapter_marker(title):
            for c in (post.get("categories") or {}).values():
                cslug = (c.get("slug") or "").strip()
                cname = (c.get("name") or "").strip()
                if _META_POST_CAT_RE.match(cslug) or _META_POST_CAT_RE.match(cname):
                    return False

        # Off-site / PDF link-out posts with no real chapter body.
        if _is_linkout_post(post):
            return False

        # Must have some meaningful text.
        return _text_len(post.get("content") or "") >= 250

    def _qualifying_posts(
        self,
        cat: dict[str, Any],
        posts: list[dict[str, Any]],
        hub_links: set[str],
    ) -> list[dict[str, Any]]:
        cat_posts = self._posts_for_category(int(cat["ID"]), posts)
        cat_post_paths = {_url_dedupe_key(p.get("URL") or "") for p in cat_posts}
        category_slug = (cat.get("slug") or "").strip()
        return [
            p
            for p in cat_posts
            if self._is_qualifying_chapter_post(
                p,
                hub_links=hub_links,
                category_slug=category_slug,
                cat_post_paths=cat_post_paths,
            )
        ]

    def _is_chaptered_novel(self, cat: dict[str, Any], qualifying: list[dict[str, Any]]) -> bool:
        if len(qualifying) < 5:
            return False
        marked = sum(1 for p in qualifying if _has_chapter_marker(unescape(p.get("title") or "")))
        # Chaptered novels usually have chapter markers; allow a small number of
        # unmarked extras (afterword, preview) but require a clear signal.
        return marked >= 3 and marked >= max(3, len(qualifying) * 0.4)

    def _build_catalog(self) -> list[SearchResult]:
        cats = self._fetch_categories()
        posts = self._fetch_all_posts()
        hub_links = self._fetch_hub_links()

        # First pass: collect qualifying posts per category.
        candidates: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
        for cat in cats:
            slug = (cat.get("slug") or "").strip()
            name = (cat.get("name") or "").strip()
            if not slug or not name:
                continue
            if _NON_NOVEL_CAT_RE.match(slug) or _NON_NOVEL_CAT_RE.match(name):
                continue
            qualifying = self._qualifying_posts(cat, posts, hub_links)
            if not self._is_chaptered_novel(cat, qualifying):
                continue
            candidates.append((cat, qualifying))

        # Second pass: drop grouping/tag categories whose posts mostly belong to
        # another qualifying novel category.
        qual_post_keys: dict[int, set[str]] = {}
        for cat, qualifying in candidates:
            qual_post_keys[int(cat["ID"])] = {
                _url_dedupe_key(p.get("URL") or "") for p in qualifying
            }

        kept: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
        for cat, qualifying in candidates:
            cid = int(cat["ID"])
            own = set(qual_post_keys[cid])
            # A post is "exclusive" if no other qualifying category contains it.
            for other_id, other_keys in qual_post_keys.items():
                if other_id == cid:
                    continue
                own -= other_keys
            total = len(qual_post_keys[cid])
            if total == 0:
                continue
            # Keep if it has enough exclusive posts to be a real novel.
            if len(own) >= 5 or (len(own) >= 3 and len(own) / total >= 0.6):
                kept.append((cat, qualifying))
                continue
            logger.info(
                "Skipping grouping/overlap category %s (%d posts, %d exclusive)",
                cat.get("slug"),
                total,
                len(own),
            )

        results: list[SearchResult] = []
        for cat, qualifying in kept:
            slug = (cat.get("slug") or "").strip()
            name = unescape(cat.get("name") or "").strip()
            url = f"{self.scraper.origin}category/{slug}/"
            info = f"{len(qualifying)} chapters"
            results.append(
                SearchResult(
                    title=name,
                    url=url,
                    info=info,
                )
            )

        results.sort(key=lambda r: r.title.casefold())
        return results

    # -- catalog ----------------------------------------------------------- #

    def _download_catalog(self) -> list[dict[str, Any]]:
        results = self._build_catalog()
        if not results:
            raise LNException(f"No chaptered novels found for {_HOST}")
        if len(results) < _MIN_CATALOG:
            raise LNException(f"Catalog for {_HOST} looks incomplete ({len(results)} novels)")
        # Dedupe by URL (defensive: duplicate category slugs).
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        for r in results:
            key = _url_dedupe_key(r.url)
            if key in seen:
                continue
            seen.add(key)
            out.append(
                {
                    "title": r.title,
                    "url": r.url,
                    "info": r.info or "",
                }
            )
        return out

    def _load_catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._download_catalog()
        return self._catalog_cache

    def _search_results(self) -> list[SearchResult]:
        return [
            SearchResult(title=r["title"], url=r["url"], info=str(r.get("info") or ""))
            for r in self._load_catalog()
        ]

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in (query or "").lower().split() if t]
        if not terms:
            return []
        return [r for r in self._search_results() if all(t in r.title.lower() for t in terms)][:50]

    # -- novel info -------------------------------------------------------- #

    def _category_slug_from_url(self, url: str) -> str:
        segs = [s for s in urlparse(url or "").path.split("/") if s]
        if len(segs) >= 2 and segs[0] == "category":
            return unquote(segs[-1])
        if segs:
            return unquote(segs[-1])
        return ""

    def _find_category(self, slug: str) -> dict[str, Any]:
        slug_norm = (slug or "").strip().casefold()
        for cat in self._fetch_categories():
            if (cat.get("slug") or "").strip().casefold() == slug_norm:
                return cat
        # Fallback: fetch directly.
        data = self._api_get(
            "/categories/slug:" + quote(slug, safe=""),
            {"fields": _CAT_FIELDS},
        )
        if isinstance(data, dict) and data.get("ID"):
            return data
        raise LNException(f"No category found for slug {slug!r} on {_HOST}")

    def _post_lookups(
        self, posts: list[dict[str, Any]]
    ) -> tuple[dict[str, dict[str, Any]], dict[int, dict[str, Any]], dict[str, dict[str, Any]]]:
        by_url: dict[str, dict[str, Any]] = {}
        by_id: dict[int, dict[str, Any]] = {}
        by_slug: dict[str, dict[str, Any]] = {}
        for p in posts:
            url = p.get("URL") or ""
            key = _url_dedupe_key(url)
            if key:
                by_url[key] = p
            pid = p.get("ID")
            if pid is not None:
                try:
                    by_id[int(pid)] = p
                except (TypeError, ValueError):
                    pass
            slug = (p.get("slug") or "").strip()
            if slug:
                by_slug.setdefault(slug, p)
                # Also store decoded form for percent-encoded slugs.
                dec = unquote(slug)
                if dec != slug:
                    by_slug.setdefault(dec, p)
        return by_url, by_id, by_slug

    def _resolve_toc_link(
        self,
        href: str,
        by_url: dict[str, dict[str, Any]],
        by_id: dict[int, dict[str, Any]],
        by_slug: dict[str, dict[str, Any]],
    ) -> dict[str, Any] | None:
        href = unescape((href or "").strip())
        if not href:
            return None
        if href.startswith("//"):
            href = "https:" + href
        # Off-site links are never followed.
        if not _is_same_host(href):
            return None

        # Direct URL match.
        hit = by_url.get(_url_dedupe_key(href.split("#")[0]))
        if hit is not None:
            return hit

        # ?p=ID shortlink.
        m = re.search(r"(?:^|[?&])p=(\d+)(?:&|$)", href)
        if m:
            pid = int(m.group(1))
            if pid in by_id:
                return by_id[pid]

        # Slug match from path.
        path = unquote(urlparse(href).path or "").rstrip("/")
        slug = path.rsplit("/", 1)[-1] if path else ""
        if slug:
            hit = by_slug.get(slug)
            if hit is not None:
                return hit
            # Try numeric-suffix fallback (stale slug like foo-2).
            m2 = re.match(r"^(?P<base>.+)-(\d+)$", slug)
            if m2:
                base = m2.group("base")
                hit = by_slug.get(base)
                if hit is not None:
                    return hit

        # Path-key match without query.
        clean_key = _url_dedupe_key(href.split("#")[0].split("?")[0])
        return by_url.get(clean_key)

    def _find_toc_post(
        self,
        cat_posts: list[dict[str, Any]],
        category_slug: str,
        hub_links: set[str],
    ) -> dict[str, Any] | None:
        """A post in the category that acts as a TOC/index (links to many siblings)."""
        cat_post_paths = {_url_dedupe_key(p.get("URL") or "") for p in cat_posts}
        best: dict[str, Any] | None = None
        best_count = 0
        for p in cat_posts:
            if p.get("password"):
                continue
            content = p.get("content") or ""
            links = _extract_toc_links(content)
            # Count links that resolve to other posts in the same category.
            same_cat = 0
            for href_key in links:
                if href_key in cat_post_paths:
                    # Don't count self-link.
                    if href_key == _url_dedupe_key(p.get("URL") or ""):
                        continue
                    same_cat += 1
            if same_cat >= 3 and same_cat > best_count:
                # Prefer hub-linked or slug-matching post when counts tie.
                best = p
                best_count = same_cat
        return best

    def _extract_chapter_order(
        self,
        cat: dict[str, Any],
        cat_posts: list[dict[str, Any]],
        qualifying: list[dict[str, Any]],
        hub_links: set[str],
    ) -> list[dict[str, Any]]:
        """Return qualifying posts in reading order, using TOC when available."""
        category_slug = (cat.get("slug") or "").strip()
        toc_post = self._find_toc_post(cat_posts, category_slug, hub_links)
        qualifying_by_key = {_url_dedupe_key(p.get("URL") or ""): p for p in qualifying}
        by_url, by_id, by_slug = self._post_lookups(cat_posts)

        if toc_post is None:
            # No TOC: date order.
            return list(qualifying)

        toc_url = _url_dedupe_key(toc_post.get("URL") or "")
        logger.info(
            "Using TOC post %s for category %s",
            toc_post.get("URL"),
            category_slug,
        )

        ordered: list[dict[str, Any]] = []
        seen: set[str] = set()
        skipped_offsite = 0
        skipped_unresolved = 0
        skipped_nonchapter = 0
        skipped_locked = 0
        skipped_duplicate = 0

        for href in re.findall(r'href="([^"]+)"', toc_post.get("content") or "", re.IGNORECASE):
            href = unescape(href).strip()
            if not href:
                continue
            if href.startswith("//"):
                href = "https:" + href
            # Skip off-site links.
            if not _is_same_host(href):
                skipped_offsite += 1
                logger.warning("Skipping off-site TOC link: %s", href[:200])
                continue

            # Skip links to media/PDF on same host (not a post).
            low = href.lower().split("?")[0]
            if low.endswith(".pdf") or "/wp-content/uploads/" in low:
                skipped_offsite += 1
                logger.warning("Skipping media/PDF TOC link: %s", href[:200])
                continue

            post = self._resolve_toc_link(href, by_url, by_id, by_slug)
            if post is None:
                skipped_unresolved += 1
                logger.warning("Skipping unresolved TOC link: %s", href[:200])
                continue

            key = _url_dedupe_key(post.get("URL") or "")
            if key == toc_url:
                continue
            if key in seen:
                skipped_duplicate += 1
                continue
            seen.add(key)

            # Locked?
            if post.get("password"):
                skipped_locked += 1
                logger.warning("Skipping locked TOC chapter: %s", post.get("URL"))
                continue

            # Is it a qualifying chapter?
            q = qualifying_by_key.get(key)
            if q is None:
                # It might be a non-qualifying post (announcement, link-out, etc.)
                title = unescape(post.get("title") or "")
                if _is_linkout_post(post):
                    skipped_offsite += 1
                    logger.warning(
                        "Skipping off-site/link-out TOC post: %s (%s)",
                        title,
                        post.get("URL"),
                    )
                elif _is_announcement_title(title, post.get("slug") or ""):
                    skipped_nonchapter += 1
                    logger.warning(
                        "Skipping announcement/meta TOC post: %s (%s)",
                        title,
                        post.get("URL"),
                    )
                else:
                    # Unknown non-qualifying post - skip but log.
                    skipped_nonchapter += 1
                    logger.warning(
                        "Skipping non-chapter TOC post: %s (%s)",
                        title,
                        post.get("URL"),
                    )
                continue

            ordered.append(q)

        # Append any qualifying posts not in TOC (rare) in date order.
        for p in qualifying:
            key = _url_dedupe_key(p.get("URL") or "")
            if key in seen or key == toc_url:
                continue
            logger.warning(
                "Qualifying post not in TOC, appending: %s",
                p.get("URL"),
            )
            ordered.append(p)
            seen.add(key)

        if skipped_offsite:
            logger.warning("Skipped %d off-site/media TOC links", skipped_offsite)
        if skipped_unresolved:
            logger.warning("Skipped %d unresolved TOC links", skipped_unresolved)
        if skipped_nonchapter:
            logger.warning("Skipped %d non-chapter TOC posts", skipped_nonchapter)
        if skipped_locked:
            logger.warning("Skipped %d locked TOC chapters", skipped_locked)
        if skipped_duplicate:
            logger.warning("Skipped %d duplicate TOC links", skipped_duplicate)

        return ordered

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        slug = self._category_slug_from_url(novel.url)
        if not slug:
            raise LNException(f"Could not determine category slug from {self.novel_url}")

        cat = self._find_category(slug)
        posts = self._fetch_all_posts()
        hub_links = self._fetch_hub_links()

        category_slug = (cat.get("slug") or "").strip() or slug
        cat_posts = self._posts_for_category(int(cat["ID"]), posts)
        if not cat_posts:
            raise LNException(f"No posts found for category {category_slug!r} on {_HOST}")

        qualifying = self._qualifying_posts(cat, posts, hub_links)
        chapter_posts = self._extract_chapter_order(cat, cat_posts, qualifying, hub_links)

        if not chapter_posts:
            raise LNException(f"No resolvable chapter posts found for {category_slug!r} on {_HOST}")

        novel.title = unescape(cat.get("name") or category_slug).strip()
        # Normalize the novel URL to the category URL.
        self.novel_url = f"{self.scraper.origin}category/{category_slug}/"

        # Synopsis/description from category description if present.
        desc = squash_html_text(unescape(cat.get("description") or ""))
        if desc:
            novel.synopsis = desc

        # Collect tags from chapter posts (lightweight).
        tags: list[str] = []
        seen_tags: set[str] = set()
        for p in chapter_posts[:20]:
            for t in (p.get("tags") or {}).values():
                name = unescape(t.get("name") or "").strip()
                if not name:
                    continue
                key = name.casefold()
                if key in seen_tags:
                    continue
                seen_tags.add(key)
                tags.append(name)
        if tags:
            novel.tags = tags

        # Build chapters.
        self._bodies: dict[str, str] = {}
        novel.volumes = [Volume(id=1, title="Chapters")]
        for idx, p in enumerate(chapter_posts, 1):
            title = unescape(p.get("title") or "").strip()
            url = p.get("URL") or ""
            if not url:
                continue
            self._bodies[url] = (p.get("content") or "").strip()
            novel.chapters.append(
                Chapter(
                    id=idx,
                    volume=1,
                    url=url,
                    title=title,
                )
            )

        if not novel.chapters:
            raise LNException(f"No chapter URLs found for {category_slug!r} on {_HOST}")

        # Metadata from index/TOC post or hub-linked post.
        self._apply_index_metadata(cat, cat_posts, hub_links, novel)

        # Default status: unknown (no explicit site-wide status field).
        if not getattr(novel, "author", None):
            # This is a single-translator fan blog; credit is not per-novel on the page.
            # Leave author unset rather than guessing.
            pass

    def _apply_index_metadata(
        self,
        cat: dict[str, Any],
        cat_posts: list[dict[str, Any]],
        hub_links: set[str],
        novel: Novel,
    ) -> None:
        # Find a metadata source post: prefer hub-linked post in this category,
        # then TOC post, then any hub-linked post that links into this category.
        cat_post_paths = {_url_dedupe_key(p.get("URL") or "") for p in cat_posts}
        category_slug = (cat.get("slug") or "").strip()

        index_post: dict[str, Any] | None = None
        # Hub-linked post in this category.
        for p in cat_posts:
            key = _url_dedupe_key(p.get("URL") or "")
            if key in hub_links:
                index_post = p
                break
        # TOC post.
        if index_post is None:
            index_post = self._find_toc_post(cat_posts, category_slug, hub_links)

        # Look outside category: hub-linked post that links to category posts.
        if index_post is None:
            all_posts = self._fetch_all_posts()
            for p in all_posts:
                key = _url_dedupe_key(p.get("URL") or "")
                if key not in hub_links:
                    continue
                links = _extract_same_host_links(p.get("content") or "")
                if len(links & cat_post_paths) >= 2:
                    index_post = p
                    break

        if index_post is None:
            return

        content = index_post.get("content") or ""
        text = _post_text(content)

        # Synopsis: prefer explicit "Synopsis/Summary/Description" block.
        synopsis = self._extract_synopsis(text, content)
        if synopsis and not novel.synopsis:
            novel.synopsis = synopsis
        elif synopsis and len(synopsis) > len(novel.synopsis or ""):
            # Use the longer/better one.
            novel.synopsis = synopsis

        # Author: "written by ..." or "Author: ..."
        author = self._extract_author(text)
        if author:
            novel.author = author

        # Status from explicit signals only.
        status = self._extract_status(text)
        if status is not NovelStatus.unknown:
            novel.status = status.value

        # Cover: first real image from index post content.
        cover = self._extract_cover(content)
        if cover:
            novel.cover_url = cover

    def _extract_synopsis(self, text: str, html: str) -> str | None:
        # Try to find an explicit synopsis/summary block.
        lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
        # Look for "Synopsis:" / "Summary:" label.
        for i, ln in enumerate(lines):
            m = _SYN_START_RE.match(ln)
            if not m:
                continue
            parts: list[str] = []
            rest = (m.group(1) or "").strip()
            if rest:
                parts.append(rest)
            for j in range(i + 1, len(lines)):
                nxt = lines[j].strip()
                if not nxt:
                    if parts:
                        break
                    continue
                if _SYN_STOP_RE.match(nxt) or _META_LINE_RE.match(nxt):
                    break
                # Stop at TOC-like link-heavy lines / chapter markers in isolation.
                if re.match(r"^(?:part\s+\d+|chapter\s+\d+)\b", nxt, re.IGNORECASE):
                    break
                parts.append(nxt)
                if len(" ".join(parts)) > 2000:
                    break
            if parts:
                return " ".join(parts).strip()

        # Fallback: first descriptive paragraph block before TOC/meta/link-list
        # lines. Covers short description posts and TOC/index landing pages.
        cleaned = self._clean_description_lines(lines)
        if cleaned:
            return cleaned
        return None

    def _clean_description_lines(self, lines: list[str]) -> str | None:
        out: list[str] = []
        for i, ln in enumerate(lines):
            if not ln:
                continue
            if _META_LINE_RE.match(ln):
                if out:
                    break
                continue
            if _SYN_STOP_RE.match(ln):
                break
            # Stop at chapter/TOC link lines (not blurb text mentioning chapters).
            if (
                len(ln) < 160
                and _CHAPTER_MARK_RE.search(ln)
                and (
                    re.match(
                        r"^(?:\d{1,3}[\.\):\-]\s*)?"
                        r"(?:ch(?:apter)?\.?\s*:?\s*\d|part\s*:?\s*\d|episode\s*:?\s*\d"
                        r"|prologue|epilogue|afterword|intermission|final\s+chapter"
                        r"|vol(?:ume)?\.?\s*\d)\b",
                        ln,
                        re.IGNORECASE,
                    )
                    or re.search(r"#\s*\d+\b", ln)
                )
            ):
                if out:
                    break
                continue
            # Numbered TOC entry like "0. BARREL PREVIEW".
            if (
                re.match(r"^\d{1,3}[\.\):]\s+\S", ln)
                and len(ln) < 120
                and (not re.search(r"[.!?][\"')\]]*\s*$", ln) or _CHAPTER_MARK_RE.search(ln))
            ):
                if out:
                    break
                continue
            # Skip a leading title echo (short heading, not a blurb sentence).
            if (
                not out
                and len(ln) < 100
                and not ln.endswith(":")
                and not re.search(r"[.!?][\"')\]]*\s*$", ln)
            ):
                remaining = " ".join(x.strip() for x in lines[i + 1 :] if x.strip()).strip()
                if len(remaining) > 60:
                    continue
                if len(lines) <= 2 and len(ln) < 60:
                    continue
            # Skip/break on short heading-like lines.
            if len(ln) < 60 and ln.endswith(":"):
                if out:
                    break
                continue
            out.append(ln)
            if len(" ".join(out)) > 800:
                break
        text = " ".join(out).strip()
        if len(text) < 30:
            return None
        # Don't use it if it's mostly a download instruction.
        if re.search(r"\b(?:download|pdf|epub)\b", text, re.IGNORECASE) and len(text) < 300:
            return None
        return text[:2000]

    def _extract_author(self, text: str) -> str | None:
        # Explicit "Author:" / "Written by" patterns.
        m = re.search(
            r"(?:^|\n|[.!?,]\s+)(?:(?:was|is|were)\s+written\s+by|written\s+by|author)\s*[:：]?\s+"
            r"([A-Z][^\n.;]{2,80}?)(?:\s+and\s+published|\s+for\s+|\.|,|\n|$)",
            text,
            re.IGNORECASE,
        )
        if not m:
            # "X was written by Name" where words intervene before the verb.
            m = re.search(
                r"\b(?:was|is|were)\s+(?:originally\s+)?written\s+by\s+"
                r"([A-Z][^\n.;]{2,80}?)(?:\s+and\s+published|\s+for\s+|\.|,|\n|$)",
                text,
                re.IGNORECASE,
            )
        if m:
            name = " ".join(m.group(1).split()).strip()
            # Filter obvious non-names.
            if (
                name
                and not re.search(r"\b(?:unknown|n/?a|none|tbd)\b", name, re.IGNORECASE)
                and len(name.split()) <= 8
            ):
                return name
        m2 = re.search(r"(?:^|\n|[.!?,]\s+)Author\s*[:：]\s*([^\n]{2,80})", text)
        if m2:
            name = " ".join(m2.group(1).split()).strip()
            if name and len(name.split()) <= 8:
                return name
        return None

    def _extract_status(self, text: str) -> NovelStatus:
        # Only explicit signals.
        for line in text.split("\n"):
            ln = line.strip()
            if not ln or len(ln) > 120:
                continue
            m = re.match(
                r"^(?:status|translation\s+status|tl\s+status)\s*[:：]\s*(.+)$",
                ln,
                re.IGNORECASE,
            )
            if m:
                val = m.group(1).strip()
                for status, rx in _STATUS_RE.items():
                    if rx.search(val):
                        return status
                return NovelStatus.unknown
            # Short standalone token.
            if re.fullmatch(
                r"(?:completed?|finished|ongoing|hiatus|dropped|cancelled|canceled|discontinued)",
                ln,
                re.IGNORECASE,
            ):
                for status, rx in _STATUS_RE.items():
                    if rx.search(ln):
                        return status
        # "will not be continued" / "discontinued" explicit signals.
        if re.search(
            r"\b(?:will\s+not\s+be\s+continued|discontinued|no\s+longer\s+being\s+translated)\b",
            text,
            re.IGNORECASE,
        ):
            # Be conservative: only if it looks like a status statement.
            for line in text.split("\n"):
                ln = line.strip()
                if len(ln) > 200:
                    continue
                if re.search(
                    r"\b(?:will\s+not\s+be\s+continued|discontinued|no\s+longer\s+being\s+translated)\b",
                    ln,
                    re.IGNORECASE,
                ) and (
                    re.search(
                        r"\b(?:series|translation|project|novel)\b",
                        ln,
                        re.IGNORECASE,
                    )
                    or len(ln) < 80
                ):
                    return NovelStatus.cancelled
        return NovelStatus.unknown

    def _extract_cover(self, html: str) -> str | None:
        if not html:
            return None
        soup = self.scraper.make_soup(html)
        # Prefer og:image-like meta? No, we don't have the full page here.
        # Use first content image that looks like a cover.
        for img in soup.find_all("img"):
            src = (
                img.get("data-src")
                or img.get("data-orig-file")
                or img.get("src")
                or img.get("data-lazy-src")
            )
            if not src:
                continue
            url = _img_url(str(src))
            if url:
                return self.absolute_url(url)
        return None

    # -- chapter body ------------------------------------------------------ #

    def download_chapter(self, chapter: Chapter) -> None:
        html = getattr(self, "_bodies", {}).pop(chapter.url, "")
        if not html:
            html = self._fetch_chapter_html(chapter.url)
        if not html:
            raise LNException(f"No chapter body content for {chapter.url}")

        # Password-protected / locked.
        if _LOCKED_BODY_RE.search(html[:5000]):
            raise LNException(f"Password-protected chapter: {chapter.url}")

        soup = self.scraper.make_soup(html)
        if soup.body is None:
            # wrap fragment
            soup = self.scraper.make_soup(f"<body>{html}</body>")

        # Remove obvious junk elements.
        for sel in [
            "script",
            "style",
            "noscript",
            "iframe",
            "form",
            "ins",
            ".sharedaddy",
            ".jp-relatedposts",
            ".wpcnt",
            ".post-navigation",
            ".entry-meta",
            ".entry-footer",
            ".site-info",
            "#comments",
            ".comments-area",
            ".sd-sharing-enabled",
            ".wp-block-buttons",
            ".wp-block-post-navigation-link",
        ]:
            for tag in soup.select(sel):
                tag.decompose()

        # Remove WordPress block separators/nav artifacts.
        for tag in soup.find_all(["hr"]):
            # Keep hr only if it's clearly a scene break? Better remove WP separators.
            classes = " ".join(tag.get("class") or [])
            if "wp-block-separator" in classes or not tag.get_text(strip=True):
                tag.decompose()

        self._clean_body_nodes(soup)

        body = soup.body or soup
        if _SHORT_LOCK_RE.search(body.get_text(" ", strip=True)[:2000]):
            raise LNException(f"Locked chapter: {chapter.url}")

        cleaned = self.cleaner.extract_contents(body)
        if not cleaned or len(re.sub(r"<[^>]+>", " ", cleaned).strip()) < 50:
            # Fallback: try to return the body content directly.
            text = body.get_text(" ", strip=True)
            if len(text) < 50:
                raise LNException(f"Empty chapter body for {chapter.url}")
            chapter.body = cleaned or str(body)
            return
        chapter.body = cleaned

    def _fetch_chapter_html(self, url: str) -> str:
        # Try WP.com API by slug first.
        slug = _slug(url)
        try:
            data = self._api_get(
                f"/posts/slug:{quote(slug, safe='')}",
                {"fields": "ID,URL,slug,title,content,password,status,type"},
            )
            if isinstance(data, dict) and data.get("content"):
                if data.get("password"):
                    raise LNException(f"Password-protected chapter: {url}")
                return cast(str, data.get("content") or "")
        except LNException:
            raise
        except Exception as e:  # noqa: BLE001 -- fall back to page fetch for any API error
            logger.debug("API slug fetch failed for %s: %s", url, e)

        # Fallback: fetch the page.
        try:
            soup = self.scraper.get_soup(url)
        except Exception as e:
            # 403 on WP.com can mean password-protected/private.
            msg = str(e)
            if "403" in msg or "Forbidden" in msg:
                raise LNException(f"Chapter inaccessible (possibly locked): {url}") from e
            raise

        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {url}")
        entry = (
            soup.select_one(".entry-content")
            or soup.select_one(".post-content")
            or soup.select_one("article")
        )
        if entry is None:
            return ""
        return str(entry)

    def _clean_body_nodes(self, soup: Any) -> None:
        body = soup.body or soup

        # Remove nav-like paragraphs/links at start/end.
        for tag in list(body.find_all(["p", "div", "span"])):
            if tag.parent is None:
                continue
            text = " ".join(tag.get_text(" ", strip=True).split())
            if not text:
                continue
            # Navigation lines (Prev/Next/TOC).
            if len(text) < 220 and _NAV_LINE_RE.match(text):
                tag.decompose()
                continue
            # Footer/promo/watermark lines.
            if len(text) < 350 and _FOOTER_LINE_RE.search(text):
                tag.decompose()
                continue
            # "Refer to our previous post" / recruitment / promo.
            if (
                len(text) < 400
                and re.search(
                    r"\b(?:refer\s+to\s+(?:our|my)\s+previous\s+post|recruit(?:ing|ment)\b|"
                    r"we\s+are\s+(?:recruiting|looking\s+for)|join\s+our\s+(?:team|discord)|"
                    r"discord\s+server|patreon\.com|ko-?fi\.com|buymeacoffee)\b",
                    text,
                    re.IGNORECASE,
                )
                and (
                    len(text) < 300
                    or re.search(
                        r"\b(?:recruit|discord|patreon|ko-?fi|buymeacoffee|previous\s+post)\b",
                        text,
                        re.IGNORECASE,
                    )
                )
            ):
                tag.decompose()
                continue
            # Pasted metadata lines (Alternative Names / Raw Link etc.) in body.
            if len(text) < 300 and re.match(
                r"^(?:alternative\s+names?|alt(?:ernate)?\s+names?|raw\s+link|raws?"
                r"|manga\s+raw|novel\s+updates?|associated\s+names?)\s*[:：]",
                text,
                re.IGNORECASE,
            ):
                tag.decompose()
                continue

        # Remove empty paragraphs.
        for tag in list(body.find_all(["p", "div"])):
            if tag.parent is None:
                continue
            if tag.find(["img", "figure", "iframe", "video", "audio"]):
                continue
            if not tag.get_text(" ", strip=True):
                tag.decompose()

        # Unwrap common WP wrappers that add no meaning.
        for tag in list(body.find_all("div")):
            if tag.parent is None:
                continue
            classes = " ".join(tag.get("class") or [])
            if "entry-content" in classes or "wp-block" in classes:
                tag.unwrap()
