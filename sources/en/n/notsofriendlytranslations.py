"""Not So Friendly Translations (notsofriendlytranslations.wordpress.com) — a
WordPress.com blog of human fan translations (English) of Japanese/Chinese web
and light novels, read through the public WordPress.com API
(``public-api.wordpress.com/rest/v1.1/sites/<host>/``).

Novels are WordPress *pages* (index pages) whose table of contents links to the
chapter *posts* (dated). Only same-host chapter post links are kept: many
novels on the site link most or all of their chapters to other hosts (Google
Docs, other translation blogs) and those off-site chapters are not read.
Non-story pages (illustrations/character pictures) are skipped. A ``(Locked)``
TOC label is not treated as a lock by itself (labels can be stale while the post
is public); actual password-gated/locked bodies are detected at download time and
skipped. The site has no search API, so the small catalog is built once from the
pages API and cached in memory for the session.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, List
from urllib.parse import urlencode, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import html_to_lines

_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def _squash(text: Any) -> str:
    return " ".join(unescape(str(text or "")).split())


def _norm_key(text: Any) -> str:
    return " ".join(_squash(text).split()).casefold()


def _wp_photon_url(url: str) -> str:
    clean = unescape(url or "").split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


logger = logging.getLogger(__name__)

_HOST = "notsofriendlytranslations.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_PAGE_FIELDS = "ID,title,URL,slug,content,parent,type"
_POST_SCAN_FIELDS = "ID,title,URL,slug,date,type"
_MAX_PAGES = 5
_CATALOG_VERSION = 1
_MIN_CATALOG = 3

# A dated WordPress post URL on this host.
_POST_PATH_RE = re.compile(r"^/\d{4}/\d{2}/\d{2}/[^/]+/?$")

# Obvious non-novel/meta pages (site-level, not novel names).
_NON_NOVEL_PAGE_RE = re.compile(
    r"^(?:home|about(?:-us)?|contact|donat(?:e|ions)?|manga|posted|stuff"
    r"|dropped|coming-soon|advis(?:or|ory.*)|original-novel|novels?)$",
    re.IGNORECASE,
)
_NON_NOVEL_TITLE_RE = re.compile(
    r"^(?:home|about\s+us|donations?|manga|posted|stuff|dropped|coming\s+soon"
    r"|original\s+novel|welcome\b.*)$",
    re.IGNORECASE,
)

# TOC/link text markers.
_LOCKED_RE = re.compile(r"(?<!un)\blocked\b", re.IGNORECASE)
_NON_STORY_RE = re.compile(
    r"\b(?:illustrations?|character\s+pictures?|character\s+arts?|artworks?)\b",
    re.IGNORECASE,
)
_VOLUME_LABEL_RE = re.compile(r"^(?:volume|arc|book|season|part)\s+\S+", re.IGNORECASE)
_BARE_CHAPTER_SECTION_RE = re.compile(r"^(?:chapter|volume)\s+\d+\s*$", re.IGNORECASE)

# Metadata extraction.
_BY_RE = re.compile(r"\b[Bb]y\s+([A-Z][\w'.-]*(?:\s+[A-Z][\w'.-]*){0,4})\s*\)?\s*$")
_AUTHOR_LINE_RE = re.compile(r"^(?:Raw\s+)?Author\s*[:：]\s*(.+)$", re.IGNORECASE)
_ALT_LINE_RE = re.compile(
    r"^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?)\s*[:：]?\s*$", re.IGNORECASE
)
_ALT_VALUE_RE = re.compile(
    r"^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?)\s*[:：]\s*(.+)$", re.IGNORECASE
)
_STATUS_WIP_RE = re.compile(
    r"\b(?:w\.?\s*i\.?\s*p\.?|work\s+in\s+progress|ongoing)\b", re.IGNORECASE
)
_STATUS_COMPLETE_RE = re.compile(r"\b(?:completed?|finished)\b", re.IGNORECASE)
_STATUS_DROPPED_RE = re.compile(r"\b(?:dropped|cancelled|canceled|abandoned)\b", re.IGNORECASE)
_STATUS_HIATUS_RE = re.compile(r"\b(?:hiatus|on\s+hold)\b", re.IGNORECASE)

_SYN_START_RE = re.compile(r"^(?:synopsis|description|summary)\s*[:：]?\s*(.*)$", re.IGNORECASE)
_SYN_MAX = 4000
_SYN_STOP_RE = re.compile(
    r"^(?:chapter\s+list|table\s+of\s+contents|author['’\u02bc]?s?\s+box"
    r"|available\s+in\s+other\s+languages?"
    r"|chapters?\b|volume\s+\d+\b|read\s+online\b|links?\b|raw(?:\s+link)?\b)\s*[:：]?$",
    re.IGNORECASE,
)
# Numbered TOC entry (including decimals/colon titles) used as a synopsis stop.
_CHAPTER_ENTRY_RE = re.compile(
    r"^(?:chapter|episode|ch)\.?\s*\d+(?:\.\d+)?(?:\s*[:.)\(\-–—].*)?\s*$",
    re.IGNORECASE,
)
_TOC_STOP_LINE_RE = re.compile(
    r"^(?:chapter\s+list|table\s+of\s+contents|toc)\s*[:：]?$", re.IGNORECASE
)

_COVER_BAD_RE = re.compile(
    r"logo|icon|avatar|gravatar|blavatar|placeholder|site-icon|patreon|discord|paypal|button",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(r"-(\d{2,4})x(\d{2,4})(\.[a-z0-9]+)$", re.IGNORECASE)


def _norm_apos(text: str) -> str:
    """Normalize common Unicode apostrophes to ASCII for matching."""
    return text.replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")


def _slug(text: str) -> str:
    return urlparse(text or "").path.rstrip("/").rsplit("/", 1)[-1]


def _img_url(src: str) -> str | None:
    clean = unescape((src or "").strip()).split("?")[0]
    if not clean:
        return None
    if _COVER_BAD_RE.search(clean):
        return None
    # Skip tiny icon-sized images like 150x150.
    sm = _SIZE_RE.search(clean)
    if sm:
        w, h = int(sm.group(1)), int(sm.group(2))
        if w <= 200 and h <= 200:
            return None
    if re.search(r"\.(?:jpe?g|png|webp|gif)$", clean, re.IGNORECASE):
        return _wp_photon_url(clean)
    return None


def _is_post_url(url: str) -> bool:
    try:
        p = urlparse(url or "")
    except ValueError:
        return False
    host = (p.hostname or "").lower()
    if host not in {_HOST, "www." + _HOST}:
        return False
    return bool(_POST_PATH_RE.match(p.path or ""))


def _normalize_post_url(url: str) -> str:
    p = urlparse(url or "")
    path = p.path or "/"
    if not path.endswith("/"):
        path += "/"
    return f"https://{_HOST}{path}"


def _lines_from_html(html: str) -> list[str]:
    return html_to_lines(html or "")


def _status_from_text(*parts: str) -> NovelStatus | None:
    text = " ".join(p for p in parts if p)
    if not text:
        return None
    if _STATUS_DROPPED_RE.search(text):
        return NovelStatus.cancelled
    if _STATUS_HIATUS_RE.search(text):
        return NovelStatus.hiatus
    if _STATUS_COMPLETE_RE.search(text):
        return NovelStatus.completed
    if _STATUS_WIP_RE.search(text):
        return NovelStatus.ongoing
    return None


def _is_meta_line(text: str) -> bool:
    return bool(
        re.match(
            r"^(?:Raw\s+)?Author\s*[:：]|^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?)\s*[:：]?"
            r"|^Available\s+in\s+Other\s+Languages?\s*[:：]?$|^Characters?\s*[:：]"
            r"|^Status\s*[:：]|^Genre\s*[:：]|^Tags?\s*[:：]|^Source\s*[:：]"
            r"|^Translator\s*[:：]|^Raws?\s*[:：]",
            text,
            re.IGNORECASE,
        )
    )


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


def _is_locked_body(html: str) -> bool:
    """True when the post body is a real lock gate, not story text."""
    if not html or not html.strip():
        return False
    lower = html.lower()
    if "post-password-form" in lower or "pwbox-" in lower:
        return True
    text = _squash(re.sub(r"<[^>]+>", " ", html))
    if not text:
        return False
    if _LOCKED_BODY_RE.search(text):
        return True
    # Short gated notice (no real story content).
    return len(text) < 300 and bool(_SHORT_LOCK_RE.search(text))


def _is_boilerplate_line(text: str) -> bool:
    low = text.casefold().strip()
    if not low:
        return True
    low_norm = _norm_apos(low)
    if low_norm.startswith(("author's box", "authors box")):
        return True
    if low_norm.startswith("editor") and len(text) < 40:
        return True
    if low_norm in {"editors", "editor", "translator", "translators"}:
        return True
    if low_norm.startswith(("( website )", "( patreon )", "( discord )")):
        return True
    if low_norm.startswith("patreon") and len(text) < 120:
        return True
    if "posted an hour early" in low or "join my discord" in low:
        return True
    return bool(low_norm.startswith("click icon"))


def _extract_synopsis(soup: Any) -> str | None:
    blocks: list[tuple[str, str]] = []  # (kind, text)
    for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li"]):
        text = _squash(el.get_text(" ", strip=True))
        if not text:
            continue
        has_chapter_link = False
        has_any_link = False
        for a in el.find_all("a", href=True):
            has_any_link = True
            if _is_post_url(str(a.get("href") or "")):
                has_chapter_link = True
                break
        if has_chapter_link:
            kind = "link"
        elif has_any_link:
            kind = "linked"
        else:
            kind = el.name
        blocks.append((kind, text))

    start_idx: int | None = None
    first_line: str | None = None
    for i, (kind, text) in enumerate(blocks):
        if kind == "link":
            continue
        m = re.search(r"(?:synopsis|description|summary)\s*[:：]\s*", text, re.IGNORECASE)
        if m:
            rest = _squash(text[m.end() :])
            start_idx = i
            first_line = rest
            break
        if re.match(r"^(?:synopsis|description|summary)\s*[:：]?\s*$", text, re.IGNORECASE):
            start_idx = i
            first_line = ""
            break

    collecting = start_idx is not None
    out: list[str] = []
    if collecting and first_line:
        out.append(first_line)

    if start_idx is not None:
        for kind, text in blocks[start_idx + 1 :]:
            if kind == "link":
                break
            if kind == "linked" and _CHAPTER_ENTRY_RE.match(text):
                break
            if _SYN_STOP_RE.match(text) or _TOC_STOP_LINE_RE.match(text):
                break
            if _CHAPTER_ENTRY_RE.match(text):
                break
            if _VOLUME_LABEL_RE.match(text) and len(text) < 60:
                break
            if _BARE_CHAPTER_SECTION_RE.match(text):
                break
            if _is_boilerplate_line(text):
                low = _norm_apos(text.casefold())
                if (
                    low.startswith(
                        (
                            "author's box",
                            "authors box",
                            "( website",
                            "( patreon",
                            "( discord",
                        )
                    )
                    or "patreon" in low
                ):
                    break
                continue
            if _is_meta_line(text):
                continue
            if len(text) < 2:
                continue
            out.append(text)
            if sum(len(x) for x in out) > 4000:
                break
    else:
        seen_meta = False
        skip_alt_value = False
        for kind, text in blocks:
            if kind == "link":
                if out:
                    break
                continue
            if kind == "linked" and _CHAPTER_ENTRY_RE.match(text):
                if out:
                    break
                continue
            if _TOC_STOP_LINE_RE.match(text) or _SYN_STOP_RE.match(text):
                if out:
                    break
                continue
            if _CHAPTER_ENTRY_RE.match(text):
                if out:
                    break
                continue
            if _VOLUME_LABEL_RE.match(text) and len(text) < 60:
                if out:
                    break
                continue
            if _BARE_CHAPTER_SECTION_RE.match(text):
                if out:
                    break
                continue
            if _is_boilerplate_line(text):
                if out:
                    break
                continue
            if _is_meta_line(text):
                seen_meta = True
                if re.match(
                    r"^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?|Available\s+in\s+Other\s+Languages?)\s*[:：]?\s*$",
                    text,
                    re.IGNORECASE,
                ):
                    skip_alt_value = True
                continue
            if skip_alt_value:
                # This line is the value of a label-only metadata line.
                skip_alt_value = False
                continue
            if kind == "h1":
                continue
            if len(text) < 25 and not seen_meta and not out:
                continue
            if re.match(
                r"^\((?:W\.?\s*I\.?\s*P\.?|Ongoing|Completed|Dropped|Hiatus)\)\s*$",
                text,
                re.IGNORECASE,
            ):
                continue
            out.append(text)
            if sum(len(x) for x in out) > 4000:
                break

    cleaned: list[str] = []
    for line in out:
        line = re.sub(
            r"^\((?:W\.?\s*I\.?\s*P\.?|Ongoing|Completed|Dropped|Hiatus)\)\s*",
            "",
            line,
            flags=re.IGNORECASE,
        ).strip()
        if not line:
            continue
        if _is_boilerplate_line(line):
            if cleaned:
                break
            continue
        cleaned.append(line)

    result = "\n".join(cleaned).strip()
    result = re.sub(
        r"\n*(?:Author['’\u02bc]?s?\s+Box|Editors?)\s*$",
        "",
        result,
        flags=re.IGNORECASE,
    ).strip()
    if len(result) < 10:
        return None
    return result[:_SYN_MAX]


class NotSoFriendlyTranslationsCrawler(CrawlerTemplate):
    base_url = ["https://notsofriendlytranslations.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._pages_cache: list[dict[str, Any]] | None = None
        self._posts_cache: list[dict[str, Any]] | None = None
        self._known_post_slugs: set[str] | None = None
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._post_body_cache: dict[str, str] = {}

    # -- API ------------------------------------------------------------- #

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = _API + path
        if params:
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

    def _fetch_posts_meta(self) -> list[dict[str, Any]]:
        if self._posts_cache is not None:
            return self._posts_cache
        posts: list[dict[str, Any]] = []
        for offset in range(0, _MAX_PAGES * 100, 100):
            data = self._get(
                "/posts/",
                {
                    "number": 100,
                    "offset": offset,
                    "order": "ASC",
                    "fields": _POST_SCAN_FIELDS,
                },
            )
            batch = [p for p in (data.get("posts") or []) if isinstance(p, dict) and p.get("URL")]
            if not batch and offset == 0:
                raise LNException(f"No posts on {_HOST}")
            posts.extend(batch)
            found = int(data.get("found") or 0)
            if not batch or len(posts) >= found or len(batch) < 100:
                break
        else:
            raise LNException(f"More than {_MAX_PAGES * 100} posts on {_HOST}")
        self._posts_cache = posts
        return posts

    def _known_post_slugs_set(self) -> set[str]:
        if self._known_post_slugs is not None:
            return self._known_post_slugs
        self._known_post_slugs = {_slug(str(p.get("URL") or "")) for p in self._fetch_posts_meta()}
        self._known_post_slugs.discard("")
        return self._known_post_slugs

    def _fetch_post_content(self, url: str) -> str:
        cached = self._post_body_cache.get(url)
        if cached is not None:
            return cached
        slug = _slug(url)
        if not slug:
            raise LNException(f"Cannot resolve chapter slug: {url}")
        data = self._get(
            f"/posts/slug:{slug}",
            {"fields": "ID,title,URL,content,slug,type"},
        )
        if not isinstance(data, dict) or not data.get("ID"):
            raise LNException(f"Chapter post not found: {url}")
        content = str(data.get("content") or "")
        self._post_body_cache[url] = content
        return content

    # -- page / novel helpers -------------------------------------------- #

    def _is_novel_page(self, page: dict[str, Any]) -> bool:
        slug = str(page.get("slug") or "").strip().lower()
        title = _squash(str(page.get("title") or ""))
        if not slug or not title:
            return False
        if _NON_NOVEL_PAGE_RE.match(slug) or _NON_NOVEL_TITLE_RE.match(title):
            return False
        content = str(page.get("content") or "")
        if len(_squash(self.scraper.make_soup(content).get_text(" ", strip=True))) < 20:
            return False
        return bool(self._extract_chapter_links(content))

    def _extract_chapter_links(self, html: str) -> list[tuple[str, str, str | None]]:
        """Return (url, title, volume_label) in TOC order."""
        soup = self.scraper.make_soup(html or "")
        known = self._known_post_slugs_set()
        seen: set[str] = set()
        items: list[tuple[str, str, str | None]] = []
        current_volume: str | None = None

        for el in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li"]):
            a_tags = el.find_all("a", href=True)
            text = _squash(el.get_text(" ", strip=True))
            if not a_tags and text:
                if (_VOLUME_LABEL_RE.match(text) or _BARE_CHAPTER_SECTION_RE.match(text)) and len(
                    text
                ) <= 60:
                    current_volume = text
                continue

            for a in a_tags:
                href = str(a.get("href") or "").strip()
                if not _is_post_url(href):
                    continue
                url = _normalize_post_url(href)
                slug = _slug(url)
                if not slug or slug not in known:
                    continue
                if url in seen:
                    continue
                label = _squash(a.get_text(" ", strip=True))
                if not label:
                    continue
                if _NON_STORY_RE.search(label):
                    continue
                seen.add(url)
                items.append((url, label, current_volume))
        return items

    def _page_title(self, page: dict[str, Any]) -> str:
        title = _squash(str(page.get("title") or ""))
        title = re.sub(
            r"\s*\((?:W\.?\s*I\.?\s*P\.?|Work\s+in\s+Progress)\)\s*$",
            "",
            title,
            flags=re.IGNORECASE,
        ).strip()
        return title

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
            if url:
                return url
        return None

    def _page_author(self, page: dict[str, Any], soup: Any) -> str | None:
        lines = _lines_from_html(str(page.get("content") or ""))
        for line in lines[:40]:
            m = _AUTHOR_LINE_RE.match(line)
            if m:
                value = _squash(m.group(1))
                value = re.sub(r"^by\s+", "", value, flags=re.IGNORECASE).strip()
                if value and value.casefold() not in {
                    "n/a",
                    "na",
                    "none",
                    "unknown",
                    "-",
                }:
                    return value
        h1 = soup.find("h1")
        if h1:
            h1_text = _squash(h1.get_text(" ", strip=True))
            m = _BY_RE.search(h1_text)
            if m:
                name = _squash(m.group(1))
                if name and len(name) < 80:
                    return name
        for line in lines[:10]:
            m = re.search(r"\(By\s+([^)]+)\)", line)
            if m:
                name = _squash(m.group(1))
                if name and len(name) < 80:
                    return name
        return None

    def _page_status(self, page: dict[str, Any]) -> NovelStatus | None:
        title = _squash(str(page.get("title") or ""))
        lines = _lines_from_html(str(page.get("content") or ""))[:10]
        return _status_from_text(title, " ".join(lines))

    def _page_alt_titles(self, soup: Any) -> list[str]:
        alts: list[str] = []
        lines = _lines_from_html(str(soup))
        for i, line in enumerate(lines):
            m = _ALT_VALUE_RE.match(line)
            if m:
                value = _squash(m.group(1))
                if value:
                    alts.extend(
                        [_squash(x) for x in re.split(r"\s*/\s*|\s*;\s*", value) if _squash(x)]
                    )
                continue
            if _ALT_LINE_RE.match(line):
                for nxt in lines[i + 1 : i + 3]:
                    if not nxt or _is_meta_line(nxt) or _SYN_START_RE.match(nxt):
                        break
                    if len(nxt) > 250:
                        break
                    alts.extend(
                        [_squash(x) for x in re.split(r"\s*/\s*|\s*;\s*", nxt) if _squash(x)]
                    )
                    break
                break
        seen: set[str] = set()
        out: list[str] = []
        for a in alts:
            k = a.casefold()
            if k and k not in seen:
                seen.add(k)
                out.append(a)
        return out

    # -- catalog --------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, Any]]:
        novels: list[dict[str, Any]] = []
        for page in self._fetch_pages():
            if not self._is_novel_page(page):
                continue
            soup = self.scraper.make_soup(str(page.get("content") or ""))
            title = self._page_title(page)
            if not title:
                continue
            status = self._page_status(page)
            novels.append(
                {
                    "title": title,
                    "url": str(page.get("URL") or ""),
                    "slug": str(page.get("slug") or ""),
                    "cover": self._page_cover(soup),
                    "author": self._page_author(page, soup),
                    "status": status.value if status else None,
                }
            )
        if len(novels) < _MIN_CATALOG:
            raise LNException(f"Only {len(novels)} novels on {self.scraper.origin}")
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

    def search(self, query: str) -> List[SearchResult]:
        q = _norm_key(query)
        if not q:
            return []
        tokens = [t for t in q.split() if t]
        if not tokens:
            return []
        results: list[SearchResult] = []
        for item in self._catalog_results():
            hay = _norm_key(item.title)
            if all(t in hay for t in tokens):
                results.append(item)
        return results

    # -- novel / chapters ------------------------------------------------ #

    def _find_page(self, url: str) -> dict[str, Any] | None:
        want = _slug(url)
        want_url = url.rstrip("/")
        for page in self._fetch_pages():
            page_url = str(page.get("URL") or "").rstrip("/")
            page_slug = str(page.get("slug") or "")
            if page_url == want_url or page_slug == want:
                return page
        # Try fetching directly by slug as a page.
        if want:
            data = self._get(
                f"/posts/slug:{want}",
                {"type": "page", "fields": _PAGE_FIELDS},
            )
            if isinstance(data, dict) and data.get("ID"):
                return data
        return None

    def read_novel(self, novel: Novel) -> None:
        page = self._find_page(novel.url)
        if not page:
            raise LNException(f"No novel page found for {novel.url}")

        content = str(page.get("content") or "")
        soup = self.scraper.make_soup(content)

        title = self._page_title(page)
        if not title:
            raise LNException(f"Novel page has no title: {novel.url}")
        novel.title = title
        novel.author = self._page_author(page, soup) or ""
        novel.cover_url = self._page_cover(soup) or ""
        novel.synopsis = _extract_synopsis(soup) or ""

        alts = self._page_alt_titles(soup)
        if alts:
            novel.alternative_titles = alts

        status = self._page_status(page)
        novel.status = status.value if status is not None else NovelStatus.unknown.value

        links = self._extract_chapter_links(content)
        if not links:
            raise LNException(f"No on-site chapter links found for {novel.url}")

        vol_ids: dict[str, int] = {}

        def ensure_volume(label: str | None) -> int:
            key = label or "__default__"
            if key in vol_ids:
                return vol_ids[key]
            vid = len(vol_ids) + 1
            vol_ids[key] = vid
            title_ = label if label else ("Chapters" if novel.volumes else novel.title)
            novel.add_volume(id=vid, title=title_)
            return vid

        for url, ch_title, vol_label in links:
            vid = ensure_volume(vol_label)
            novel.add_chapter(
                id=len(novel.chapters) + 1,
                url=url,
                title=ch_title,
                volume=vid,
            )

    def download_chapter(self, chapter: Chapter) -> None:
        content = self._fetch_post_content(chapter.url)
        if content.strip() and _is_locked_body(content):
            logger.info("Skipping locked chapter body: %s", chapter.url)
            raise LNException(chapter.url)
        if not content.strip():
            # Fallback to fetching the actual page HTML.
            soup = self.scraper.get_soup(chapter.url)
            tag = soup.select_one("div.entry-content, .wp-block-post-content, article")
            if tag is None:
                raise LNException(f"No chapter body at {chapter.url}")
            if _is_locked_body(str(tag)):
                logger.info("Skipping locked chapter body: %s", chapter.url)
                raise LNException(chapter.url)
            chapter.body = self.cleaner.extract_contents(tag)
            return
        soup = self.scraper.make_soup(content)
        # API content is the post body HTML fragment.
        body = soup.select_one("body") or soup
        # Drop common trailing promo/share junk.
        for junk in body.select(
            ".sharedaddy, .jp-relatedposts, .wpcnt, #jp-post-flair, "
            ".wp-block-buttons, .wp-block-jetpack-subscriptions"
        ):
            junk.decompose()
        # Remove "Author's Box" / editor/patreon/discord tail blocks.
        for el in list(body.find_all(["p", "h2", "h3", "h4", "div"])):
            text = _squash(el.get_text(" ", strip=True)).casefold()
            if not text:
                continue
            if _norm_apos(text).startswith(("author's box", "authors box")):
                if el.tag is not None:
                    for sib in list(el.tag.find_all_next()):
                        sib.decompose()
                el.decompose()
                break
            if text.startswith("( website )not so friendly translations"):
                if el.tag is not None:
                    for sib in list(el.tag.find_all_next()):
                        sib.decompose()
                el.decompose()
                break
            nxt = el.next_sibling
            if text in {"editors", "editor"} and nxt and nxt.name == "ul":
                if el.tag is not None:
                    for sib in list(el.tag.find_all_next()):
                        sib.decompose()
                if nxt:
                    nxt.decompose()
                el.decompose()
                break
        # Remove nav-only paragraphs (e.g. "<<Previous Next>>").
        nav_re = re.compile(
            r"^(?:[<«]+\s*)?(?:previous|prev|next)(?:\s*[|/]?\s*(?:previous|prev|next|chapter))*"
            r"(?:\s*[>»]+)?\s*$",
            re.IGNORECASE,
        )
        for el in list(body.find_all(["p", "div", "span"])):
            t = _squash(el.get_text(" ", strip=True))
            if t and nav_re.match(t):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(body)
