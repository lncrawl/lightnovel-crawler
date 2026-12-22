"""Half Moon Translations (acupofhalfmoon.wordpress.com) — English fan
translations of Chinese/Korean web novels (romance/shounen-ai/yaoi), read via
the WordPress.com public API (public-api.wordpress.com/rest/v1.1).

Novels are WordPress categories; each novel has an index post (synopsis,
metadata, table of contents) and chapter posts in that category. The TOC links
are the canonical chapter list and are resolved against the site's post index
(some chapters are miscategorized in genre categories and missing from the
novel category listing but still exist and are TOC-linked). Off-site and
unresolvable TOC links are skipped and logged; password-protected posts are
skipped (or fail when downloaded directly).
"""

from html import unescape
import logging
import re
import time
from typing import Any, Dict, List, Optional, Set, Tuple, cast
from urllib.parse import unquote, urlencode, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_HOST = "acupofhalfmoon.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST

_CAT_FIELDS = "ID,name,slug,post_count,description,parent"
_POST_FIELDS = (
    "ID,slug,title,URL,date,modified,categories,tags,type,status,"
    "password,content,excerpt,word_count,parent"
)
_POST_SCAN_FIELDS = "ID,slug,title,URL,date,type,status,password,excerpt,categories"
_MAX_POST_PAGES = 10
_MIN_CATALOG = 3
_CATALOG_VERSION = 2

# Genre/grouping categories that are not novels.
_NON_NOVEL_CAT_RE = re.compile(
    r"^(?:uncategorized|genres?|shounen[- ]?ai|yaoi|bl|romance|news|blog|misc"
    r"|announcements?|updates?)$",
    re.IGNORECASE,
)

# A chapter marker in a title (handles "Chpt: 1", "Chapter 2", "Chpt 3 (END)").
_CHAPTER_MARK_RE = re.compile(
    r"\b(?:ch(?:pt)?\.?\s*:?\s*\d+(?:\.\d+)?|chapter\s*:?\s*\d+(?:\.\d+)?"
    r"|episode\s*:?\s*\d+(?:\.\d+)?|part\s*:?\s*\d+(?:\.\d+)?)\b",
    re.IGNORECASE,
)
# A chapter marker in a slug.
_SLUG_CHAPTER_RE = re.compile(r"(?:^|-)ch(?:pt)?-?\d+(?:-|$)", re.IGNORECASE)

