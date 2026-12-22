"""SilverNeko Scanlations (silvernekoscanlations.home.blog) — English fan
translations of Chinese web/light novels, hosted on WordPress.com.

Novels are WordPress pages listed on the /novels/ index; each novel page
holds metadata and sometimes a partial table of contents. Chapter posts
belong to a novel category (resolved via the public WordPress.com API).
Chapters that exist only off-site (linked to another host) are skipped and
never followed. One legacy chapter is a WP page (not a post) and is
discovered via on-site links.
"""

from __future__ import annotations

from contextlib import contextmanager
from html import unescape
import logging
import re
from typing import Any, Iterator
from urllib.parse import unquote, urlparse

from bs4 import BeautifulSoup, Tag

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


@contextmanager
def best_effort(what: str, *, level: int = logging.DEBUG) -> Iterator[None]:
    try:
        yield
    except Exception as e:
        logger.log(level, "%s: %s", what, e, exc_info=level <= logging.DEBUG)


_SITE = "silvernekoscanlations.home.blog"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _SITE
_MIN_CATALOG = 3
_MAX_POST_PAGES = 30

# Non-novel / utility category slugs.
_NON_NOVEL_CAT_RE = re.compile(r"^(?:uncategorized|no-category)$", re.IGNORECASE)

# Obvious non-chapter / meta post titles.
_META_TITLE_RE = re.compile(
    r"\b(?:"
    r"announcement|notice|status\s+update|hiatus|delay(?:ed)?"
    r"|new\s+project|hello\b|dropped|release\s+schedule|polls?\b"
    r"|random|interesting\s+novel|teaser|officially\s+back"
    r"|what.?s\s+happening|giveaway|recruit(?:ment)?"
    r")\b"
    r"|\bupdated?\s+version\b"
    r"|\bupdate\s+chapter\b",
    re.IGNORECASE,
)

# A chapter-like marker/number in a title.
_CHAPTER_MARK_RE = re.compile(
    r"(?:chapter|ch\.?|episode|ep\.?|part|no\.?)\s*\d"
    r"|(?:prologue|epilogue|finale|interlude|extra|side\s*story)\b"
    r"|\b\d+(?:\.\d+)?\s*$",
    re.IGNORECASE,
)

# Explicit end-of-story markers.
_END_RE = re.compile(
    r"(?:\[END\]|\(END\)|<END>|\bTHE\s+END\b|–\s*THE\s+END\s*–)",
    re.IGNORECASE,
)

# Status markers on titles / section labels.
_CANCELLED_RE = re.compile(
    r"\b(?:dropped|discontinued|cancelled|canceled|will\s+not\s+be\s+continued)\b",
    re.IGNORECASE,
)
_COMPLETED_RE = re.compile(
    r"\b(?:completed|finished|ended)\b|(?:^|[\s:–—-])(?:the\s+)?end[.!?\s]*$",
    re.IGNORECASE,
)

# Metadata label lines in novel-page text.
_LABEL_RE = re.compile(
    r"^(?P<label>"
    r"author|translator|editor|country\s+of\s+origin|raws?|source"
    r"|status|novel\s+status|translation\s+status"
    r"|genre|genres|tags?|theme|themes"
    r"|description|synopsis|summary"
    r"|warning|note|disclaimer|credits?"
    r"|alternative\s+names?|alt(?:ernative)?\s+titles?"
    r")(?:\s*\([^)]*\))?\s*[:：]\s*(?P<value>.*)$",
    re.IGNORECASE,
)

# Lines that should not leak into synopsis.
_SYNOPSIS_SKIP_RE = re.compile(
    r"^(?:chapter\s+list|table\s+of\s+contents|toc|contents?|index)\s*[:：]?$"
    r"|^(?:translator'?s?\s+notes?|t/n|tn)\s*[:：]"
    r"|^(?:spoilers?)\b"
    r"|^(?:sequel|prequel|spin-?off)\s*[:：]",
    re.IGNORECASE,
)

# "Took this image from..." / image credit lines -> not synopsis, not kept as body text.
_IMAGE_CREDIT_RE = re.compile(
    r"^(?:\*?\s*(?:image|photo|art|cover)\s+(?:taken|from)\b"
    r"|\*?\s*took\s+this\s+(?:image|photo|art|cover)\b"
    r"|please\s+be\s+advised\b)",
    re.IGNORECASE,
)

# Promo / nav text inside chapter bodies.
_PROMO_RE = re.compile(
    r"patreon\.com|mypatreon|\bpatreon\b|ko-?fi\.com|buymeacoffee\.com"
    r"|discord\.gg|discord\.com/invite|discord\s+channel"
    r"|join\s+(?:our|the|my)\s+discord"
    r"|become\s+(?:a\s+|my\s+)?patron\b"
    r"|check\s+out\s+my\s+other\b[^.!\n]{0,120}\b(?:project|novel|work|series|translation)s?\b"
    r"|read\s+more\s+than\s+\d+\s+(?:translated\s+)?chapters?\b"
    r"|read\s+(?:the\s+)?advance[d]?\s+chapters?\b"
    r"|if\s+you(?:'re| are)\s+reading\s+this\s+(?:on|at|somewhere)"
    r"|read\s+(?:this|it)\s+(?:at|on)\s+\S+\.(?:com|net|org|site|me|io)"
    r"|originally\s+(?:posted|translated)\s+(?:at|on)\s+"
    r"|we(?:'re| are)\s+recruiting\s+(?:translators?|editors?|proofreaders?)"
    r"|support\s+(?:me|us)\s+on\s+(?:patreon|ko-?fi|buymeacoffee)",
    re.IGNORECASE,
)
_NAV_TEXT_RE = re.compile(
    r"^(?:[<«←❮‹\[]+\s*)?"
    r"(?:prev(?:ious)?(?:\s+(?:chapter|part|post))?|next(?:\s+(?:chapter|part|post))?"
    r"|toc|table\s+of\s+contents?|home|index|back\s+to\s+(?:the\s+)?(?:top|toc))"
    r"(?:(?:\s*[|/»>→❯›\-\u2013\u2014\]]+\s*|\s+)"
    r"(?:prev(?:ious)?(?:\s+(?:chapter|part|post))?|next(?:\s+(?:chapter|part|post))?"
    r"|toc|table\s+of\s+contents?|home|index|back\s+to\s+(?:the\s+)?(?:top|toc)))*"
    r"(?:\s*[>»→❯›\]]+)?\s*$",
    re.IGNORECASE,
)
# "Back to the top" style anchor links.
_BACK_TOP_RE = re.compile(r"^back\s+to\s+(?:the\s+)?top\s*$", re.IGNORECASE)

# Translator/editor credit lines at chapter start.
_CREDIT_LINE_RE = re.compile(
    r"^(?:translated?\s+by|translator|editor|proofread(?:er)?|"
    r"tlc?|ed(?:itor)?|pr|cleaner|typesetter|qc|raw\s+provider)\s*[:：]\s*\S",
    re.IGNORECASE,
)

# Locked/password content markers.
_LOCKED_BODY_RE = re.compile(
    r"this\s+(?:content|post)\s+is\s+password[- ]protected"
    r"|subscribe\s+(?:to\s+\S+\s+)?to\s+get\s+access"
    r"|this\s+content\s+is\s+for\s+subscribers"
    r"|become\s+a\s+paid\s+subscriber",
    re.IGNORECASE,
)

# Decorative separator lines.
_SEP_RE = re.compile(r"^[.\s·•\-–—_~*=]+$")

# Bad cover URL fragments.
_BAD_COVER_RE = re.compile(
    r"gravatar\.com/avatar|(?:^|[/?_-])(?:pixel|spacer|transparent|blank|default)\b"
    r"|ko-?fi\.com|buymeacoffee|patreon|donat"
    r"|fireworks|confetti|celebrat"
    r"|wp-content/uploads/.*/(?:smiley|emoji|icon)\b",
    re.IGNORECASE,
)

# Placeholder/default image names.
_PLACEHOLDER_COVER_RE = re.compile(
    r"(?:^|/)(?:default|no[-_]?image|no[-_]?cover|placeholder|blank|empty)(?:[-_].*)?\.(?:jpe?g|png|gif|webp|svg)$",
    re.IGNORECASE,
)

# Site-specific WP.com upload marker (for photon normalization attempts).
_WPCOM_UPLOAD_RE = re.compile(
    r"^https?://(?P<host>[a-z0-9.-]+)(?P<path>/wp-content/uploads/[^\s\"']+)$",
    re.IGNORECASE,
)

# Author value cleanup.
_AUTHOR_NOISE_RE = re.compile(
    r"\b(?:unknown|n/?a|none|not\s+available|anonymous)\b",
    re.IGNORECASE,
)
_CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")


def _clean_text(value: str) -> str:
    return " ".join(unescape(value or "").replace("\xa0", " ").split()).strip()


def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", _clean_text(value)).strip().casefold()


