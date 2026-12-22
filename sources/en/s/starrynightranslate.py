"""starrynightranslate.com (Starry Night Translations) — human fan
translations of Korean web novels (Romance Fantasy / Childcare / Modern
Romance / Romance Comedy), Blogger on a custom domain.

The site's own novel list page (a static page titled "Novel List" in the
pages feed) links to one static TOC page per novel. Each TOC page carries
the real title, the original author (Writer), the official source site, a
synopsis and chapter links; the label code is taken from the chapter post
slugs and matched to the site's own Blogger labels. Novels are therefore
discovered from the novel list page, not from a hardcoded list.

Chapters are Blogger posts under the novel's label (feed
``/feeds/posts/default/-/<label>?alt=json``). Post titles use the opaque
label code (``MLIIWTFL Chapter 288``); chapter titles are cleaned to drop
that code. Some older TOC links point at the translator's previous
``starrynightn.blogspot.com`` blog but resolve to this host; the feed
gives the canonical URLs.

Main-site chapters are free full text. "Advanced chapters" / bonus
chapters are hosted off-site (Ko-fi shop / a separate blog) and are not
chapter posts; such links are dropped and never read. In-body Ko-fi
promo blocks and prev/next nav are stripped from chapter bodies.

The catalog is the novel list + TOC pages scan, cached per crawler
instance. Search reads it, and a direct label URL resolves against it when
built or falls back to a live lookup.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, Iterable
from urllib.parse import quote, unquote, unquote_plus, urlparse

from bs4 import Tag

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

# Part of the catalog cache key: bump when the catalog shape changes.
_CATALOG_VERSION = 1
_MIN_CATALOG = 5
_MAX_FEED_PAGES = 40
_FEED_PAGE_SIZE = 150

# A Blogger post URL: /YYYY/MM/<slug>.html
_POST_PATH_RE = re.compile(r"/\d{4}/\d{2}/([^/?#]+\.html?)$", re.IGNORECASE)

# Static pages that are never novel TOC pages (slug base, without ".html").
_SITE_PAGE_RE = re.compile(
    r"^(?:home|index|about|contact|privacy|disclaimer|terms|faq|donat|support|"
    r"ko-?fi|patreon|dmca|raws?|glossary|novel-list|new-novel|announce(?:ment)?|"
    r"reader-box|projects|series|toc|table-of-contents)(?:[-_]|$)",
    re.IGNORECASE,
)

# Prefix in the novel list page's link text ("🍬; Title" / "🍬 ; Title").
_LIST_MARKER_RE = re.compile(r"^[\s\W_]*(?=[A-Za-z0-9\"'(])")

# Novel page metadata labels.
_WRITER_RE = re.compile(r"^(?:\|\s*)?Writers?\s*[:：]\s*(.*)$", re.IGNORECASE)
_TRANSLATOR_RE = re.compile(r"^Translators?\s*[:：]\s*(.*)$", re.IGNORECASE)
_STATUS_RE = re.compile(r"^Status\s*[:：]\s*(.*)$", re.IGNORECASE)
_GENRE_RE = re.compile(r"^(?:Genres?|Tags?)\s*[:：]\s*(.*)$", re.IGNORECASE)
_SYNOPSIS_HEAD_RE = re.compile(r"^(?:synopsis|summary|description)\s*[:：]?$", re.IGNORECASE)
_SYNOPSIS_STOP_RE = re.compile(
    r"^(?:chapters?|table of contents|toc|index|advanced chapters?)\b",
    re.IGNORECASE,
)
_NON_NOVEL_LABEL_RE = re.compile(
    r"^(?:romance\s+fantasy|childcare|modern\s+romance|romance\s+comedy|"
    r"announcement|announcements|news|update|updates|uncategorized|novel|novels)$",
    re.IGNORECASE,
)

# Labels that are site/genre buckets, not content labels to ignore on posts.
_NON_CONTENT_LABEL_RE = re.compile(
    r"^(?:announcement|announcements|news|update|updates|uncategorized|novel|novels)$",
    re.IGNORECASE,
)

# Chapter title cleanup: drop a leading opaque code prefix ("MLIIWTFL Chapter 288").
_CODE_PREFIX_RE = re.compile(
    r"^(?P<code>[A-Z][A-Z0-9&._-]{1,30})\s*[-–—:|~]?\s*"
    r"(?P<rest>(?:chapter|ch\.?|epilogue|prologue|extra|side\s*story|bonus|special|"
    r"afterword|interlude|part|volume|vol\.?|book|finale|author'?s?\s*note)\b.*)$",
    re.IGNORECASE,
)

# Body cleaning.
_PROMO_HREF_RE = re.compile(
    r"(?:ko-fi\.com|patreon\.com|buymeacoffee\.com|paypal\.me|trakteer\.id)",
    re.IGNORECASE,
)
_PROMO_TEXT_RE = re.compile(
    r"advanced chapters?\s+(?:available|here|of\b|list\b)|"
    r"support me|if you (?:enjoy|like) (?:the|this) translation|"
    r"access advanced chapters|click here",
    re.IGNORECASE,
)
_NAV_TEXT_RE = re.compile(
    r"^(?:prev(?:ious)?(?:\s+(?:chapter|part|post))?|"
    r"next(?:\s+(?:chapter|part|post))?)$",
    re.IGNORECASE,
)


def _clean(text: str) -> str:
    return " ".join(unescape(text or "").replace("\xa0", " ").split())


def _slug(url: str) -> str:
    path = unquote(urlparse(url or "").path).rstrip("/")
    if "/p/" in path:
        return path.rsplit("/p/", 1)[-1]
    return path.rsplit("/", 1)[-1]


def _post_slug(url: str) -> str | None:
    m = _POST_PATH_RE.search(unquote(urlparse(url or "").path))
    if not m:
        return None
    return m.group(1)


def _publish_order(entry: dict[str, Any]) -> tuple[str, float]:
    title = str((entry.get("title") or {}).get("$t") or "")
    m = re.search(r"\d+(?:\.\d+)?", title)
    return str((entry.get("published") or {}).get("$t") or ""), (float(m.group()) if m else 0.0)


def _alt_link(entry: dict[str, Any]) -> str | None:
    for link in entry.get("link") or []:
        if link.get("rel") == "alternate":
            href = link.get("href")
            if href:
                return str(href)
    return None


def _is_nav_block(tag: Any) -> bool:
    links = tag.find_all("a")
    if not links:
        return False
    text = " ".join(tag.get_text(" ", strip=True).split())
    link_texts = [" ".join(a.get_text(" ", strip=True).split()) for a in links]
    if not all(t and _NAV_TEXT_RE.match(t) for t in link_texts):
        return False
    rest = text
    for t in link_texts:
        rest = rest.replace(t, " ", 1)
    return not re.sub(r"[\s_|/\\\-–—«»<>.]+", "", rest)


def _status_of(text: str) -> NovelStatus | None:
    t = (text or "").lower()
    if "complet" in t or "finish" in t or "end" in t:
        return NovelStatus.completed
    if "hiatus" in t:
        return NovelStatus.hiatus
    if "drop" in t or "cancel" in t:
        return NovelStatus.cancelled
    if "ongoing" in t or "active" in t or "updating" in t:
        return NovelStatus.ongoing
    return None


def _is_code_label(term: str) -> bool:
    """Opaque code labels are short ALL-CAPS tokens (e.g. MLIIWTFL)."""
    t = term.strip()
    return 2 <= len(t) <= 16 and t == t.upper() and any(c.isalpha() for c in t)


class StarrynightranslateCrawler(CrawlerTemplate):
    can_search = True
    base_url = [
        "https://www.starrynightranslate.com/",
        "https://starrynightranslate.com/",
    ]
    language = "en"

    def initialize(self) -> None:
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._page_map: dict[str, dict[str, Any]] | None = None
        self._pages_meta: dict[str, str] | None = None

    # -- static pages ------------------------------------------------- #

    def _pages_feed(self) -> dict[str, str]:
        """Static pages feed: slug -> page title (one request per instance)."""
        if self._pages_meta is not None:
            return self._pages_meta
        data = self.scraper.get_json(
            f"{self.base_url[0]}feeds/pages/default?alt=json&max-results=500"
        )
        pages: dict[str, str] = {}
        for e in (data.get("feed") or {}).get("entry") or []:
            link = _alt_link(e) or ""
            if "/p/" not in link:
                continue
            slug = _slug(link)
            title = _clean(str((e.get("title") or {}).get("$t") or ""))
            if slug:
                pages[slug] = title
        self._pages_meta = pages
        return self._pages_meta

    def _clean_page_title(self, title: str) -> str:
        t = _clean(title)
        t = re.sub(r"^[^\w\"'(\[]+", "", t).strip()
        t = re.sub(r"[^\w\"')\]]+$", "", t).strip()
        return t

    def _novel_list_url(self) -> str:
        for slug, title in self._pages_feed().items():
            clean = self._clean_page_title(title).lower()
            base = slug.removesuffix(".html").lower()
            if "novel list" in clean or base.startswith("novel-list"):
                return f"{self.base_url[0]}p/{slug}"
        raise LNException(f"Novel list page not found on {self.base_url[0]}")

    def _iter_novel_page_links(self) -> list[tuple[str, str, str]]:
        """(page_slug, display_title, absolute_url) from the novel list page."""
        soup = self.scraper.get_soup(self._novel_list_url())
        body = soup.select_one("div.post-body, .entry-content")
        if not body:
            raise LNException(f"No body on novel list page: {self._novel_list_url()}")
        list_slug = _slug(self._novel_list_url())
        seen: set[str] = set()
        out: list[tuple[str, str, str]] = []
        for a in body.select("a[href]"):
            href = self.absolute_url(str(a.get("href") or ""))
            if not href:
                continue
            host = (urlparse(href).hostname or "").lower()
            if host not in {
                "www.starrynightranslate.com",
                "starrynightranslate.com",
            }:
                continue
            if "/p/" not in urlparse(href).path:
                continue
            slug = _slug(href)
            if not slug or slug in seen or slug == list_slug:
                continue
            base = slug.removesuffix(".html")
            if _SITE_PAGE_RE.search(base):
                continue
            seen.add(slug)
            text = _clean(a.get_text(" ", strip=True))
            text = _LIST_MARKER_RE.sub("", text).strip()
            out.append((slug, text, href))
        return out

    # -- label mapping ------------------------------------------------ #

    def _all_labels(self) -> list[str]:
        data = self.scraper.get_json(
            f"{self.base_url[0]}feeds/posts/summary?alt=json&max-results=0"
        )
        return [
            str(c.get("term") or "")
            for c in (data.get("feed") or {}).get("category") or []
            if c.get("term")
        ]

    def _label_for_page_soup(self, soup: Any, known_lower: set[str]) -> str | None:
        body = soup.select_one("div.post-body, .entry-content")
        if not body:
            return None
        # Prefer longest label to avoid accidental prefix collisions.
        labels = sorted(known_lower, key=len, reverse=True)
        for a in body.select("a[href]"):
            href = str(a.get("href") or "")
            slug = _post_slug(href)
            if not slug:
                continue
            slug_l = slug.lower()
            for label in labels:
                if slug_l == label or slug_l.startswith(label + "-"):
                    return label
        return None

    def _match_label_for_page(
        self, page_slug: str, title: str, known_lower: set[str]
    ) -> str | None:
        base = page_slug.removesuffix(".html").lower()
        for label in known_lower:
            if base == label or base.startswith((label + "-", label + "_")):
                return label
        clean = _clean(title).lower()
        for label in known_lower:
            if clean == label or clean.startswith((label + " ", label + "-")):
                return label
        return None

    def _looks_like_code(self, title: str, label: str) -> bool:
        t = _clean(title).strip().lower()
        low = _clean(label).strip().lower()
        if not t or not low:
            return False
        if t == low:
            return True
        # A very short all-caps token is likely the code, not a display title.
        raw = _clean(title).strip()
        return len(raw) <= 12 and raw == raw.upper() and any(c.isalpha() for c in raw)

    # -- novel page parsing ------------------------------------------- #

    def _extract_cover(self, body: Tag) -> str | None:
        for img in body.select("img"):
            src = str(
                img.get("data-src")
                or img.get("data-lazy-src")
                or img.get("data-original")
                or img.get("data-orig-file")
                or img.get("src")
                or ""
            ).strip()
            if not src or src.startswith("data:"):
                continue
            lower = src.lower()
            if any(
                x in lower
                for x in (
                    "icon",
                    "logo",
                    "avatar",
                    "badge",
                    "button",
                    "pixel",
                    "spacer",
                    "1x1",
                    "transparent",
                    "blank.gif",
                )
            ):
                continue
            width = str(img.get("width") or "")
            height = str(img.get("height") or "")
            if width in {"1", "2", "3"} or height in {"1", "2", "3"}:
                continue
            return self.absolute_url(src)
        return None

    def _parse_novel_page_soup(self, soup: Any, page_slug: str, page_url: str) -> dict[str, Any]:
        body = soup.select_one("div.post-body, .entry-content")
        if not body:
            return {}

        page_title = ""
        title_el = soup.select_one("h3.post-title, h1.post-title, .post-title")
        if title_el:
            page_title = _clean(title_el.get_text(" ", strip=True))

        lines = [ln for ln in (_clean(x) for x in body.get_text("\n").split("\n")) if ln]

        title = lines[0] if lines else page_title

        author = ""
        translator = ""
        status: NovelStatus | None = None
        synopsis_lines: list[str] = []
        in_synopsis = False
        i = 0

        def _next_value(idx: int) -> str:
            if idx + 1 >= len(lines):
                return ""
            nxt = _clean(lines[idx + 1])
            # Don't consume a line that is itself a known label/heading.
            if re.match(
                r"^(?:\|\s*)?(?:writers?|translators?|status|genres?|tags?|official\s+sites?|source|raws?|synopsis|summary|description|chapters?|table of contents|toc|index)\b",
                nxt,
                re.IGNORECASE,
            ):
                return ""
            return nxt

        while i < len(lines):
            line = lines[i]
            if not author:
                m = _WRITER_RE.match(line)
                if m:
                    val = _clean(m.group(1))
                    if not val:
                        val = _next_value(i)
                        if val:
                            i += 1
                    if val:
                        author = val
                    i += 1
                    continue
            if not translator:
                m = _TRANSLATOR_RE.match(line)
                if m:
                    val = _clean(m.group(1))
                    if not val:
                        val = _next_value(i)
                        if val:
                            i += 1
                    if val:
                        translator = val
                    i += 1
                    continue
            m = _STATUS_RE.match(line)
            if m and status is None:
                val = _clean(m.group(1))
                if not val:
                    val = _next_value(i)
                status = _status_of(val)

            if _SYNOPSIS_HEAD_RE.match(line):
                in_synopsis = True
                i += 1
                continue
            if in_synopsis:
                if _SYNOPSIS_STOP_RE.match(line):
                    break
                if re.match(
                    r"^(?:chapter|prologue|epilogue|side\s*story|extra|afterword)\b",
                    line,
                    re.IGNORECASE,
                ):
                    break
                if re.match(r"^advanced\s+chapters?\b", line, re.IGNORECASE):
                    break
                synopsis_lines.append(line)
            i += 1

        synopsis = "\n".join(synopsis_lines).strip()
        synopsis = re.sub(r"\n?Chapters?\s*$", "", synopsis, flags=re.IGNORECASE).strip()

        cover = self._extract_cover(body)

        if not title:
            title = page_title

        return {
            "title": title,
            "page_title": page_title,
            "author": author,
            "translator": translator,
            "synopsis": synopsis,
            "cover": cover,
            "status": status.name if status else "",
        }

    # -- catalog ------------------------------------------------------ #

    def _build_novel_page_map(self) -> dict[str, dict[str, Any]]:
        """Scan the novel list page + each TOC page to map label -> metadata."""
        known_labels = self._all_labels()
        known_lower = {t.lower() for t in known_labels}
        # keep original casing
        label_case = {t.lower(): t for t in known_labels}

        page_links = self._iter_novel_page_links()
        if not page_links:
            raise LNException(f"No novel links found on {self.base_url[0]} novel list")

        novel_map: dict[str, dict[str, Any]] = {}
        for page_slug, display_title, page_url in page_links:
            try:
                soup = self.scraper.get_soup(page_url)
            except Exception as e:
                raise LNException(f"Failed to fetch novel page {page_url}: {e}") from e
            info = self._parse_novel_page_soup(soup, page_slug, page_url)
            if not info:
                continue
            label = self._label_for_page_soup(soup, known_lower)
            if not label:
                label = self._match_label_for_page(
                    page_slug,
                    str(info.get("title") or "") or str(info.get("page_title") or ""),
                    known_lower,
                )
            if not label:
                logger.warning("No label code found for novel page %s", page_url)
                continue
            label_orig = label_case.get(label.lower(), label)
            # prefer display title from the novel list page when the page gives only the code
            title = str(info.get("title") or display_title or label_orig)
            if self._looks_like_code(title, label_orig) and display_title:
                title = display_title
            novel_map[label.lower()] = {
                "label": label_orig,
                "title": title,
                "url": self._label_url(label_orig),
                "page_slug": page_slug,
                "page_url": page_url,
                "author": str(info.get("author") or ""),
                "translator": str(info.get("translator") or ""),
                "synopsis": str(info.get("synopsis") or ""),
                "cover": str(info.get("cover") or ""),
                "status": str(info.get("status") or ""),
                "genres": list(info.get("genres") or []),
            }

        if len(novel_map) < _MIN_CATALOG:
            raise LNException(f"Only {len(novel_map)} novels resolved on {self.base_url[0]}")
        return novel_map

    def _build_catalog(self) -> list[dict[str, Any]]:
        page_map = self._build_novel_page_map()
        self._page_map = page_map
        catalog = list(page_map.values())
        catalog.sort(key=lambda r: str(r.get("title") or "").casefold())
        if len(catalog) < _MIN_CATALOG:
            raise LNException(f"Only {len(catalog)} novels on {self.base_url[0]}")
        return catalog

    def _catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            data = self._build_catalog()
            self._catalog_cache = data
            # Index for read_novel lookups.
            if self._page_map is None:
                self._page_map = {
                    str(r.get("label") or "").lower(): r for r in data if r.get("label")
                }
        return self._catalog_cache

    def _catalog_results(self) -> list[SearchResult]:
        return [
            SearchResult(
                title=str(r.get("title") or ""),
                url=str(r.get("url") or ""),
                info=str(r.get("author") or ""),
            )
            for r in self._catalog()
        ]

    def search(self, query: str) -> Iterable[SearchResult]:
        terms = [t for t in query.casefold().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog_results() if all(t in r.title.casefold() for t in terms)][
            :50
        ]

    def _label_url(self, label: str) -> str:
        return f"{self.base_url[0]}search/label/{quote(label, safe='')}"

    def _novel_label(self) -> str:
        m = re.search(r"/search/label/([^/?#]+)", self._novel_url or "")
        if not m:
            raise LNException(f"Expected a /search/label/<label> URL: {self._novel_url}")
        return unquote_plus(m.group(1))

    def _match_page_for_label(self, label: str, pages: dict[str, str]) -> str | None:
        want = label.strip().lower()
        if not want:
            return None
        for slug in pages:
            base = slug.removesuffix(".html").lower()
            if base == want or base.startswith((want + "-", want + "_")):
                return slug
        code_re = re.compile(r"^" + re.escape(want) + r"(?:$|[^a-z0-9])", re.IGNORECASE)
        for slug, title in pages.items():
            clean = self._clean_page_title(title)
            if code_re.match(clean.strip()):
                return slug
        return None

    def _find_page_info(self, label: str) -> dict[str, Any] | None:
        # in-memory map (from a previous build/scan or class-level index)
        if self._page_map is not None:
            info = self._page_map.get(label.lower())
            if info:
                return info

        # Reuse the catalog when it is already available before scanning the site.
        if self._catalog_cache is None:
            try:
                self._catalog()
            except LNException:
                logger.debug(
                    "Catalog unavailable for %s; falling back to live lookup",
                    self.base_url[0],
                )
            if self._page_map is not None:
                info = self._page_map.get(label.lower())
                if info:
                    return info

        # quick match from static pages feed
        pages = self._pages_feed()
        slug = self._match_page_for_label(label, pages)
        if slug:
            page_url = f"{self.base_url[0]}p/{slug}"
            soup = self.scraper.get_soup(page_url)
            info = self._parse_novel_page_soup(soup, slug, page_url)
            title = str(info.get("title") or pages.get(slug) or label)
            return {
                "label": label,
                "title": title,
                "url": self._label_url(label),
                "page_slug": slug,
                "page_url": page_url,
                "author": str(info.get("author") or ""),
                "translator": str(info.get("translator") or ""),
                "synopsis": str(info.get("synopsis") or ""),
                "cover": str(info.get("cover") or ""),
                "status": str(info.get("status") or ""),
                "genres": [],
            }

        # full scan (builds map in memory)
        page_map = self._build_novel_page_map()
        self._page_map = page_map
        return page_map.get(label.lower())

    def _fetch_label_entries(self, label: str) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        start = 1
        for _ in range(_MAX_FEED_PAGES):
            url = (
                f"{self.base_url[0]}feeds/posts/default/-/{quote(label, safe='')}"
                f"?alt=json&max-results={_FEED_PAGE_SIZE}&start-index={start}"
            )
            data = self.scraper.get_json(url)
            feed = data.get("feed") or {}
            batch = feed.get("entry") or []
            entries.extend(batch)
            total = int((feed.get("openSearch$totalResults") or {}).get("$t") or 0)
            start += len(batch)
            if not batch or (total and start > total):
                break
        else:
            logger.warning(
                "Stopped after %d pages of label %s: later posts not read",
                _MAX_FEED_PAGES,
                label,
            )
        entries.sort(key=_publish_order)
        return entries

    def _clean_chapter_title(self, title: str, label: str) -> str:
        t = _clean(title)
        if not t:
            return t
        label_re = re.compile(
            r"^" + re.escape(label.strip()) + r"\s*[-–—:|~]?\s*",
            re.IGNORECASE,
        )
        stripped = label_re.sub("", t).strip()
        if stripped and stripped != t:
            t = stripped
        else:
            m = _CODE_PREFIX_RE.match(t)
            if m:
                t = m.group("rest").strip()
        t = re.sub(r"\s+", " ", t).strip()
        return t or _clean(title)

    def _select_genres(self, genre_counts: dict[str, int], label_l: str) -> list[str]:
        known_lower: set[str] = set()
        if self._page_map is not None:
            known_lower = {str(k).lower() for k in self._page_map}
        known_lower.add(label_l)

        out: list[str] = []
        for term, _count in sorted(genre_counts.items(), key=lambda kv: (-kv[1], kv[0].lower())):
            tl = term.lower()
            if tl in known_lower:
                continue
            if _NON_CONTENT_LABEL_RE.match(term):
                continue
            # Skip opaque novel-code labels (all-caps tokens).
            if _is_code_label(term) and tl != label_l:
                continue
            out.append(term)
        return out

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        self._novel_url = novel.url
        label = self._novel_label()
        page_info = self._find_page_info(label)
        if not page_info:
            page_info = {
                "label": label,
                "title": label,
                "url": self._label_url(label),
                "page_slug": "",
                "page_url": "",
                "author": "",
                "translator": "",
                "synopsis": "",
                "cover": "",
                "status": "",
                "genres": [],
            }

        self._novel.title = str(page_info.get("title") or label)
        self._novel.author = str(page_info.get("author") or "")
        self._novel.synopsis = str(page_info.get("synopsis") or "")
        self._novel.cover_url = str(page_info.get("cover") or "")

        status_name = str(page_info.get("status") or "")
        self._novel.status = (
            NovelStatus[status_name]
            if status_name in NovelStatus.__members__
            else NovelStatus.unknown
        )

        translator = str(page_info.get("translator") or "").strip()
        if translator:
            self._novel.translators = [translator]

        entries = self._fetch_label_entries(label)
        if not entries:
            raise LNException(f"No posts under label {label}")

        genre_counts: dict[str, int] = {}
        label_l = label.lower()
        seen_urls: set[str] = set()
        for entry in entries:
            title = _clean(str((entry.get("title") or {}).get("$t") or ""))
            link = _alt_link(entry)
            if not link or link in seen_urls:
                continue
            if not title:
                continue
            seen_urls.add(link)

            for cat in entry.get("category") or []:
                term = str(cat.get("term") or "").strip()
                if not term or term.lower() == label_l:
                    continue
                genre_counts[term] = genre_counts.get(term, 0) + 1

            chap_title = self._clean_chapter_title(title, label)
            self._novel.chapters.append(
                Chapter(id=len(self._novel.chapters) + 1, title=chap_title, url=link, volume=1)
            )

        if not self._novel.chapters:
            raise LNException(f"No chapters found for label {label}")

        self._novel.volumes = [Volume(id=1, title="Chapters")]

        genres = self._select_genres(genre_counts, label_l)
        if genres:
            self._novel.tags = genres
        elif page_info.get("genres"):
            self._novel.tags = list(page_info["genres"])

    # -- chapter body ------------------------------------------------- #

    def _strip_promo(self, body: Any) -> None:
        body_tag = body.tag
        if not body_tag:
            return
        # Remove promo links (Ko-fi/Patreon/etc.) and their promo containers.
        for a in list(body.select("a[href]")):
            a_tag = a.tag
            if not a_tag or not a.parent:
                continue
            href = str(a.get("href") or "")
            if not _PROMO_HREF_RE.search(href):
                continue
            target: Any = a_tag
            for parent in a_tag.parents:
                if parent is body_tag:
                    break
                if not isinstance(parent, Tag) or parent.name not in {
                    "p",
                    "div",
                    "span",
                    "center",
                    "font",
                    "b",
                    "strong",
                    "small",
                }:
                    break
                text = " ".join(parent.get_text(" ", strip=True).split())
                if len(text) <= 600 or _PROMO_TEXT_RE.search(text):
                    target = parent
                else:
                    break
            if target is not None and target.parent is not None:
                target.decompose()

        # Remove promo/nav text blocks that remain.
        for el in list(body.find_all(["p", "div", "span", "center"])):
            if not el or not el.parent:
                continue
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            if len(text) <= 600 and _PROMO_TEXT_RE.search(text):
                el.decompose()
                continue
            if _is_nav_block(el):
                el.decompose()

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("div.post-body.entry-content, div.post-body")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        self._strip_promo(body)
        return self.cleaner.extract_contents(body)
