"""Nirellav Translations (nirellavtranslation.wordpress.com) — a WordPress.com
blog of fan translations (English) of Korean romance/fantasy web and light
novels, read through the public WordPress.com API
(``public-api.wordpress.com/rest/v1.1/sites/<host>/``).

Novels are WordPress *pages* (index pages) whose table of contents links to the
chapter *posts* (dated). Only same-host chapter post links that resolve to real
posts are kept: index-only links whose URL is stale are resolved by slug, and
dead/off-site links are skipped. Non-story pages (home/contact/library/project
lists/coming-soon) are excluded.

A ``(Locked)`` TOC label is not trusted; actual password-gated/locked bodies are
detected at download time (``has_password`` / ``post-password-form``) and
skipped. The site has no search API, so the catalog is built once from the pages
and posts APIs and cached in memory for the session.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, List
from urllib.parse import unquote, urlencode, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import html_to_lines

_WP_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def _squash(text: str | None) -> str:
    return " ".join(unescape(text or "").split())


def _norm_key(text: str | None) -> str:
    return " ".join(_squash(text).split()).casefold()


def _wp_photon_url(url: str) -> str:
    clean = unescape(url or "").split("?")[0]
    m = _WP_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


logger = logging.getLogger(__name__)

_HOST = "nirellavtranslation.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_PAGE_FIELDS = "ID,title,URL,slug,content,parent,type"
_POST_SCAN_FIELDS = "ID,title,URL,slug,date,categories,type,password"
_MAX_PAGES = 10
_CATALOG_VERSION = 1
_MIN_CATALOG = 3

# A dated WordPress post URL on this host.
_POST_PATH_RE = re.compile(r"^/\d{4}/\d{2}/\d{2}/[^/]+/?$")

# Obvious non-novel/meta pages (site-level, not novel names).
_NON_NOVEL_PAGE_RE = re.compile(
    r"^(?:home|about(?:-us)?|contact(?:-me)?|donat(?:e|ions)?|support|blog(?:-\d+)?"
    r"|library|main-projects?|dropped-projects?|projects?|posted|stuff"
    r"|dropped|coming-soon|advis(?:or|ory.*)|original-novel|novels?)$",
    re.IGNORECASE,
)
_NON_NOVEL_TITLE_RE = re.compile(
    r"^(?:home|about\s+us|contact\s*(?:me|us)?|donations?|library|main\s+projects?"
    r"|dropped\s+projects?|posted|stuff|dropped|coming\s+soon"
    r"|original\s+novel|welcome\b.*)$",
    re.IGNORECASE,
)

# TOC/link text markers.
_NON_STORY_RE = re.compile(
    r"\b(?:illustrations?|character\s+pictures?|character\s+arts?|artworks?)\b",
    re.IGNORECASE,
)
_VOLUME_LABEL_RE = re.compile(
    r"^(?:(?:volume|arc|book|season|part)\s+\S+"
    r"|(?:special\s+|if\s+)?side\s+story\b.*"
    r"|extra(?:\s+story)?\b.*)$",
    re.IGNORECASE,
)
_BARE_CHAPTER_SECTION_RE = re.compile(r"^(?:chapter|volume)\s+\d+\s*$", re.IGNORECASE)

# Metadata extraction.
_AUTHOR_LINE_RE = re.compile(r"^(?:Raw\s+)?Author\s*[:：]\s*(.+)$", re.IGNORECASE)
_ALT_VALUE_RE = re.compile(
    r"^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?|"
    r"Associated\s+Names?|Also\s+Known\s+As|AKA\b|Other\s+Names?"
    r"|Original\s+(?:Titles?|Names?)|Native\s+Titles?)\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)
_ALT_LINE_RE = re.compile(
    r"^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?|"
    r"Associated\s+Names?|Also\s+Known\s+As|Other\s+Names?"
    r"|Original\s+(?:Titles?|Names?)|Native\s+Titles?)\s*[:：]?\s*$",
    re.IGNORECASE,
)
_STATUS_WIP_RE = re.compile(
    r"\b(?:w\.?\s*i\.?\s*p\.?|work\s+in\s+progress|ongoing)\b", re.IGNORECASE
)
_STATUS_COMPLETE_RE = re.compile(r"\b(?:completed?|finished)\b", re.IGNORECASE)
_STATUS_DROPPED_RE = re.compile(r"\b(?:dropped|cancelled|canceled|abandoned)\b", re.IGNORECASE)
_STATUS_HIATUS_RE = re.compile(r"\b(?:hiatus|on\s+hold)\b", re.IGNORECASE)

_SYN_MAX = 4000
_SYN_STOP_RE = re.compile(
    r"^(?:chapter\s+list|table\s+of\s+contents|author['’\u02bc]?s?\s+box"
    r"|available\s+in\s+other\s+languages?"
    r"|chapters?\b|volume\s+\d+\b|read\s+online\b|links?\b|raw(?:\s+link)?\b)\s*[:：]?$",
    re.IGNORECASE,
)
_CHAPTER_ENTRY_RE = re.compile(
    r"^(?:chapter|episode|ch)\.?\s*\d+(?:\.\d+)?(?:\s*[:.)\(\-–—].*)?\s*$",
    re.IGNORECASE,
)
_TOC_STOP_LINE_RE = re.compile(
    r"^(?:chapter\s+list|table\s+of\s+contents|toc)\s*[:：]?$", re.IGNORECASE
)

_COVER_BAD_RE = re.compile(
    r"logo|icon|avatar|gravatar|blavatar|placeholder|site-icon|"
    r"patreon|discord|paypal|button|kofi|ko-fi|buymeacoffee|buy-me-a-coffee|"
    r"donat(?:e|ion)|support-button|become-a-patron",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(r"-(\d{2,4})x(\d{2,4})(\.[a-z0-9]+)$", re.IGNORECASE)

_META_LINE_RE = re.compile(
    r"^(?:Raw\s+)?Author\s*[:：]|^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?|"
    r"Associated\s+Names?|Also\s+Known\s+As|Other\s+Names?|"
    r"Original\s+(?:Titles?|Names?)|Native\s+Titles?)\s*[:：]?"
    r"|^Available\s+in\s+Other\s+Languages?\s*[:：]?$|^Characters?\s*[:：]"
    r"|^Status\s*[:：]|^Genre\s*[:：]|^Tags?\s*[:：]|^Source\s*[:：]"
    r"|^Translator\s*[:：]|^Raws?\s*[:：]|^Rating\s*[:：]|^Warning\s*[:：]"
    r"|^Novel\s*Updates?\s*[:：]",
    re.IGNORECASE,
)

# Age-rating tokens sometimes appear in the trailing genre/label line.
_AGE_RATING_TOKEN_RE = re.compile(
    r"^(?:R\s*-?\s*\d{1,2}|PG\s*-?\s*\d{1,2}|NC\s*-?\s*\d{1,2}|(?:1[0-9]|[2-9])\+)$",
    re.IGNORECASE,
)

# Chapter body cleaning: trailing nav/credit/promo lines.
_NAV_RE = re.compile(
    r"^(?:[<«]+\s*)?(?:previous|prev|next|back|home|toc|table\s+of\s+contents)"
    r"(?:\s*(?:chapter)?\s*[|/]\s*(?:previous|prev|next|back|home|toc|table\s+of\s+contents)"
    r"(?:\s*chapter)?)*"
    r"(?:\s*[>»]+)?\s*$",
    re.IGNORECASE,
)
# "Back TOC Next" / "TOC NEXT" / "BACK TOC NEXT" compact nav tokens.
_COMPACT_NAV_RE = re.compile(
    r"^(?:(?:back|prev(?:ious)?|next|toc|table\s+of\s+contents|home)\s*){2,}$",
    re.IGNORECASE,
)
# Repeated site promo/credit lines in bodies.
_PROMO_LINE_RE = re.compile(
    r"^(?:\( ?website ?\)|\( ?patreon ?\)|\( ?discord ?\)|"
    r"not\s+so\s+friendly\s+translations|nirellav\s+translations?)\b",
    re.IGNORECASE,
)


def _norm_apos(text: str) -> str:
    """Normalize common Unicode apostrophes to ASCII for matching."""
    return text.replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")


def _slug(text: str) -> str:
    return unquote(urlparse(text or "").path).rstrip("/").rsplit("/", 1)[-1].lower()


def _norm_path(url: str) -> str:
    try:
        p = urlparse(url or "")
    except ValueError:
        return ""
    path = (p.path or "/").rstrip("/").lower()
    return path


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
    return bool(_META_LINE_RE.match(text))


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


def _cat_slugs(item: dict[str, Any]) -> list[str]:
    cats = item.get("categories")
    if isinstance(cats, dict):
        out: list[str] = []
        for c in cats.values():
            if isinstance(c, dict) and c.get("slug"):
                out.append(str(c.get("slug") or "").lower())
        return out
    if isinstance(cats, list):
        return [
            str(c.get("slug") or "").lower() for c in cats if isinstance(c, dict) and c.get("slug")
        ]
    return []


class NirellavTranslationCrawler(CrawlerTemplate):
    base_url = ["https://nirellavtranslation.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._pages_cache: list[dict[str, Any]] | None = None
        self._posts_cache: list[dict[str, Any]] | None = None
        self._posts_by_slug: dict[str, dict[str, Any]] | None = None
        self._posts_by_path: dict[str, dict[str, Any]] | None = None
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
        self._posts_by_slug = None
        self._posts_by_path = None
        return posts

    def _post_index(
        self,
    ) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        if self._posts_by_slug is None or self._posts_by_path is None:
            by_slug: dict[str, dict[str, Any]] = {}
            by_path: dict[str, dict[str, Any]] = {}
            ambiguous_slugs: set[str] = set()
            for post in self._fetch_posts_meta():
                slug = str(post.get("slug") or "").lower().strip()
                if slug:
                    if slug in ambiguous_slugs:
                        pass
                    elif slug in by_slug:
                        ambiguous_slugs.add(slug)
                        by_slug.pop(slug, None)
                    else:
                        by_slug[slug] = post
                path = _norm_path(str(post.get("URL") or ""))
                if path and path not in by_path:
                    by_path[path] = post
            self._posts_by_slug = by_slug
            self._posts_by_path = by_path
        return self._posts_by_slug, self._posts_by_path

    def _resolve_post(self, url: str) -> dict[str, Any] | None:
        """Resolve a TOC link URL to a scanned post (canonical path first, then slug)."""
        by_slug, by_path = self._post_index()
        path = _norm_path(url)
        if path:
            post = by_path.get(path)
            if post is not None:
                return post
        slug = _slug(url)
        if slug:
            return by_slug.get(slug)
        return None

    def _fetch_post_content(self, post: dict[str, Any]) -> str:
        post_id = post.get("ID")
        cache_key = str(post_id) if post_id else str(post.get("URL") or "")
        if not cache_key:
            raise LNException("Cannot resolve chapter post id")
        cached = self._post_body_cache.get(cache_key)
        if cached is not None:
            return cached
        if not post_id:
            raise LNException(f"Cannot fetch chapter post without ID: {cache_key}")
        data = self._get(
            f"/posts/{post_id}",
            {"fields": "ID,title,URL,content,slug,type,password"},
        )
        if not isinstance(data, dict) or not data.get("ID"):
            raise LNException(f"Chapter post not found: {cache_key}")
        if data.get("password"):
            raise LNException(f"Password-protected chapter: {data.get('URL') or cache_key}")
        content = str(data.get("content") or "")
        self._post_body_cache[cache_key] = content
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
        return bool(self._extract_chapter_links(content, page_url=str(page.get("URL") or "")))

    def _extract_chapter_links(
        self, html: str, *, page_url: str = ""
    ) -> list[tuple[str, str, str | None]]:
        """Return (url, title, volume_label) in TOC order."""
        soup = self.scraper.make_soup(html or "")
        seen: set[str] = set()
        items: list[tuple[str, str, str | None]] = []
        current_volume: str | None = None
        skipped_unresolved = 0
        skipped_locked = 0

        for el in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li"]):
            a_tags = el.find_all("a", href=True)
            text = _squash(el.get_text(" ", strip=True))
            if not a_tags and text:
                if (_VOLUME_LABEL_RE.match(text) or _BARE_CHAPTER_SECTION_RE.match(text)) and len(
                    text
                ) <= 80:
                    current_volume = text.rstrip(":").strip() or text
                continue

            if a_tags and text:
                # Volume label may appear in the same element as chapter links.
                pre_text = ""
                for child in el.contents:
                    if not isinstance(child, str) and child.name == "a":
                        break
                    if isinstance(child, str):
                        pre_text += child
                    else:
                        pre_text += child.get_text(" ", strip=True)
                pre_text = _squash(pre_text).rstrip(":| ").strip()
                if (
                    pre_text
                    and len(pre_text) <= 80
                    and (
                        _VOLUME_LABEL_RE.match(pre_text) or _BARE_CHAPTER_SECTION_RE.match(pre_text)
                    )
                ):
                    current_volume = pre_text

            for a in a_tags:
                href = str(a.get("href") or "").strip()
                if not _is_post_url(href):
                    continue
                post = self._resolve_post(href)
                if post is None:
                    skipped_unresolved += 1
                    continue
                if post.get("password"):
                    skipped_locked += 1
                    continue
                url = str(post.get("URL") or "").strip() or _normalize_post_url(href)
                dedupe = _norm_path(url)
                if not dedupe or dedupe in seen:
                    continue
                label = _squash(a.get_text(" ", strip=True))
                if not label:
                    continue
                if _NON_STORY_RE.search(label):
                    continue
                seen.add(dedupe)
                items.append((url, label, current_volume))
        if skipped_unresolved or skipped_locked:
            ctx = page_url or self.novel_url or ""
            logger.info(
                "Skipped TOC links%s: %d unresolved, %d locked/password-protected (kept %d)",
                f" for {ctx}" if ctx else "",
                skipped_unresolved,
                skipped_locked,
                len(items),
            )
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
            classes = img.get("class") or []
            if "wp-block-cover__image-background" in str(classes):
                continue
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
        for line in lines[:60]:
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
            m = re.search(r"\(By\s+([^)]+)\)", h1_text)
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
                if value and value.casefold() not in {"n/a", "none", "unknown", "-"}:
                    alts.extend(
                        [
                            _squash(x)
                            for x in re.split(r"\s*/\s*|\s*;\s*|\s*\|\s*", value)
                            if _squash(x)
                        ]
                    )
                continue
            if _ALT_LINE_RE.match(line):
                for nxt in lines[i + 1 : i + 4]:
                    if not nxt or _is_meta_line(nxt) or _SYN_STOP_RE.match(nxt):
                        break
                    if len(nxt) > 300:
                        break
                    alts.extend(
                        [
                            _squash(x)
                            for x in re.split(r"\s*/\s*|\s*;\s*|\s*\|\s*", nxt)
                            if _squash(x)
                        ]
                    )
                    break
                break
        seen: set[str] = set()
        out: list[str] = []
        for alt in alts:
            key = alt.casefold()
            if key and key not in seen:
                seen.add(key)
                out.append(alt)
        return out

    def _page_genres(self, soup: Any) -> list[str]:
        lines = _lines_from_html(str(soup))
        for line in reversed(lines[-12:]):
            if not line or len(line) > 200:
                continue
            if _is_meta_line(line):
                continue
            if _CHAPTER_ENTRY_RE.match(line):
                continue
            if re.search(r"https?://", line, re.IGNORECASE):
                continue
            # A genre line is a short comma-separated list of labels.
            parts = [p.strip() for p in re.split(r"\s*,\s*", line) if p.strip()]
            if len(parts) < 2:
                continue
            if any(len(p) > 40 for p in parts):
                continue
            if any(_CHAPTER_ENTRY_RE.match(p) for p in parts):
                continue
            # Avoid sentences / prose.
            if re.search(r"[.!?]\s*$", line):
                continue
            if any(re.search(r"[.!?].+\w", p) for p in parts):
                continue
            # Genre labels are short (1-5 words) and not prose fragments.
            if any(len(p.split()) > 5 for p in parts):
                continue
            # Most tokens should look like short labels.
            if not all(re.search(r"[A-Za-z]", p) for p in parts):
                continue
            # Reject lines that look like quotes or dialogue.
            if re.search(r"[\"“”\[\]()]", line):
                # Allow rating-like tokens such as R-15 / R18.
                cleaned = re.sub(r"\bR-?\d{1,2}\b", "", line)
                if re.search(r"[\"“”\[\]()]", cleaned):
                    continue
            seen: set[str] = set()
            out: list[str] = []
            for p in parts:
                if _AGE_RATING_TOKEN_RE.match(p):
                    continue
                k = p.casefold()
                if k and k not in seen:
                    seen.add(k)
                    out.append(p)
            if len(out) < 2:
                continue
            return out
        return []

    def _extract_synopsis(self, soup: Any) -> str | None:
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
                kind = str(el.name)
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
                if _VOLUME_LABEL_RE.match(text) and len(text) < 80:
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
                if sum(len(x) for x in out) > _SYN_MAX:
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
                if _VOLUME_LABEL_RE.match(text) and len(text) < 80:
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
                        r"^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?|"
                        r"Associated\s+Names?|Also\s+Known\s+As|Other\s+Names?"
                        r"|Original\s+(?:Titles?|Names?)|Native\s+Titles?"
                        r"|Available\s+in\s+Other\s+Languages?)\s*[:：]?\s*$",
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
                if sum(len(x) for x in out) > _SYN_MAX:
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

    # -- catalog --------------------------------------------------------- #

    def _build_catalog(self) -> list[dict[str, Any]]:
        # Ensure post index is ready so TOC link resolution works.
        self._fetch_posts_meta()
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
                    "page_id": page.get("ID"),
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

    def _find_page_by_id(self, page_id: Any) -> dict[str, Any] | None:
        if page_id is None:
            return None
        for page in self._fetch_pages():
            if page.get("ID") == page_id:
                return page
        return None

    def _find_page_by_slug(self, slug: str) -> dict[str, Any] | None:
        want = (slug or "").lower().strip()
        if not want:
            return None
        for page in self._fetch_pages():
            if str(page.get("slug") or "").lower().strip() == want:
                return page
        return None

    def _find_page_by_url(self, url: str) -> dict[str, Any] | None:
        want = (url or "").rstrip("/").lower()
        if not want:
            return None
        for page in self._fetch_pages():
            page_url = str(page.get("URL") or "").rstrip("/").lower()
            if page_url == want:
                return page
        return None

    def _find_page_containing_post(self, post: dict[str, Any]) -> dict[str, Any] | None:
        target_slug = str(post.get("slug") or "").lower().strip()
        target_path = _norm_path(str(post.get("URL") or ""))
        if not target_slug and not target_path:
            return None
        for page in self._fetch_pages():
            content = str(page.get("content") or "")
            if not content:
                continue
            for href in re.findall(r"""href\s*=\s*["']([^"']+)["']""", content, re.IGNORECASE):
                if not _is_post_url(href):
                    continue
                if target_path and _norm_path(href) == target_path:
                    return page
                if target_slug and _slug(href) == target_slug:
                    return page
        return None

    def _find_page_for_category(self, cat_slug: str) -> dict[str, Any] | None:
        want = (cat_slug or "").lower().strip()
        if not want:
            return None
        # Direct page slug match (common case: /category/obey-me/ -> page obey-me).
        page = self._find_page_by_slug(want)
        if page is not None and self._is_novel_page(page):
            return page

        # Fallback: find a post in this category, then locate the page containing it.
        for post in self._fetch_posts_meta():
            if want in _cat_slugs(post):
                found = self._find_page_containing_post(post)
                if found is not None:
                    return found
        return None

    def _resolve_page(self, url: str) -> dict[str, Any] | None:
        raw = url or ""
        path = unquote(urlparse(raw).path).strip("/")

        # /category/<slug>/...
        m = re.match(r"^category/([^/]+)", path, re.IGNORECASE)
        if m:
            cat_slug = m.group(1).lower()
            page = self._find_page_for_category(cat_slug)
            if page is not None:
                return page

        # Direct page URL match.
        page = self._find_page_by_url(raw)
        if page is not None:
            return page

        # Page slug match.
        slug = path.rsplit("/", 1)[-1].lower() if path else ""
        if slug:
            page = self._find_page_by_slug(slug)
            if page is not None and str(page.get("type") or "") == "page":
                return page

        # Dated post URL -> find the page whose TOC contains this post.
        if _is_post_url(raw):
            post = self._resolve_post(raw)
            if post is not None:
                found = self._find_page_containing_post(post)
                if found is not None:
                    return found
            # Try matching by URL slug against page TOC links even if post not in scan.
            pseudo = {"slug": _slug(raw), "URL": raw}
            found = self._find_page_containing_post(pseudo)
            if found is not None:
                return found

        return None

    def read_novel(self, novel: Novel) -> None:
        self._fetch_posts_meta()
        page = self._resolve_page(novel.url)
        if not page:
            raise LNException(f"No novel page found for {novel.url}")

        content = str(page.get("content") or "")
        soup = self.scraper.make_soup(content)

        title = self._page_title(page)
        if not title:
            raise LNException(f"Novel page has no title: {novel.url}")
        novel.title = title
        novel.url = str(page.get("URL") or novel.url)
        novel.author = self._page_author(page, soup) or ""
        novel.cover_url = self._page_cover(soup) or ""
        novel.synopsis = self._extract_synopsis(soup) or ""

        alts = self._page_alt_titles(soup)
        if alts:
            novel.alternative_titles = alts

        status = self._page_status(page)
        novel.status = status.value if status is not None else NovelStatus.unknown.value

        genres = self._page_genres(soup)
        if genres:
            novel.tags = genres

        links = self._extract_chapter_links(content, page_url=novel.url)
        if not links:
            raise LNException(f"No on-site chapter links found for {novel.url}")

        vol_ids: dict[str, int] = {}

        def ensure_volume(label: str | None) -> int:
            key = label or "__default__"
            if key in vol_ids:
                return vol_ids[key]
            vid = len(vol_ids) + 1
            vol_ids[key] = vid
            volume = novel.add_volume(id=vid, title=label or novel.title)
            volume.id = vid
            return vid

        for url, ch_title, vol_label in links:
            vid = ensure_volume(vol_label)
            novel.add_chapter(
                id=len(novel.chapters) + 1,
                url=url,
                title=ch_title,
                volume=vid,
            )

    def _clean_chapter_body(self, body: Any) -> None:
        # Drop common trailing promo/share junk.
        for junk in body.select(
            ".sharedaddy, .jp-relatedposts, .wpcnt, #jp-post-flair, "
            ".wp-block-buttons, .wp-block-jetpack-subscriptions, "
            ".wp-block-latest-comments, .wp-block-post-navigation-link"
        ):
            junk.decompose()
        # Remove "Author's Box" / editor/patreon/discord tail blocks.
        for el in list(body.find_all(["p", "h2", "h3", "h4", "div"])):
            text = _squash(el.get_text(" ", strip=True)).casefold()
            if not text:
                continue
            if _norm_apos(text).startswith(("author's box", "authors box")):
                for sib in list(el.find_all_next()):
                    sib.decompose()
                el.decompose()
                break
            if "not so friendly translations" in text and (
                text.startswith("( website )") or len(text) < 120
            ):
                for sib in list(el.find_all_next()):
                    sib.decompose()
                el.decompose()
                break
            if _PROMO_LINE_RE.match(text) and len(text) < 120:
                for sib in list(el.find_all_next()):
                    sib.decompose()
                el.decompose()
                break
            if text in {"editors", "editor"} and el.find_next_sibling("ul"):
                for sib in list(el.find_all_next()):
                    sib.decompose()
                el.decompose()
                break
        # Remove nav-only paragraphs (e.g. "<<Previous Next>>", "BACK TOC NEXT").
        for el in list(body.find_all(["p", "div", "span"])):
            t = _squash(el.get_text(" ", strip=True))
            if not t:
                continue
            if _NAV_RE.match(t) or _COMPACT_NAV_RE.match(t):
                el.decompose()
        # Remove trailing standalone promo/credit lines.
        for el in list(body.find_all(["p", "div"])):
            t = _squash(el.get_text(" ", strip=True))
            if not t:
                continue
            if _PROMO_LINE_RE.match(t) and len(t) < 160:
                # Only remove if it's near the end (no substantial text after).
                tail_text = _squash(
                    " ".join(
                        sib.get_text(" ", strip=True)
                        for sib in el.find_all_next()
                        if hasattr(sib, "get_text")
                    )
                )
                if len(tail_text) < 40:
                    for sib in list(el.find_all_next()):
                        sib.decompose()
                    el.decompose()
                    break

    def download_chapter(self, chapter: Chapter) -> None:
        post = self._resolve_post(chapter.url)
        if post is None:
            raise LNException(f"Chapter post not found: {chapter.url}")

        content = self._fetch_post_content(post)
        if content.strip() and _is_locked_body(content):
            logger.info("Skipping locked chapter body: %s", chapter.url)
            raise LNException(chapter.url)
        if not content.strip():
            soup = self.scraper.get_soup(chapter.url)
            tag = soup.select_one("div.entry-content, .wp-block-post-content, article")
            if not tag:
                raise LNException(f"No chapter body at {chapter.url}")
            if _is_locked_body(str(tag)):
                logger.info("Skipping locked chapter body: %s", chapter.url)
                raise LNException(chapter.url)
            self._clean_chapter_body(tag)
            chapter.body = self.cleaner.extract_contents(tag)
            return

        soup = self.scraper.make_soup(content)
        body = soup.select_one("body") or soup
        self._clean_chapter_body(body)
        chapter.body = self.cleaner.extract_contents(body)