# Obvious non-story post slugs/titles (announcements, notices).
_META_SLUG_RE = re.compile(
    r"^(?:announcement|announcements?|news|site-?update|hiatus-?notice"
    r"|schedule|poll|giveaway|recruit(?:ment)?)\b",
    re.IGNORECASE,
)
_META_TITLE_RE = re.compile(
    r"^\s*\[(?:announcement|notice|site\s+update|schedule)\]",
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
_TOC_STOP_LINE_RE = re.compile(
    r"^(?:table\s+of\s+contents|toc)\s*[:：]?$",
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

# Volume/section heading in TOC (when not a chapter link).
_VOLUME_LABEL_RE = re.compile(
    r"^(?:arc|volume|book|season|part|act|episode|extra(?:s)?|side\s+stor(?:y|ies)"
    r"|specials?|bonus|prologue|epilogue)\b",
    re.IGNORECASE,
)


def _clean(text: str) -> str:
    return " ".join(unescape(text or "").split())


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", _clean(text)).strip().casefold()


def _slug(text: str) -> str:
    return unquote(urlparse(text or "").path).rstrip("/").rsplit("/", 1)[-1]


def _photon(url: str) -> str:
    """WordPress.com uploads may 403 on the blog host; Photon serves the same file."""
    clean = unescape(url or "").split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _img_url(src: str) -> Optional[str]:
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


def _is_category_url(url: str) -> bool:
    try:
        p = urlparse(url or "")
    except ValueError:
        return False
    host = (p.hostname or "").lower()
    if host not in {_HOST, "www." + _HOST}:
        return False
    return bool(re.match(r"^/category/[^/]+/?$", p.path or ""))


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
        return unquote(url or "").strip().lower()
    host = (p.hostname or "").lower().removeprefix("www.")
    path = unquote(p.path or "/").rstrip("/").lower()
    return f"{host}{path}"


def _norm_url(url: str) -> str:
    return _url_dedupe_key(url)


def _is_chapter_like(title: str = "", slug: str = "") -> bool:
    return bool(_CHAPTER_MARK_RE.search(title or "") or _SLUG_CHAPTER_RE.search(slug or ""))


def _is_meta_post(url: str = "", title: str = "", slug: str = "") -> bool:
    s = slug or _slug(url)
    t = (title or "").strip()
    if _META_SLUG_RE.search(s) or _META_TITLE_RE.search(t):
        return True
    tl = t.lower()
    return bool("password chapter" in tl and "summary" in tl)


def _lines_from_html(html: str) -> List[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|h\d|li|div|figure|figcaption|ul|ol|tr|td|th|blockquote)>",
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


def _parse_status(text: str) -> Optional[NovelStatus]:
    for status, rx in _STATUS_RE.items():
        if rx.search(text or ""):
            return status
    return None


def _rating_tag(tag: str) -> bool:
    return bool(re.search(r"\b(?:r-?\s*1[58]|r-?\s*18\+?)\b", tag or "", re.IGNORECASE))


class ACupOfHalfMoonCrawler(CrawlerTemplate):
    base_url = ["https://acupofhalfmoon.wordpress.com/"]
    language = "en"
    has_mtl = False
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._post_index: Optional[List[Dict[str, Any]]] = None
        self._catalog_data: Optional[List[Dict[str, Any]]] = None

    # -- WP.com API ------------------------------------------------------ #

    def _api_get(self, path: str, params: Dict[str, str]) -> Dict[str, Any]:
        url = _API + path
        if params:
            url = url + "?" + urlencode(params)
        return cast(Dict[str, Any], self.scraper.get_json(url) or {})

    def _paged_posts(
        self,
        *,
        post_type: str = "post",
        fields: str,
        category: Optional[str] = None,
        search: Optional[str] = None,
        max_pages: int = _MAX_POST_PAGES,
        extra: Optional[Dict[str, str]] = None,
    ) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        page = 1
        while page <= max_pages:
            params: Dict[str, str] = {
                "type": post_type,
                "number": "100",
                "page": str(page),
                "fields": fields,
                "order": "ASC",
            }
            if category:
                params["category"] = category
            if search:
                params["search"] = search
            if extra:
                params.update(extra)
            data = self._api_get("/posts/", params)
            batch = data.get("posts") or []
            if not isinstance(batch, list) or not batch:
                break
            items.extend(cast(List[Dict[str, Any]], batch))
            found = int(data.get("found") or 0)
            if len(items) >= found or len(batch) < 100:
                break
            page += 1
            time.sleep(0.1)
        return items

    def _fetch_post(self, post_id: int, fields: str) -> Dict[str, Any]:
        return cast(
            "Dict[str, Any]",
            self.scraper.get_json(f"{_API}/posts/{post_id}?fields={fields}") or {},
        )

    def _fetch_by_slug(
        self, slug: str, *, post_type: str = "post", fields: str = _POST_FIELDS
    ) -> Optional[Dict[str, Any]]:
        data = self._api_get(
            "/posts/",
            {
                "type": post_type,
                "number": "1",
                "fields": fields,
                "slug": slug,
            },
        )
        batch = data.get("posts") or []
        if isinstance(batch, list) and batch:
            item = batch[0]
            if isinstance(item, dict):
                return cast(Dict[str, Any], item)
        return None

    def _fetch_categories(self) -> List[Dict[str, Any]]:
        data = self._api_get("/categories/", {"number": "100", "fields": _CAT_FIELDS})
        cats = data.get("categories") or []
        if not isinstance(cats, list):
            return []
        return cast(List[Dict[str, Any]], cats)

    def _ensure_post_index(self) -> List[Dict[str, Any]]:
        if self._post_index is not None:
            return self._post_index
        self._post_index = self._paged_posts(
            post_type="post",
            fields=_POST_SCAN_FIELDS,
            max_pages=_MAX_POST_PAGES,
        )
        logger.info("acupofhalfmoon: indexed %d posts", len(self._post_index))
        return self._post_index

    def _build_lookup(
        self, posts: Optional[List[Dict[str, Any]]] = None
    ) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, List[Dict[str, Any]]]]:
        if posts is None:
            posts = self._ensure_post_index()
        by_url: Dict[str, Dict[str, Any]] = {}
        by_slug: Dict[str, List[Dict[str, Any]]] = {}
        for item in posts:
            url = _norm_url(str(item.get("URL") or ""))
            if url:
                by_url[url] = item
            slug = str(item.get("slug") or "").strip().lower()
            if slug:
                by_slug.setdefault(slug, []).append(item)
        return by_url, by_slug

    # -- novel/category helpers ------------------------------------------ #

    def _is_novel_category(self, cat: Dict[str, Any]) -> bool:
        slug = str(cat.get("slug") or "").strip().lower()
        name = str(cat.get("name") or "").strip()
        if not slug or not name:
            return False
        if _NON_NOVEL_CAT_RE.match(slug) or _NON_NOVEL_CAT_RE.match(name):
            return False
        # Genre/grouping categories have no direct chapter posts of their own in
        # practice; novel categories on this site are leaf series categories.
        # Keep categories that have posts and are not obvious non-novel buckets.
        try:
            post_count = int(cat.get("post_count") or 0)
        except (TypeError, ValueError):
            post_count = 0
        return post_count > 0

    def _novel_categories(self) -> List[Dict[str, Any]]:
        cats = self._fetch_categories()
        novels = [c for c in cats if self._is_novel_category(c)]
        if not novels:
            raise LNException("No novel categories found on acupofhalfmoon")
        return novels

    def _category_slug_from_url(self, url: str) -> Optional[str]:
        try:
            p = urlparse(url or "")
        except ValueError:
            return None
        host = (p.hostname or "").lower()
        if host not in {_HOST, "www." + _HOST}:
            return None
        m = re.match(r"^/category/([^/]+)/?$", p.path or "")
        if m:
            return unquote(m.group(1)).strip().lower()
        return None

    def _post_slug_from_url(self, url: str) -> Optional[str]:
        if not _is_same_host(url):
            return None
        slug = _slug(url)
        return slug or None

    def _index_post_for_category(
        self, category_name: str, posts: List[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        candidates: List[Dict[str, Any]] = []
        for post in posts:
            cats = post.get("categories") or {}
            if not isinstance(cats, dict) or category_name not in cats:
                continue
            title = str(post.get("title") or "")
            slug = str(post.get("slug") or "")
            if _is_chapter_like(title, slug):
                continue
            if _is_meta_post(url=str(post.get("URL") or ""), title=title, slug=slug):
                continue
            candidates.append(post)
        if not candidates:
            return None

        # Prefer the one whose slug is closest to the category slug / shortest
        # (index posts usually share the novel slug), but deterministically.
        def score(p: Dict[str, Any]) -> Tuple[int, int, str]:
            slug = str(p.get("slug") or "")
            # Prefer posts that look like a TOC/intro (have "table of contents"
            # in content when available) - but scan index has no content.
            has_toc = 0
            excerpt = str(p.get("excerpt") or "")
            if re.search(r"table of contents|synopsis|description", excerpt, re.IGNORECASE):
                has_toc = -1
            return (has_toc, len(slug), slug)

        candidates.sort(key=score)
        return candidates[0]

    def _resolve_novel_context(self, novel_url: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Return (category, index_post_scan) for a novel URL."""
        cats = self._novel_categories()
        cat_by_slug = {str(c.get("slug") or "").strip().lower(): c for c in cats}

        # 1) Category URL.
        cat_slug = self._category_slug_from_url(novel_url)
        if cat_slug:
            cat = cat_by_slug.get(cat_slug)
            if not cat:
                raise LNException(f"Unknown acupofhalfmoon category: {cat_slug}")
            posts = self._ensure_post_index()
            index_post = self._index_post_for_category(str(cat.get("name") or ""), posts)
            if not index_post:
                raise LNException(f"No index post found for acupofhalfmoon category: {cat_slug}")
            return cat, index_post

        # 2) Post URL (index post or chapter post).
        post_slug = self._post_slug_from_url(novel_url)
        if not post_slug:
            raise LNException(f"Invalid acupofhalfmoon novel URL: {novel_url}")

        # Try to find in cached index first.
        posts = self._ensure_post_index()
        by_url, by_slug = self._build_lookup(posts)
        norm = _norm_url(novel_url)
        item = by_url.get(norm)
        if item is None:
            candidates = by_slug.get(post_slug.lower(), [])
            item = candidates[0] if candidates else None

        if item is None:
            # Fallback: fetch the post directly.
            item = self._fetch_by_slug(post_slug, post_type="post", fields=_POST_SCAN_FIELDS)

        if not isinstance(item, dict) or not item.get("ID"):
            raise LNException(f"Post not found on acupofhalfmoon: {novel_url}")

        item_cats = item.get("categories") or {}
        if not isinstance(item_cats, dict):
            item_cats = {}

        # Pick the novel category this post belongs to.
        chosen: Optional[Dict[str, Any]] = None
        for slug, cat in cat_by_slug.items():
            name = str(cat.get("name") or "")
            if name in item_cats or slug in item_cats:
                chosen = cat
                break
        if chosen is None:
            # Maybe the URL is the index post and its categories don't include a
            # recognized novel category (unlikely) - try matching by slug.
            for slug, cat in cat_by_slug.items():
                if slug == post_slug.lower():
                    chosen = cat
                    break
        if chosen is None:
            raise LNException(f"Could not map URL to an acupofhalfmoon novel category: {novel_url}")

        index_post = self._index_post_for_category(str(chosen.get("name") or ""), posts)
        if not index_post:
            # The post itself may be the index post.
            title = str(item.get("title") or "")
            if not _is_chapter_like(title, str(item.get("slug") or "")):
                index_post = item
            else:
                raise LNException(
                    f"No index post found for acupofhalfmoon category: {chosen.get('slug')}"
                )
        return chosen, index_post

    # -- TOC / metadata -------------------------------------------------- #

    def _is_offsite_chapter_like(self, href: str, text: str) -> bool:
        host = (urlparse(href).hostname or "").lower()
        if not host or _is_same_host(href):
            return False
        t = (text or "").strip().lower()
        if not t:
            return False
        # Obvious non-chapter destinations.
        if any(
            x in host
            for x in (
                "novelupdates.com",
                "jjwxc.net",
                "gongzicp.com",
                "ko-fi.com",
                "patreon.com",
                "discord.",
                "twitter.com",
                "x.com",
                "facebook.com",
                "instagram.com",
                "imgur.com",
                "i0.wp.com",
                "i1.wp.com",
                "i2.wp.com",
                "cdn.",
                "amazon.",
                "docs.google.com",
                "drive.google.com",
            )
        ):
            return False
        if re.search(r"\.(?:jpg|jpeg|png|gif|webp|pdf)(?:$|\?)", href, re.IGNORECASE):
            return False
        # Looks like a chapter link if it has chapter marker or chapterish text.
        slug = _slug(href)
        return bool(_is_chapter_like(text, slug) or re.search(r"\bchapter\b|\bch\b", t))

    def _extract_toc(self, html: str, novel_url: str) -> List[Dict[str, str]]:
        soup = self.scraper.make_soup(html)
        novel_norm = _norm_url(novel_url)
        body = soup.body or soup

        # Locate TOC start.
        toc_started = False
        for el in body.find_all(
            ["h1", "h2", "h3", "h4", "h5", "h6", "p", "div", "li", "strong", "b"]
        ):
            text = _clean(el.get_text(" ", strip=True))
            if _TOC_STOP_LINE_RE.match(text):
                toc_started = True
                break
        # Fallback: if no explicit TOC marker, scan the whole page.
        scan_all = not toc_started

        links: List[Dict[str, str]] = []
        seen: Set[str] = set()
        current_volume = ""
        started = scan_all

        for el in body.find_all(True):
            # Detect TOC start marker.
            if not started and el.name in {
                "h1",
                "h2",
                "h3",
                "h4",
                "h5",
                "h6",
                "p",
                "div",
                "li",
                "strong",
                "b",
            }:
                text = _clean(el.get_text(" ", strip=True))
                if _TOC_STOP_LINE_RE.match(text):
                    started = True
                continue

            if not started:
                continue

            # Volume/section heading (non-link block text).
            if (
                el.name in {"h1", "h2", "h3", "h4", "h5", "h6", "p", "div", "li"}
                and el.find("a") is None
            ):
                label = _clean(el.get_text(" ", strip=True))
                # Accept explicit volume labels, or short section-like lines
                # that appear in the TOC area (e.g. "Back to the Real World:").
                if (
                    label
                    and len(label) <= 120
                    and not _TOC_STOP_LINE_RE.match(label)
                    and (
                        _VOLUME_LABEL_RE.match(label)
                        or (
                            len(label) <= 80
                            and (
                                label.endswith((":", "："))
                                or re.match(
                                    r"^(?:arc|act|book|part)\b",
                                    label,
                                    re.IGNORECASE,
                                )
                            )
                        )
                    )
                ):
                    current_volume = label.strip().rstrip(":：").strip()
                continue

            if el.name != "a":
                continue

            href = str(el.get("href") or "").strip()
            if not href or href.startswith("#"):
                continue
            if href.startswith("/"):
                href = f"https://{_HOST}{href}"
            href = href.split("#")[0]
            text = _clean(el.get_text(" ", strip=True))
            if not text:
                continue

            try:
                parsed = urlparse(href)
            except ValueError:
                continue
            if parsed.scheme not in {"http", "https"}:
                continue

            norm = _norm_url(href)
            if norm in seen or norm == novel_norm:
                continue

            if not _is_same_host(href):
                if self._is_offsite_chapter_like(href, text):
                    logger.warning("Off-site TOC link skipped: %s (%s)", text, href)
                continue

            # Skip obvious non-content paths.
            path = unquote(parsed.path).rstrip("/")
            if not path or path == "/":
                continue
            parts = [p for p in path.split("/") if p]
            if not parts:
                continue
            if parts[0].lower() in {
                "category",
                "tag",
                "author",
                "feed",
                "wp-admin",
                "wp-content",
                "wp-json",
                "comments",
            }:
                continue
            # Skip the novels/home page.
            if len(parts) == 1 and parts[0].lower() in {
                "novels",
                "home",
                "about",
                "contact",
            }:
                continue

            # Accept dated post URLs and same-host post-like links.
            # On this site chapters are dated posts; also be tolerant.
            if not (_is_post_url(href) or _is_chapter_like(text, _slug(href))):
                # Could still be a chapter if it resolves later, but avoid
                # pulling in random site links.
                continue

            seen.add(norm)
            links.append(
                {
                    "url": _normalize_post_url(href),
                    "text": text,
                    "slug": _slug(href).lower(),
                    "volume": current_volume,
                }
            )

        return links

    def _resolve_toc_link(
        self,
        link: Dict[str, str],
        by_url: Dict[str, Dict[str, Any]],
        by_slug: Dict[str, List[Dict[str, Any]]],
    ) -> Optional[Dict[str, Any]]:
        href = link["url"]
        norm = _norm_url(href)

        # 1) Exact URL match.
        item = by_url.get(norm)
        if item is not None:
            return item

        slug = str(link.get("slug") or _slug(href)).strip().lower()
        if not slug:
            return None

        # 2) Slug match.
        candidates = list(by_slug.get(slug, []))

        # 3) Numeric suffix fallback for stale slugs (e.g. foo -> foo-2, foo-2 -> foo).
        if not candidates:
            m = re.match(r"^(.*?)-(\d+)$", slug)
            if m and m.group(2) == "2":
                candidates = list(by_slug.get(m.group(1), []))
            elif m is None or m.group(2) != "2":
                candidates = list(by_slug.get(slug + "-2", []))

        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]

        # Prefer exact URL-normalized match among candidates (should not happen here).
        for c in candidates:
            if _norm_url(str(c.get("URL") or "")) == norm:
                return c

        # Ambiguous.
        logger.warning(
            "Ambiguous chapter slug %r (%d candidates), dropping: %s",
            slug,
            len(candidates),
            href,
        )
        return None

    def _chapter_title(self, item: Dict[str, Any], fallback: str) -> str:
        title = _clean(str(item.get("title") or "")) or _clean(fallback)
        # Remove site suffixes if any.
        title = re.sub(
            r"\s*[–—|]\s*Half\s+Moon\s+Translations?\s*$",
            "",
            title,
            flags=re.IGNORECASE,
        ).strip()
        title = re.sub(r"\s+", " ", title).strip()
        return title

    def _chapter_number_token(self, title: str = "", slug: str = "") -> Optional[str]:
        # Used only for dedupe heuristics. Prefer the display title; fall back to
        # the slug when the title contains digits but in a malformed form (e.g.
        # "Chapter 1 16"). If the title has no digits at all (e.g. "Extra iv"),
        # do not guess from the slug alone.
        for source in (title or "",):
            m = re.search(
                r"\b(?:ch(?:pt)?|chapter|episode|part)\.?\s*:?\s*(\d+(?:\.\d+)?)"
                r"(?!\s*\d)\b",
                source,
                re.IGNORECASE,
            )
            if m:
                return m.group(1)
        if not re.search(r"\d", title or ""):
            return None
        m = re.search(
            r"(?:^|-)ch(?:pt)?-?(\d+(?:\.\d+)?)(?:-|$)",
            slug or "",
            re.IGNORECASE,
        )
        if m:
            return m.group(1)
        return None

    def _detect_mtl(self, items: List[Dict[str, Any]]) -> bool:
        for item in items:
            text = f"{item.get('title') or ''} {item.get('excerpt') or ''}"
            if _MTL_RE.search(text):
                return True
        return False

    # -- catalog --------------------------------------------------------- #

    def _build_catalog(self) -> List[Dict[str, Any]]:
        cats = self._novel_categories()
        all_posts = self._ensure_post_index()
        by_url, by_slug = self._build_lookup(all_posts)

        if not all_posts:
            raise LNException("acupofhalfmoon post index is empty")

        out: List[Dict[str, Any]] = []
        for cat in cats:
            cat_name = str(cat.get("name") or "").strip()
            cat_slug = str(cat.get("slug") or "").strip().lower()
            if not cat_name or not cat_slug:
                raise LNException("acupofhalfmoon category missing name/slug")

            index_post = self._index_post_for_category(cat_name, all_posts)
            if not index_post:
                raise LNException(f"No index post found for acupofhalfmoon category: {cat_slug}")

            post_id = int(index_post.get("ID") or 0)
            if not post_id:
                raise LNException(f"Index post missing ID for acupofhalfmoon category: {cat_slug}")

            full = self._fetch_post(post_id, _POST_FIELDS)
            if not isinstance(full, dict) or not full.get("ID"):
                raise LNException(
                    f"Failed to fetch index post for acupofhalfmoon category: {cat_slug}"
                )

            content = str(full.get("content") or "")
            if not content.strip():
                raise LNException(
                    f"Empty index post content for acupofhalfmoon category: {cat_slug}"
                )

            novel_url = str(full.get("URL") or index_post.get("URL") or "")
            if not novel_url:
                raise LNException(f"Index post missing URL for acupofhalfmoon category: {cat_slug}")

            title = self._clean_title(str(full.get("title") or cat_name))
            if not title:
                title = cat_name

            meta = self._extract_meta(full, title)

            toc_links = self._extract_toc(content, novel_url)
            resolved = self._resolve_chapters(toc_links, by_url, by_slug)

            chapter_items: List[Dict[str, Any]] = []
            for item in resolved:
                item_title = self._chapter_title(item, "")
                if _is_meta_post(
                    url=str(item.get("URL") or ""),
                    title=item_title,
                    slug=str(item.get("slug") or ""),
                ):
                    continue
                if item.get("password"):
                    continue
                chapter_items.append(item)

            has_mtl = self._detect_mtl(chapter_items)
            # Also check the index post / metadata for MTL markers.
            index_blob = " ".join(
                [
                    str(full.get("title") or ""),
                    str(full.get("excerpt") or ""),
                    " ".join(meta.get("alt_titles") or []),
                    str(meta.get("synopsis") or ""),
                ]
            )
            if not has_mtl and _MTL_RE.search(index_blob):
                has_mtl = True

            out.append(
                {
                    "title": title,
                    "url": novel_url,
                    "category_slug": cat_slug,
                    "category_name": cat_name,
                    "index_post_slug": str(full.get("slug") or ""),
                    "status": meta["status"].name,
                    "resolvable": len(chapter_items),
                    "has_mtl": has_mtl,
                    "cover": meta.get("cover") or "",
                    "author": meta.get("author") or "",
                    "tags": meta.get("tags") or [],
                    "synopsis": meta.get("synopsis") or "",
                }
            )

        if len(out) < _MIN_CATALOG:
            raise LNException(
                f"acupofhalfmoon catalog too small ({len(out)} novels) - refusing partial catalog"
            )
        return out

    def _catalog(self) -> List[Dict[str, Any]]:
        if self._catalog_data is None:
            self._catalog_data = self._build_catalog()
        return self._catalog_data

    def _catalog_result(self, novel: Dict[str, Any]) -> SearchResult:
        status_name = str(novel.get("status") or "")
        info = ""
        if status_name and status_name != "unknown":
            try:
                info = NovelStatus[status_name].name
            except KeyError:
                info = status_name
        author = str(novel.get("author") or "").strip()
        if author:
            info = f"{info} | {author}" if info else author
        return SearchResult(
            title=str(novel.get("title") or ""),
            url=str(novel.get("url") or ""),
            info=info,
        )

    def search(self, query: str) -> List[SearchResult]:
        """Search the novel catalog by title (no on-site search endpoint)."""
        q = (query or "").strip().lower()
        if not q:
            return []
        results: List[SearchResult] = []
        for novel in self._catalog():
            if not novel.get("resolvable") or novel.get("has_mtl"):
                continue
            hay = " ".join(
                [
                    str(novel.get("title") or ""),
                    str(novel.get("category_name") or ""),
                    str(novel.get("author") or ""),
                    " ".join(novel.get("tags") or []),
                ]
            ).lower()
            if q in hay:
                results.append(self._catalog_result(novel))
        return results

    # -- metadata extraction --------------------------------------------- #

    def _clean_title(self, title: str) -> str:
        t = _clean(title)
        # Remove decorative site suffixes.
        t = re.sub(
            r"\s*[–—|]\s*Half\s+Moon\s+Translations?\s*$", "", t, flags=re.IGNORECASE
        ).strip()
        # Remove trailing "(Completed)" / "(Ongoing)" only when it's clearly a
        # status badge appended to the title (rare in post titles, common on lists).
        t = re.sub(
            r"\s*[\[(]\s*(?:completed?|ongoing|hiatus|dropped|in\s+progress)\s*[\])]\s*$",
            "",
            t,
            flags=re.IGNORECASE,
        ).strip()
        return t

    def _extract_meta(self, page: Dict[str, Any], novel_title: str = "") -> Dict[str, Any]:
        html = str(page.get("content") or "")
        lines = _lines_from_html(html)

        meta: Dict[str, Any] = {
            "author": "",
            "status": NovelStatus.unknown,
            "tags": [],
            "synopsis": "",
            "alt_titles": [],
            "cover": "",
        }

        # Cover.
        cover = ""
        soup = self.scraper.make_soup(html)
        for img in soup.select("img[src], img[data-src], img[data-orig-file]"):
            src = str(
                img.get("data-orig-file")
                or img.get("data-large-file")
                or img.get("data-src")
                or img.get("src")
                or ""
            ).strip()
            if not src or src.startswith("data:"):
                continue
            candidate = _img_url(src)
            if not candidate:
                continue
            width = str(img.get("width") or "")
            height = str(img.get("height") or "")
            if width.isdigit() and int(width) <= 60:
                continue
            if height.isdigit() and int(height) <= 60:
                continue
            cover = self.absolute_url(candidate) or candidate
            break
        meta["cover"] = cover

        # Author(s).
        authors = self._extract_authors(lines)
        if authors:
            meta["author"] = ", ".join(authors)

        # Status: explicit "Status:" line wins. Ignore "Status in COO".
        status = self._extract_status(lines)
        meta["status"] = status or NovelStatus.unknown

        # Tags/genres.
        meta["tags"] = self._extract_tags(lines)

        # Synopsis.
        meta["synopsis"] = self._extract_synopsis(lines)

        # Alternative titles.
        meta["alt_titles"] = self._extract_alt_titles(lines, novel_title)

        return meta

    def _extract_authors(self, lines: List[str]) -> List[str]:
        authors: List[str] = []
        i = 0
        while i < len(lines):
            line = lines[i]
            m = re.match(r"^author\s*[:：]\s*(.*)$", line, re.IGNORECASE)
            if not m:
                # Some pages use "Author" as a label line and value on next line.
                if re.match(r"^author\s*[:：]?\s*$", line, re.IGNORECASE):
                    # collect following non-label lines until next metadata label
                    j = i + 1
                    while j < len(lines) and j < i + 4:
                        v = lines[j].strip()
                        if not v or _META_LINE_RE.match(v) or _SYN_START_RE.match(v):
                            break
                        # Skip if it's clearly a label-only line.
                        if re.match(
                            r"^(?:status|genre|raw|original|translator|description|synopsis|table)\b",
                            v,
                            re.IGNORECASE,
                        ):
                            break
                        authors.extend(self._split_names(v))
                        j += 1
                    if authors:
                        break
                i += 1
                continue
            raw = m.group(1).strip()
            if not raw:
                # value on next line(s)
                j = i + 1
                while j < len(lines) and j < i + 4:
                    v = lines[j].strip()
                    if not v or _META_LINE_RE.match(v) or _SYN_START_RE.match(v):
                        break
                    authors.extend(self._split_names(v))
                    j += 1
            else:
                authors.extend(self._split_names(raw))
            if authors:
                break
            i += 1
        # dedupe
        seen: Set[str] = set()
        out: List[str] = []
        for a in authors:
            k = a.casefold()
            if k in seen:
                continue
            seen.add(k)
            out.append(a)
        return out

    def _split_names(self, raw: str) -> List[str]:
        # Split on commas / & / and, but keep the name (including CJK).
        raw = re.sub(r"\s+", " ", raw).strip()
        if not raw:
            return []
        # Remove trailing parenthetical only when it's a note like "(author)"? no, keep.
        # But remove "Please support..." artifacts.
        if re.match(
            r"^(?:please support|support the author|n/?a|unknown|none)$",
            raw,
            re.IGNORECASE,
        ):
            return []
        parts = re.split(r"\s*(?:,|&|\band\b|/|、)\s*", raw)
        out: List[str] = []
        for part in parts:
            name = part.strip().strip(".;")
            if not name:
                continue
            if name.casefold() in {"n/a", "unknown", "none", "author", "raw author"}:
                continue
            # Skip obvious non-name noise.
            if len(name) > 80:
                continue
            out.append(name)
        return out

    def _extract_status(self, lines: List[str]) -> Optional[NovelStatus]:
        # Explicit "Status:" line (not "Status in COO").
        for i, line in enumerate(lines[:80]):
            m = re.match(r"^status\s*[:：]\s*(.*)$", line, re.IGNORECASE)
            if not m:
                continue
            # Ignore "Status in COO: ..." (different field).
            if line.strip().lower().startswith("status in coo"):
                continue
            value = m.group(1).strip()
            if not value:
                # Value on next line.
                for j in range(i + 1, min(i + 4, len(lines))):
                    candidate = lines[j].strip()
                    if not candidate:
                        continue
                    if _META_LINE_RE.match(candidate) or _SYN_START_RE.match(candidate):
                        break
                    value = candidate
                    break
            if not value:
                continue
            parsed = _parse_status(value)
            if parsed is not None:
                return parsed
            # Schedule note like "(Mon & Thurs)" means in progress.
            if re.search(r"\b(?:mon|tue|wed|thu|fri|sat|sun)\b", value, re.IGNORECASE):
                return NovelStatus.ongoing
        return None

    def _extract_tags(self, lines: List[str]) -> List[str]:
        tags: List[str] = []
        for i, line in enumerate(lines):
            m = re.match(r"^(?:genre|genres|tags?)\s*[:：]\s*(.*)$", line, re.IGNORECASE)
            if not m:
                continue
            raw = m.group(1).strip()
            if not raw:
                # Value on next line(s).
                for j in range(i + 1, min(i + 4, len(lines))):
                    candidate = lines[j].strip()
                    if not candidate:
                        continue
                    if _META_LINE_RE.match(candidate) or _SYN_START_RE.match(candidate):
                        break
                    raw = candidate
                    break
            if not raw:
                continue
            parts = re.split(r"\s*[,/|]\s*", raw)
            for part in parts:
                t = part.strip().strip(".")
                if not t:
                    continue
                if len(t) > 40:
                    continue
                if re.match(r"^(?:unknown|n/?a|none)$", t, re.IGNORECASE):
                    continue
                if _rating_tag(t):
                    continue
                # Skip status values leaked as tags.
                if (
                    _parse_status(t)
                    in {
                        NovelStatus.completed,
                        NovelStatus.ongoing,
                        NovelStatus.hiatus,
                        NovelStatus.cancelled,
                    }
                    and len(t.split()) <= 2
                ):
                    continue
                tags.append(t)
        # dedupe
        seen: Set[str] = set()
        out: List[str] = []
        for t in tags:
            k = t.casefold()
            if k in seen:
                continue
            seen.add(k)
            out.append(t)
        return out

    def _extract_alt_titles(self, lines: List[str], novel_title: str = "") -> List[str]:
        alts: List[str] = []
        i = 0
        while i < len(lines):
            line = lines[i]
            m = re.match(
                r"^(?:original\s+title|alternate\s+title|alternative\s+title|"
                r"alt(?:ernate)?\s+titles?|associated\s+names?|also\s+known\s+as|"
                r"native\s+title|raw\s+title)\s*[:：]\s*(.*)$",
                line,
                re.IGNORECASE,
            )
            if m:
                val = m.group(1).strip()
                if val:
                    alts.extend(self._split_alt_title(val))
                else:
                    # values on following lines
                    j = i + 1
                    while j < len(lines) and j < i + 8:
                        v = lines[j].strip()
                        if not v:
                            j += 1
                            continue
                        if (
                            _META_LINE_RE.match(v)
                            or _SYN_START_RE.match(v)
                            or _SYN_STOP_RE.match(v)
                        ):
                            break
                        if _TOC_STOP_LINE_RE.match(v):
                            break
                        # Stop at chapter-like lines.
                        if _CHAPTER_MARK_RE.search(v) and len(v) < 120:
                            break
                        alts.extend(self._split_alt_title(v))
                        j += 1
                i += 1
                continue
            i += 1

        # dedupe
        seen: Set[str] = set()
        out: List[str] = []
        novel_title_norm = _norm(novel_title)
        for a in alts:
            k = a.casefold()
            if k in seen or (novel_title_norm and k == novel_title_norm):
                continue
            seen.add(k)
            out.append(a)
        return out

    def _split_alt_title(self, raw: str) -> List[str]:
        raw = raw.strip()
        if not raw:
            return []
        if raw.casefold() in {"n/a", "none", "unknown"}:
            return []
        # Split on " / " or " | " or newlines already handled.
        parts = re.split(r"\s*/\s*|\s*\|\s*", raw)
        out: List[str] = []
        for part in parts:
            t = part.strip().strip(".;")
            if not t or len(t) > 200:
                continue
            if t.casefold() in {"n/a", "none", "unknown"}:
                continue
            out.append(t)
        return out

    def _extract_synopsis(self, lines: List[str]) -> str:
        start = None
        collected: List[str] = []
        for i, line in enumerate(lines):
            m = _SYN_START_RE.match(line)
            if not m:
                # Also handle "Description:" as label line with value on next line.
                if re.match(
                    r"^(?:description|synopsis|summary)\s*[:：]?\s*$",
                    line,
                    re.IGNORECASE,
                ):
                    start = i + 1
                    collected = []
                    break
                continue
            rest = m.group(1).strip()
            start = i + 1
            collected = [rest] if rest else []
            break

        if start is None:
            return ""

        out: List[str] = list(collected)
        for line in lines[start:]:
            low = line.strip().lower()
            if not low:
                # Keep a paragraph break marker.
                if out and out[-1] != "":
                    out.append("")
                continue
            if _SYN_STOP_RE.match(line) or _TOC_STOP_LINE_RE.match(line):
                break
            if _META_LINE_RE.match(line):
                # metadata line after synopsis started -> stop
                if out:
                    break
                continue
            # A chapter-like line marks start of TOC.
            if _CHAPTER_MARK_RE.search(line) and len(line) < 160:
                if out:
                    break
                continue
            # Skip pure URLs.
            if line.startswith(("http://", "https://")):
                if out:
                    break
                continue
            # Skip obvious promo/nav junk.
            if re.match(r"^(?:previous|next|index|home)\s*$", line, re.IGNORECASE):
                break
            out.append(line)
            if len(out) >= 60:
                break

        # Trim trailing empty lines.
        while out and out[-1] == "":
            out.pop()
        # Collapse multiple blank lines.
        text_lines: List[str] = []
        blank = False
        for line in out:
            if line == "":
                if not blank and text_lines:
                    text_lines.append("")
                blank = True
            else:
                text_lines.append(line)
                blank = False
        text = "\n".join(text_lines).strip()
        return text

    def _resolve_chapters(
        self,
        toc_links: List[Dict[str, str]],
        by_url: Dict[str, Dict[str, Any]],
        by_slug: Dict[str, List[Dict[str, Any]]],
    ) -> List[Dict[str, Any]]:
        resolved: List[Dict[str, Any]] = []
        seen_ids: Set[int] = set()
        seen_urls: Set[str] = set()
        seen_num_tokens: Dict[str, str] = {}
        unresolved: List[str] = []

        for link in toc_links:
            item = self._resolve_toc_link(link, by_url, by_slug)
            if item is None:
                unresolved.append(f"{link.get('text', '')} -> {link.get('url', '')}")
                continue

            post_id = int(item.get("ID") or 0)
            url_norm = _norm_url(str(item.get("URL") or link.get("url") or ""))
            if post_id and post_id in seen_ids:
                logger.warning(
                    "Skipping duplicate TOC chapter (same post ID %s): %s",
                    post_id,
                    item.get("URL"),
                )
                continue
            if url_norm and url_norm in seen_urls:
                logger.warning(
                    "Skipping duplicate TOC chapter (same URL): %s",
                    item.get("URL"),
                )
                continue

            title = self._chapter_title(item, link.get("text", ""))
            slug = str(item.get("slug") or "")
            token = self._chapter_number_token(link.get("text", "") or title, slug)
            if token:
                prev = seen_num_tokens.get(token)
                if prev:
                    # Same chapter number resolved twice - keep the first (TOC order),
                    # but warn. This catches stale duplicate posts like mpfilwm-chpt-1.
                    logger.warning(
                        "Skipping duplicate chapter number %s: %s (already have %s)",
                        token,
                        item.get("URL"),
                        prev,
                    )
                    continue

            # Attach volume label from TOC.
            volume = str(link.get("volume") or "").strip()
            if volume:
                item = dict(item)
                item["_volume"] = volume
            # Also store the TOC text as preferred display title.
            toc_text = _clean(str(link.get("text") or ""))
            if toc_text:
                item = dict(item)
                item["_toc_title"] = toc_text

            if post_id:
                seen_ids.add(post_id)
            if url_norm:
                seen_urls.add(url_norm)
            if token:
                seen_num_tokens[token] = str(item.get("URL") or url_norm)
            resolved.append(item)

        if unresolved:
            for entry in unresolved[:20]:
                logger.warning("Unresolved TOC link (skipped): %s", entry)
            if len(unresolved) > 20:
                logger.warning("... and %d more unresolved TOC links", len(unresolved) - 20)

        return resolved

    # -- novel info ------------------------------------------------------ #

    def read_novel(self, novel: Novel) -> None:
        _cat, index_scan = self._resolve_novel_context(novel.url)
        post_id = int(index_scan.get("ID") or 0)
        if not post_id:
            raise LNException(f"Index post missing ID: {novel.url}")

        index_post = self._fetch_post(post_id, _POST_FIELDS)
        if not isinstance(index_post, dict) or not index_post.get("ID"):
            raise LNException(f"Failed to fetch index post: {novel.url}")

        content = str(index_post.get("content") or "")
        if not content.strip():
            raise LNException(f"Empty index post content: {novel.url}")

        index_url = str(index_post.get("URL") or novel.url)
        title = self._clean_title(str(index_post.get("title") or ""))
        if not title:
            # Fallback to category name.
            title = str(_cat.get("name") or "").strip()
        if not title:
            raise LNException(f"Could not determine novel title: {novel.url}")
        novel.title = title

        meta = self._extract_meta(index_post, title)
        if meta.get("synopsis"):
            novel.synopsis = str(meta["synopsis"])
        if meta.get("cover"):
            novel.cover_url = str(meta["cover"])
        if meta.get("author"):
            novel.author = str(meta["author"])
        if meta.get("tags"):
            novel.tags = list(meta["tags"])
        alt_titles = list(meta.get("alt_titles") or [])
        if alt_titles:
            novel.alternative_titles = alt_titles
        status = meta.get("status") or NovelStatus.unknown
        novel.status = status.value if isinstance(status, NovelStatus) else str(status)

        # Build post index for TOC resolution.
        all_posts = self._ensure_post_index()
        by_url, by_slug = self._build_lookup(all_posts)

        toc_links = self._extract_toc(content, index_url)
        if not toc_links:
            raise LNException(f"No TOC links found on index post: {index_url}")

        resolved = self._resolve_chapters(toc_links, by_url, by_slug)

        chapters: List[Dict[str, Any]] = []
        locked = 0
        for item in resolved:
            item_title = self._chapter_title(
                item, str(item.get("_toc_title") or f"Chapter {len(chapters) + 1}")
            )
            if _is_meta_post(
                url=str(item.get("URL") or ""),
                title=item_title,
                slug=str(item.get("slug") or ""),
            ):
                logger.warning(
                    "Skipping meta/non-chapter post: %s (%s)",
                    item_title,
                    item.get("URL"),
                )
                continue
            if item.get("password"):
                locked += 1
                logger.warning(
                    "Skipping locked/password-protected chapter: %s (%s)",
                    item_title,
                    item.get("URL"),
                )
                continue
            chapters.append(item)

        if locked:
            logger.warning("Skipped %d locked chapter(s) for %s", locked, index_url)

        # MTL detection.
        if self._detect_mtl(chapters) or _MTL_RE.search(
            " ".join(
                [
                    str(index_post.get("title") or ""),
                    str(index_post.get("excerpt") or ""),
                    str(meta.get("synopsis") or ""),
                ]
            )
        ):
            novel.is_mtl = True
            logger.warning("MTL marker detected for %s", index_url)

        if not chapters:
            raise LNException(f"No resolvable chapters found for {index_url}")

        # Volumes + chapters.
        current_vol_id = 0
        current_vol_name: Optional[str] = None
        default_vol_name = "Chapters"

        for i, item in enumerate(chapters):
            url = _normalize_post_url(str(item.get("URL") or ""))
            toc_title = _clean(str(item.get("_toc_title") or ""))
            chapter_title = toc_title or self._chapter_title(item, f"Chapter {i + 1}")
            vol_name = str(item.get("_volume") or "").strip() or default_vol_name
            if vol_name != current_vol_name:
                current_vol_id += 1
                current_vol_name = vol_name
                novel.add_volume(id=current_vol_id, title=vol_name)
            vol_id = current_vol_id

            novel.add_chapter(
                id=i + 1,
                title=chapter_title,
                url=url,
                volume=vol_id,
                post_id=int(item.get("ID") or 0),
            )

        # If only the default volume exists, keep it simple.
        if len(novel.volumes) == 0:
            novel.add_volume(id=1, title=default_vol_name)

    # -- chapter download ------------------------------------------------ #

    def download_chapter(self, chapter: Chapter) -> None:
        url = _normalize_post_url(chapter.url)
        post_id = int(chapter.get("post_id") or 0)

        html = ""
        if post_id:
            data = self._fetch_post(post_id, "ID,title,URL,content,type,status,password")
            if isinstance(data, dict):
                if data.get("password"):
                    raise LNException(f"Password-protected chapter: {url}")
                html = str(data.get("content") or "")

        if not html:
            slug = _slug(url)
            item = self._fetch_by_slug(
                slug,
                post_type="post",
                fields="ID,title,URL,content,type,status,password",
            )
            if isinstance(item, dict) and str(item.get("content") or ""):
                if item.get("password"):
                    raise LNException(f"Password-protected chapter: {url}")
                # Only accept if it's the same post (URL match) or same slug.
                item_url = str(item.get("URL") or "")
                if not item_url or _norm_url(item_url) == _norm_url(url) or _slug(item_url) == slug:
                    html = str(item.get("content") or "")

        if not html:
            raise LNException(f"No chapter body found: {url}")

        if _LOCKED_BODY_RE.search(html):
            # WordPress password-protected placeholder.
            text = re.sub(r"<[^>]+>", " ", html)
            text = " ".join(text.split())
            if len(text) < 400:
                raise LNException(f"Password-protected chapter: {url}")

        soup = self.scraper.make_soup(html)
        root = soup.body or soup
        self._clean_chapter_body(root)
        chapter.body = self.cleaner.extract_contents(root)

    def _clean_chapter_body(self, root: Any) -> None:
        # Remove WordPress/share/nav junk.
        for sel in [
            ".sharedaddy",
            ".wpcnt",
            ".jp-relatedposts",
            ".post-navigation",
            ".nav-links",
            "#jp-post-flair",
            ".wp-block-buttons",
            ".wp-block-post-navigation-link",
            ".wp-block-latest-posts",
            ".wp-block-post-date",
            ".wp-block-post-author",
            ".wp-block-post-terms",
            ".wp-block-comments",
            ".wp-block-post-comments-form",
        ]:
            for el in root.select(sel):
                el.decompose()

        # Remove script/style/iframe/noscript forms.
        for tag in ["script", "style", "noscript", "iframe", "form"]:
            for el in root.select(tag):
                el.decompose()

        # Remove empty containers and nav/promo lines.
        for el in list(root.find_all(["p", "div", "span", "li"])):
            text = _clean(el.get_text(" ", strip=True))
            if not text:
                if el.find(["img", "hr", "figure", "picture", "video", "audio"]):
                    continue
                if el.name in {"p", "div", "span", "li"}:
                    el.decompose()
                continue

            # Pure nav line like "Prev | TOC | Next" or "Table of Contents".
            if _NAV_LINE_RE.match(text):
                # If it contains only nav-like links/text, remove.
                links = el.find_all("a")
                if links:
                    link_texts = [_clean(a.get_text(" ", strip=True)) for a in links]
                    non_nav = [
                        t
                        for t in link_texts
                        if t and not _NAV_LINE_RE.match(t) and t not in {"←", "→", "«", "»"}
                    ]
                    if not non_nav:
                        rest = text
                        for t in link_texts:
                            rest = rest.replace(t, " ")
                        rest = rest.strip(" |/·-–—→←«»")
                        if not rest or _NAV_LINE_RE.match(rest):
                            el.decompose()
                            continue
                else:
                    # Plain "Table of Contents" / "Next Chapter" line.
                    el.decompose()
                    continue

            # Footer/promo lines (donation, repost warning, discord).
            if _FOOTER_LINE_RE.match(text):
                el.decompose()
                continue

            # Ko-fi / donation image links.
            links = el.find_all("a", href=True)
            if links and len(links) == len(el.find_all("a")):
                hrefs = [str(a.get("href") or "") for a in links]
                if hrefs and all(
                    re.search(
                        r"ko-fi\.com|patreon\.com|buymeacoffee\.com|paypal\.",
                        h,
                        re.IGNORECASE,
                    )
                    for h in hrefs
                ):
                    # Only remove if the whole block is just that donation link.
                    rest = text.lower()
                    if len(rest) < 120 or re.search(r"support|donat|ko-?fi|patreon", rest):
                        el.decompose()
                        continue

        # Remove standalone "Previous/Next" link paragraphs that survived.
        for el in list(root.find_all(["p", "div"])):
            text = _clean(el.get_text(" ", strip=True))
            if not text:
                continue
            if re.match(
                r"^(?:[<«←❮‹]+\s*)?(?:prev(?:ious)?(?:\s+chapter)?|next(?:\s+chapter)?"
                r"|table\s+of\s+contents|toc|index)"
                r"(?:\s*[|/»>→❯›\-–—]+\s*(?:prev(?:ious)?(?:\s+chapter)?|next(?:\s+chapter)?"
                r"|table\s+of\s+contents|toc|index))*\s*[>»→❯›]*\s*$",
                text,
                re.IGNORECASE,
            ):
                el.decompose()
