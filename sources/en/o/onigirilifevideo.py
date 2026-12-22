"""Onigiri TLife (onigirilifevideo.wordpress.com) — English translations of
Filipino web novels (Wattpad originals).

WordPress.com blog; content is read through the public WP.com REST API because
the HTML site is behind a bot-check. Novel index pages live under /novels/ and
/the-saloon/ (WP pages) and list chapter links; chapter bodies are WP pages
(and a few dated posts). Some index links use stale onigirilife.com or
onigirilife.video.blog aliases — they resolve to the same wordpress.com slugs.

No machine-translation markers found on the site (credits name human
translators/editors). No paywall/password-protected chapters observed.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/onigirilifevideo.wordpress.com"
_PAGE_FIELDS = "ID,title,URL,slug,date,content,type,status"
_POST_FIELDS = "ID,title,URL,slug,date,content,type,status,categories,tags"
_MAX_SCAN_PAGES = 5
_CANONICAL_HOST = "onigirilifevideo.wordpress.com"
_SITE_HOSTS = {
    "onigirilifevideo.wordpress.com",
    "www.onigirilifevideo.wordpress.com",
    "onigirilife.video.blog",
    "onigirilife.com",
    "www.onigirilife.com",
}
_INDEX_PREFIXES = ("/novels/", "/the-saloon/")
_NAV_RE = re.compile(
    r"^(?:previous|next|prev|toc|table\s+of\s+contents?|home|index)\s*$",
    re.IGNORECASE,
)
_NAV_WORDS = {
    "previous",
    "next",
    "prev",
    "toc",
    "table",
    "of",
    "contents",
    "content",
    "home",
    "index",
}
_NON_CHAPTER_SLUG_RE = re.compile(
    r"(?:^|[-_])(?:disclaimer|main[-_ ]?chara(?:cter)?s?)(?:$|[-_])",
    re.IGNORECASE,
)
_NON_CHAPTER_TITLE_RE = re.compile(r"(?:\bdisclaimer\b|\bmain\s+chara(?:cter)?s?\b)", re.IGNORECASE)
_TEASER_RE = re.compile(
    r"\b(?:read\s+(?:it\s+)?(?:here|chapter\b|episode\b|part\b|ch\.?\s*\d)|"
    r"continue\s+(?:here|reading)|click\s+here|start\s+(?:from|reading)|"
    r"available\s+here)\b",
    re.IGNORECASE,
)
_CHAPTER_HINT_RE = re.compile(
    r"\b(?:chapter|ch\.?|episode|part|prologue|epilogue|extra|finale|volume|book)\b"
    r"|\b\d+\b",
    re.IGNORECASE,
)
_SKIP_TITLES_RE = re.compile(
    r"^(?:update|announcement|news|new\s+logo|founding|happy\b|beginning\s+of|"
    r"a\s+new\s+challenger|welcome\s+a\s+lunatic)",
    re.IGNORECASE,
)
_STATUS_RE = re.compile(r"\bStatus\s*:\s*(.+)", re.IGNORECASE)


def _norm_path(url: str) -> str:
    return unquote(urlparse(url).path).rstrip("/").lower()


def _slug_of(url: str) -> str:
    return _norm_path(url).rsplit("/", 1)[-1]


def _is_site_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in _SITE_HOSTS


def _canonical_url(url: str) -> str:
    p = urlparse(url)
    path = unquote(p.path)
    if not path.startswith("/"):
        path = "/" + path
    return f"https://{_CANONICAL_HOST}{path}"


def _lines_from_html(content: str) -> list[str]:
    text = re.sub(r"<br\s*/?>", "\n", content or "", flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|h\d|li|div|figure|figcaption|tr|blockquote)>",
        "\n",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<[^>]+>", " ", text)
    return [line for x in unescape(text).split("\n") if (line := " ".join(x.split()))]


def _text_len(content: str) -> int:
    return len(" ".join(_lines_from_html(content)))


def _is_nav_only(text: str) -> bool:
    text = " ".join((text or "").split()).strip()
    if not text or len(text) > 120:
        return False
    if _NAV_RE.match(text):
        return True
    words = re.findall(r"[a-z]+", text.lower())
    return bool(words) and all(w in _NAV_WORDS for w in words)


def _is_novel_index_path(path: str) -> bool:
    for prefix in _INDEX_PREFIXES:
        if path.startswith(prefix) and path != prefix.rstrip("/"):
            rest = path[len(prefix) :].strip("/")
            if rest and "/" not in rest:
                return True
    return False


def _split_people(value: str) -> list[str]:
    parts = re.split(r"\s*(?:,|&|\band\b|/)\s*", value or "")
    out: list[str] = []
    for part in parts:
        name = " ".join(part.split()).strip(" -–—")
        if not name or name.lower() in {"n/a", "none", "tba"}:
            continue
        out.append(name)
    return out


def _dedupe_strings(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        key = value.strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(value.strip())
    return out


def _clean_author(value: str) -> str:
    text = " ".join(unescape(value or "").split()).strip()
    if not text:
        return ""
    # Keep the primary pen name; drop "formerly known as ..." noise.
    m = re.match(
        r"^(.+?)\s*,?\s*(?:formerly\s+known\s+as|aka\b|a\.k\.a\.)\s+.+$",
        text,
        re.IGNORECASE,
    )
    if m:
        primary = m.group(1).strip(" ,")
        if primary:
            text = primary
    # Remove leading "By:" remnants.
    text = re.sub(r"^By\s*:\s*", "", text, flags=re.IGNORECASE).strip()
    return text


def _parse_status(value: str) -> NovelStatus:
    v = (value or "").strip().lower()
    if not v:
        return NovelStatus.unknown
    # Use explicit status words only.
    if re.search(r"\b(?:completed?|finished|ended)\b", v):
        return NovelStatus.completed
    if re.search(r"\b(?:ongoing|on[- ]?going|updating|active)\b", v):
        return NovelStatus.ongoing
    if re.search(r"\b(?:hiatus|on\s+hold|paused)\b", v):
        return NovelStatus.hiatus
    if re.search(r"\b(?:dropped|cancelled|canceled|abandoned|discontinued)\b", v):
        return NovelStatus.cancelled
    if re.search(r"\b(?:incomplete)\b", v):
        # "Incomplete" on this site means not finished but not explicitly cancelled.
        return NovelStatus.ongoing
    return NovelStatus.unknown


def _clean_synopsis(lines: list[str]) -> str:
    # Trim leading/trailing empty lines.
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    # Collapse multiple blank lines.
    out: list[str] = []
    blank = False
    for line in lines:
        if not line.strip():
            if not blank:
                out.append("")
            blank = True
            continue
        blank = False
        out.append(line.strip())
    text = "\n".join(out).strip()
    # Avoid returning a bare label.
    if re.fullmatch(r"(?i)synopsis\s*:?", text):
        return ""
    return text


class OnigiriTLifeCrawler(CrawlerTemplate):
    base_url = [
        "https://onigirilifevideo.wordpress.com/",
        "https://onigirilife.video.blog/",
    ]
    language = "en"
    can_search = True
    request_rate_limit = 1

    _pages_cache: list[dict[str, Any]] | None
    _posts_cache: list[dict[str, Any]] | None
    _items_by_slug: dict[str, list[dict[str, Any]]]
    _catalog_cache: list[dict[str, Any]] | None

    def initialize(self) -> None:
        self._pages_cache = None
        self._posts_cache = None
        self._items_by_slug = {}
        self._catalog_cache = None

    # -- WP.com API --------------------------------------------------------- #

    def _api_get(self, path: str) -> dict[str, Any]:
        url = f"{_API}{path}"
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}fields={_PAGE_FIELDS}"
        data = self.scraper.get_json(url)
        if not isinstance(data, dict):
            raise LNException(f"Unexpected API response: {url}")
        return data

    def _fetch_items(self, item_type: str) -> list[dict[str, Any]]:
        """Fetch all pages or posts (oldest first) from the WP.com public API."""
        fields = _PAGE_FIELDS if item_type == "page" else _POST_FIELDS
        out: list[dict[str, Any]] = []
        handle: str | None = None
        seen: set[str] = set()
        for _ in range(_MAX_SCAN_PAGES):
            url = (
                f"{_API}/posts/?type={quote(item_type)}&number=100"
                f"&fields={quote(fields, safe=',')}&order=ASC"
            )
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.scraper.get_json(url)
            if not isinstance(data, dict):
                break
            batch = [p for p in (data.get("posts") or []) if isinstance(p, dict)]
            out.extend(batch)
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch or handle in seen:
                break
            seen.add(handle)
        return out

    def _pages(self) -> list[dict[str, Any]]:
        if self._pages_cache is None:
            self._pages_cache = self._fetch_items("page")
        return self._pages_cache

    def _posts(self) -> list[dict[str, Any]]:
        if self._posts_cache is None:
            self._posts_cache = self._fetch_items("post")
        return self._posts_cache

    def _all_items(self) -> list[dict[str, Any]]:
        return [*self._pages(), *self._posts()]

    def _build_item_index(self) -> None:
        if self._items_by_slug:
            return
        for item in self._all_items():
            slug = str(item.get("slug") or "").lower()
            if slug:
                self._items_by_slug.setdefault(slug, []).append(item)

    def _resolve_site_url(self, url: str) -> dict[str, Any] | None:
        """Resolve an on-site URL to a cached WP.com page/post, or None."""
        if not _is_site_url(url):
            return None
        path = _norm_path(url)
        slug = _slug_of(url)
        self._build_item_index()
        candidates = self._items_by_slug.get(slug.lower(), [])
        # Prefer exact path match.
        for item in candidates:
            if _norm_path(str(item.get("URL") or "")) == path:
                return item
        # Dated post URLs: path ends with /slug but also has date prefix.
        for item in candidates:
            item_path = _norm_path(str(item.get("URL") or ""))
            if item_path.endswith("/" + slug.lower()):
                return item
        # Fallback: unique slug match.
        if len(candidates) == 1:
            return candidates[0]
        # Ambiguous slug: prefer page for non-dated paths, post for dated paths.
        is_dated = bool(re.search(r"/\d{4}/\d{2}/\d{2}/", urlparse(url).path))
        for item in candidates:
            if is_dated and item.get("type") == "post":
                return item
            if not is_dated and item.get("type") == "page":
                return item
        return candidates[0] if candidates else None

    def _fetch_item_by_slug(self, slug: str) -> dict[str, Any] | None:
        """Fetch a single item by slug via API (fallback when not cached)."""
        url = f"{_API}/posts/slug:{quote(slug, safe='')}?fields={quote(_POST_FIELDS, safe=',')}"
        try:
            data = self.scraper.get_json(url)
        except Exception as e:  # noqa: BLE001 -- slug miss should not abort
            logger.info("No API item for slug %s: %s", slug, e)
            return None
        return data if isinstance(data, dict) and data.get("ID") else None

    # -- catalog ------------------------------------------------------------ #

    def _index_pages(self) -> list[dict[str, Any]]:
        """Novel index pages: WP pages directly under /novels/ or /the-saloon/."""
        out: list[dict[str, Any]] = []
        for page in self._pages():
            path = _norm_path(str(page.get("URL") or ""))
            if _is_novel_index_path(path):
                out.append(page)
        return out

    def _is_mtl_novel(self, page: dict[str, Any]) -> bool:
        """True when the index page declares the novel machine translated."""
        text = " ".join(_lines_from_html(str(page.get("content") or "")))
        return bool(re.search(r"\bmachine[- ]translated\b|\bMTL\b", text, re.IGNORECASE))

    def _novel_record(self, page: dict[str, Any]) -> dict[str, Any]:
        return {
            "title": unescape(str(page.get("title") or "")).strip(),
            "url": str(page.get("URL") or ""),
            "slug": str(page.get("slug") or ""),
            "mtl": self._is_mtl_novel(page),
        }

    def _has_resolvable_chapters(self, index_page: dict[str, Any]) -> bool:
        index_path = _norm_path(str(index_page.get("URL") or ""))
        index_slug = str(index_page.get("slug") or "").lower()
        index_paths = self._index_url_paths()
        # Check TOC links.
        for _anchor, href in self._collect_index_links(index_page):
            if not _is_site_url(href):
                continue
            target_path = _norm_path(href)
            if target_path == index_path or target_path in index_paths:
                continue
            item = self._resolve_site_url(href)
            if item is None:
                continue
            resolved = self._follow_teaser(item)
            if resolved is None:
                continue
            if self._is_index_like(resolved, index_path):
                continue
            if self._looks_like_chapter_item(
                resolved, unescape(str(index_page.get("title") or "")).strip()
            ):
                return True
        # Orphan scan.
        for item in self._all_items():
            path = _norm_path(str(item.get("URL") or ""))
            if not path or path == index_path or path in index_paths:
                continue
            if not self._is_same_novel_by_toc(item, index_slug):
                continue
            if self._looks_like_chapter_item(
                item, unescape(str(index_page.get("title") or "")).strip()
            ):
                return True
        return False

    def _build_catalog(self) -> list[dict[str, Any]]:
        pages = self._index_pages()
        if not pages:
            raise LNException("No novel index pages found on Onigiri TLife")
        self._posts()
        self._build_item_index()
        records: list[dict[str, Any]] = []
        for p in pages:
            rec = self._novel_record(p)
            if self._has_resolvable_chapters(p):
                records.append(rec)
            else:
                logger.warning("Excluded novel with no resolvable chapters: %s", rec.get("url"))
        if not records:
            raise LNException("No readable novels found on Onigiri TLife")
        return records

    def _fetch_catalog(self, build: bool = False) -> list[dict[str, Any]]:
        if build or self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def search(self, query: str) -> list[SearchResult]:
        q = (query or "").strip().lower()
        if not q:
            return []
        out: list[SearchResult] = []
        for rec in self._fetch_catalog():
            if rec.get("mtl"):
                continue
            title = str(rec.get("title") or "")
            hay = f"{title} {rec.get('slug') or ''}".lower()
            if q in hay:
                out.append(SearchResult(title=title, url=str(rec.get("url") or "")))
        return out

    # -- novel parsing ------------------------------------------------------ #

    def _find_index_page(self, url: str) -> dict[str, Any]:
        path = _norm_path(url)
        slug = _slug_of(url)
        for page in self._pages():
            page_path = _norm_path(str(page.get("URL") or ""))
            if page_path == path:
                return page
        for page in self._pages():
            if str(page.get("slug") or "").lower() == slug.lower() and _is_novel_index_path(
                _norm_path(str(page.get("URL") or ""))
            ):
                return page
        # Fallback: direct API fetch (cold read).
        item = self._fetch_item_by_slug(slug)
        if item and str(item.get("type")) == "page":
            return item
        raise LNException(f"Novel index page not found: {url}")

    def _extract_cover(self, content: str) -> str | None:
        for m in re.finditer(r"<img\b[^>]*>", content or "", re.IGNORECASE):
            tag = m.group(0)
            src = ""
            for attr in ("data-orig-file", "data-src", "data-lazy-src", "src"):
                am = re.search(rf"""{attr}=["']([^"']+)["']""", tag, re.IGNORECASE)
                if am:
                    src = am.group(1).strip()
                    break
            if not src:
                continue
            if src.startswith("data:"):
                continue
            low = src.lower()
            if any(
                x in low
                for x in (
                    "gravatar.com",
                    "pixel.wp.com",
                    "stats.wp.com",
                    "wpcom-smileys",
                    "ko-fi",
                    "buymeacoffee",
                    "paypal",
                    "donate",
                    "fireworks",
                    "placeholder",
                    "1x1",
                )
            ):
                continue
            if re.search(r"/s\d+x\d+/", low):
                # Likely a tiny icon; skip.
                continue
            return self.absolute_url(src)
        return None

    def _extract_metadata(self, novel: Novel, page: dict[str, Any]) -> None:
        lines = _lines_from_html(str(page.get("content") or ""))
        title = unescape(str(page.get("title") or "")).strip()
        novel.title = title

        author = ""
        translators: list[str] = []
        editors: list[str] = []
        status = NovelStatus.unknown
        synopsis_lines: list[str] = []
        in_synopsis = False
        skip_labels = re.compile(
            r"^(?:chapters?|table\s+of\s+contents?|main\s+char(?:acter)?s?|"
            r"disclaimer!?|other\b.*installments?|notes?\s+and\s+warnings?|notes?)\s*:?\s*$",
            re.IGNORECASE,
        )
        meta_label = re.compile(
            r"^(By|Author|Translated\s+by|Translator|Edited\s+by|Editor|Status|"
            r"Language|Raw\s+Title|Title|Genre|Tags?)\s*[:：]?\s+(.*)$",
            re.IGNORECASE,
        )

        for raw in lines:
            line = raw.strip()
            if not line:
                if in_synopsis:
                    synopsis_lines.append("")
                continue

            m = meta_label.match(line)
            if m:
                in_synopsis = False
                label = " ".join(m.group(1).strip().lower().split())
                value = m.group(2).strip()
                if label in {"by", "author"}:
                    author = value or author
                elif label in {"translated by", "translator"}:
                    if value and value.lower() not in {"", "n/a", "none"}:
                        translators.extend(_split_people(value))
                elif label in {"edited by", "editor"}:
                    if value and value.lower() not in {"", "n/a", "none"}:
                        editors.extend(_split_people(value))
                elif label == "status":
                    status = _parse_status(value)
                continue

            if re.match(r"^synopsis\s*:?\s*$", line, re.IGNORECASE):
                in_synopsis = True
                continue

            if skip_labels.match(line):
                in_synopsis = False
                continue

            # A chapter/item label line means metadata/synopsis ended.
            if (
                in_synopsis
                and _CHAPTER_HINT_RE.match(line)
                and len(line) < 120
                and re.match(
                    r"^(?:chapter|ch\.?|episode|part|prologue|epilogue|extra|book)\b",
                    line,
                    re.IGNORECASE,
                )
            ):
                in_synopsis = False
                continue

            if in_synopsis:
                synopsis_lines.append(line)

        novel.author = _clean_author(author)
        novel.translators = _dedupe_strings(translators)
        novel.editors = _dedupe_strings(editors)
        novel.status = status.value
        novel.synopsis = _clean_synopsis(synopsis_lines)

        # Cover: first image in content that isn't obviously decorative.
        novel.cover_url = self._extract_cover(str(page.get("content") or "")) or ""

    def _index_url_paths(self) -> set[str]:
        paths = set()
        for page in self._pages():
            path = _norm_path(str(page.get("URL") or ""))
            if _is_novel_index_path(path):
                paths.add(path)
        return paths

    def _is_index_like(self, item: dict[str, Any], novel_path: str) -> bool:
        path = _norm_path(str(item.get("URL") or ""))
        if path == novel_path:
            return True
        return path in self._index_url_paths()

    def _is_meta_page(self, item: dict[str, Any]) -> bool:
        slug = str(item.get("slug") or "")
        title = unescape(str(item.get("title") or "")).strip()
        if _NON_CHAPTER_SLUG_RE.search(slug):
            return True
        return bool(_NON_CHAPTER_TITLE_RE.search(title))

    def _looks_like_announcement(self, item: dict[str, Any]) -> bool:
        content = str(item.get("content") or "")
        lines = _lines_from_html(content)
        text = " ".join(lines)
        if len(text) >= 800:
            return False
        title = unescape(str(item.get("title") or "")).strip()
        # Teaser posts usually say "read it here/continue here" and are short.
        if _TEASER_RE.search(text) and len(text) < 1200:
            return True
        # Very short posts with no story markers.
        if len(text) < 250 and _TEASER_RE.search(text):
            return True
        # Announcement-like titles with tiny body.
        return bool(_SKIP_TITLES_RE.match(title) and len(text) < 1200)

    def _follow_teaser(self, item: dict[str, Any]) -> dict[str, Any] | None:
        """If item is a teaser linking to the real chapter, return the real item."""
        content = str(item.get("content") or "")
        lines = _lines_from_html(content)
        text = " ".join(lines)
        if len(text) > 1500:
            return item

        hrefs = [h for h in re.findall(r'href="([^"]+)"', content) if _is_site_url(h)]
        if not hrefs:
            return item

        # Many links means this is an index/announcement, not a teaser.
        if len(hrefs) > 3:
            return item

        teaser_signal = bool(_TEASER_RE.search(text))
        # Very short post with a single on-site link is likely a teaser/pointer.
        very_short_pointer = len(text) < 500 and len(hrefs) <= 3
        if not teaser_signal and not very_short_pointer:
            return item

        for href in hrefs:
            target = self._resolve_site_url(href)
            if target is None:
                continue
            target_path = _norm_path(str(target.get("URL") or ""))
            if target_path == _norm_path(str(item.get("URL") or "")):
                continue
            # Don't follow to novel indexes or to another teaser.
            if _is_novel_index_path(target_path):
                continue
            target_text_len = _text_len(str(target.get("content") or ""))
            if target_text_len < 300:
                continue
            # Follow when the target is clearly larger / real content.
            if target_text_len > max(len(text) * 2, 400):
                return target
        return item

    def _chapter_title_from_item(self, item: dict[str, Any], fallback: str) -> str:
        title = unescape(str(item.get("title") or "")).strip() or fallback
        # Remove common site prefixes like "WoE 2: LD Ch.1" / "AMWSN Chapter 1"?
        # Keep as-is; the title is meaningful. But strip excessive whitespace.
        return " ".join(title.split())

    def _chapter_url(self, item: dict[str, Any]) -> str:
        return _canonical_url(str(item.get("URL") or ""))

    def _collect_index_links(self, index_page: dict[str, Any]) -> list[tuple[str, str]]:
        """Return (anchor_text, href) for links in the index page, in order."""
        content = str(index_page.get("content") or "")
        out: list[tuple[str, str]] = []
        for m in re.finditer(
            r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', content, re.IGNORECASE | re.DOTALL
        ):
            href = m.group(1).strip()
            anchor = " ".join(unescape(re.sub(r"<[^>]+>", " ", m.group(2))).split()).strip()
            if href:
                out.append((anchor, href))
        return out

    def _is_toc_backlink(self, content: str, novel_slug: str) -> bool:
        toc_re = re.compile(
            r"table\s+of\s+contents?|(?:^|\b)toc\b|return\s+to\s+toc", re.IGNORECASE
        )
        for m in re.finditer(
            r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
            content or "",
            re.IGNORECASE | re.DOTALL,
        ):
            href = m.group(1)
            anchor = " ".join(unescape(re.sub(r"<[^>]+>", " ", m.group(2))).split())
            if not toc_re.search(anchor):
                continue
            if not _is_site_url(href):
                continue
            if _slug_of(href) == novel_slug.lower():
                return True
        return False

    def _is_same_novel_by_toc(self, item: dict[str, Any], novel_slug: str) -> bool:
        return self._is_toc_backlink(str(item.get("content") or ""), novel_slug)

    def _looks_like_chapter_item(self, item: dict[str, Any], novel_title: str) -> bool:
        if self._looks_like_announcement(item):
            return False
        title = unescape(str(item.get("title") or "")).strip()
        slug = str(item.get("slug") or "")
        text_len = _text_len(str(item.get("content") or ""))
        if text_len < 200:
            return False
        if self._is_meta_page(item):
            return False
        # Skip if it's basically the novel index itself (title same, no chapter hint).
        if title.strip().lower() == novel_title.strip().lower() and not _CHAPTER_HINT_RE.search(
            slug
        ):
            return False
        # Must have some chapter-like signal in title/slug, or be substantial.
        if _CHAPTER_HINT_RE.search(title) or _CHAPTER_HINT_RE.search(slug):
            return True
        # Substantial content with TOC back-link is acceptable.
        return text_len >= 1000

    def read_novel(self, novel: Novel) -> None:
        self._pages()
        self._posts()
        self._build_item_index()

        index_page = self._find_index_page(novel.url)
        index_path = _norm_path(str(index_page.get("URL") or ""))
        index_slug = str(index_page.get("slug") or "").lower() or _slug_of(novel.url)
        novel.url = _canonical_url(str(index_page.get("URL") or novel.url))
        novel.volumes = []
        novel.chapters = []

        self._extract_metadata(novel, index_page)
        if not novel.title:
            novel.title = unescape(str(index_page.get("title") or "")).strip()
        novel.is_mtl = self._is_mtl_novel(index_page)

        logger.info("Novel: %s", novel.title)

        index_paths = self._index_url_paths()
        seen: set[str] = set()
        chapters: list[dict[str, Any]] = []
        skipped = 0

        def add_item(item: dict[str, Any], anchor: str = "") -> None:
            nonlocal skipped
            if not item:
                return
            # Follow teaser posts to real chapter pages.
            resolved = self._follow_teaser(item)
            if resolved is None:
                return
            item2 = resolved
            path = _norm_path(str(item2.get("URL") or ""))
            if not path or path in seen:
                return
            if self._is_index_like(item2, index_path):
                return
            if path in index_paths:
                # Other novel index.
                logger.info("Skipped other novel index link: %s", path)
                return
            if self._looks_like_announcement(item2) and not _CHAPTER_HINT_RE.search(
                unescape(str(item2.get("title") or ""))
            ):
                logger.warning("Skipped announcement/teaser: %s", path)
                skipped += 1
                return
            if not self._looks_like_chapter_item(item2, novel.title):
                logger.warning("Skipped non-chapter/meta item: %s", path)
                skipped += 1
                return
            seen.add(path)
            title = self._chapter_title_from_item(item2, anchor)
            chapters.append(
                {
                    "title": title,
                    "url": self._chapter_url(item2),
                    "slug": str(item2.get("slug") or ""),
                }
            )

        # 1) Links from the index page, in order.
        for anchor, href in self._collect_index_links(index_page):
            if not href:
                continue
            if not _is_site_url(href):
                logger.info("Skipped off-site TOC link: %s", href)
                continue
            target_path = _norm_path(href)
            if target_path in index_paths:
                logger.info("Skipped other novel index link: %s", href)
                continue
            if target_path == index_path:
                continue
            item = self._resolve_site_url(href)
            if item is None:
                logger.warning("Unresolved TOC link: %s", href)
                continue
            add_item(item, anchor=anchor)

        # 2) Orphan scan: pages/posts with TOC back-link to this novel but not
        # linked from the index (e.g. Lustrous Desires ch. 7-8 exist on site but
        # the index text lists them without links).
        for item in self._all_items():
            path = _norm_path(str(item.get("URL") or ""))
            if not path or path in seen:
                continue
            if self._is_index_like(item, index_path) or path in index_paths:
                continue
            if not self._is_same_novel_by_toc(item, index_slug):
                continue
            add_item(item)

        if skipped:
            logger.info(
                "Skipped %d non-chapter/unresolved items for %s",
                skipped,
                novel.title,
            )

        if not chapters:
            raise LNException(f"No chapters found for {novel.url}")

        # Dedupe by chapter URL (keep first).
        deduped: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for ch in chapters:
            key = ch["url"].rstrip("/").lower()
            if key in seen_urls:
                continue
            seen_urls.add(key)
            deduped.append(ch)
        chapters = deduped

        novel.add_volume(id=1, title="Chapters")
        for ch in chapters:
            novel.add_chapter(title=ch["title"], url=ch["url"], volume=1)

    def _strip_nav_elements(self, soup: Any) -> None:
        for tag in soup.find_all(["p", "div", "span", "h1", "h2", "h3", "h4", "h5", "h6"]):
            text = tag.get_text(" ", strip=True)
            if not text:
                continue
            if _is_nav_only(text):
                tag.decompose()
                continue
            # "Previous || Table of Contents || Next" sometimes has separators.
            compact = " ".join(text.replace("|", " ").replace("·", " ").split()).strip()
            if _is_nav_only(compact):
                tag.decompose()

    def download_chapter(self, chapter: Chapter) -> None:
        self._build_item_index()
        item = self._resolve_site_url(chapter.url)
        if item is None:
            # Fallback: fetch by slug.
            slug = _slug_of(chapter.url)
            try:
                item = self._fetch_item_by_slug(slug)
            except Exception as e:
                msg = str(e)
                if "403" in msg or "401" in msg:
                    raise LNException(f"Locked or inaccessible chapter: {chapter.url}") from e
                raise

        if item is None:
            raise LNException(f"Chapter not found: {chapter.url}")

        content = str(item.get("content") or "")
        if "post-password-form" in content:
            raise LNException(f"Password-protected chapter: {chapter.url}")
        if not content.strip():
            # Try fetching by API directly in case cache was metadata-only.
            slug = str(item.get("slug") or "") or _slug_of(chapter.url)
            fresh = self._fetch_item_by_slug(slug)
            if fresh:
                content = str(fresh.get("content") or "")
        if not content.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")

        soup = self.scraper.make_soup(content)
        body = soup.body or soup
        self._strip_nav_elements(body)

        # Remove share/like blocks commonly injected by WP.
        for selector in (
            ".sharedaddy",
            ".wpcnt",
            ".jp-relatedposts",
            "#jp-post-flair",
            ".post-navigation",
            ".nav-links",
        ):
            for tag in body.select(selector):
                tag.decompose()

        # Remove short promo paragraphs that only cross-link to other novel indexes.
        index_paths = self._index_url_paths()
        for a in list(body.find_all("a", href=True)):
            href_val = a.get("href")
            href = href_val if isinstance(href_val, str) else ""
            if not _is_site_url(href):
                continue
            if _norm_path(href) not in index_paths:
                continue
            parent = a.parent
            if parent and parent.name in {"p", "div", "span", "li"}:
                ptext = parent.get_text(" ", strip=True)
                if len(ptext) < 260 and not _CHAPTER_HINT_RE.search(ptext):
                    parent.decompose()
                    continue
            if a.tag:
                a.tag.unwrap()

        chapter.body = self.cleaner.extract_contents(body)