def _element_text_lines(el: Tag) -> list[str]:
    """Text lines from an element, split on <br> boundaries."""
    if not el.find("br"):
        text = _clean_text(el.get_text(" ", strip=True))
        return [text] if text else []

    lines: list[str] = []
    buf: list[str] = []

    def _flush() -> None:
        text = _clean_text(" ".join(buf))
        if text:
            lines.append(text)
        buf.clear()

    for node in el.descendants:
        if isinstance(node, Tag):
            if node.name == "br":
                _flush()
            continue
        # Skip comments / non-text nodes.
        if type(node).__name__ == "Comment":
            continue
        buf.append(str(node))
    _flush()
    return lines


def _normalize_site_url(url: str) -> str | None:
    url = unescape((url or "").strip())
    if not url:
        return None
    if url.startswith("//"):
        url = "https:" + url
    if url.startswith("http://"):
        url = "https://" + url[len("http://") :]
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if host != _SITE:
        return None
    path = unquote(parsed.path or "/")
    path = re.sub(r"/{2,}", "/", path)
    if not path.startswith("/"):
        path = "/" + path
    # keep trailing slash for consistency except empty
    if not path.endswith("/") and "." not in path.rsplit("/", 1)[-1]:
        path = path + "/"
    return f"https://{_SITE}{path}"


def _slug_from_url(url: str) -> str:
    try:
        path = unquote(urlparse((url or "").strip()).path or "")
    except ValueError:
        path = url or ""
    return path.rstrip("/").rsplit("/", 1)[-1].lower()


def _is_sep_text(text: str) -> bool:
    stripped = (text or "").strip()
    return not stripped or bool(_SEP_RE.match(stripped))


def _is_nav_text(text: str) -> bool:
    t = _clean_text(text)
    if not t:
        return True
    if _NAV_TEXT_RE.match(t):
        return True
    if _BACK_TOP_RE.match(t):
        return True
    # Common compact nav like "<Prev | TOC | Next>"
    compact = re.sub(r"\s+", " ", t).strip()
    return bool(
        re.fullmatch(
            r"[<\[\(]?\s*prev\s*[|/\\]+\s*toc\s*[|/\\]+\s*next\s*[>\]\)]?",
            compact,
            re.IGNORECASE,
        )
    )


def _is_promo_text(text: str) -> bool:
    t = _clean_text(text)
    if not t:
        return False
    return bool(_PROMO_RE.search(t))


def _is_meta_post_title(title: str) -> bool:
    return bool(_META_TITLE_RE.search(_clean_text(title)))


def _looks_like_chapter_title(title: str) -> bool:
    t = _clean_text(title)
    if not t:
        return False
    if _is_meta_post_title(t):
        return False
    return bool(_CHAPTER_MARK_RE.search(t))


def _is_novel_index_page_slug(slug: str) -> bool:
    # Index pages are the novel pages themselves; chapters as pages are rare (164-2).
    # We don't hardcode; this is a negative guard used with other signals.
    return False


def _safe_urljoin(base: str, href: str) -> str | None:
    href = unescape((href or "").strip())
    if not href:
        return None
    if href.startswith("#"):
        return None
    if href.startswith("//"):
        href = "https:" + href
    if href.startswith("/"):
        href = f"https://{_SITE}{href}"
    return _normalize_site_url(href)


def _photon_url(url: str) -> str | None:
    """Try a WP.com photon URL for a raw upload URL."""
    m = _WPCOM_UPLOAD_RE.match(url or "")
    if not m:
        return None
    host = m.group("host").lower()
    path = m.group("path")
    # Already a photon/i0.wp.com style URL.
    if host.endswith(".wp.com") and host.startswith("i"):
        return None
    # photon expects the original host+path.
    return f"https://i0.wp.com/{host}{path.lstrip('/')}"


def _is_bad_cover_url(url: str) -> bool:
    if not url:
        return True
    if _BAD_COVER_RE.search(url):
        return True
    if _PLACEHOLDER_COVER_RE.search(url):
        return True
    # very small tracking-like images
    return bool(re.search(r"[?&](?:w|width|h|height)=1(?:&|$)", url))


