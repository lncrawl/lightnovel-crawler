from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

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

logger = logging.getLogger(__name__)

_HOME = "https://zmunjali.wordpress.com/"
_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def squash_html_text(text: str | None) -> str:
    return " ".join(unescape(text or "").split())


def wp_photon_url(url: str) -> str:
    clean = unescape(url or "").split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _make_soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html or "", "lxml")


_HOST = "zmunjali.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_PAGE_FIELDS = "ID,title,URL,slug,parent,content,featured_image,type,status"
_POST_FIELDS = "ID,title,URL,slug,date,categories,type,content,excerpt,featured_image,status"
_MAX_PAGES = 10
_MIN_CHAPTERS = 2
_MIN_WORDS = 200
_CATALOG_VERSION = 1

# Site-level non-novel root pages (not a novel catalogue).
_NON_NOVEL_RE = re.compile(
    r"^(?:about|perihal|contact|donation|dropped|teaser|status|main[-_]?projects?"
    r"|fanfic[-_]?project|gallery|glossary|menu|index|home|faq|privacy[-_]?policy"
    r"|roxism[-_]?hq)$",
    re.IGNORECASE,
)

# Child pages that are not chapters (illustrations / placeholders).
_NON_CHAPTER_SLUG_RE = re.compile(
    r"illustration|glossary|donation|status|about|contact|fanfic", re.IGNORECASE
)

