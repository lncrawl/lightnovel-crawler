"""Puttty Translations (putttytranslations.wordpress.com) — a WordPress.com blog
of human fan translations (English) of Chinese/Korean web and light novels, read
through the public WordPress.com REST API
(``public-api.wordpress.com/rest/v1.1/sites/<host>/``).

Novels are WordPress post categories and chapters their posts, oldest first.
Index pages (WordPress pages) provide synopsis/cover/volume structure. A few
chapters are misfiled under junk categories (e.g. "Random") instead of the
novel's own category; they are recovered by TOC link match or title prefix.
Index/meta posts, announcements and off-site stubs are skipped. Password-gated
chapters are detected at download time (API ``password`` / ``post-password-form``)
and skipped. The site has no search API, so the catalog is built once from the
categories/posts/pages APIs and cached in memory.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, unquote, urljoin, urlparse

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
    Volume,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import html_to_lines

logger = logging.getLogger(__name__)

_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def squash_html_text(text: Any) -> str:
    return " ".join(unescape(str(text or "")).split())


def wp_photon_url(url: str) -> str:
    clean = unescape(url or "").split("?")[0]
    match = _WP_UPLOADS_RE.match(clean)
    if match is None:
        return url
    return f"https://i0.wp.com/{match.group(1)}/wp-content/uploads/{match.group(2)}?ssl=1"


_HOST = "putttytranslations.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_SCAN_FIELDS = "ID,title,URL,slug,date,categories,type,content,password"
_PAGE_FIELDS = "ID,title,URL,slug,content,parent,type"
_CAT_FIELDS = "ID,name,slug,post_count,description"
_MAX_PAGES = 10
_MIN_CATALOG = 3
# A real chapter here is hundreds of words; announcements/stubs are tiny.
_MIN_WORDS = 200

_NON_NOVEL_CAT_RE = re.compile(
    r"^(?:uncategorized|random|teaser|unedited|announcements?|martial-world)$",
    re.IGNORECASE,
)

# Chapter-like marker in a post title.
_CHAPTER_MARK_RE = re.compile(
    r"\b(?:chapter|ch\.?\s*\d|prologue|epilogue|interlude|afterword|finale"
    r"|part\s+\d|side\s+story|extra\b)\b",
    re.IGNORECASE,
)

# Split a title into (novel prefix, chapter label) at the chapter marker.
_PREFIX_SPLIT_RE = re.compile(
    r"\s*[\u2013\u2014\-:]\s*"
    r"(?=(?:volume\s+\d+\s+)?(?:chapter|ch\.?\s*\d|prologue|epilogue|interlude"
    r"|afterword|finale|part\s+\d|side\s+story|extra\b))",
    re.IGNORECASE,
)

_VOLUME_LABEL_RE = re.compile(
    r"^(?:volume|book|arc|season|part)\s+\S+",
    re.IGNORECASE,
)

# Trailing editorial/status markers in chapter titles (not story content).
_EDITORIAL_MARKER_RE = re.compile(
    r"(?:\s*[\(\[]\s*"
    r"(?:un\s*-?\s*edited|recruitment\s*(?:call|notice)?|recruiting)"
    r"\s*[\)\]])+\s*$",
    re.IGNORECASE,
)

_BAD_COVER_RE = re.compile(
    r"logo|icon|avatar|gravatar|blavatar|placeholder|site-icon|cropped-|"
    r"kofi|ko-fi|buymeacoffee|buy-me-a-coffee|paypalobjects|donat(?:e|ion)|"
    r"support-button|become-a-patron",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(r"-(\d{2,4})x(\d{2,4})(\.[a-z0-9]+)$", re.IGNORECASE)

_SYN_STOP_RE = re.compile(
    r"^(?:chapters?\b|table\s+of\s+contents|toc\b|contents\b|index\b|"
    r"volume\s+\d+\s*[:：\-–—]|book\s+\d+\s*[:：\-–—]|"
    r"links?\b|raws?\b|translation\b|release\s+schedule\b|notes?\b|"
    r"join\s+my\s+discord|discord\b|ko-?fi\b|patreon\b|buy\s+me\s+a\s+coffee\b|"
    r"support\s+me\b|warning\b|rating\b|tags?\b|genre\b|author\b|status\b|"
    r"original\s+title\b|novelupdates\b|nu\s+link\b|glossary\b)\s*[:：]?",
    re.IGNORECASE,
)
_META_LINE_RE = re.compile(
    r"^(?:raws?\s*[:：]?|author\s*[:：]|translator\s*[:：]|translated\s+by\s*[:：]|"
    r"status\s*[:：]|genre\s*[:：]|tags?\s*[:：]|rating\s*[:：]|chapters?\s*[:：]|"
    r"name\s*[:：]|title\s*[:：]|original\s+title\s*[:：]|alternative\s+names?\s*[:：]|"
    r"associated\s+names?\s*[:：]|source\s*[:：]|description\s+from\b|"
    r"novelupdates\s*[:：]?|nu\s*[:：]?|nu\s+link\s*[:：]?|"
    r"original\s+chinese\s+web\s*novel\b|original\s+web\s*novel\b|"
    r"glossary\s*[:：]?|summary\s+by\b)",
    re.IGNORECASE,
)
_TOC_STOP_LINE_RE = re.compile(
    r"^(?:table\s+of\s+contents|toc|chapter\s+list|index)\s*[:：]?$",
    re.IGNORECASE,
)
_NAV_TEXT_RE = re.compile(
    r"^(?:previous\s+chapter|next\s+chapter|toc|content\s+page|index|"
    r"table\s+of\s+contents|chapter\s+list)$",
    re.IGNORECASE,
)


def _norm(text: str) -> str:
    text = squash_html_text(text).casefold()
    text = text.replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")
    text = re.sub(r"[‐‑‒–—―\-]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _url_path_slug(url: str) -> str:
    return unquote(urlparse(url or "").path).rstrip("/").rsplit("/", 1)[-1]


def _normalize_post_url(url: str, home: str) -> str:
    """Normalize a same-host post URL for dedupe (case-insensitive path)."""
    p = urlparse(url or "")
    path = unquote(p.path or "/")
    if not path.endswith("/"):
        path += "/"
    # Normalize the path case for dedupe key but keep canonical form lowercased.
    host = (p.hostname or urlparse(home).hostname or _HOST).lower()
    return f"https://{host}{path}".casefold()


def _canonical_url(url: str, home: str) -> str:
    """Return an absolute, normalized same-host URL."""
    p = urlparse(url or "")
    path = unquote(p.path or "/")
    if not path.endswith("/"):
        path += "/"
    host = (p.hostname or urlparse(home).hostname or _HOST).lower()
    return f"https://{host}{path}"


def _word_count(html: str) -> int:
    return len(re.sub(r"<[^>]+>", " ", unescape(html or "")).split())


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


def _has_chapter_marker(title: str) -> bool:
    return bool(_CHAPTER_MARK_RE.search(title or ""))


def _title_prefix(title: str) -> str:
    """Novel-name prefix before the chapter marker (normalized for matching)."""
    t = squash_html_text(title)
    m = _PREFIX_SPLIT_RE.search(t)
    if m:
        t = t[: m.start()]
    else:
        m2 = _CHAPTER_MARK_RE.search(t)
        if m2:
            before = t[: m2.start()]
            sep = re.search(r"[\u2013\u2014\-:]\s*$", before)
            t = before[: sep.start()] if sep else before
    t = re.sub(r"[\s\u2013\u2014\-:]+$", "", t).strip()
    return _norm(t)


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
    return raw


def _strip_editorial_markers(title: str) -> str:
    """Remove trailing editorial/status markers, preserving story title parts."""
    text = (title or "").strip()
    if not text:
        return ""
    cleaned = _EDITORIAL_MARKER_RE.sub("", text).strip()
    return cleaned or text


def _is_index_like_title(title: str) -> bool:
    t = squash_html_text(title)
    if not t:
        return True
    if re.search(
        r"\b(?:table\s+of\s+contents|toc\b|glossary|index\s+page)\b",
        t,
        re.IGNORECASE,
    ):
        return True
    # No chapter marker usually means index/about/meta post.
    return not _has_chapter_marker(t)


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


def _is_nav_text(text: str) -> bool:
    """True for a short navigation-only line (prev/next/toc/content)."""
    raw = squash_html_text(text)
    if not raw or len(raw) > 120:
        return False
    # Strip common separators and nav words, see if anything remains.
    stripped = re.sub(r"[\s|«»<>·•\-\u2013\u2014]+", " ", raw, flags=re.IGNORECASE).strip()
    stripped = re.sub(
        r"\b(?:previous|next|chapter|chapters|toc|content\s+page|index|"
        r"table\s+of\s+contents|home|back)\b",
        " ",
        stripped,
        flags=re.IGNORECASE,
    )
    stripped = re.sub(r"[\s|«»<>·•\-\u2013\u2014]+", " ", stripped).strip()
    return not stripped


class PutttyTranslationsCrawler(CrawlerTemplate):
    base_url = ["https://putttytranslations.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._categories_cache: list[dict[str, Any]] | None = None
        self._pages_cache: list[dict[str, Any]] | None = None
        self._all_posts_cache: list[dict[str, Any]] | None = None
        self._known_post_slugs: set[str] | None = None
        self._bodies: dict[str, str] = {}

    # -- API ------------------------------------------------------------- #

    def _get_json_api(self, path: str) -> Any:
        return self.scraper.get_json(_API + path)

    def _fetch_categories(self) -> list[dict[str, Any]]:
        if self._categories_cache is None:
            data = self._get_json_api(f"/categories/?number=100&fields={_CAT_FIELDS}")
            cats = data.get("categories") if isinstance(data, dict) else None
            self._categories_cache = [c for c in (cats or []) if isinstance(c, dict)]
        return self._categories_cache

    def _fetch_pages(self) -> list[dict[str, Any]]:
        if self._pages_cache is not None:
            return self._pages_cache
        pages: list[dict[str, Any]] = []
        for offset in range(0, _MAX_PAGES * 100, 100):
            data = self._get_json_api(
                f"/posts/?type=page&number=100&offset={offset}&order=ASC&fields={_PAGE_FIELDS}"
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
        return self._pages_cache

    def _fetch_all_posts(self) -> list[dict[str, Any]]:
        if self._all_posts_cache is not None:
            return self._all_posts_cache
        posts: list[dict[str, Any]] = []
        seen_ids: set[Any] = set()
        for page_no in range(1, _MAX_PAGES + 1):
            data = self._get_json_api(
                f"/posts/?number=100&page={page_no}&order=ASC&fields={_SCAN_FIELDS}"
            )
            batch = data.get("posts") if isinstance(data, dict) else None
            if not batch:
                if page_no == 1:
                    raise LNException(f"No posts returned by {self.scraper.origin}")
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

    def _known_post_slugs_set(self) -> set[str]:
        if self._known_post_slugs is not None:
            return self._known_post_slugs
        self._known_post_slugs = {
            str(p.get("slug") or "").lower() for p in self._fetch_all_posts() if p.get("slug")
        }
        self._known_post_slugs.discard("")
        return self._known_post_slugs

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
    def _is_real_chapter(post: dict[str, Any]) -> bool:
        if _is_password(post):
            return False
        title = _title_of(post)
        if _is_index_like_title(title):
            return False
        if _word_count(str(post.get("content") or "")) < _MIN_WORDS:
            return False
        return _has_chapter_marker(title)

    def _novel_category_slugs(self) -> set[str]:
        return {
            str(c.get("slug") or "").lower()
            for c in self._fetch_categories()
            if self._is_novel_category(c)
        }

    def _category_by_slug(self, slug: str) -> dict[str, Any] | None:
        want = slug.lower()
        for cat in self._fetch_categories():
            if str(cat.get("slug") or "").lower() == want:
                return cat
        return None

    def _page_for_category(
        self, cat: dict[str, Any], pages: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        """Find the index page matching a novel category (by title/slug)."""
        cat_slug = str(cat.get("slug") or "").strip().lower()
        cat_name = _norm(str(cat.get("name") or ""))

        best: dict[str, Any] | None = None
        best_score = -1
        for page in pages:
            page_slug = str(page.get("slug") or "").strip().lower()
            page_title = _norm(str(page.get("title") or ""))
            if not page_slug or not page_title:
                continue
            score = -1
            if page_slug == cat_slug:
                score = 4
            elif page_title == cat_name:
                score = 3
            elif cat_name and (cat_name in page_title or page_title in cat_name):
                # Avoid loose matches on very short names.
                shorter = min(len(cat_name), len(page_title))
                if shorter >= 4:
                    score = 2
            if score > best_score:
                best_score = score
                best = page

        if best_score >= 2:
            return best
        return None

    def _toc_slug_map(self, page: dict[str, Any] | None) -> dict[str, str | None]:
        """Map post slug -> volume label from an index page TOC."""
        if not page:
            return {}
        content = str(page.get("content") or "")
        if not content:
            return {}
        soup = self.scraper.make_soup(content)
        known = self._known_post_slugs_set()
        out: dict[str, str | None] = {}
        current_volume: str | None = None

        for el in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li"]):
            a_tags = el.find_all("a", href=True)
            text = squash_html_text(el.get_text(" ", strip=True))

            # A volume label is a heading or plain-text line matching a volume
            # pattern. Skip elements that contain chapter post links or nav anchors.
            if text and len(text) <= 100:
                has_chapter_link = False
                for a in a_tags:
                    href = str(a.get("href") or "").strip()
                    slug = self._resolve_link_slug(href)
                    if slug and slug in known:
                        has_chapter_link = True
                        break
                is_heading = el.name in {"h1", "h2", "h3", "h4", "h5", "h6"}
                if (
                    (is_heading or not a_tags)
                    and not has_chapter_link
                    and _VOLUME_LABEL_RE.match(text)
                ):
                    cleaned = re.sub(
                        r"\s*[:：]\s*(?:chapter|ch\.?).*$",
                        "",
                        text,
                        flags=re.IGNORECASE,
                    ).strip()
                    cleaned = re.sub(
                        r"\s*[\-–—]\s*(?:chapter|ch\.?).*$",
                        "",
                        cleaned,
                        flags=re.IGNORECASE,
                    ).strip()
                    current_volume = cleaned or text
                    continue

            for a in a_tags:
                href = str(a.get("href") or "").strip()
                slug = self._resolve_link_slug(href)
                if not slug or slug not in known:
                    continue
                if slug not in out:
                    out[slug] = current_volume
        return out

    def _resolve_link_slug(self, href: str) -> str | None:
        """Resolve an href (possibly relative) to a same-host post slug."""
        if not href:
            return None
        href = href.strip()
        if href.startswith("#"):
            return None
        # Resolve relative URLs.
        try:
            abs_url = urljoin(self.scraper.origin, href)
            p = urlparse(abs_url)
        except ValueError:
            return None
        host = (p.hostname or "").lower()
        if host not in {_HOST, "www." + _HOST}:
            return None
        path = unquote(p.path or "/")
        # Skip obvious non-post paths.
        if not path or path == "/":
            return None
        if re.match(
            r"^/(?:category|tag|feed|wp-content|wp-admin|wp-json)(?:/|$)",
            path,
            re.IGNORECASE,
        ):
            return None
        slug = path.rstrip("/").rsplit("/", 1)[-1]
        if not slug:
            return None
        # Skip page-like slugs that are obviously not posts (anchors handled above).
        return slug.lower()

    def _posts_for_category(
        self,
        cat_slug: str,
        posts: list[dict[str, Any]],
        *,
        toc_slug_map: dict[str, str | None] | None = None,
    ) -> list[dict[str, Any]]:
        """Posts belonging to this novel: direct members + orphan junk-category posts
        whose slug is linked from the novel TOC or whose title prefix matches."""
        want = cat_slug.lower()
        novel_cats = self._novel_category_slugs()
        direct: list[dict[str, Any]] = []
        for post in posts:
            slugs = _cat_slugs(post)
            if want in slugs:
                direct.append(post)

        direct_slugs = {str(p.get("slug") or "").lower() for p in direct if p.get("slug")}
        toc_map = toc_slug_map or {}

        # Dominant normalized title prefix from direct chapter posts.
        prefixes: dict[str, int] = {}
        for post in direct:
            title = _title_of(post)
            if not _has_chapter_marker(title):
                continue
            pfx = _title_prefix(title)
            if pfx:
                prefixes[pfx] = prefixes.get(pfx, 0) + 1
        best_prefix = max(prefixes, key=lambda k: (prefixes[k], len(k))) if prefixes else ""

        matched: list[dict[str, Any]] = list(direct)
        for post in posts:
            post_slug = str(post.get("slug") or "").lower()
            if not post_slug or post_slug in direct_slugs:
                continue
            post_slugs = set(_cat_slugs(post))
            # Only adopt posts not claimed by any real novel category.
            if post_slugs & novel_cats:
                continue

            # Match by TOC link (strongest signal).
            if post_slug in toc_map:
                matched.append(post)
                direct_slugs.add(post_slug)
                continue

            # Match by title prefix.
            title = _title_of(post)
            if not _has_chapter_marker(title) or not best_prefix:
                continue
            pfx = _title_prefix(title)
            if not pfx:
                continue
            if pfx == best_prefix or best_prefix.startswith(pfx) or pfx.startswith(best_prefix):
                shorter = min(len(best_prefix), len(pfx))
                if shorter >= 4:
                    matched.append(post)
                    direct_slugs.add(post_slug)

        return matched

    def _chapter_posts_for_category(
        self,
        cat_slug: str,
        posts: list[dict[str, Any]],
        *,
        toc_slug_map: dict[str, str | None] | None = None,
    ) -> list[dict[str, Any]]:
        out = [
            p
            for p in self._posts_for_category(cat_slug, posts, toc_slug_map=toc_slug_map)
            if self._is_real_chapter(p)
        ]
        out.sort(key=lambda p: (str(p.get("date") or ""), int(p.get("ID") or 0)))
        return out

    # -- metadata -------------------------------------------------------- #

    def _extract_synopsis(self, page: dict[str, Any]) -> str:
        content = str(page.get("content") or "")
        if not content:
            return ""
        soup = self.scraper.make_soup(content)
        known = self._known_post_slugs_set()
        blocks: list[tuple[str, str]] = []
        for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li"]):
            text = squash_html_text(el.get_text(" ", strip=True))
            if not text:
                continue
            a_tags = el.find_all("a", href=True)
            has_chapter_link = False
            has_any_link = False
            for a in a_tags:
                href = str(a.get("href") or "").strip()
                has_any_link = True
                slug = self._resolve_link_slug(href)
                if slug and slug in known:
                    has_chapter_link = True
                    break
            if has_chapter_link:
                kind = "chapter_link"
            elif has_any_link:
                kind = "link"
            else:
                kind = str(el.name)
            blocks.append((kind, text))

        out: list[str] = []
        for kind, text in blocks:
            if kind == "chapter_link":
                if out:
                    break
                continue
            if _TOC_STOP_LINE_RE.match(text):
                if out:
                    break
                continue
            # Volume/section labels mark the TOC.
            if _VOLUME_LABEL_RE.match(text) and len(text) <= 80:
                if out:
                    break
                continue
            # Stop on chapter-like entries even if not linked to a known post.
            # Real TOC entries are short and mostly the chapter title.
            if (
                _CHAPTER_MARK_RE.search(text)
                and len(text) < 180
                and out
                and re.match(
                    r"^(?:volume\s+\d+\s+)?(?:chapter|ch\.?\s*\d|prologue|epilogue|interlude|afterword|finale|part\s+\d)\b",
                    text,
                    re.IGNORECASE,
                )
            ):
                break
            if _META_LINE_RE.match(text):
                continue
            if _SYN_STOP_RE.match(text):
                if out:
                    break
                continue
            # Skip standalone link-label lines (e.g. "Novel Updates", "Glossary").
            if (
                kind == "link"
                and len(text) <= 80
                and re.match(
                    r"^(?:novel\s*updates?|glossary|toc|table\s+of\s+contents|here|link)\b",
                    text,
                    re.IGNORECASE,
                )
            ):
                continue
            if len(text) < 2:
                continue
            out.append(text)
            if sum(len(x) for x in out) > 4000:
                break

        # Trim leading junk.
        while out and (
            not out[0] or _META_LINE_RE.match(out[0]) or re.fullmatch(r"[\W_]+", out[0])
        ):
            out.pop(0)

        result = "\n\n".join(out).strip()[:4000]
        return result

    def _extract_cover(self, page: dict[str, Any]) -> str | None:
        content = str(page.get("content") or "")
        if not content:
            return None
        soup = self.scraper.make_soup(content)
        for img in soup.find_all("img"):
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

    def _extract_status(self, page: dict[str, Any]) -> NovelStatus | None:
        content = str(page.get("content") or "")
        if not content:
            return None
        for line in html_to_lines(content):
            m = re.match(r"^Status\s*[:：]\s*(.+)$", line, re.IGNORECASE)
            if not m:
                continue
            value = squash_html_text(m.group(1)).casefold()
            if not value:
                continue
            if re.search(r"\b(?:dropped|cancelled|canceled|abandoned)\b", value):
                return NovelStatus.cancelled
            if re.search(r"\b(?:hiatus|on\s+hold)\b", value):
                return NovelStatus.hiatus
            if re.search(r"\b(?:completed?|finished)\b", value):
                return NovelStatus.completed
            if re.search(r"\b(?:ongoing|active|wip|work\s+in\s+progress)\b", value):
                return NovelStatus.ongoing
        return None

    def _extract_translator(self, page: dict[str, Any]) -> str | None:
        content = str(page.get("content") or "")
        if not content:
            return None
        for line in html_to_lines(content):
            m = re.match(r"^Translated\s+by\s*[:：]\s*(.+)$", line, re.IGNORECASE)
            if not m:
                continue
            value = squash_html_text(m.group(1))
            if value and value.casefold() not in {"n/a", "na", "none", "unknown", "-"}:
                return value
        return None

    # -- catalog --------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, Any]]:
        cats = self._fetch_categories()
        pages = self._fetch_pages()
        posts = self._fetch_all_posts()

        novels: list[dict[str, Any]] = []
        for cat in cats:
            if not self._is_novel_category(cat):
                continue
            cat_slug = str(cat.get("slug") or "").lower()
            page = self._page_for_category(cat, pages)
            toc_map = self._toc_slug_map(page)
            chapters = self._chapter_posts_for_category(cat_slug, posts, toc_slug_map=toc_map)
            if not chapters:
                continue

            title = squash_html_text(str((page or {}).get("title") or cat.get("name") or ""))
            if not title:
                continue

            status = self._extract_status(page) if page else None
            cover = self._extract_cover(page) if page else None

            novels.append(
                {
                    "title": title,
                    "slug": cat_slug,
                    "url": f"{self.scraper.origin}category/{cat_slug}/",
                    "chapters": len(chapters),
                    "status": status.value if status else None,
                    "cover": cover,
                }
            )

        novels.sort(key=lambda r: str(r["title"]).casefold())
        if len(novels) < _MIN_CATALOG:
            raise LNException(f"Only {len(novels)} novels on {self.scraper.origin}")
        return novels

    def _catalog(self, *, build: bool = False) -> list[dict[str, Any]]:
        if build or self._catalog_cache is None:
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

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in _norm(query).split() if t]
        if not terms:
            return []
        return [r for r in self._catalog_results() if all(t in _norm(r.title) for t in terms)][:50]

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
            return self._category_slug_for_post_slug(m.group(1).lower())

        # Fallback: a page slug or a bare category slug.
        slug = path.rsplit("/", 1)[-1].lower() if path else ""
        if slug:
            cat = self._category_by_slug(slug)
            if cat and self._is_novel_category(cat):
                return slug
            # Try matching a page slug to a category.
            for page in self._fetch_pages():
                if str(page.get("slug") or "").lower() != slug:
                    continue
                for cat in self._fetch_categories():
                    if not self._is_novel_category(cat):
                        continue
                    matched = self._page_for_category(cat, self._fetch_pages())
                    if matched and str(matched.get("slug") or "").lower() == slug:
                        return str(cat.get("slug") or "").lower()
                break
        raise LNException(f"No novel category in URL: {url}")

    def _category_slug_for_post_slug(self, post_slug: str) -> str:
        posts = self._fetch_all_posts()
        novel_cats = self._novel_category_slugs()
        want = post_slug.lower()

        target: dict[str, Any] | None = None
        for post in posts:
            if str(post.get("slug") or "").lower() == want:
                target = post
                break
        if target is None:
            # Fallback: fetch the post directly by slug.
            try:
                data = self._get_json_api(
                    f"/posts/slug:{quote(want, safe='')}?fields=ID,title,URL,slug,categories,type"
                )
            except LNException:
                data = None
            if isinstance(data, dict) and data.get("ID"):
                target = data

        if target is None:
            raise LNException(f"No post found for slug: {post_slug}")

        post_slugs = set(_cat_slugs(target))
        # Direct novel category.
        for s in post_slugs:
            if s in novel_cats:
                return s

        # Orphan (e.g. filed under Random): match by TOC link or title prefix.
        title = _title_of(target)
        prefix = _title_prefix(title) if _has_chapter_marker(title) else ""
        for cat in self._fetch_categories():
            if not self._is_novel_category(cat):
                continue
            cat_slug = str(cat.get("slug") or "").lower()
            page = self._page_for_category(cat, self._fetch_pages())
            toc_map = self._toc_slug_map(page)
            if want in toc_map:
                return cat_slug
            if prefix:
                # Compare against the category's dominant prefix.
                cat_posts = [
                    p
                    for p in posts
                    if cat_slug in set(_cat_slugs(p)) and _has_chapter_marker(_title_of(p))
                ]
                prefixes: dict[str, int] = {}
                for p in cat_posts:
                    pfx = _title_prefix(_title_of(p))
                    if pfx:
                        prefixes[pfx] = prefixes.get(pfx, 0) + 1
                best_prefix = max(prefixes, key=lambda k: (prefixes[k], len(k))) if prefixes else ""
                if best_prefix:
                    shorter = min(len(best_prefix), len(prefix))
                    if shorter >= 4 and (
                        prefix == best_prefix
                        or best_prefix.startswith(prefix)
                        or prefix.startswith(best_prefix)
                    ):
                        return cat_slug

        raise LNException(f"No novel category for post: {post_slug}")

    def read_novel(self, novel: Novel) -> None:
        cat_slug = self._resolve_category_slug(novel.url)
        cat = self._category_by_slug(cat_slug)
        if not cat or not self._is_novel_category(cat):
            raise LNException(f"No novel category for {novel.url}")

        pages = self._fetch_pages()
        page = self._page_for_category(cat, pages)
        posts = self._fetch_all_posts()
        toc_map = self._toc_slug_map(page)

        chapters = self._chapter_posts_for_category(cat_slug, posts, toc_slug_map=toc_map)
        if not chapters:
            raise LNException(f"No readable chapter posts for {novel.url}")

        title = squash_html_text(str((page or {}).get("title") or cat.get("name") or ""))
        if not title:
            raise LNException(f"No novel title for {novel.url}")
        novel.title = title

        if page:
            synopsis = self._extract_synopsis(page)
            if synopsis:
                novel.synopsis = synopsis
            cover = self._extract_cover(page)
            if cover:
                novel.cover_url = cover
            translator = self._extract_translator(page)
            if translator:
                novel.translators = [translator]
            status = self._extract_status(page)
            if status is not None:
                novel.status = status.value

        # Stabilize URL to the category URL.
        novel.url = f"{self.scraper.origin}category/{cat_slug}/"

        novel.volumes = []
        novel.chapters = []
        self._bodies = {}
        seen: set[str] = set()
        locked = 0

        # Build volumes in order of first appearance.
        vol_ids: dict[str, int] = {}
        volumes: list[Volume] = []

        def ensure_volume(label: str | None) -> int:
            key = label or "__default__"
            if key in vol_ids:
                return vol_ids[key]
            vid = len(volumes) + 1
            vol_ids[key] = vid
            if label:
                vol_title = label
            elif volumes:
                # A default group before named volumes (e.g. "Volume 1" content
                # before an explicit "Volume 2" heading).
                vol_title = "Volume 1"
            else:
                vol_title = novel.title
            volumes.append(novel.add_volume(id=vid, title=vol_title))
            return vid

        for post in chapters:
            url = str(post.get("URL") or "").strip()
            if not url:
                continue
            norm_url = _normalize_post_url(url, self.scraper.origin)
            if norm_url in seen:
                continue
            seen.add(norm_url)

            if _is_password(post):
                locked += 1
                logger.info("Skipped locked chapter: %s", url)
                continue

            slug = str(post.get("slug") or "").lower()
            vol_label = toc_map.get(slug)
            if slug not in toc_map:
                # Not in TOC: infer from title (e.g. "Book 4 Chapter 1...").
                m = re.match(
                    r"^(Volume\s+\d+|Book\s+\d+)\b",
                    _title_of(post),
                    re.IGNORECASE,
                )
                if m:
                    inferred = squash_html_text(m.group(1))
                    inferred_norm = _norm(inferred)
                    matched_label: str | None = None
                    for existing in vol_ids:
                        if existing == "__default__":
                            continue
                        if _norm(existing).startswith(inferred_norm):
                            matched_label = existing
                            break
                    vol_label = matched_label or inferred
            vid = ensure_volume(vol_label)

            ch_title = _strip_editorial_markers(_strip_prefix(_title_of(post), novel.title))
            content = str(post.get("content") or "").strip()
            canonical = _canonical_url(url, self.scraper.origin)
            self._bodies[canonical] = content
            # Also store by raw URL for safety.
            self._bodies[url] = content
            novel.add_chapter(url=canonical, title=ch_title, volume=vid)

        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)
        if not novel.chapters:
            raise LNException(f"No readable chapter posts for {novel.url}")

        # If the default volume precedes named volumes, give it a generic label.
        if len(volumes) > 1 and "__default__" in vol_ids:
            default_vid = vol_ids["__default__"]
            for v in volumes:
                if v.id == default_vid and v.title == novel.title:
                    v.title = "Volume 1"
                    break

        # A single unnamed/default volume is named after the novel.
        if len(volumes) == 1 and "__default__" in vol_ids:
            volumes[0].title = novel.title

    def _fetch_post_content(self, url: str) -> str:
        bodies: dict[str, str] = getattr(self, "_bodies", {})
        cached = bodies.pop(url, "")
        if cached:
            return cached
        # Try canonical/normalized forms.
        canonical = _canonical_url(url, self.scraper.origin)
        cached = bodies.pop(canonical, "")
        if cached:
            return cached

        slug = _url_path_slug(url)
        if not slug:
            raise LNException(f"No chapter slug in URL: {url}")
        data = self._get_json_api(
            f"/posts/slug:{quote(slug, safe='')}?fields=ID,title,URL,content,password"
        )
        if not isinstance(data, dict) or not data.get("ID"):
            raise LNException(f"Chapter not found: {url}")
        if _is_password(data):
            raise LNException(f"Password-protected chapter: {url}")
        return str(data.get("content") or "")

    def download_chapter(self, chapter: Chapter) -> None:
        url = chapter.url or ""
        html = self._fetch_post_content(url)

        if _is_password({"content": html}):
            raise LNException(f"Password-protected chapter: {url}")

        if not html.strip():
            raise LNException(f"Empty chapter body: {url}")

        soup = self.scraper.make_soup(html)
        body = soup.body or soup

        # Remove WP junk and nav blocks.
        for junk in body.select(
            ".sharedaddy, .jp-relatedposts, .wpcnt, #jp-post-flair, "
            ".wp-block-buttons, .wp-block-jetpack-subscriptions"
        ):
            junk.decompose()
        for hr in list(body.find_all("hr")):
            hr.decompose()
        for el in list(body.find_all(["p", "div", "nav", "span"])):
            if not el.parent:
                continue
            text = squash_html_text(el.get_text(" ", strip=True))
            if not text:
                continue
            # Only remove small nav-only containers (not big wrappers).
            if _is_nav_text(text) and len(text) <= 120:
                el.decompose()

        if _is_locked_body(str(body)):
            raise LNException(f"Locked chapter: {url}")

        cleaned = self.cleaner.extract_contents(body)
        if not cleaned or not cleaned.strip():
            # Fallback: try extracting from the full soup.
            cleaned = self.cleaner.extract_contents(soup.body or soup)
        if not cleaned or not cleaned.strip():
            raise LNException(f"Empty chapter body after cleaning: {url}")
        chapter.body = cleaned