class SilverNekoScanlationsCrawler(CrawlerTemplate):
    base_url = [
        "https://silvernekoscanlations.home.blog/",
    ]
    language = "en"
    has_mtl = False
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._body_cache: dict[str, str] = {}
        self._pages_cache: list[dict[str, Any]] | None = None
        self._categories_cache: list[dict[str, Any]] | None = None
        self._all_posts_cache: list[dict[str, Any]] | None = None
        self._catalog_cache: list[dict[str, Any]] | None = None

    def _get_soup(self, url: str, **kwargs: Any) -> BeautifulSoup:
        ps = self.scraper.get_soup(url, **kwargs)
        root = ps.root
        if isinstance(root, BeautifulSoup):
            return root
        raise LNException(f"Could not parse page: {url}")

    def _make_soup(self, html: Any) -> BeautifulSoup:
        ps = self.scraper.make_soup(html)
        root = ps.root
        if isinstance(root, BeautifulSoup):
            return root
        return BeautifulSoup(str(html or ""), "lxml")

    # ------------------------------------------------------------------
    # WP.com API helpers
    # ------------------------------------------------------------------

    def _api_get(self, path: str) -> dict[str, Any]:
        url = path if path.startswith("http") else f"{_API}{path}"
        data = self.scraper.get_json(url)
        if not isinstance(data, dict):
            raise LNException(f"Unexpected API response for {url}")
        return data

    def _fetch_all_pages(self) -> list[dict[str, Any]]:
        if self._pages_cache is not None:
            return list(self._pages_cache)
        pages: list[dict[str, Any]] = []
        offset = 0
        while True:
            data = self._api_get(
                f"/posts/?type=page&number=100&offset={offset}"
                "&fields=ID,slug,title,URL,date,modified,content,excerpt,parent,type,status"
                "&order=ASC"
            )
            batch = data.get("posts") or []
            if not batch:
                break
            pages.extend([p for p in batch if isinstance(p, dict)])
            offset += len(batch)
            if len(batch) < 100 or offset >= 500:
                break
        self._pages_cache = pages
        return list(pages)

    def _fetch_page_by_slug(self, slug: str) -> dict[str, Any] | None:
        data = None
        got_data = False
        with best_effort("silvernekoscanlations _fetch_page_by_slug: _api_get"):
            data = self._api_get(
                f"/posts/slug:{slug}?type=page&fields=ID,slug,title,URL,date,modified,content,excerpt,parent,type,status"
            )
            got_data = True
        if not got_data:
            return None
        if isinstance(data, dict) and data.get("ID"):
            return data
        return None

    def _fetch_post_by_slug(self, slug: str) -> dict[str, Any] | None:
        data = None
        got_data = False
        with best_effort("silvernekoscanlations _fetch_post_by_slug: _api_get"):
            data = self._api_get(
                f"/posts/slug:{slug}?fields=ID,slug,title,URL,date,content,categories,tags,type,status"
            )
            got_data = True
        if not got_data:
            return None
        if isinstance(data, dict) and data.get("ID"):
            return data
        return None

    def _fetch_categories(self) -> list[dict[str, Any]]:
        if self._categories_cache is not None:
            return list(self._categories_cache)
        data = self._api_get("/categories?number=100")
        cats = [c for c in (data.get("categories") or []) if isinstance(c, dict) and c.get("slug")]
        self._categories_cache = cats
        return list(cats)

    def _fetch_posts_for_category(self, slug: str) -> list[dict[str, Any]]:
        posts: list[dict[str, Any]] = []
        page = 1
        while True:
            data = self._api_get(
                f"/posts/?category={slug}&number=100&page={page}"
                "&fields=ID,slug,title,URL,date,content,categories,tags,type,status"
                "&order=ASC"
            )
            batch = data.get("posts") or []
            if not batch:
                break
            for p in batch:
                if isinstance(p, dict):
                    posts.append(p)
            if len(batch) < 100:
                break
            page += 1
            if page > _MAX_POST_PAGES:
                logger.warning("Stopped after %d pages for category %s", page, slug)
                break
        return posts

    def _fetch_all_posts(self) -> list[dict[str, Any]]:
        if self._all_posts_cache is not None:
            return list(self._all_posts_cache)
        posts: list[dict[str, Any]] = []
        page = 1
        while True:
            data = self._api_get(
                f"/posts/?number=100&page={page}"
                "&fields=ID,slug,title,URL,date,content,categories,tags,type,status"
                "&order=ASC"
            )
            batch = data.get("posts") or []
            if not batch:
                break
            for p in batch:
                if isinstance(p, dict):
                    posts.append(p)
            if len(batch) < 100:
                break
            page += 1
            if page > _MAX_POST_PAGES:
                logger.warning("Stopped after %d post pages for %s", page, _SITE)
                break
        self._all_posts_cache = posts
        return list(posts)

    # ------------------------------------------------------------------
    # Catalog
    # ------------------------------------------------------------------

    def _parse_novels_page(self, html: str) -> list[dict[str, str]]:
        """Return novel page links in order with a status hint from section headings."""
        soup = self._make_soup(html or "")
        items: list[dict[str, str]] = []
        seen: set[str] = set()
        current_status = ""
        # Walk elements in document order.
        for el in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "a"]):
            # Determine section status from headings / strong labels.
            if el.name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                heading = _clean_text(el.get_text(" ", strip=True))
                if heading:
                    current_status = self._status_hint_from_text(heading)
                continue
            # A paragraph that is just a label like "Dropped:" / "Currently Translating:"
            if el.name in {"p", "li"}:
                # Check for direct text that looks like a section label.
                own = _clean_text(el.get_text(" ", strip=True))
                # If it's a short label-only line, treat as section marker.
                if own and len(own) <= 60 and not el.find("a", href=True):
                    hint = self._status_hint_from_text(own)
                    if hint:
                        current_status = hint
                        continue
                # Also detect label in strong/bold-only paragraphs.
                strong = el.find(["strong", "b"])
                if strong and not el.find("a", href=True):
                    label = _clean_text(strong.get_text(" ", strip=True))
                    hint = self._status_hint_from_text(label)
                    if hint:
                        current_status = hint
                        continue

            anchors = el.find_all("a", href=True) if el.name != "a" else [el]
            for a in anchors:
                href = _safe_urljoin(self.base_url[0], str(a.get("href") or ""))
                if not href:
                    continue
                slug = _slug_from_url(href)
                if not slug or slug in {"novels", "about", "contact", "polls"}:
                    continue
                # Only keep links to novel index pages (same host, page-like path).
                try:
                    parsed = urlparse(href)
                except ValueError:
                    continue
                if (parsed.hostname or "").lower() != _SITE:
                    continue
                parts = [p for p in parsed.path.split("/") if p]
                # Novel index pages are /<slug>/ (single segment).
                if len(parts) != 1:
                    continue
                # Skip obvious non-novel utility pages.
                if re.search(
                    r"glossar|release-schedule|poll|about|contact|novels?$",
                    slug,
                    re.IGNORECASE,
                ):
                    continue
                norm = href.rstrip("/") + "/"
                if norm in seen:
                    continue
                seen.add(norm)
                items.append({"url": norm, "slug": slug, "status_hint": current_status})
        return items

    def _status_hint_from_text(self, text: str) -> str:
        t = _clean_text(text).strip(":： ").lower()
        if not t:
            return ""
        if re.search(r"\bdropped\b|\bdiscontinued\b|\bcancelled\b|\bcanceled\b", t):
            return "cancelled"
        if re.search(r"\bcompleted\b|\bfinished\b", t):
            return "completed"
        if re.search(r"\bcurrently\s+translating\b|\bongoing\b|\bactive\b", t):
            return "ongoing"
        if re.search(r"\bhiatus\b|\bon\s+hold\b", t):
            return "hiatus"
        return ""

    def _match_category(
        self, page_slug: str, page_title: str, categories: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        """Find the WP category that corresponds to a novel page."""
        page_slug_l = (page_slug or "").lower()
        title_l = (page_title or "").lower()
        # Collect non-utility categories.
        candidates = [
            c
            for c in categories
            if isinstance(c, dict)
            and c.get("slug")
            and not _NON_NOVEL_CAT_RE.match(str(c.get("slug") or ""))
        ]
        if not candidates:
            return None

        # 1) Exact slug match.
        for c in candidates:
            if str(c.get("slug") or "").lower() == page_slug_l:
                return c

        # 2) Category slug is a token/segment in the page slug (e.g. -lcu / wpgsfbm).
        for c in candidates:
            cat_slug = str(c.get("slug") or "").lower()
            if not cat_slug:
                continue
            if (
                page_slug_l == cat_slug
                or page_slug_l.endswith("-" + cat_slug)
                or page_slug_l.startswith(cat_slug + "-")
                or f"-{cat_slug}-" in f"-{page_slug_l}-"
            ):
                return c

        # 3) Abbreviation in page title like "(ASV)" matches category slug.
        paren = re.findall(r"\(([^)]+)\)", page_title or "")
        for p in paren:
            token = re.sub(r"[^a-z0-9]+", "", p.lower())
            if not token:
                continue
            for c in candidates:
                cat_slug = str(c.get("slug") or "").lower()
                cat_norm = re.sub(r"[^a-z0-9]+", "", cat_slug)
                if token and token == cat_norm:
                    return c

        # 4) Category name appears meaningfully in page title (long names).
        for c in candidates:
            cat_name = _clean_text(str(c.get("name") or "")).lower()
            if len(cat_name) >= 8 and cat_name in title_l:
                return c

        return None

    def _count_catalog_chapters(
        self,
        *,
        posts: list[dict[str, Any]],
        cat_slug: str | None,
        pages: list[dict[str, Any]],
        novel_url: str,
    ) -> int:
        """Count deduped chapter-like items (posts + on-site chapter pages)."""
        tokens: list[str] = []
        for post in posts:
            if not self._post_in_category(post, cat_slug):
                continue
            title = _clean_text(post.get("title") or "")
            if not _looks_like_chapter_title(title):
                continue
            url = str(post.get("URL") or "").strip()
            norm = _normalize_site_url(url)
            if not norm:
                continue
            tokens.append(self._chapter_dedupe_token({"title": title, "url": norm}))

        novel_norm = novel_url.rstrip("/") + "/"
        for p in pages:
            slug = str(p.get("slug") or "")
            title = _clean_text(p.get("title") or "")
            if not slug or not title:
                continue
            page_url = str(p.get("URL") or "").rstrip("/") + "/"
            if page_url == novel_norm:
                continue
            if not _looks_like_chapter_title(title):
                continue
            content = str(p.get("content") or "")
            if (
                novel_norm not in content
                and novel_norm.replace("https://", "http://") not in content
            ):
                continue
            norm = _normalize_site_url(str(p.get("URL") or "").strip())
            if not norm:
                continue
            tokens.append(self._chapter_dedupe_token({"title": title, "url": norm}))

        return len(self._dedupe_chapter_tokens(tokens))

    @staticmethod
    def _dedupe_chapter_tokens(tokens: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for token in tokens:
            if token in seen:
                continue
            seen.add(token)
            out.append(token)
        return out

    def _post_in_category(self, post: dict[str, Any], cat_slug: str | None) -> bool:
        if not cat_slug:
            return False
        cats = post.get("categories") or {}
        if not isinstance(cats, dict):
            return False
        target = cat_slug.lower()
        for k, v in cats.items():
            slug = ""
            if isinstance(v, dict):
                slug = str(v.get("slug") or "")
            if not slug:
                slug = str(k)
            if slug.lower() == target:
                return True
        return False

    def _build_catalog(self) -> list[dict[str, Any]]:
        novels_page = self._fetch_page_by_slug("novels")
        if not novels_page:
            raise LNException(f"Novels index page not found on {_SITE}")
        items = self._parse_novels_page(str(novels_page.get("content") or ""))
        if not items:
            raise LNException(f"No novel links found on {_SITE}/novels/")

        categories = self._fetch_categories()
        all_posts = self._fetch_all_posts()
        pages = self._fetch_all_pages()

        catalog: list[dict[str, Any]] = []
        for item in items:
            page = self._fetch_page_by_slug(item["slug"])
            if not page:
                # Try from already-fetched pages list.
                for p in pages:
                    if str(p.get("slug") or "").lower() == item["slug"].lower():
                        page = p
                        break
            if not page:
                logger.warning("Skipping missing novel page: %s", item["url"])
                continue

            page_title = _clean_text(page.get("title") or item["slug"])
            display_title = self._display_title_from_page(
                page_title, str(page.get("content") or "")
            )
            cat = self._match_category(item["slug"], page_title, categories)
            cat_slug = str(cat.get("slug") or "") if cat else ""

            chapter_count = self._count_catalog_chapters(
                posts=all_posts,
                cat_slug=cat_slug or None,
                pages=pages,
                novel_url=item["url"],
            )

            if chapter_count < 2:
                logger.info(
                    "Excluding novel with %d resolvable chapter(s): %s",
                    chapter_count,
                    item["url"],
                )
                continue

            cover = self._extract_cover_from_html(str(page.get("content") or ""))
            status_hint = item.get("status_hint") or ""
            # Also detect explicit status from page title/content.
            status = self._status_from_hint_and_page(
                status_hint, page_title, str(page.get("content") or "")
            )

            catalog.append(
                {
                    "title": display_title,
                    "url": item["url"],
                    "page_title": page_title,
                    "cover": cover or "",
                    "cat_slug": cat_slug,
                    "status": status,
                    "chapter_count": chapter_count,
                }
            )

        if not catalog:
            raise LNException(f"No resolvable novels found on {_SITE}")
        if len(catalog) < _MIN_CATALOG:
            raise LNException(f"Catalog too small on {_SITE}: {len(catalog)} novels")
        return catalog

    def _catalog(self, *, build: bool = False) -> list[dict[str, Any]]:
        del build
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _catalog_records(self) -> list[dict[str, Any]]:
        try:
            records = self._catalog()
        except LNException:
            raise
        except Exception as e:
            raise LNException(f"Catalog not available for {_SITE}: {e}") from e
        # Defensive filter: exclude 0-resolvable / 1-chapter teasers and MTL-marked novels.
        out: list[dict[str, Any]] = []
        for rec in records:
            if int(rec.get("chapter_count") or 0) < 2:
                continue
            if rec.get("mtl") or rec.get("has_mtl"):
                continue
            out.append(rec)
        return out

    def search(self, query: str) -> list[SearchResult]:
        """Search the cached catalog by title (no on-site search API)."""
        if not query or not query.strip():
            return []
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        results: list[SearchResult] = []
        for rec in self._catalog_records():
            hay = " ".join(
                [
                    str(rec.get("title") or ""),
                    str(rec.get("page_title") or ""),
                    str(rec.get("alt") or ""),
                ]
            ).lower()
            if all(t in hay for t in terms):
                results.append(
                    SearchResult(
                        title=str(rec.get("title") or ""),
                        url=str(rec.get("url") or ""),
                        info=self._catalog_info(rec),
                    )
                )
        return results[:50]

    @staticmethod
    def _catalog_info(rec: dict[str, Any]) -> str:
        parts: list[str] = []
        count = int(rec.get("chapter_count") or 0)
        if count > 0:
            parts.append(f"{count} chapters")
        status = str(rec.get("status") or "")
        if status and status != "unknown":
            parts.append(status)
        return " | ".join(parts)

    # ------------------------------------------------------------------
    # Novel resolution
    # ------------------------------------------------------------------

    def _resolve_novel_page_url(self, url: str) -> str:
        """Resolve a novel/chapter/category URL to the novel index page URL."""
        norm = _normalize_site_url(url) or url
        parsed = urlparse(norm)
        parts = [p for p in unquote(parsed.path or "").split("/") if p]

        # Category URL.
        if len(parts) >= 2 and parts[-2] == "category":
            cat_slug = parts[-1].lower()
            page_url = self._novel_page_for_category_slug(cat_slug)
            if page_url:
                return page_url
            raise LNException(f"No novel page for category: {url}")

        # Post URL (/YYYY/MM/DD/slug/).
        if len(parts) >= 4 and parts[0].isdigit() and len(parts[0]) == 4:
            post_slug = parts[-1]
            post = self._fetch_post_by_slug(post_slug)
            if not post:
                # Try without the date path by slug lookup (best-effort).
                post = self._fetch_post_by_slug(post_slug)
            if post:
                page_url = self._novel_page_from_post(post)
                if page_url:
                    return page_url
            raise LNException(f"Could not resolve chapter post to a novel: {url}")

        # Single-segment page URL.
        if len(parts) == 1:
            slug = parts[0].lower()
            # If it's the novels index or a utility page, reject.
            if slug in {
                "novels",
                "about",
                "contact",
                "polls",
                "glossaries",
                "release-schedule",
            }:
                raise LNException(f"Not a novel page: {url}")
            # Confirm it's a page on the site (or accept it as the novel URL).
            return f"https://{_SITE}/{slug}/"

        # Home or unknown.
        if not parts:
            raise LNException(f"No novel in URL: {url}")

        # Fallback: treat last segment as a page slug.
        return f"https://{_SITE}/{parts[-1].lower()}/"

    def _novel_page_for_category_slug(self, cat_slug: str) -> str | None:
        # Try to find a matching page via categories + pages.
        categories = self._fetch_categories()
        cat = None
        for c in categories:
            if str(c.get("slug") or "").lower() == cat_slug.lower():
                cat = c
                break
        if not cat:
            return None
        # Match category to a novel page.
        pages = self._fetch_all_pages()
        novels_page = self._fetch_page_by_slug("novels")
        novel_links = self._parse_novels_page(str((novels_page or {}).get("content") or ""))
        # Restrict to pages that look like novel pages (linked from novels page) when possible.
        candidate_pages = []
        linked_slugs = {item["slug"].lower() for item in novel_links}
        for p in pages:
            slug = str(p.get("slug") or "").lower()
            if slug in linked_slugs:
                candidate_pages.append(p)
        if not candidate_pages:
            candidate_pages = pages
        for p in candidate_pages:
            slug = str(p.get("slug") or "")
            title = _clean_text(p.get("title") or "")
            if self._match_category(slug, title, [cat]) is not None:
                # Ensure this page actually matches this specific category.
                matched = self._match_category(slug, title, categories)
                if matched and str(matched.get("slug") or "").lower() == cat_slug.lower():
                    return f"https://{_SITE}/{slug}/"
        # Fallback: if category slug itself is a page slug.
        page = self._fetch_page_by_slug(cat_slug)
        if page:
            return f"https://{_SITE}/{cat_slug.lower()}/"
        return None

    def _novel_page_from_post(self, post: dict[str, Any]) -> str | None:
        cats = post.get("categories") or {}
        if not isinstance(cats, dict):
            return None
        # Pick the most specific novel-like category.
        candidates: list[dict[str, Any]] = []
        for v in cats.values():
            if not isinstance(v, dict):
                continue
            slug = str(v.get("slug") or "")
            if not slug or _NON_NOVEL_CAT_RE.match(slug):
                continue
            candidates.append(v)
        if not candidates:
            return None
        # Prefer the one with most posts (likely the novel category).
        candidates.sort(key=lambda c: int(c.get("post_count") or 0), reverse=True)
        for cat in candidates:
            slug = str(cat.get("slug") or "")
            page_url = self._novel_page_for_category_slug(slug)
            if page_url:
                return page_url
        return None

    # ------------------------------------------------------------------
    # Metadata parsing
    # ------------------------------------------------------------------

    def _display_title_from_page(self, page_title: str, page_html: str) -> str:
        title = _clean_text(page_title)
        # Remove trailing abbreviation in parens for display? No - keep page title as-is.
        # But strip site suffixes if any.
        title = re.sub(r"\s*[|\-–—]\s*SilverNeko.*$", "", title, flags=re.IGNORECASE).strip()
        return title or _clean_text(page_title)

    def _status_from_hint_and_page(self, hint: str, page_title: str, page_html: str) -> str:
        # Explicit page title markers.
        if _CANCELLED_RE.search(page_title or ""):
            return NovelStatus.cancelled
        if _COMPLETED_RE.search(page_title or ""):
            return NovelStatus.completed
        # Scan page text for explicit status labels.
        soup = self._make_soup(page_html or "")
        for line in self._iter_text_lines(soup):
            m = _LABEL_RE.match(line)
            if m and m.group("label").lower().replace(" ", "") in {
                "status",
                "novelstatus",
                "translationstatus",
            }:
                val = m.group("value").strip()
                if _CANCELLED_RE.search(val):
                    return NovelStatus.cancelled
                if _COMPLETED_RE.search(val):
                    return NovelStatus.completed
                if re.search(r"\b(?:ongoing|active|updating)\b", val, re.IGNORECASE):
                    return NovelStatus.ongoing
                if re.search(r"\b(?:hiatus|on\s+hold|paused)\b", val, re.IGNORECASE):
                    return NovelStatus.hiatus
            # "Country of origin: 97 chapters [complete]" style
            if re.search(r"\[(?:complete[d]?|finished)\]", line, re.IGNORECASE):
                # This is original-novel status, not translation status. Do not map
                # blindly except when it's clearly a status label.
                pass
        # Section hint from novels page ("Dropped" section).
        if hint == "cancelled":
            return NovelStatus.cancelled
        if hint == "completed":
            return NovelStatus.completed
        if hint == "hiatus":
            return NovelStatus.hiatus
        # Do not guess ongoing from "Currently Translating" section alone.
        return NovelStatus.unknown

    def _iter_text_lines(self, soup: BeautifulSoup) -> list[str]:
        lines: list[str] = []
        for el in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "div"]):
            # Avoid duplicating nested text too much: only take leaf-ish blocks.
            if el.name == "div" and el.find(["p", "li", "h1", "h2", "h3", "h4", "h5", "h6"]):
                continue
            text = _clean_text(el.get_text(" ", strip=True))
            if text:
                lines.append(text)
        if not lines:
            text = _clean_text(soup.get_text("\n", strip=True))
            for raw in text.split("\n"):
                t = _clean_text(raw)
                if t:
                    lines.append(t)
        return lines

    def _extract_cover_from_html(self, html: str) -> str | None:
        soup = self._make_soup(html or "")
        for img in soup.find_all("img"):
            cover = self._cover_from_img(img)
            if cover:
                return cover
        return None

    def _cover_from_img(self, img: Tag) -> str | None:
        # Try common lazy attributes first.
        candidates: list[str] = []
        for attr in (
            "data-orig-file",
            "data-large-file",
            "data-src",
            "data-lazy-src",
            "data-original",
            "src",
        ):
            val = img.get(attr)
            if isinstance(val, str) and val.strip():
                candidates.append(val.strip())
            elif isinstance(val, list) and val:
                candidates.append(str(val[0]).strip())
        # srcset
        srcset = img.get("srcset") or img.get("data-srcset")
        if isinstance(srcset, str) and srcset:
            # pick the last/largest candidate
            parts = [p.strip().split(" ")[0] for p in srcset.split(",") if p.strip()]
            if parts:
                candidates.append(parts[-1])
                candidates.insert(0, parts[-1])

        for raw in candidates:
            url = _normalize_site_url(raw) or raw
            if url.startswith("//"):
                url = "https:" + url
            if not url.startswith("http"):
                continue
            if _is_bad_cover_url(url):
                continue
            # Skip tiny wp.com stats pixels.
            if "pixel.wp.com" in url or "stats.wp.com" in url:
                continue
            # Skip emoji/smiley.
            if "/smilies/" in url or "s.w.org/images/core/emoji" in url:
                continue
            # Prefer original upload over resized ?w= / ?resize= variants when possible.
            # (keep as-is; photon normalization is for dead URLs only, handled later)
            return url
        return None

    def _parse_metadata(self, page_title: str, page_html: str) -> dict[str, Any]:
        soup = self._make_soup(page_html or "")
        title = self._display_title_from_page(page_title, page_html)
        cover = self._extract_cover_from_html(page_html)

        authors: list[str] = []
        alt_titles: list[str] = []
        tags: list[str] = []
        status = NovelStatus.unknown

        # Extract alt title from page title parentheses like "(ASV)"/"(WPGSFBM)" / "(LCU)".
        m = re.match(r"^(?P<main>.+?)\s*\((?P<alt>[^)]+)\)\s*$", title)
        if m:
            main = m.group("main").strip()
            alt = m.group("alt").strip()
            # Only treat as alt if it's an abbreviation/code-like or clearly an alternate name.
            # Don't split normal titles; abbreviations are usually short uppercase tokens.
            if main and alt and re.fullmatch(r"[A-Z0-9]{2,20}", alt.replace(" ", "")):
                # Keep the full title as display? The page shows "(ASV)" as part of identity.
                # Better keep display title as full title but also record alt/code.
                # Actually "A Smile From The Villain (ASV)" - the main is the title, (ASV) is an abbreviation.
                # Keep full title as-is; do not split into alt_titles wrongly.
                pass

        # Parse text blocks for metadata.
        in_description = False
        seen_description_label = False
        description_lines: list[str] = []
        stop_parsing = False
        for el in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "figcaption"]):
            # Skip blocks that are chapter-link containers (TOC) once description is done.
            anchors = el.find_all("a", href=True)
            has_chapter_link = any(
                _normalize_site_url(str(a.get("href") or ""))
                and _looks_like_chapter_title(_clean_text(a.get_text(" ", strip=True)))
                for a in anchors
            )
            # A TOC block (links to chapters) - stop synopsis capture.
            if has_chapter_link:
                break

            # Split on <br> so a single block with multiple labelled lines
            # (e.g. "Author: ...<br>Country of origin: ...<br>Raws: ...") is
            # parsed line-by-line instead of swallowing everything into the
            # first label value.
            lines = _element_text_lines(el)
            if not lines:
                continue

            for text in lines:
                if not text:
                    continue

                # Skip nav-like lines
                if _is_nav_text(text):
                    continue

                label_match = _LABEL_RE.match(text)
                if label_match:
                    label = label_match.group("label").lower().strip()
                    value = label_match.group("value").strip()
                    label_norm = re.sub(r"\s+", " ", label)

                    if label_norm == "author":
                        authors.extend(self._parse_authors(value))
                        in_description = False
                        continue
                    if label_norm in {"status", "novel status", "translation status"}:
                        parsed = self._parse_status_value(value)
                        if parsed != NovelStatus.unknown:
                            status = parsed
                        in_description = False
                        continue
                    if label_norm in {
                        "genre",
                        "genres",
                        "tag",
                        "tags",
                        "theme",
                        "themes",
                    }:
                        tags.extend(self._parse_tags(value))
                        in_description = False
                        continue
                    if label_norm in {
                        "alternative names",
                        "alternative titles",
                        "alt titles",
                        "alt title",
                        "alt name",
                    }:
                        alt_titles.extend(self._parse_alt_titles(value))
                        in_description = False
                        continue
                    if label_norm in {"description", "synopsis", "summary"}:
                        seen_description_label = True
                        in_description = True
                        if value:
                            # value may be on same line
                            cleaned = self._clean_synopsis_line(value)
                            if cleaned:
                                description_lines.append(cleaned)
                        continue
                    if label_norm in {"translator", "editor", "raws", "raw", "source"}:
                        # Explicit non-author/non-synopsis metadata; ignore.
                        in_description = False
                        continue
                    if label_norm in {
                        "warning",
                        "note",
                        "disclaimer",
                        "credits",
                        "credit",
                    }:
                        # Keep warning/note out of synopsis but don't lose the fact it existed.
                        # For adult warning, we may detect later; but do not shove into synopsis.
                        in_description = False
                        continue
                    if label_norm == "country of origin":
                        # May contain "[complete]" status hint for original.
                        if _CANCELLED_RE.search(value):
                            # original cancelled, not translation status
                            pass
                        in_description = False
                        continue

                # Image credit / "Took this image from..." - exclude from synopsis.
                if _IMAGE_CREDIT_RE.search(text):
                    in_description = False
                    continue

                # TOC / chapter list starts.
                if re.match(
                    r"^(?:chapter\s+list|table\s+of\s+contents|toc|contents?)\s*[:：]?$",
                    text,
                    re.IGNORECASE,
                ):
                    stop_parsing = True
                    break

                # Stop on sequel/prequel/spinoff promo labels.
                if _SYNOPSIS_SKIP_RE.match(text):
                    # If it's a spoiler line after description started, stop.
                    if in_description and re.match(r"^spoilers?\b", text, re.IGNORECASE):
                        stop_parsing = True
                        break
                    # sequel/prequel/spinoff labels should not enter synopsis
                    if re.match(r"^(?:sequel|prequel|spin-?off)\s*[:：]", text, re.IGNORECASE):
                        in_description = False
                        continue
                    if in_description:
                        continue

                # Skip lines that are just the title repeated.
                if _norm(text) == _norm(title) or _norm(text) == _norm(page_title):
                    continue

                # Skip obvious metadata-ish junk.
                if re.match(r"^https?://\S+$", text):
                    continue

                # Synopsis capture.
                if in_description:
                    cleaned = self._clean_synopsis_line(text)
                    if cleaned:
                        description_lines.append(cleaned)
                    continue

                # If no explicit "Description:" label, collect plausible intro paragraphs
                # before TOC/chapter links appear.
                if not seen_description_label:
                    # Avoid collecting the first heading which is often the Chinese title.
                    if el.name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                        # CJK title line or short heading - treat as possible alt title.
                        if _CJK_RE.search(text) and len(text) <= 120:
                            alt_titles.append(text)
                        continue
                    # Skip CJK-only short title lines.
                    if _CJK_RE.search(text) and len(text) <= 60 and not re.search(r"[.!?]", text):
                        # Could be original title.
                        if not re.search(r"[:：]", text):
                            alt_titles.append(text)
                        continue
                    # Skip raw links / "Home" link etc.
                    if text.lower() in {"home", "here"}:
                        continue
                    # Skip obvious translator/admin notes (not a blurb).
                    if re.search(
                        r"\b(?:picked\s+up\s+the\s+novel|looking\s+for\s+an\s+editor"
                        r"|feel\s+free\s+to\s+point|my\s+proposed\s+schedule"
                        r"|i(?:'ll| will)\s+post\s+chapter|chapters?\s+from\s+\d+\s*-\s*\d+\s+are\s+on"
                        r"|contact\s+me|don'?t\s+repost|link\s+(?:is\s+)?below"
                        r"|please\s+tell\s+me\s+which\s+one\s+is\s+more\s+convenient)\b",
                        text,
                        re.IGNORECASE,
                    ):
                        continue
                    # Heuristic: accept paragraph-like text as intro until TOC appears.
                    # But avoid eating "Author: ..." style labels that weren't matched.
                    if re.match(
                        r"^(?:country\s+of\s+origin|raws?)\s*[:：]",
                        text,
                        re.IGNORECASE,
                    ):
                        continue
                    # Accept as synopsis candidate if it's reasonably long or reads like prose.
                    if len(text) >= 20:
                        description_lines.append(text)

            if stop_parsing:
                break

        synopsis = self._join_synopsis(description_lines)

        # Fallback: if no synopsis found, use excerpt-like first paragraph from page.
        if not synopsis:
            synopsis = ""

        # Deduplicate alt titles.
        alt_titles = self._dedupe_titles(alt_titles, title, page_title)
        tags = self._dedupe_tags(tags)

        return {
            "title": title,
            "cover": cover,
            "authors": authors,
            "alt_titles": alt_titles,
            "synopsis": synopsis,
            "tags": tags,
            "status": status,
        }

    def _clean_synopsis_line(self, text: str) -> str:
        t = _clean_text(text)
        if not t:
            return ""
        if _SYNOPSIS_SKIP_RE.match(t):
            return ""
        if _IMAGE_CREDIT_RE.search(t):
            return ""
        if re.match(r"^(?:chapter\s+list|table\s+of\s+contents|toc)\s*[:：]?$", t, re.IGNORECASE):
            return ""
        if re.match(r"^(?:translator'?s?\s+notes?|t/n|tn)\s*[:：]", t, re.IGNORECASE):
            return ""
        # Strip leading "Description:" / "Synopsis:" if it leaked.
        t = re.sub(
            r"^(?:description|synopsis|summary)\s*[:：]\s*", "", t, flags=re.IGNORECASE
        ).strip()
        return t

    def _join_synopsis(self, lines: list[str]) -> str:
        out: list[str] = []
        seen: set[str] = set()
        for line in lines:
            t = _clean_text(line)
            if not t:
                continue
            key = _norm(t)
            if not key or key in seen:
                continue
            # Stop if we hit obvious TOC start markers.
            if re.match(
                r"^(?:chapter\s+list|table\s+of\s+contents|toc|contents?)\s*[:：]?$",
                t,
                re.IGNORECASE,
            ):
                break
            # Stop at chapter-link-like lines.
            if re.match(r"^(?:chapter|episode|part)\s+\d", t, re.IGNORECASE) and len(t) < 120:
                # could be a TOC entry
                break
            seen.add(key)
            out.append(t)
        # Trim trailing promo/meta lines.
        while out and (
            _SYNOPSIS_SKIP_RE.match(out[-1])
            or re.match(r"^(?:chapter\s+list|toc)\b", out[-1], re.IGNORECASE)
            or _IMAGE_CREDIT_RE.search(out[-1])
        ):
            out.pop()
        return "\n\n".join(out).strip()

    def _parse_authors(self, value: str) -> list[str]:
        raw = _clean_text(value)
        if not raw:
            return []
        # Remove parenthesized notes that are not names.
        # But keep CJK names in parens? no - parse carefully.
        # Split on common separators.
        parts = re.split(r"\s*[,/;&|]\s*|\s+\+\s+|\s+and\s+", raw)
        out: list[str] = []
        for part in parts:
            name = _clean_text(part).strip(" -–—:|")
            if not name:
                continue
            if _AUTHOR_NOISE_RE.search(name):
                continue
            # Strip role markers.
            name = re.sub(r"^(?:by|author)\s*[:：]\s*", "", name, flags=re.IGNORECASE).strip()
            # If contains both Latin and CJK, prefer Latin when it's a clear primary.
            if _CJK_RE.search(name) and re.search(r"[A-Za-z]", name):
                # e.g. "Tian Hua Fang (甜画舫)" or mixed; keep the full string as-is
                # but if it's "Latin (CJK)" keep as-is (common). If it's "CJK Latin" ambiguous.
                # Do not mangle; keep.
                pass
            elif _CJK_RE.search(name) and not re.search(r"[A-Za-z]", name):
                # Pure CJK name is fine.
                pass
            # Skip if it looks like a date/count/status.
            if re.fullmatch(r"[\d\s./-]+", name):
                continue
            if len(name) > 80:
                continue
            out.append(name)
        return self._dedupe_names(out)

    @staticmethod
    def _dedupe_names(names: list[str]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for name in names:
            k = _norm(name)
            if not k or k in seen:
                continue
            seen.add(k)
            out.append(name)
        return out

    def _parse_status_value(self, value: str) -> NovelStatus:
        v = _clean_text(value)
        if not v:
            return NovelStatus.unknown
        if _CANCELLED_RE.search(v):
            return NovelStatus.cancelled
        if re.search(r"\b(?:completed|finished|ended|complete)\b", v, re.IGNORECASE):
            return NovelStatus.completed
        if re.search(r"\b(?:hiatus|on\s+hold|paused)\b", v, re.IGNORECASE):
            return NovelStatus.hiatus
        if re.search(r"\b(?:ongoing|active|updating)\b", v, re.IGNORECASE):
            return NovelStatus.ongoing
        return NovelStatus.unknown

    def _parse_tags(self, value: str) -> list[str]:
        raw = _clean_text(value)
        if not raw:
            return []
        parts = re.split(r"\s*[,/|;]\s*", raw)
        return [p.strip() for p in parts if p.strip()]

    def _parse_alt_titles(self, value: str) -> list[str]:
        raw = _clean_text(value)
        if not raw:
            return []
        # Split only on explicit separators, not bare commas (commas may be in titles).
        parts = re.split(r"\s*[;/|]\s*|\s*\n\s*", raw)
        out: list[str] = []
        for p in parts:
            t = p.strip().strip("-–—")
            if t:
                out.append(t)
        return out

    def _dedupe_titles(self, titles: list[str], main_title: str, page_title: str) -> list[str]:
        out: list[str] = []
        seen = {_norm(main_title), _norm(page_title)}
        for t in titles:
            tt = _clean_text(t).strip(" -–—:|")
            if not tt:
                continue
            key = _norm(tt)
            if not key or key in seen:
                continue
            # Don't add if it's just the same as main title.
            if key == _norm(main_title):
                continue
            # Skip very long garbage.
            if len(tt) > 200:
                continue
            seen.add(key)
            out.append(tt)
        return out

    @staticmethod
    def _dedupe_tags(tags: list[str]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for tag in tags:
            t = _clean_text(tag).strip(" -–—:|#")
            if not t:
                continue
            k = t.casefold()
            if k in seen:
                continue
            if len(t) > 60:
                continue
            seen.add(k)
            out.append(t)
        return out

    # ------------------------------------------------------------------
    # read_novel
    # ------------------------------------------------------------------

    def read_novel(self, novel: Novel) -> None:
        self._body_cache = getattr(self, "_body_cache", {})
        novel_page_url = self._resolve_novel_page_url(novel.url)
        page = self._fetch_page_by_slug(_slug_from_url(novel_page_url))
        if not page:
            # Maybe the URL was already a page slug but fetch failed; try direct.
            slug = _slug_from_url(novel_page_url)
            page = self._fetch_page_by_slug(slug)
        if not page:
            raise LNException(f"Novel page not found: {novel.url}")

        page_title = _clean_text(page.get("title") or "")
        page_html = str(page.get("content") or "")
        meta = self._parse_metadata(page_title, page_html)

        # Title: prefer parsed/display title.
        novel.title = meta["title"] or page_title

        # Authors.
        authors = meta.get("authors") or []
        if authors:
            novel.author = ", ".join(authors)

        # Synopsis.
        synopsis = meta.get("synopsis") or ""
        if synopsis:
            novel.synopsis = synopsis

        # Cover.
        cover = meta.get("cover") or ""
        if cover:
            cover = self._normalize_cover_url(cover)
        if cover:
            novel.cover_url = cover

        # Tags.
        tags = meta.get("tags") or []
        if tags:
            novel.tags = tags

        # Alt titles.
        alt_titles = meta.get("alt_titles") or []
        if alt_titles:
            novel.alternative_titles = alt_titles

        # Status: combine page metadata + novels-page section hint.
        status = meta.get("status") or NovelStatus.unknown
        if status == NovelStatus.unknown:
            # Try to infer from novels page section (explicit "Dropped" section).
            hint = self._status_hint_for_novel_url(novel_page_url)
            status = self._status_from_hint_only(hint)
        # Do not guess ongoing from "Currently Translating"; leave unknown.
        novel.status = status.value if isinstance(status, NovelStatus) else str(status)

        # Chapters.
        categories = self._fetch_categories()
        cat = self._match_category(_slug_from_url(novel_page_url), page_title, categories)
        cat_slug = str(cat.get("slug") or "") if cat else ""

        chapters_raw = self._collect_chapters(
            novel_page_url=novel_page_url,
            novel_title=novel.title,
            cat_slug=cat_slug,
        )

        if not chapters_raw:
            raise LNException(f"No chapters found for {novel.url}")

        # Stabilize: sort by date then by numeric hint then by title.
        chapters_raw.sort(key=lambda c: (c.get("date") or "", c.get("order") or 0))

        seen_urls: set[str] = set()
        seen_ids: set[str] = set()
        locked = 0
        for ch in chapters_raw:
            url = str(ch.get("url") or "")
            norm = _normalize_site_url(url) or url
            if not norm or norm in seen_urls:
                continue
            seen_urls.add(norm)
            cid = str(ch.get("id") or "")
            if cid and cid in seen_ids:
                # Duplicate by ID - skip.
                continue
            if cid:
                seen_ids.add(cid)
            if ch.get("locked"):
                locked += 1
                continue
            body = ch.get("body") or ""
            if body:
                self._body_cache[norm] = body
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=norm,
                    title=str(ch.get("title") or "").strip(),
                    volume=1,
                )
            )

        if locked:
            logger.info("Skipped %d locked chapter(s) for %s", locked, novel.url)
        if not novel.chapters:
            raise LNException(f"No unlocked chapters found for {novel.url}")

        novel.volumes = [Volume(id=1)]

    def _status_hint_for_novel_url(self, novel_page_url: str) -> str:
        novels_page = None
        got_novels_page = False
        with best_effort("silvernekoscanlations _status_hint_for_novel_url: _fetch_page_by_slug"):
            novels_page = self._fetch_page_by_slug("novels")
            got_novels_page = True
        if not got_novels_page:
            return ""
        if not novels_page:
            return ""
        items = self._parse_novels_page(str(novels_page.get("content") or ""))
        target = novel_page_url.rstrip("/") + "/"
        for item in items:
            if str(item.get("url") or "").rstrip("/") + "/" == target:
                return str(item.get("status_hint") or "")
        return ""

    @staticmethod
    def _status_from_hint_only(hint: str) -> NovelStatus:
        if hint == "cancelled":
            return NovelStatus.cancelled
        if hint == "completed":
            return NovelStatus.completed
        if hint == "hiatus":
            return NovelStatus.hiatus
        # "ongoing"/currently translating is not an explicit completion status.
        return NovelStatus.unknown

    # ------------------------------------------------------------------
    # Chapter collection
    # ------------------------------------------------------------------

    def _collect_chapters(
        self,
        *,
        novel_page_url: str,
        novel_title: str,
        cat_slug: str,
    ) -> list[dict[str, Any]]:
        chapters: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        seen_ids: set[str] = set()

        # 1) Posts from category (primary source).
        if cat_slug:
            posts = self._fetch_posts_for_category(cat_slug)
            for post in posts:
                item = self._chapter_from_post(post, novel_title=novel_title)
                if not item:
                    continue
                url = str(item.get("url") or "")
                if not url or url in seen_urls:
                    continue
                cid = str(item.get("id") or "")
                if cid and cid in seen_ids:
                    continue
                seen_urls.add(url)
                if cid:
                    seen_ids.add(cid)
                chapters.append(item)

        # 2) On-site chapter-like pages linked to this novel (e.g. WD 31.1).
        pages = self._fetch_all_pages()
        novel_norm = novel_page_url.rstrip("/") + "/"
        for page in pages:
            page_url = str(page.get("URL") or "").rstrip("/") + "/"
            if not page_url or page_url == novel_norm:
                continue
            if page_url in seen_urls:
                continue
            # Skip known non-chapter pages.
            slug = str(page.get("slug") or "").lower()
            if re.search(
                r"^(?:about|contact|novels|polls|glossaries|release-schedule)$"
                r"|glossary",
                slug,
            ):
                continue
            title = _clean_text(page.get("title") or "")
            if not _looks_like_chapter_title(title):
                continue
            content = str(page.get("content") or "")
            # Must belong to this novel: content links to novel index URL.
            if (
                novel_norm not in content
                and novel_norm.replace("https://", "http://") not in content
            ):
                continue
            item = self._chapter_from_page(page)
            if not item:
                continue
            url = str(item.get("url") or "")
            if not url or url in seen_urls:
                continue
            cid = str(item.get("id") or "")
            if cid and cid in seen_ids:
                continue
            seen_urls.add(url)
            if cid:
                seen_ids.add(cid)
            chapters.append(item)

        # 3) Supplement from index-page TOC links (on-site only).
        # This catches chapter posts/pages linked on the index page that might not
        # be in the category (rare, but keeps it generic).
        toc_urls = self._extract_index_chapter_links(novel_page_url)
        for href in toc_urls:
            norm = _normalize_site_url(href)
            if not norm or norm in seen_urls:
                continue
            resolved = self._resolve_chapter_link(norm)
            if not resolved:
                continue
            url = str(resolved.get("url") or "")
            if not url or url in seen_urls:
                continue
            cid = str(resolved.get("id") or "")
            if cid and cid in seen_ids:
                continue
            seen_urls.add(url)
            if cid:
                seen_ids.add(cid)
            chapters.append(resolved)

        # Dedupe by numeric chapter token when the same chapter appears twice
        # (e.g. update/repost) - keep the canonical (earliest date, then first).
        chapters = self._dedupe_chapters(chapters)

        return chapters

    def _chapter_from_post(
        self, post: dict[str, Any], *, novel_title: str
    ) -> dict[str, Any] | None:
        title = _clean_text(post.get("title") or "")
        if not title:
            return None
        if not _looks_like_chapter_title(title):
            # Also reject intro posts whose title is basically the novel title.
            if _norm(title) == _norm(novel_title):
                return None
            return None
        if _is_meta_post_title(title):
            return None

        url = str(post.get("URL") or "").strip()
        if not url:
            return None
        # Only keep on-site URLs.
        norm = _normalize_site_url(url)
        if not norm:
            return None

        content = str(post.get("content") or "")
        locked = self._is_locked_content(content)
        body = ""
        if not locked and content:
            body = content

        return {
            "id": f"post:{post.get('ID', '')}",
            "url": norm,
            "title": title,
            "date": str(post.get("date") or ""),
            "body": body,
            "locked": locked,
            "order": self._chapter_order_hint(title),
        }

    def _chapter_from_page(self, page: dict[str, Any]) -> dict[str, Any] | None:
        title = _clean_text(page.get("title") or "")
        if not title or not _looks_like_chapter_title(title):
            return None
        if _is_meta_post_title(title):
            return None
        url = str(page.get("URL") or "").strip()
        norm = _normalize_site_url(url)
        if not norm:
            return None
        content = str(page.get("content") or "")
        locked = self._is_locked_content(content)
        body = "" if locked else content
        return {
            "id": f"page:{page.get('ID', '')}",
            "url": norm,
            "title": title,
            "date": str(page.get("date") or ""),
            "body": body,
            "locked": locked,
            "order": self._chapter_order_hint(title),
        }

    def _is_locked_content(self, html: str) -> bool:
        if not html:
            return False
        if "post-password-form" in html:
            return True
        soup = self._make_soup(html)
        text = soup.get_text(" ", strip=True)
        return bool(_LOCKED_BODY_RE.search(text)) and len(text) < 800

    def _chapter_order_hint(self, title: str) -> float:
        """Numeric hint for ordering when dates are identical/missing."""
        # Prefer chapter number.
        m = re.search(
            r"(?:chapter|ch\.?|episode|ep\.?|part|no\.?)\s*(\d+(?:\.\d+)?)",
            title,
            re.IGNORECASE,
        )
        if m:
            try:
                return float(m.group(1))
            except ValueError:
                pass
        # Trailing number (e.g. "ASV 5", "LCU 3.2", "WD 31.1").
        m2 = re.search(r"\b(\d+(?:\.\d+)?)\s*$", title)
        if m2:
            try:
                return float(m2.group(1))
            except ValueError:
                pass
        return 0.0

    def _extract_index_chapter_links(self, novel_page_url: str) -> list[str]:
        page = self._fetch_page_by_slug(_slug_from_url(novel_page_url))
        if not page:
            return []
        soup = self._make_soup(str(page.get("content") or ""))
        out: list[str] = []
        for a in soup.find_all("a", href=True):
            href = _safe_urljoin(self.base_url[0], str(a.get("href") or ""))
            if not href:
                continue
            try:
                host = (urlparse(href).hostname or "").lower()
            except ValueError:
                continue
            if host != _SITE:
                continue
            # Skip links to novel index itself / utility pages.
            slug = _slug_from_url(href)
            if not slug:
                continue
            if re.search(
                r"glossary|release-schedule|poll|about|contact|novels?$",
                slug,
                re.IGNORECASE,
            ):
                continue
            # Skip the novel page itself.
            if href.rstrip("/") + "/" == novel_page_url.rstrip("/") + "/":
                continue
            # Accept only chapter-like links (by link text or URL shape).
            link_text = _clean_text(a.get_text(" ", strip=True))
            if _looks_like_chapter_title(link_text) or _looks_like_chapter_title(
                slug.replace("-", " ")
            ):
                out.append(href)
                continue
            # Also accept dated post links that look like chapter URLs.
            parts = [p for p in urlparse(href).path.split("/") if p]
            if (
                len(parts) >= 4
                and parts[0].isdigit()
                and _looks_like_chapter_title(slug.replace("-", " "))
            ):
                out.append(href)
        return out

    def _resolve_chapter_link(self, url: str) -> dict[str, Any] | None:
        """Resolve an on-site chapter URL to a chapter item (post or page)."""
        norm = _normalize_site_url(url)
        if not norm:
            return None
        slug = _slug_from_url(norm)
        if not slug:
            return None

        # Try post first (most chapters are posts).
        # Use dated URL info? WP.com slug endpoint works by slug.
        post = self._fetch_post_by_slug(slug)
        if post:
            item = self._chapter_from_post(post, novel_title="")
            if item:
                return item

        # Try page.
        page = self._fetch_page_by_slug(slug)
        if page:
            item = self._chapter_from_page(page)
            if item:
                return item

        # Fallback: scan cached pages by URL.
        for p in self._fetch_all_pages():
            p_url = _normalize_site_url(str(p.get("URL") or ""))
            if p_url and p_url.rstrip("/") == norm.rstrip("/"):
                return self._chapter_from_page(p)
        return None

    def _dedupe_chapters(self, chapters: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Dedupe by URL (already done) and by numeric chapter token when duplicated."""
        # Group by normalized chapter number token.
        by_token: dict[str, list[dict[str, Any]]] = {}
        order: list[str] = []
        for ch in chapters:
            token = self._chapter_dedupe_token(ch)
            if token not in by_token:
                by_token[token] = []
                order.append(token)
            by_token[token].append(ch)

        out: list[dict[str, Any]] = []
        for token in order:
            group = by_token[token]
            if len(group) == 1 or token.startswith("no-token:"):
                out.extend(group)
                continue
            # Keep the canonical one: prefer non-locked, prefer richer body, then earliest date.
            group.sort(
                key=lambda c: (
                    1 if c.get("locked") else 0,
                    -len(str(c.get("body") or "")),
                    str(c.get("date") or ""),
                    len(str(c.get("url") or "")),
                )
            )
            out.append(group[0])
        return out

    def _chapter_dedupe_token(self, ch: dict[str, Any]) -> str:
        title = _clean_text(str(ch.get("title") or ""))
        # Extract chapter number.
        m = re.search(
            r"(?:chapter|ch\.?|episode|ep\.?|part|no\.?)\s*(\d+(?:\.\d+)?)",
            title,
            re.IGNORECASE,
        )
        if not m:
            # Trailing number.
            m = re.search(r"\b(\d+(?:\.\d+)?)\s*$", title)
        if m:
            num = m.group(1)
            # Normalize 31.10 vs 31.1 is rare but be safe.
            try:
                if "." in num:
                    num = str(float(num))
                else:
                    num = str(int(num))
            except ValueError:
                pass
            return f"num:{num}"
        # No numeric token - use URL as unique token.
        return f"no-token:{ch.get('url', '')}"

    # ------------------------------------------------------------------
    # Chapter body
    # ------------------------------------------------------------------

    def download_chapter(self, chapter: Chapter) -> None:
        html = getattr(self, "_body_cache", {}).pop(chapter.url, "")
        if not html:
            html = self._fetch_chapter_html(chapter.url)

        if not html:
            raise LNException(f"No chapter body at {chapter.url}")

        # Locked check.
        soup = self._make_soup(html)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        body_text = soup.get_text(" ", strip=True)
        if _LOCKED_BODY_RE.search(body_text) and len(body_text) < 800:
            raise LNException(f"Locked chapter: {chapter.url}")

        cleaned = self._clean_body_html(html, chapter_title=chapter.title)
        if not cleaned or len(self._make_soup(cleaned).get_text(" ", strip=True)) < 40:
            # If cleaning was too aggressive, try lighter pass.
            cleaned = self._clean_body_html(html, chapter_title=chapter.title, light=True)
        if not cleaned:
            raise LNException(f"Empty chapter body at {chapter.url}")
        chapter.body = cleaned

    def _fetch_chapter_html(self, url: str) -> str:
        norm = _normalize_site_url(url) or url
        slug = _slug_from_url(norm)

        # Try post by slug.
        post = self._fetch_post_by_slug(slug)
        if post and str(post.get("content") or "").strip():
            return str(post.get("content") or "")

        # Try page by slug.
        page = self._fetch_page_by_slug(slug)
        if page and str(page.get("content") or "").strip():
            return str(page.get("content") or "")

        # Fallback: fetch the URL directly and extract content.
        soup = None
        got_soup = False
        with best_effort("silvernekoscanlations _fetch_chapter_html: get_soup"):
            soup = self._get_soup(norm)
            got_soup = True
        if not got_soup:
            return ""

        # WordPress page/post content.
        for sel in (
            "div.entry-content",
            "div.wp-block-post-content",
            "article .entry-content",
            "article",
            "main",
        ):
            tag = soup.select_one(sel)
            if tag:
                return str(tag)
        body = soup.find("body")
        return str(body) if body else ""

    def _clean_body_html(self, html: str, *, chapter_title: str = "", light: bool = False) -> str:
        soup = self._make_soup(html)
        root = soup.body or soup

        # Remove obvious junk elements.
        for tag in root.select(
            "script, style, noscript, iframe, form, nav, footer, header, aside, "
            ".sharedaddy, .jp-relatedposts, .wpcnt, .wp-block-buttons, "
            ".wp-block-post-navigation-link, .post-navigation, .nav-links, "
            "#jp-post-flair, .comment-respond, .comments-area"
        ):
            tag.decompose()

        # Remove nav/promo blocks by text.
        for el in list(
            root.find_all(["p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "span", "hr"])
        ):
            if not isinstance(el, Tag):
                continue
            text = _clean_text(el.get_text(" ", strip=True))

            # Empty elements: still check for promo images.
            if not text:
                if el.name == "hr":
                    # keep separators? usually not meaningful; but be conservative
                    continue
                if el.find("img"):
                    img = el.find("img")
                    if isinstance(img, Tag):
                        src = str(img.get("src") or img.get("data-src") or "")
                        if _PROMO_RE.search(src) or _BAD_COVER_RE.search(src):
                            el.decompose()
                            continue
                # Remove empty paragraphs/divs.
                if el.name in {"p", "div", "span"} and not el.find(["img", "br", "hr"]):
                    el.decompose()
                continue

            # Only remove if it looks like a nav block (short).
            if _is_nav_text(text) and len(text) <= 200:
                el.decompose()
                continue

            # Translator/editor credit lines (repeated boilerplate).
            if len(text) <= 200 and _CREDIT_LINE_RE.match(text):
                el.decompose()
                continue

            if not light and _is_promo_text(text):
                # Strip promo lines; if it's a short standalone block, remove whole element.
                if len(text) <= 500:
                    el.decompose()
                    continue
                # Mixed block: remove promo sentences/links inside.
                self._strip_promo_from_tag(el)
                continue

            # Translator/editor credit line at very top is kept (not promo).
            # Remove "Back to the top" anchors/lines.
            if _BACK_TOP_RE.match(text) and len(text) <= 60:
                el.decompose()
                continue

        # Remove standalone nav links that remain (e.g. <Prev | TOC | Next> as links in a p).
        for el in list(root.find_all(["p", "div"])):
            if not isinstance(el, Tag):
                continue
            text = _clean_text(el.get_text(" ", strip=True))
            if not text:
                continue
            if _is_nav_text(text) and len(text) <= 200:
                el.decompose()
                continue
            # A paragraph that is only links to prev/next/toc on-site.
            links = el.find_all("a", href=True)
            if links and len(text) <= 120:
                link_texts = [_clean_text(a.get_text(" ", strip=True)).lower() for a in links]
                nav_words = {
                    "prev",
                    "previous",
                    "next",
                    "toc",
                    "table of contents",
                    "index",
                    "home",
                }
                if all((t in nav_words or not t) for t in link_texts):
                    el.decompose()
                    continue

        # Remove "Back to the top" links anywhere.
        for a in list(root.find_all("a", href=True)):
            text = _clean_text(a.get_text(" ", strip=True))
            href = str(a.get("href") or "")
            if _BACK_TOP_RE.match(text) or href.endswith("#top") or href == "#top":
                # If the parent is just this link, remove parent.
                parent = a.parent
                a.decompose()
                if isinstance(parent, Tag) and parent.name in {"p", "div"}:
                    ptext = _clean_text(parent.get_text(" ", strip=True))
                    if not ptext or _is_nav_text(ptext):
                        parent.decompose()

        # Remove title echo at start.
        if chapter_title:
            self._remove_title_echo(root, chapter_title)

        # Return inner HTML.
        if root.name == "body":
            # extract_contents expects a tag; it returns inner html.
            return self.cleaner.extract_contents(root)
        # Wrap-less: use extract_contents on root.
        return self.cleaner.extract_contents(root)

    def _strip_promo_from_tag(self, tag: Tag) -> None:
        for child in list(tag.find_all(["a", "p", "span", "div", "strong", "em"])):
            if not isinstance(child, Tag):
                continue
            text = _clean_text(child.get_text(" ", strip=True))
            if text and _is_promo_text(text) and len(text) <= 500:
                child.decompose()

    def _remove_title_echo(self, root: Tag, chapter_title: str) -> None:
        norm_title = _norm(chapter_title)
        if not norm_title:
            return
        # Look at first few meaningful elements.
        count = 0
        for el in list(root.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "div"], limit=10)):
            if not isinstance(el, Tag):
                continue
            text = _clean_text(el.get_text(" ", strip=True))
            if not text:
                continue
            count += 1
            if count > 4:
                break
            if _norm(text) == norm_title:
                el.decompose()
                break
            # Sometimes title is prefixed.
            if (
                norm_title
                and _norm(text).startswith(norm_title)
                and len(text) <= len(chapter_title) + 20
            ):
                el.decompose()
                break

    # ------------------------------------------------------------------
    # Cover handling
    # ------------------------------------------------------------------

    def _normalize_cover_url(self, url: str) -> str | None:
        url = (url or "").strip()
        if not url:
            return None
        if url.startswith("//"):
            url = "https:" + url
        if not url.startswith("http"):
            url = self.absolute_url(url)
        if not url:
            return None
        if _is_bad_cover_url(url):
            return None

        # Try to validate the URL. If dead, try photon normalization for wp.com uploads.
        ok = self._cover_url_ok(url)
        if ok:
            return url

        photon = _photon_url(url)
        if photon and photon != url and self._cover_url_ok(photon):
            return photon

        # If it looks like a raw wp.com upload, try photon even if the check was inconclusive.
        # But don't return a known-bad URL.
        if photon and photon != url:
            # Last resort: return photon URL (better than dead raw URL).
            return photon

        logger.info("Dropping unreachable cover URL: %s", url)
        return None

    def _cover_url_ok(self, url: str) -> bool:
        resp = None
        got_resp = False
        with best_effort("silvernekoscanlations _cover_url_ok: get"):
            resp = self.scraper.get(
                url,
                timeout=10,
                allow_redirects=True,
                stream=True,
                headers={"Accept": "image/*,*/*;q=0.8"},
            )
            got_resp = True
        if not got_resp:
            return False
        try:
            status = int(getattr(resp, "status_code", 0) or 0)
            if status == 200:
                ctype = str(getattr(resp, "headers", {}).get("Content-Type") or "")
                # Accept image content types or octet-stream; reject obvious HTML.
                return "text/html" not in ctype.lower()
            # Some CDNs return 403 to HEAD-like behavior but 200 to real GET; we did GET.
            # Treat 403/405 as inconclusive-fail here.
            return False
        finally:
            with best_effort("silvernekoscanlations _cover_url_ok: close"):
                resp.close()