_BAD_COVER_RE = re.compile(
    r"logo|icon|avatar|gravatar|blavatar|placeholder|site-icon|cropped-|"
    r"kofi|ko-fi|buymeacoffee|buy-me-a-coffee|paypal|donat(?:e|ion)|"
    r"support-button|become-a-patron|patreon|fireworks",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(r"-(\d{2,4})x(\d{2,4})(\.[a-z0-9]+)$", re.IGNORECASE)
_DATE_PATH_RE = re.compile(r"/\d{4}/\d{2}/\d{2}/")

_SYN_START_RE = re.compile(r"^(?:synopsis|summary|description)\s*[:：]?\s*(.*)$", re.IGNORECASE)
_SYN_STOP_RE = re.compile(
    r"^(?:table\s+of\s+contents|toc\b|index\b|chapter\s+list|chapters?\b|"
    r"volume\s+\d+|act\s+\d+|arc\s+\d+|book\s+\d+|level\s+\d+|"
    r"rank\b|illustrations?\s*$|"
    r"to\s*be?\s*continued|nu\s+link|novelupdates?\b|link\s*:)\s*[:：]?",
    re.IGNORECASE,
)
_META_LINE_RE = re.compile(
    r"^(?:author|translator|translation|editor|proofreader|illustrator|"
    r"raws?|source|genre|tags?|status|alternative\s+(?:title|name)s?|"
    r"associated\s+names?|original\s+title|title|release\s+schedule|schedule|note|"
    r"other\s+version|"
    r"作者|原作者|原作|翻訳者?|訳者|"
    r"table\s+of\s+contents|toc\b|index\b)\s*[:：]",
    re.IGNORECASE,
)
_AUTHOR_RE = re.compile(r"^(?:author|作者|原作|原作者)\s*[:：]\s*(.+)$", re.IGNORECASE)
_TRANSLATOR_RE = re.compile(
    r"^(?:translator|translation|翻訳者?|訳者)\s*[:：]\s*(.+)$", re.IGNORECASE
)
_ALT_RE = re.compile(
    r"^(?:alternative\s+(?:title|name)s?|associated\s+names?|alt(?:ernate)?\s+titles?)\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)
_STATUS_RE = re.compile(r"^status\s*[:：]\s*(.+)$", re.IGNORECASE)
_TITLE_RE = re.compile(r"^(?:title|original\s+title|raw\s+title)\s*[:：]\s*(.+)$", re.IGNORECASE)

# Generic promo/nav patterns in chapter bodies.
_NAV_RE = re.compile(
    r"^(?:previous\s*(?:chapter|part)?|next\s*(?:chapter|part)?|"
    r"prev(?:ious)?\s*>>?|next\s*>>?|<<\s*prev(?:ious)?|>>\s*next|"
    r"table\s+of\s+contents|toc|back|index)$",
    re.IGNORECASE,
)
_CREDIT_RE = re.compile(
    r"^(?:tl|ed|pf|pr|translator|editor|proofreader|translation|tlc)\s*[:/|]",
    re.IGNORECASE,
)
_PROMO_URL_RE = re.compile(
    r"patreon\.com|ko-?fi\.com|buymeacoffee\.com|paypal\.(?:com|me)|"
    r"discord\.(?:gg|com/invite)|trakteer\.id",
    re.IGNORECASE,
)


def _norm(text: str) -> str:
    text = squash_html_text(text).casefold()
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = re.sub(r"[‐‑‒–—―\-]+", " ", text)
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _alt_key(text: str) -> str:
    key = _norm(text)
    if key:
        return key
    # Fallback for non-Latin titles (CJK, etc.).
    return re.sub(r"\s+", " ", squash_html_text(text).casefold()).strip()


def _word_count(html: str) -> int:
    return len(re.sub(r"<[^>]+>", " ", unescape(html or "")).split())


def _lines(html: str) -> list[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|h\d|li|div|figure|figcaption|ul|ol|tr|blockquote|td|th)>",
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


def _same_host(url: str, host: str) -> bool:
    try:
        p = urlparse(url or "")
    except ValueError:
        return False
    netloc = (p.hostname or "").lower()
    return netloc in {host, "www." + host}


def _slug_from_url(url: str) -> str:
    return unquote(urlparse(url or "").path).rstrip("/").rsplit("/", 1)[-1]


def _is_date_post_url(url: str) -> bool:
    return bool(_DATE_PATH_RE.search(urlparse(url or "").path))


def _is_password(page: dict[str, Any]) -> bool:
    if page.get("_locked"):
        return True
    content = str(page.get("content") or "")
    return bool(page.get("password")) or "post-password-form" in content


def _is_junk_page(page: dict[str, Any]) -> bool:
    if _is_password(page):
        return False
    content = str(page.get("content") or "")
    if _word_count(content) < _MIN_WORDS:
        return True
    slug = str(page.get("slug") or "")
    return bool(_NON_CHAPTER_SLUG_RE.search(slug))


def _is_real_chapter_page(page: dict[str, Any]) -> bool:
    if _is_password(page):
        return False
    if str(page.get("type") or "") not in {"page", ""}:
        # posts are fine too; type may be absent
        pass
    content = str(page.get("content") or "")
    if _word_count(content) < _MIN_WORDS:
        return False
    slug = str(page.get("slug") or "")
    return not _NON_CHAPTER_SLUG_RE.search(slug)


def _title_of(item: dict[str, Any]) -> str:
    return squash_html_text(str(item.get("title") or ""))


def _split_csv(value: str) -> list[str]:
    parts = re.split(r"\s*[,/;|]\s*", value.strip())
    out: list[str] = []
    for part in parts:
        item = squash_html_text(part)
        if item and item.lower() not in {"n/a", "none", "unknown", "-", "?"}:
            out.append(item)
    return out


def _clean_author(value: str) -> list[str]:
    text = squash_html_text(value)
    text = re.sub(r"\s*\([^)]*\)", " ", text)
    text = squash_html_text(text)
    if not text:
        return []
    parts = re.split(r"\s*[;/|]\s*", text)
    return [p.strip() for p in parts if p.strip()]


def _page_parent_id(page: dict[str, Any]) -> int | None:
    parent = page.get("parent")
    if isinstance(parent, dict):
        pid = parent.get("ID")
        if isinstance(pid, int) and pid:
            return pid
    if isinstance(parent, int) and parent:
        return parent
    return None


class ZmunjaliCrawler(SoupTemplate):
    base_url = ["https://zmunjali.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._pages_cache: list[dict[str, Any]] | None = None
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._chapter_bodies: dict[str, str] = {}

    # -- API ------------------------------------------------------------- #

    def _get_json_api(self, path: str) -> Any:
        return self.scraper.get_json(_API + path)

    def _fetch_all_pages(self) -> list[dict[str, Any]]:
        if self._pages_cache is not None:
            return self._pages_cache
        pages: list[dict[str, Any]] = []
        seen: set[Any] = set()
        for page_no in range(1, _MAX_PAGES + 1):
            data = self._get_json_api(
                f"/posts/?type=page&number=100&page={page_no}&order=ASC&fields={_PAGE_FIELDS}"
            )
            batch = data.get("posts") if isinstance(data, dict) else None
            if not batch:
                if page_no == 1:
                    raise LNException(f"No pages returned by {_HOME}")
                break
            got = 0
            for item in batch:
                if not isinstance(item, dict):
                    continue
                pid = item.get("ID")
                if pid in seen:
                    continue
                seen.add(pid)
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
        return self._pages_cache

    def _fetch_page_by_slug(self, slug: str, *, parent_slug: str = "") -> dict[str, Any] | None:
        slug_l = slug.lower()
        matches = [p for p in self._fetch_all_pages() if str(p.get("slug") or "").lower() == slug_l]
        if parent_slug:
            parent_l = parent_slug.lower()
            for p in matches:
                url = str(p.get("URL") or "")
                parts = [x for x in unquote(urlparse(url).path).strip("/").split("/") if x]
                if len(parts) >= 2 and parts[0].lower() == parent_l:
                    return p
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1 and not parent_slug:
            # Ambiguous slug with no parent hint; refuse to guess.
            logger.warning(
                "Ambiguous page slug %r (%d matches); refusing to guess",
                slug,
                len(matches),
            )
            return None

        def _lookup_page_slug(s: str) -> dict[str, Any] | None:
            try:
                data = self._get_json_api(
                    f"/posts/slug:{quote(s, safe='')}?type=page&fields={_PAGE_FIELDS}"
                )
            except Exception as exc:
                if "403" in str(exc) or "forbidden" in str(exc).lower():
                    return {"_locked": True, "slug": s, "type": "page"}
                if "404" in str(exc) or "not found" in str(exc).lower():
                    return None
                raise
            if isinstance(data, dict) and data.get("ID"):
                if parent_slug:
                    url = str(data.get("URL") or "")
                    parts = [x for x in unquote(urlparse(url).path).strip("/").split("/") if x]
                    if len(parts) >= 2 and parts[0].lower() != parent_slug.lower():
                        logger.warning(
                            "Slug lookup for %r returned wrong parent (%s), skipping",
                            s,
                            url,
                        )
                        return None
                pages = self._fetch_all_pages()
                if not any(p.get("ID") == data.get("ID") for p in pages):
                    pages.append(data)
                return data
            return None

        result = _lookup_page_slug(slug)
        if result is None and not slug.endswith("-2"):
            # Numeric suffix fallback for stale slugs (e.g. chapter-1 -> chapter-1-2).
            result = _lookup_page_slug(slug + "-2")
            if result is not None and not result.get("_locked"):
                logger.warning("Used numeric-suffix fallback slug %s-2", slug)
        return result

    def _fetch_post_by_slug(self, slug: str) -> dict[str, Any] | None:
        def _lookup_post_slug(s: str) -> dict[str, Any] | None:
            try:
                data = self._get_json_api(f"/posts/slug:{quote(s, safe='')}?fields={_POST_FIELDS}")
            except Exception as exc:
                if "403" in str(exc) or "forbidden" in str(exc).lower():
                    return {"_locked": True, "slug": s, "type": "post"}
                if "404" in str(exc) or "not found" in str(exc).lower():
                    return None
                raise
            if isinstance(data, dict) and data.get("ID"):
                return data
            return None

        result = _lookup_post_slug(slug)
        if result is None and not slug.endswith("-2"):
            result = _lookup_post_slug(slug + "-2")
            if result is not None and not result.get("_locked"):
                logger.warning("Used numeric-suffix fallback slug %s-2", slug)
        return result

    # -- page helpers ---------------------------------------------------- #

    def _root_pages(self) -> list[dict[str, Any]]:
        return [p for p in self._fetch_all_pages() if _page_parent_id(p) is None]

    def _children_of(self, page_id: int) -> list[dict[str, Any]]:
        return [
            p
            for p in self._fetch_all_pages()
            if _page_parent_id(p) == page_id and str(p.get("status") or "") == "publish"
        ]

    def _real_child_chapters(self, page: dict[str, Any]) -> list[dict[str, Any]]:
        pid = page.get("ID")
        if not isinstance(pid, int):
            return []
        children = self._children_of(pid)
        out = [c for c in children if _is_real_chapter_page(c)]
        return out

    @staticmethod
    def _extract_links(content: str) -> list[tuple[str, str]]:
        """Return (url, label) pairs from anchors in order."""
        out: list[tuple[str, str]] = []
        for m in re.finditer(
            r"""<a\b[^>]*href\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""",
            content or "",
            flags=re.IGNORECASE | re.DOTALL,
        ):
            url = unescape(m.group(1)).strip()
            label = squash_html_text(re.sub(r"<[^>]+>", " ", m.group(2)))
            if url:
                out.append((url, label))
        return out

    def _is_on_site(self, url: str) -> bool:
        return _same_host(url, _HOST)

    def _looks_like_chapter_link(self, url: str, novel_slug: str) -> bool:
        """True for on-site chapter-like links (child page or date-based post)."""
        if not self._is_on_site(url):
            return False
        path = unquote(urlparse(url).path).rstrip("/")
        if not path or path == f"/{novel_slug}":
            return False
        # Date-based post URL.
        if _is_date_post_url(url):
            return True
        # Child page under the novel slug.
        parts = [p for p in path.split("/") if p]
        if len(parts) == 2 and parts[0].lower() == novel_slug.lower():
            return True
        # Some chapter pages are root pages (rare) but linked from index.
        if len(parts) == 1 and parts[0].lower() != novel_slug.lower():
            # Accept only if it looks chapter-like.
            slug = parts[0].lower()
            if re.search(
                r"(?:chapter|ch|act|part|level|episode|prologue|epilogue|side[-_]?story|ss\b)",
                slug,
            ):
                return True
        return False

    def _chapter_links_from_index(self, page: dict[str, Any]) -> list[tuple[str, str]]:
        """Chapter links from the index page content, in order, deduped."""
        content = str(page.get("content") or "")
        novel_slug = str(page.get("slug") or "").lower()
        seen: set[str] = set()
        out: list[tuple[str, str]] = []
        for url, label in self._extract_links(content):
            if not self._is_on_site(url):
                # Off-site link: log but never follow.
                if url.startswith("http"):
                    # only log when it looks like it was meant as a chapter link
                    low = (label + " " + url).lower()
                    if (
                        any(
                            k in low
                            for k in (
                                "chapter",
                                "act",
                                "part",
                                "link",
                                "gestyy",
                                "bit.ly",
                            )
                        )
                        and label.strip()
                    ):
                        logger.warning("Skipping off-site TOC link %r -> %s", label, url)
                continue
            if not self._looks_like_chapter_link(url, novel_slug):
                continue
            slug = _slug_from_url(url).lower()
            if _NON_CHAPTER_SLUG_RE.search(slug):
                continue
            # If it's a cached page, skip obvious stubs/illustrations.
            if not _is_date_post_url(url):
                url_parts = [x for x in unquote(urlparse(url).path).strip("/").split("/") if x]
                parent_hint = url_parts[0] if len(url_parts) >= 2 else novel_slug
                cached = None
                slug_l = slug.lower()
                matches = [
                    p for p in self._fetch_all_pages() if str(p.get("slug") or "").lower() == slug_l
                ]
                if parent_hint:
                    ph = parent_hint.lower()
                    for p in matches:
                        purl = str(p.get("URL") or "")
                        pparts = [
                            x for x in unquote(urlparse(purl).path).strip("/").split("/") if x
                        ]
                        if len(pparts) >= 2 and pparts[0].lower() == ph:
                            cached = p
                            break
                if cached is None and len(matches) == 1:
                    cached = matches[0]
                if cached is not None and not _is_real_chapter_page(cached):
                    continue
            key = urlparse(url).path.rstrip("/").lower()
            if key in seen:
                continue
            seen.add(key)
            out.append((url, label))
        return out

    def _is_novel_index(self, page: dict[str, Any]) -> bool:
        if _page_parent_id(page) is not None:
            return False
        slug = str(page.get("slug") or "").strip().lower()
        if not slug or _NON_NOVEL_RE.match(slug):
            return False
        real_children = self._real_child_chapters(page)
        if len(real_children) >= _MIN_CHAPTERS:
            return True
        links = self._chapter_links_from_index(page)
        return len(links) >= _MIN_CHAPTERS

    # -- catalog --------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, Any]]:
        pages = self._fetch_all_pages()
        if not pages:
            raise LNException(f"No pages found on {_HOME}")

        items: list[dict[str, Any]] = []
        for page in self._root_pages():
            if not self._is_novel_index(page):
                continue
            slug = str(page.get("slug") or "")
            title = _title_of(page) or slug.replace("-", " ").title()
            url = str(page.get("URL") or f"{_HOME}{slug}/")
            cover = None
            featured = page.get("featured_image")
            if isinstance(featured, str) and featured:
                cover = _img_url(featured)
            if not cover:
                cover = self._extract_cover(str(page.get("content") or ""))

            # count resolvable chapters
            chapter_links = self._chapter_links_from_index(page)
            real_children = self._real_child_chapters(page)
            if len(chapter_links) >= _MIN_CHAPTERS:
                chapter_count = len(chapter_links)
            else:
                chapter_count = len(real_children)

            if chapter_count < _MIN_CHAPTERS:
                logger.warning(
                    "Excluding novel index %s (%s): only %d resolvable chapters",
                    slug,
                    url,
                    chapter_count,
                )
                continue

            items.append(
                {
                    "slug": slug,
                    "title": title,
                    "url": url,
                    "cover": cover,
                    "chapter_count": chapter_count,
                    "page_id": page.get("ID"),
                }
            )

        if len(items) < 1:
            raise LNException(f"No novel index pages found on {_HOME}")
        return items

    def _catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    # -- crawler interface ----------------------------------------------- #

    def search(self, query: str) -> list[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        catalog = self._catalog()
        needles = [t for t in (_norm(query), query.casefold()) if t]
        if not needles:
            return []
        results: list[SearchResult] = []
        for item in catalog:
            hay = _norm(str(item.get("title") or ""))
            title_cf = str(item.get("title") or "").casefold()
            if any(n in hay or n in title_cf for n in needles):
                results.append(self._search_result(item))
        return results

    def _search_result(self, item: dict[str, Any]) -> SearchResult:
        count = int(item.get("chapter_count") or 0)
        return SearchResult(
            title=str(item.get("title") or ""),
            url=str(item.get("url") or ""),
            info=f"{count} chapters" if count else "",
            cover=str(item.get("cover") or ""),
        )

    def _resolve_index_page(self) -> dict[str, Any]:
        """Resolve self.novel_url to a root index page."""
        url = self.novel_url or ""
        parsed = urlparse(url)
        path = unquote(parsed.path).strip("/")
        parts = [p for p in path.split("/") if p]

        # Category URL: /category/<slug>/
        if len(parts) >= 2 and parts[0].lower() == "category":
            slug = parts[1]
            page = self._fetch_page_by_slug(slug)
            if page and self._is_novel_index(page):
                self.novel_url = str(page.get("URL") or url)
                return page
            # Try to find a matching index page by slug
            for p in self._root_pages():
                if str(p.get("slug") or "").lower() == slug.lower() and self._is_novel_index(p):
                    self.novel_url = str(p.get("URL") or url)
                    return p
            raise LNException(f"No novel index page found for category {slug!r}")

        # Direct page URL: /<slug>/ or /<slug>/<child>/
        if parts:
            slug = parts[0]
            page = self._fetch_page_by_slug(slug)
            if page and _page_parent_id(page) is None:
                self.novel_url = str(page.get("URL") or url)
                return page
            # Maybe it's a child URL; resolve parent
            if page and _page_parent_id(page) is not None:
                parent_id = _page_parent_id(page)
                for p in self._fetch_all_pages():
                    if p.get("ID") == parent_id:
                        self.novel_url = str(p.get("URL") or url)
                        return p
            # Fallback: search root pages
            for p in self._root_pages():
                if str(p.get("slug") or "").lower() == slug.lower():
                    self.novel_url = str(p.get("URL") or url)
                    return p

        raise LNException(f"Could not resolve novel page for {url!r}")

    @staticmethod
    def _extract_cover(content: str) -> str | None:
        if not content:
            return None
        for m in re.finditer(r"<img\b[^>]*>", content, flags=re.IGNORECASE):
            tag = m.group(0)
            orig = re.search(
                r"""\bdata-orig-file\s*=\s*["']([^"']+)["']""", tag, flags=re.IGNORECASE
            )
            src_m = re.search(r"""\bsrc\s*=\s*["']([^"']+)["']""", tag, flags=re.IGNORECASE)
            candidate = orig.group(1) if orig else (src_m.group(1) if src_m else "")
            url = _img_url(candidate)
            if url:
                return url
        return None

    @staticmethod
    def _is_meta_line(line: str) -> bool:
        return bool(
            _META_LINE_RE.match(line)
            or _TITLE_RE.match(line)
            or _ALT_RE.match(line)
            or _AUTHOR_RE.match(line)
            or _TRANSLATOR_RE.match(line)
        )

    @staticmethod
    def _looks_like_synopsis(text: str) -> bool:
        if len(text) >= 120:
            return True
        return bool(re.search(r"[.!?。！？]\s", text) or re.search(r"[.!?。！？]$", text))

    @staticmethod
    def _extract_synopsis(content: str) -> str:
        if not content:
            return ""
        # Collect paragraph-like blocks
        blocks = re.findall(
            r"<(?:p|div|li|h[1-6])\b[^>]*>(.*?)</(?:p|div|li|h[1-6])>",
            content,
            flags=re.IGNORECASE | re.DOTALL,
        )

        def _stop(line: str) -> bool:
            return bool(_SYN_STOP_RE.match(line) or ZmunjaliCrawler._is_meta_line(line))

        # Try explicit "Synopsis/Summary/Description:" marker first.
        for block in blocks:
            b_lines = _lines(block)
            for i, line in enumerate(b_lines):
                m = _SYN_START_RE.match(line)
                if not m:
                    continue
                collected_lines: list[str] = []
                rest = m.group(1).strip()
                if rest and not _stop(rest):
                    collected_lines.append(rest)
                stop_hit = False
                for nxt in b_lines[i + 1 :]:
                    if _stop(nxt):
                        stop_hit = True
                        break
                    collected_lines.append(nxt)
                if not stop_hit:
                    started = False
                    for b2 in blocks:
                        b2_lines = _lines(b2)
                        if not started:
                            if b2 == block:
                                started = True
                            continue
                        for ln in b2_lines:
                            if _stop(ln):
                                stop_hit = True
                                break
                            collected_lines.append(ln)
                        if stop_hit:
                            break
                if collected_lines:
                    return "\n\n".join(collected_lines).strip()[:4000]
                # Marker found but no content collected before stop; keep scanning.

        # Fallback: take the first substantial paragraph(s) that are not meta/TOC.
        collected: list[str] = []

        def _flush_or_reset() -> str | None:
            text = "\n\n".join(collected).strip()
            if text and ZmunjaliCrawler._looks_like_synopsis(text):
                return text[:4000]
            collected.clear()
            return None

        for block in blocks:
            b_lines = _lines(block)
            for line in b_lines:
                if ZmunjaliCrawler._is_meta_line(line):
                    if collected:
                        result = _flush_or_reset()
                        if result is not None:
                            return result
                    continue
                if _SYN_STOP_RE.match(line):
                    if collected:
                        result = _flush_or_reset()
                        if result is not None:
                            return result
                    continue
                # skip very short junk / navigation
                if len(line) < 20 and not collected:
                    continue
                # skip lines that look like TOC entries (chapter links text)
                if (
                    re.match(
                        r"^(?:chapter|act|level|part|episode|volume)\s+\S",
                        line,
                        re.IGNORECASE,
                    )
                    and len(line) < 80
                ):
                    if collected:
                        result = _flush_or_reset()
                        if result is not None:
                            return result
                    continue
                collected.append(line)
                if len("\n\n".join(collected)) > 1200:
                    return "\n\n".join(collected).strip()[:4000]
        return "\n\n".join(collected).strip()[:4000]

    def _extract_authors(self, content: str) -> list[str]:
        authors: list[str] = []
        for line in _lines(content):
            m = _AUTHOR_RE.match(line)
            if m:
                authors.extend(_clean_author(m.group(1)))
        # dedupe preserve order
        seen: set[str] = set()
        out: list[str] = []
        for a in authors:
            k = a.lower()
            if k in seen:
                continue
            seen.add(k)
            out.append(a)
        return out

    def _extract_translators(self, content: str) -> list[str]:
        translators: list[str] = []
        for line in _lines(content):
            m = _TRANSLATOR_RE.match(line)
            if not m:
                continue
            value = squash_html_text(m.group(1))
            # Skip "Translation : Roxism HQ" (site name) but keep if it's a person.
            # Site/project name is not a translator person; keep generic.
            if not value:
                continue
            # Avoid treating "Roxism HQ" as a person translator when it's the site.
            # But the guide says "translators if labeled..." - keep it, it's labeled.
            translators.extend(_split_csv(value))
        seen: set[str] = set()
        out: list[str] = []
        for t in translators:
            k = t.lower()
            if k in seen:
                continue
            seen.add(k)
            out.append(t)
        return out

    def _extract_alt_titles(self, content: str, main_title: str) -> list[str]:
        alts: list[str] = []
        main_norm = _alt_key(main_title)
        for line in _lines(content):
            m = _ALT_RE.match(line)
            if m:
                alts.extend(_split_csv(m.group(1)))
                continue
            m = _TITLE_RE.match(line)
            if m:
                val = squash_html_text(m.group(1))
                if val and _alt_key(val) != main_norm:
                    alts.append(val)
        # Also collect early non-Latin title-like lines (common on this site).
        for line in _lines(content)[:12]:
            if _META_LINE_RE.match(line) or _SYN_START_RE.match(line):
                continue
            if _SYN_STOP_RE.match(line):
                break
            # CJK or Cyrillic etc. line that looks like a title (short)
            if len(line) <= 120 and not line.endswith(".") and not line.endswith("。"):
                has_non_latin = any(
                    (
                        "\u4e00" <= ch <= "\u9fff"
                        or "\u3040" <= ch <= "\u30ff"
                        or "\uac00" <= ch <= "\ud7af"
                    )
                    for ch in line
                )
                if has_non_latin and _alt_key(line) != main_norm:
                    alts.append(line)
        seen: set[str] = set()
        out: list[str] = []
        for a in alts:
            a = squash_html_text(a)
            if not a:
                continue
            k = _alt_key(a)
            if not k or k == main_norm or k in seen:
                continue
            seen.add(k)
            out.append(a)
        return out

    @staticmethod
    def _extract_status(content: str) -> NovelStatus:
        for line in _lines(content):
            m = _STATUS_RE.match(line)
            if not m:
                continue
            val = m.group(1).strip().lower()
            if not val:
                continue
            if any(
                k in val
                for k in (
                    "completed",
                    "complete",
                    "finished",
                    "ended",
                )
            ):
                return NovelStatus.completed
            if any(
                k in val
                for k in (
                    "ongoing",
                    "on-going",
                    "active",
                    "updating",
                )
            ):
                return NovelStatus.ongoing
            if any(
                k in val
                for k in (
                    "hiatus",
                    "on hold",
                    "on-hold",
                    "paused",
                )
            ):
                return NovelStatus.hiatus
            if any(
                k in val
                for k in (
                    "dropped",
                    "discontinued",
                    "cancelled",
                    "canceled",
                    "abandoned",
                    "will not be continued",
                )
            ):
                # No NovelStatus.dropped value; unknown is safer than a lie.
                return NovelStatus.unknown
        # Content-level explicit stop signal near the top/meta area.
        head = squash_html_text(re.sub(r"<[^>]+>", " ", content or ""))[:800].lower()
        if "will not be continued" in head or "has been discontinued" in head:
            return NovelStatus.unknown
        return NovelStatus.unknown

    @staticmethod
    def _natural_key(text: str) -> list[object]:
        parts = re.split(r"(\d+(?:\.\d+)?)", (text or "").lower())
        key: list[object] = []
        for part in parts:
            if not part:
                continue
            if re.fullmatch(r"\d+(?:\.\d+)?", part):
                try:
                    key.append(float(part))
                except ValueError:
                    key.append(part)
            else:
                key.append(part)
        return key

    def _chapter_title_from_link(self, label: str, url: str) -> str:
        label = squash_html_text(label)
        if label:
            return label
        slug = _slug_from_url(url)
        slug = re.sub(r"[-_]+", " ", slug).strip()
        return slug.title() if slug else ""

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        index_page = self._resolve_index_page()
        content = str(index_page.get("content") or "")
        novel_slug = str(index_page.get("slug") or "")

        title = _title_of(index_page) or novel_slug.replace("-", " ").title()
        novel.title = title
        novel.language = self.language

        authors = self._extract_authors(content)
        if authors:
            novel.author = ", ".join(authors)

        cover = None
        featured = index_page.get("featured_image")
        if isinstance(featured, str) and featured:
            cover = _img_url(featured)
        if not cover:
            cover = self._extract_cover(content)
        novel.cover_url = cover or ""

        novel.synopsis = self._extract_synopsis(content)
        novel.alternative_titles = self._extract_alt_titles(content, title)

        translators = self._extract_translators(content)
        if translators:
            filtered = [t for t in translators if _norm(t) not in {"roxism hq", "roxism"}]
            if filtered:
                novel.translators = filtered

        status = self._extract_status(content)
        novel.status = status.value if isinstance(status, NovelStatus) else "Unknown"

        chapter_links = self._chapter_links_from_index(index_page)
        seen_urls: set[str] = set()
        skipped_locked = 0
        skipped_unresolved = 0
        skipped_offsite = 0
        chapters: list[dict[str, Any]] = []

        def _add(url: str, label: str, body: str | None = None) -> None:
            key = urlparse(url).path.rstrip("/").lower()
            if not key or key in seen_urls:
                return
            seen_urls.add(key)
            chapters.append({"url": url, "title": squash_html_text(label), "body": body})

        if len(chapter_links) >= _MIN_CHAPTERS:
            for url, label in chapter_links:
                if not self._is_on_site(url):
                    skipped_offsite += 1
                    logger.warning("Skipping off-site chapter %r -> %s", label, url)
                    continue
                slug = _slug_from_url(url)
                if not slug:
                    skipped_unresolved += 1
                    logger.warning("Skipping chapter with empty slug: %s", url)
                    continue

                # Page chapters are usually in the pages cache already.
                if not _is_date_post_url(url):
                    # Derive parent slug from URL path for collision safety.
                    url_parts = [x for x in unquote(urlparse(url).path).strip("/").split("/") if x]
                    parent_hint = url_parts[0] if len(url_parts) >= 2 else novel_slug
                    page = self._fetch_page_by_slug(slug, parent_slug=parent_hint)
                    if page is None:
                        # Fallback: some index links use page-style URLs for posts.
                        post = self._fetch_post_by_slug(slug)
                        if (
                            post is not None
                            and not _is_password(post)
                            and _is_real_chapter_page(post)
                        ):
                            logger.warning(
                                "Resolved page-style link as post: %r (%s)",
                                label,
                                url,
                            )
                            _add(
                                str(post.get("URL") or url),
                                _title_of(post) or label,
                                str(post.get("content") or ""),
                            )
                            continue
                        if post is not None and _is_password(post):
                            skipped_locked += 1
                            logger.warning(
                                "Skipping locked/password-protected chapter %r (%s)",
                                _title_of(post) or label,
                                url,
                            )
                            continue
                        skipped_unresolved += 1
                        logger.warning(
                            "Skipping unresolved page chapter %r (slug=%s, url=%s)",
                            label,
                            slug,
                            url,
                        )
                        continue
                    if _is_password(page):
                        skipped_locked += 1
                        logger.warning(
                            "Skipping locked/password-protected page chapter %r (%s)",
                            _title_of(page) or label,
                            url,
                        )
                        continue
                    if not _is_real_chapter_page(page):
                        logger.warning(
                            "Skipping non-chapter/stub page %r (%s, %d words)",
                            _title_of(page) or label,
                            url,
                            _word_count(str(page.get("content") or "")),
                        )
                        skipped_unresolved += 1
                        continue
                    _add(
                        str(page.get("URL") or url),
                        _title_of(page) or label,
                        str(page.get("content") or ""),
                    )
                else:
                    # Date-based post link: trust the curated index link; body is
                    # fetched on demand. This avoids bulk post fetches during read.
                    _add(url, label, None)
        else:
            children = self._real_child_chapters(index_page)
            children.sort(
                key=lambda p: (
                    self._natural_key(str(p.get("slug") or "")),
                    self._natural_key(str(p.get("title") or "")),
                )
            )
            for page in children:
                if _is_password(page):
                    skipped_locked += 1
                    logger.warning(
                        "Skipping locked/password-protected child page %r (%s)",
                        _title_of(page),
                        page.get("URL"),
                    )
                    continue
                if not _is_real_chapter_page(page):
                    logger.warning(
                        "Skipping non-chapter/stub child page %r (%s)",
                        _title_of(page),
                        page.get("URL"),
                    )
                    continue
                _add(
                    str(page.get("URL") or ""),
                    _title_of(page),
                    str(page.get("content") or ""),
                )

        if skipped_locked:
            logger.warning("Skipped %d locked/password-protected chapters", skipped_locked)
        if skipped_offsite:
            logger.warning("Skipped %d off-site chapter links", skipped_offsite)
        if skipped_unresolved:
            logger.warning("Skipped %d unresolved/missing chapters", skipped_unresolved)

        # Merge in any real child pages not already claimed by index links.
        # This recovers on-site chapters whose index link pointed off-site.
        if chapters and not any(_is_date_post_url(str(c.get("url") or "")) for c in chapters):
            extra = 0
            for page in self._real_child_chapters(index_page):
                purl = str(page.get("URL") or "")
                key = urlparse(purl).path.rstrip("/").lower()
                if key in seen_urls:
                    continue
                if _is_password(page):
                    continue
                _add(purl, _title_of(page), str(page.get("content") or ""))
                extra += 1
            if extra:
                chapters.sort(
                    key=lambda c: (
                        self._natural_key(_slug_from_url(str(c.get("url") or ""))),
                        self._natural_key(str(c.get("title") or "")),
                    )
                )
                logger.info("Added %d unclaimed child page chapters (index had gaps)", extra)

        if not chapters:
            raise LNException(f"No readable chapters found for {novel.url!r}")

        vol_id = 1
        novel.volumes = [Volume(id=vol_id, title="Chapters")]
        for i, item in enumerate(chapters, 1):
            chap_url = str(item["url"])
            novel.chapters.append(
                Chapter(
                    id=i,
                    title=str(item.get("title") or f"Chapter {i}"),
                    url=chap_url,
                    volume=vol_id,
                )
            )
            body = item.get("body")
            if isinstance(body, str) and body:
                self._chapter_bodies[chap_url] = body

        logger.info(
            "Loaded %d chapters for %s (locked=%d, offsite=%d, unresolved=%d)",
            len(novel.chapters),
            novel.url,
            skipped_locked,
            skipped_offsite,
            skipped_unresolved,
        )

    def _clean_content(self, html: str) -> str:
        if not html:
            return ""
        soup = _make_soup(html)

        # Remove obvious junk.
        for tag in soup.select(
            "script, style, noscript, iframe, form, svg, .sharedaddy, .wpcnt, "
            ".wp-block-buttons, .wp-block-post-navigation-link, .jp-relatedposts, "
            ".post-navigation, nav"
        ):
            tag.decompose()

        # Remove promo images/links (patreon/ko-fi/donation).
        for a in soup.find_all("a", href=True):
            href = str(a.get("href") or "")
            if _PROMO_URL_RE.search(href):
                # If the link wraps an image or is a small promo block, remove it.
                parent = a.parent
                a.decompose()
                if parent and parent.name in {"p", "div", "figure"}:
                    text = parent.get_text(" ", strip=True)
                    if not text or len(text) < 120:
                        parent.decompose()
        for img in soup.find_all("img"):
            src = str(img.get("src") or img.get("data-orig-file") or "")
            if _PROMO_URL_RE.search(src) or _BAD_COVER_RE.search(src):
                parent = img.parent
                img.decompose()
                if parent and parent.name in {"p", "div", "figure", "a"}:
                    text = parent.get_text(" ", strip=True)
                    if not text:
                        parent.decompose()

        # Remove nav paragraphs (Prev/Next/ToC).
        for tag in list(soup.find_all(["p", "div", "h1", "h2", "h3", "h4", "h5", "h6"])):
            text = " ".join(tag.get_text(" ", strip=True).split())
            if not text:
                continue
            low = text.lower()
            # Pure nav blocks like "<<PREV — ToC —- NEXT>>"
            if re.fullmatch(
                r"[\s<>\-\u2013\u2014|«»~]*"
                r"(?:(?:prev(?:ious)?(?:\s+chapter|\s+part)?|next(?:\s+chapter|\s+part)?|toc|table\s+of\s+contents|back|index)\b[\s<>\-\u2013\u2014|«»~]*)+",
                low,
            ):
                tag.decompose()
                continue
            # A paragraph that is just a few nav links.
            links = tag.find_all("a")
            if links and len(links) <= 4:
                link_text = " ".join(a.get_text(" ", strip=True) for a in links)
                remainder = text
                for a in links:
                    remainder = remainder.replace(a.get_text(" ", strip=True), " ")
                remainder = " ".join(remainder.split())
                remainder_clean = re.sub(r"[\s<>\-\u2013\u2014|«»~:]+", "", remainder).strip()
                if not remainder_clean and any(
                    k in link_text.lower()
                    for k in (
                        "prev",
                        "next",
                        "toc",
                        "table of contents",
                        "back",
                        "index",
                    )
                ):
                    tag.decompose()
                    continue

        # Remove leading translator/editor/credit lines and promo headers.
        body = soup.body or soup
        # Walk top-level-ish children in order for leading meta removal.
        removed_leading = 0
        for child in list(body.children):
            if getattr(child, "name", None) is None:
                continue
            if removed_leading > 25:
                break
            text = " ".join(child.get_text(" ", strip=True).split())
            if not text:
                # keep empty tags for now; cleaner will handle
                continue
            low = text.lower()
            # Credit/meta lines at top.
            if _CREDIT_RE.match(text):
                child.decompose()
                removed_leading += 1
                continue
            # Recruitment / promo callouts near top.
            if (
                removed_leading < 10
                and re.search(
                    r"\b(recruit(?:ing|ment)|patreon|ko-?fi|donat(?:e|ion)|buy\s*me\s*a\s*coffee)\b",
                    low,
                )
                and len(text) < 300
            ):
                child.decompose()
                removed_leading += 1
                continue
            # "CLICK THE LINK BELOW..." style promo.
            if (
                removed_leading < 10
                and re.match(
                    r"^(?:click\s+the\s+link\s+below|this\s*!!+|read\s+on\s+|support\s+)",
                    low,
                )
                and len(text) < 200
            ):
                child.decompose()
                removed_leading += 1
                continue
            # Stop after we hit real content.
            if len(text) > 40:
                break
            removed_leading += 1

        # Remove trailing promo/nav blocks.
        for tag in list(body.find_all(["p", "div"], recursive=False))[::-1]:
            text = " ".join(tag.get_text(" ", strip=True).split())
            if not text:
                continue
            low = text.lower()
            if _PROMO_URL_RE.search(str(tag)) and (len(text) < 300 or tag.find("img")):
                tag.decompose()
                continue
            if (
                re.search(
                    r"\b(become\s+my\s+patron|advance\s+chapter|read\s+the\s+advance)\b",
                    low,
                )
                and len(text) < 400
            ):
                tag.decompose()
                continue
            # once we hit substantial non-promo text, stop
            if len(text) > 60:
                break

        # Final pass: remove empty paragraphs.
        for tag in list(soup.find_all(["p", "div"])):
            if tag.find(["img", "figure", "iframe", "video"]):
                continue
            text = tag.get_text(" ", strip=True)
            if not text or text == "\xa0":
                tag.decompose()

        return self.cleaner.extract_contents(soup.body or soup) or ""

    def download_chapter(self, chapter: Chapter) -> None:
        url = str(chapter.url)
        html = self._chapter_bodies.get(url)

        if not html:
            slug = _slug_from_url(url)
            item: dict[str, Any] | None = None
            try:
                if _is_date_post_url(url):
                    item = self._fetch_post_by_slug(slug)
                else:
                    url_parts = [x for x in unquote(urlparse(url).path).strip("/").split("/") if x]
                    parent_hint = url_parts[0] if len(url_parts) >= 2 else ""
                    item = self._fetch_page_by_slug(slug, parent_slug=parent_hint)
                    if item is None:
                        # Some index links use page-style URLs for actual posts.
                        item = self._fetch_post_by_slug(slug)
            except LNException:
                raise
            except Exception as exc:
                if "403" in str(exc) or "forbidden" in str(exc).lower():
                    raise LNException(f"Password-protected chapter: {url}") from exc
                raise
            if item is None:
                raise LNException(f"Chapter not found: {url}")
            if _is_password(item):
                raise LNException(f"Password-protected chapter: {url}")
            html = str(item.get("content") or "")
            if _word_count(html) < _MIN_WORDS:
                raise LNException(f"Chapter has no readable body (stub/empty): {url}")
            self._chapter_bodies[url] = html

        body = self._clean_content(html)
        if not body or len(re.sub(r"<[^>]+>", " ", body).split()) < 20:
            raise LNException(f"Empty chapter body after cleaning: {url}")
        chapter.body = body
