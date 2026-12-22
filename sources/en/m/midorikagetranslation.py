"""Midorikage Translation (midorikagetranslation.wordpress.com) — a WordPress.com
blog of human fan translations (Japanese to English) of web novels, read through
the public WordPress.com API (``public-api.wordpress.com/rest/v1.1/sites/<host>/``).

Novels are WordPress *pages* (index pages) that carry the synopsis/author and a
table-of-contents linking to chapter *posts* (dated). Only same-host chapter post
links are kept; off-site chapter links (e.g. another translator host) are never
fetched. Posts in each novel's WordPress category provide the canonical post IDs
and bodies. Index/meta/announcement posts and non-story entries (illustrations,
character pictures) are skipped. A stale "(Locked)" TOC label is not trusted; a
password-gated body is detected at download time and skipped (LNException). The
site exposes no search API, so ``search`` filters the catalog built from the
pages API.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import quote, unquote, urlparse

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import require

_SITE_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")


def _wp_photon_url(url: str) -> str:
    clean = unescape(url or "").split("?")[0]
    m = _SITE_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def squash_html_text(text: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", text or "")).split())


def norm_key(text: str) -> str:
    text = squash_html_text(text).casefold()
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


logger = logging.getLogger(__name__)

_HOST = "midorikagetranslation.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_PAGE_FIELDS = "ID,title,URL,slug,content,parent,type"
_CAT_FIELDS = "ID,name,slug,post_count,description,parent"
_POST_SCAN_FIELDS = "ID,title,URL,slug,date,type,categories,password,content"
_MAX_PAGES = 20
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

# Categories that are not novels.
_NON_NOVEL_CAT_RE = re.compile(r"^(?:uncategorized|announcement|announcements?)$", re.IGNORECASE)

# TOC/link text markers.
_NON_STORY_RE = re.compile(
    r"\b(?:illustrations?|character\s+pictures?|character\s+arts?|artworks?)\b",
    re.IGNORECASE,
)
_VOLUME_LABEL_RE = re.compile(
    r"^(?:(?:volume|arc|book|season|part)\s+\S+|(?:chapter|section)\s+[IVXLC]+\s*)$",
    re.IGNORECASE,
)
_BARE_CHAPTER_SECTION_RE = re.compile(r"^(?:chapter|volume)\s+\d+\s*$", re.IGNORECASE)

# Metadata extraction.
_BY_RE = re.compile(r"\b[Bb]y\s+([A-Z][\w'.-]*(?:\s+[A-Z][\w'.-]*){0,4})\s*\)?\s*$")
_AUTHOR_LINE_RE = re.compile(r"^(?:Raw\s+)?Author\s*[:：]\s*(.+)$", re.IGNORECASE)
_ALT_LINE_RE = re.compile(
    r"^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?|Associated\s+Names?)\s*[:：]?\s*$",
    re.IGNORECASE,
)
_ALT_VALUE_RE = re.compile(
    r"^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?|Associated\s+Names?)\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)
_STATUS_WIP_RE = re.compile(
    r"\b(?:w\.?\s*i\.?\s*p\.?|work\s+in\s+progress|ongoing)\b", re.IGNORECASE
)
_STATUS_COMPLETE_RE = re.compile(r"\b(?:completed|finished)\b", re.IGNORECASE)
_STATUS_DROPPED_RE = re.compile(r"\b(?:dropped|cancelled|canceled|abandoned)\b", re.IGNORECASE)
_STATUS_HIATUS_RE = re.compile(r"\b(?:hiatus|on\s+hold)\b", re.IGNORECASE)

_SYN_START_RE = re.compile(r"^(?:synopsis|description|summary)\s*[:：]?\s*(.*)$", re.IGNORECASE)
_SYN_MAX = 4000
_SYN_STOP_RE = re.compile(
    r"^(?:chapter\s+list|table\s+of\s+contents|author['’\u02bc]?s?\s+box"
    r"|available\s+in\s+other\s+languages?"
    r"|chapters?\b|volume\s+\d+\b|read\s+online\b|links?\b|raw(?:\s+link)?\b"
    r"|source\s*[:：]?|syosetu\s+link\b)\s*[:：]?$",
    re.IGNORECASE,
)
# Chapter/prologue TOC entry used as a synopsis stop.
_CHAPTER_ENTRY_RE = re.compile(
    r"^(?:chapter|episode|ch)\.?\s*\d+(?:\.\d+)?(?:\s*[:.)\(\-–—].*)?\s*$"
    r"|^(?:prologue|epilogue|interlude|finale|afterword|side\s+story|extra)"
    r"(?:\s*[:.\(\[\-–—].*|\s+\d.*|\s*$)",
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


def _norm_apos(text: str) -> str:
    """Normalize common Unicode apostrophes to ASCII for matching."""
    return text.replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")


def _slug(text: str) -> str:
    return unquote(urlparse(text or "").path).rstrip("/").rsplit("/", 1)[-1]


def _slug_norm(slug: str) -> str:
    """Normalize a slug for fuzzy matching (hyphens/spaces/punctuation folded)."""
    value = unquote(slug or "").casefold()
    value = value.replace("\u2019", "'").replace("\u2018", "'")
    value = re.sub(r"['\u02bc]", "", value)
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def _img_url(src: str) -> Optional[str]:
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


def _is_same_host(url: str) -> bool:
    try:
        p = urlparse(url or "")
    except ValueError:
        return False
    host = (p.hostname or "").lower()
    return host in {_HOST, "www." + _HOST}


def _lines_from_html(html: str) -> List[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|h\d|li|div|figure|figcaption|ul|ol|tr|blockquote)>",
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


def _status_from_text(*parts: str) -> Optional[NovelStatus]:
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
            r"^(?:Raw\s+)?Author\s*[:：]|^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?|Associated\s+Names?)\s*[:：]?"
            r"|^Available\s+in\s+Other\s+Languages?\s*[:：]?$|^Characters?\s*[:：]"
            r"|^Status\s*[:：]|^Genre\s*[:：]|^Tags?\s*[:：]|^Source\s*[:：]"
            r"|^Translator\s*[:：]|^Raws?\s*[:：]|^Syosetu\s+link\s*[:：]?"
            r"|^Novelupdates?\s*[:：]?|^NU\s*[:：]?",
            text,
            re.IGNORECASE,
        )
    )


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


def _extract_synopsis(soup: Any) -> Optional[str]:
    blocks: List[Tuple[str, str]] = []  # (kind, text)
    for el in soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li"]):
        a_tags = el.find_all("a", href=True)
        has_chapter_link = False
        has_any_link = False
        for a in a_tags:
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

        if has_chapter_link:
            # Keep chapter-link blocks intact.
            text = squash_html_text(el.get_text(" ", strip=True))
            if text:
                blocks.append((kind, text))
            continue

        # Split on <br> to avoid merging metadata and synopsis lines.
        raw_parts = re.split(r"<br\s*/?>", str(el))
        texts: List[str] = []
        for part in raw_parts:
            t = squash_html_text(re.sub(r"<[^>]+>", " ", part))
            if t:
                texts.append(t)
        if not texts:
            text = squash_html_text(el.get_text(" ", strip=True))
            if text:
                texts = [text]
        for text in texts:
            blocks.append((kind, text))

    start_idx: Optional[int] = None
    first_line: Optional[str] = None
    for i, (kind, text) in enumerate(blocks):
        if kind == "link":
            continue
        m = re.search(r"(?:synopsis|description|summary)\s*[:：]\s*", text, re.IGNORECASE)
        if m:
            rest = squash_html_text(text[m.end() :])
            start_idx = i
            first_line = rest
            break
        if re.match(r"^(?:synopsis|description|summary)\s*[:：]?\s*$", text, re.IGNORECASE):
            start_idx = i
            first_line = ""
            break

    collecting = start_idx is not None
    out: List[str] = []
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
                if out:
                    break
                continue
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
            # Publishing/translator notes that are not synopsis.
            stripped = text.strip()
            if stripped.startswith("*") and len(stripped) < 300:
                continue
            if re.fullmatch(r"\[[^\]]{0,200}\]", stripped):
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
                    r"^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?|Associated\s+Names?"
                    r"|Available\s+in\s+Other\s+Languages?)\s*[:：]?\s*$",
                    text,
                    re.IGNORECASE,
                ):
                    skip_alt_value = True
                continue
            # Publishing/translator notes that are not synopsis.
            stripped = text.strip()
            if stripped.startswith("*") and len(stripped) < 300:
                continue
            if re.fullmatch(r"\[[^\]]{0,200}\]", stripped):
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

    cleaned: List[str] = []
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


class MidorikageTranslationCrawler(CrawlerTemplate):
    base_url = ["https://midorikagetranslation.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._pages_cache: Optional[List[Dict[str, Any]]] = None
        self._categories_cache: Optional[List[Dict[str, Any]]] = None
        self._posts_by_cat: Dict[str, List[Dict[str, Any]]] = {}
        self._bodies: Dict[str, str] = {}
        self._post_id_by_url: Dict[str, int] = {}

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    # -- API ------------------------------------------------------------- #

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        url = _API + path
        if params:
            from urllib.parse import urlencode

            url = f"{url}?{urlencode(params)}"
        return self.scraper.get_json(url) or {}

    def _fetch_pages(self) -> List[Dict[str, Any]]:
        if self._pages_cache is not None:
            return self._pages_cache
        pages: List[Dict[str, Any]] = []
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
        if not pages:
            raise LNException(f"No pages on {_HOST}")
        self._pages_cache = pages
        return pages

    def _fetch_categories(self) -> List[Dict[str, Any]]:
        if self._categories_cache is not None:
            return self._categories_cache
        data = self._get("/categories/", {"number": 100, "fields": _CAT_FIELDS})
        cats = data.get("categories") if isinstance(data, dict) else None
        out = [c for c in (cats or []) if isinstance(c, dict) and c.get("slug")]
        if not out:
            raise LNException(f"No categories on {_HOST}")
        self._categories_cache = out
        return out

    def _fetch_posts_for_category(self, cat_slug: str) -> List[Dict[str, Any]]:
        cached = self._posts_by_cat.get(cat_slug)
        if cached is not None:
            return cached
        posts: List[Dict[str, Any]] = []
        seen_ids: Set[Any] = set()
        for offset in range(0, _MAX_PAGES * 100, 100):
            data = self._get(
                "/posts/",
                {
                    "category": cat_slug,
                    "number": 100,
                    "offset": offset,
                    "order": "ASC",
                    "fields": _POST_SCAN_FIELDS,
                },
            )
            batch = [p for p in (data.get("posts") or []) if isinstance(p, dict) and p.get("ID")]
            if not batch and offset == 0:
                # Empty category is possible for a non-novel; let caller decide.
                self._posts_by_cat[cat_slug] = []
                return []
            got = 0
            for post in batch:
                pid = post.get("ID")
                if pid in seen_ids:
                    continue
                seen_ids.add(pid)
                posts.append(post)
                got += 1
            found = int(data.get("found") or 0)
            if got == 0 or len(posts) >= found or len(batch) < 100:
                break
        else:
            raise LNException(
                f"Post listing for category {cat_slug!r} hit the cap "
                f"({len(posts)} posts); catalog may be incomplete"
            )
        self._posts_by_cat[cat_slug] = posts
        return posts

    def _fetch_post_by_id(self, post_id: int) -> Dict[str, Any]:
        data = self._get(
            f"/posts/{post_id}",
            {"fields": "ID,title,URL,slug,content,password,type"},
        )
        if not isinstance(data, dict) or not data.get("ID"):
            raise LNException(f"Chapter post not found: {post_id}")
        return data

    # -- page / novel helpers -------------------------------------------- #

    @staticmethod
    def _is_novel_category(cat: Dict[str, Any]) -> bool:
        slug = str(cat.get("slug") or "").strip().lower()
        name = str(cat.get("name") or "").strip()
        if not slug or not name:
            return False
        if _NON_NOVEL_CAT_RE.match(slug):
            return False
        return int(cat.get("post_count") or 0) > 0

    def _extract_toc_links(self, html: str) -> List[Tuple[str, str, Optional[str]]]:
        """Return (url, title, volume_label) in TOC order."""
        soup = self.scraper.make_soup(html or "")
        seen: Set[str] = set()
        items: List[Tuple[str, str, Optional[str]]] = []
        current_volume: Optional[str] = None

        for el in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li"]):
            a_tags = el.find_all("a", href=True)
            text = squash_html_text(el.get_text(" ", strip=True))
            if not a_tags and text:
                if (_VOLUME_LABEL_RE.match(text) or _BARE_CHAPTER_SECTION_RE.match(text)) and len(
                    text
                ) <= 80:
                    current_volume = text
                continue

            for a in a_tags:
                href = str(a.get("href") or "").strip()
                if not _is_post_url(href):
                    continue
                url = _normalize_post_url(href)
                slug = _slug(url)
                if not slug or slug == "__trashed":
                    continue
                # Dedupe with case-insensitive percent-encoding normalization.
                dedupe_key = unquote(url).casefold().rstrip("/")
                if dedupe_key in seen:
                    continue
                label = squash_html_text(a.get_text(" ", strip=True))
                if not label:
                    continue
                if _NON_STORY_RE.search(label):
                    continue
                seen.add(dedupe_key)
                items.append((url, label, current_volume))
        return items

    def _is_novel_page(self, page: Dict[str, Any]) -> bool:
        slug = str(page.get("slug") or "").strip().lower()
        title = squash_html_text(str(page.get("title") or ""))
        if not slug or not title:
            return False
        if _NON_NOVEL_PAGE_RE.match(slug) or _NON_NOVEL_TITLE_RE.match(title):
            return False
        content = str(page.get("content") or "")
        if len(squash_html_text(self.scraper.make_soup(content).get_text(" ", strip=True))) < 20:
            return False
        return bool(self._extract_toc_links(content))

    @staticmethod
    def _page_title(page: Dict[str, Any]) -> str:
        title = squash_html_text(str(page.get("title") or ""))
        title = re.sub(
            r"\s*\((?:W\.?\s*I\.?\s*P\.?|Work\s+in\s+Progress)\)\s*$",
            "",
            title,
            flags=re.IGNORECASE,
        ).strip()
        return title

    @staticmethod
    def _page_cover(soup: Any) -> Optional[str]:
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

    @staticmethod
    def _page_author(page: Dict[str, Any], soup: Any) -> Optional[str]:
        lines = _lines_from_html(str(page.get("content") or ""))
        for line in lines[:40]:
            m = _AUTHOR_LINE_RE.match(line)
            if m:
                value = squash_html_text(m.group(1))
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
            h1_text = squash_html_text(h1.get_text(" ", strip=True))
            m = _BY_RE.search(h1_text)
            if m:
                name = squash_html_text(m.group(1))
                if name and len(name) < 80:
                    return name
        for line in lines[:10]:
            m = re.search(r"\(By\s+([^)]+)\)", line)
            if m:
                name = squash_html_text(m.group(1))
                if name and len(name) < 80:
                    return name
        return None

    @staticmethod
    def _page_status(page: Dict[str, Any]) -> Optional[NovelStatus]:
        title = squash_html_text(str(page.get("title") or ""))
        lines = _lines_from_html(str(page.get("content") or ""))[:10]
        return _status_from_text(title, " ".join(lines))

    @staticmethod
    def _page_alt_titles(soup: Any) -> List[str]:
        alts: List[str] = []
        lines = _lines_from_html(str(soup))
        for i, line in enumerate(lines):
            m = _ALT_VALUE_RE.match(line)
            if m:
                value = squash_html_text(m.group(1))
                if value:
                    alts.extend(
                        [
                            squash_html_text(x)
                            for x in re.split(r"\s*/\s*|\s*;\s*", value)
                            if squash_html_text(x)
                        ]
                    )
                continue
            if _ALT_LINE_RE.match(line):
                for nxt in lines[i + 1 : i + 3]:
                    if not nxt or _is_meta_line(nxt) or _SYN_START_RE.match(nxt):
                        break
                    if len(nxt) > 250:
                        break
                    alts.extend(
                        [
                            squash_html_text(x)
                            for x in re.split(r"\s*/\s*|\s*;\s*", nxt)
                            if squash_html_text(x)
                        ]
                    )
                    break
                break
        seen: Set[str] = set()
        out: List[str] = []
        for a in alts:
            k = a.casefold()
            if k and k not in seen:
                seen.add(k)
                out.append(a)
        return out

    @staticmethod
    def _slug_token_set(text: str) -> Set[str]:
        return {t for t in _slug_norm(text).split() if len(t) > 1}

    def _match_category_to_page(
        self,
        category: Dict[str, Any],
        pages: List[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        """Find the index page that best matches a novel category."""
        cat_slug = str(category.get("slug") or "")
        cat_name = norm_key(str(category.get("name") or ""))
        cat_tokens = self._slug_token_set(cat_slug)
        if not cat_tokens:
            return None

        best: Optional[Dict[str, Any]] = None
        best_score = 0
        for page in pages:
            if not self._is_novel_page(page):
                continue
            page_slug = str(page.get("slug") or "")
            page_title = norm_key(str(page.get("title") or ""))
            page_tokens = self._slug_token_set(page_slug)
            if not page_tokens:
                continue

            score = 0
            if page_slug == cat_slug:
                score = 100
            elif _slug_norm(cat_slug) and (
                _slug_norm(cat_slug) in _slug_norm(page_slug)
                or _slug_norm(page_slug) in _slug_norm(cat_slug)
            ):
                score = 80
            else:
                overlap = cat_tokens & page_tokens
                if cat_tokens and overlap == cat_tokens:
                    score = 70
                elif page_tokens and overlap == page_tokens:
                    score = 65
                elif overlap:
                    ratio = len(overlap) / max(len(cat_tokens), len(page_tokens))
                    if ratio >= 0.6:
                        score = int(ratio * 60)

            # Boost on title/name containment.
            if cat_name and page_title:
                if cat_name == page_title:
                    score = max(score, 95)
                elif cat_name in page_title or page_title in cat_name:
                    score = max(score, 75)

            if score > best_score:
                best_score = score
                best = page

        return best if best_score >= 50 else None

    def _match_page_to_category(
        self,
        page: Dict[str, Any],
        categories: List[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        """Find the novel category that best matches an index page."""
        page_slug = str(page.get("slug") or "")
        page_title = norm_key(str(page.get("title") or ""))
        page_tokens = self._slug_token_set(page_slug)
        if not page_tokens:
            return None

        best: Optional[Dict[str, Any]] = None
        best_score = 0
        for cat in categories:
            if not self._is_novel_category(cat):
                continue
            cat_slug = str(cat.get("slug") or "")
            cat_name = norm_key(str(cat.get("name") or ""))
            cat_tokens = self._slug_token_set(cat_slug)
            if not cat_tokens:
                continue

            score = 0
            if page_slug == cat_slug:
                score = 100
            elif _slug_norm(cat_slug) and (
                _slug_norm(cat_slug) in _slug_norm(page_slug)
                or _slug_norm(page_slug) in _slug_norm(cat_slug)
            ):
                score = 80
            else:
                overlap = cat_tokens & page_tokens
                if cat_tokens and overlap == cat_tokens:
                    score = 70
                elif page_tokens and overlap == page_tokens:
                    score = 65
                elif overlap:
                    ratio = len(overlap) / max(len(cat_tokens), len(page_tokens))
                    if ratio >= 0.6:
                        score = int(ratio * 60)

            if cat_name and page_title:
                if cat_name == page_title:
                    score = max(score, 95)
                elif cat_name in page_title or page_title in cat_name:
                    score = max(score, 75)

            if score > best_score:
                best_score = score
                best = cat

        return best if best_score >= 50 else None

    @staticmethod
    def _page_toc_slugs(page: Dict[str, Any]) -> Set[str]:
        content = str(page.get("content") or "")
        slugs: Set[str] = set()
        for href in re.findall(r"""href\s*=\s*["']([^"']+)["']""", content, re.IGNORECASE):
            if _is_post_url(href):
                slug = _slug(href)
                if slug and slug != "__trashed":
                    slugs.add(slug)
        return slugs

    def _match_page_by_post_overlap(
        self,
        pages: List[Dict[str, Any]],
        post_slugs: Set[str],
    ) -> Optional[Dict[str, Any]]:
        if not post_slugs:
            return None
        best: Optional[Dict[str, Any]] = None
        best_score = 0
        for page in pages:
            if not self._is_novel_page(page):
                continue
            toc = self._page_toc_slugs(page)
            overlap = len(toc & post_slugs)
            if overlap > best_score:
                best_score = overlap
                best = page
        return best if best_score > 0 else None

    # -- catalog --------------------------------------------------------- #

    def _build_catalog(self) -> List[Dict[str, Any]]:
        pages = self._fetch_pages()
        categories = self._fetch_categories()
        novels: List[Dict[str, Any]] = []

        for page in pages:
            if not self._is_novel_page(page):
                continue
            soup = self.scraper.make_soup(str(page.get("content") or ""))
            title = self._page_title(page)
            if not title:
                continue
            status = self._page_status(page)
            cat = self._match_page_to_category(page, categories)
            novels.append(
                {
                    "title": title,
                    "url": str(page.get("URL") or ""),
                    "page_slug": str(page.get("slug") or ""),
                    "cat_slug": str(cat.get("slug") or "") if cat else "",
                    "cover": self._page_cover(soup),
                    "author": self._page_author(page, soup),
                    "status": status.value if status else None,
                }
            )

        # Also include novel categories that have no matching index page.
        matched_cat_slugs = {str(n.get("cat_slug") or "") for n in novels}
        page_slugs = {str(n.get("page_slug") or "") for n in novels}
        for cat in categories:
            if not self._is_novel_category(cat):
                continue
            cat_slug = str(cat.get("slug") or "")
            if cat_slug in matched_cat_slugs:
                continue
            # Skip if a page with the same slug was already added (unlikely).
            if cat_slug in page_slugs:
                continue
            cat_name = squash_html_text(str(cat.get("name") or ""))
            if not cat_name:
                continue
            novels.append(
                {
                    "title": cat_name,
                    "url": f"{self._home()}category/{cat_slug}/",
                    "page_slug": "",
                    "cat_slug": cat_slug,
                    "cover": None,
                    "author": None,
                    "status": None,
                }
            )

        novels.sort(key=lambda r: norm_key(str(r.get("title") or "")))
        if len(novels) < _MIN_CATALOG:
            raise LNException(f"Only {len(novels)} novels on {self._home()}")
        return novels

    def _catalog(self) -> List[Dict[str, Any]]:
        return self._build_catalog()

    def _catalog_results(self) -> List[SearchResult]:
        out: List[SearchResult] = []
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
        q = norm_key(query)
        if not q:
            return []
        tokens = [t for t in q.split() if t]
        if not tokens:
            return []
        results: List[SearchResult] = []
        for item in self._catalog_results():
            hay = norm_key(item.title)
            if all(t in hay for t in tokens):
                results.append(item)
        return results

    # -- novel / chapters ------------------------------------------------ #

    def _find_page_by_slug(self, slug: str) -> Optional[Dict[str, Any]]:
        want = (slug or "").strip().lower()
        if not want:
            return None
        for page in self._fetch_pages():
            page_slug = str(page.get("slug") or "").strip().lower()
            if page_slug == want:
                return page
        # Try direct fetch by slug as a page.
        data = self._get(
            f"/posts/slug:{quote(want, safe='')}",
            {"type": "page", "fields": _PAGE_FIELDS},
        )
        if isinstance(data, dict) and data.get("ID"):
            return data
        return None

    def _find_category_by_slug(self, slug: str) -> Optional[Dict[str, Any]]:
        want = (slug or "").strip().lower()
        if not want:
            return None
        for cat in self._fetch_categories():
            if str(cat.get("slug") or "").strip().lower() == want:
                return cat
        return None

    def _resolve_novel_context(
        self, url: str
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], List[Dict[str, Any]]]:
        """Return (index_page, category, category_posts)."""
        try:
            path = unquote(urlparse(url or "").path).strip("/")
        except ValueError:
            path = ""

        # Category URL: /category/<slug>/...
        m = re.match(r"^category/([^/]+)", path, re.IGNORECASE)
        if m:
            cat_slug = m.group(1).lower()
            cat = self._find_category_by_slug(cat_slug)
            if not cat:
                # Unknown category slug; still try to fetch posts.
                cat = {"slug": cat_slug, "name": cat_slug, "post_count": 0}
            posts = self._fetch_posts_for_category(cat_slug)
            pages = self._fetch_pages()
            page = self._match_category_to_page(cat, pages)
            if page is None:
                post_slugs = {_slug(str(p.get("URL") or "")) for p in posts}
                post_slugs.discard("")
                page = self._match_page_by_post_overlap(pages, post_slugs)
            return page, cat, posts

        # Post URL: /YYYY/MM/DD/<slug>/
        m = re.match(r"^\d{4}/\d{2}/\d{2}/([^/]+)", path)
        if m:
            post_slug = m.group(1).lower()
            pages = self._fetch_pages()
            # Find page whose TOC contains this post slug.
            for page in pages:
                if not self._is_novel_page(page):
                    continue
                if post_slug in self._page_toc_slugs(page):
                    cat = self._match_page_to_category(page, self._fetch_categories())
                    posts = (
                        self._fetch_posts_for_category(str(cat.get("slug") or "")) if cat else []
                    )
                    return page, cat, posts
            # Fallback: resolve via post metadata (single slug lookup).
            data = self._get(
                f"/posts/slug:{quote(post_slug, safe='')}",
                {"fields": "ID,URL,slug,categories,type"},
            )
            if isinstance(data, dict) and data.get("ID"):
                cats = data.get("categories")
                cat_slugs: List[str] = []
                if isinstance(cats, dict):
                    cat_slugs = [
                        str(v.get("slug") or "").lower()
                        for v in cats.values()
                        if isinstance(v, dict) and v.get("slug")
                    ]
                for cs in cat_slugs:
                    cat = self._find_category_by_slug(cs)
                    if cat and self._is_novel_category(cat):
                        posts = self._fetch_posts_for_category(cs)
                        post_slugs_set = {_slug(str(p.get("URL") or "")) for p in posts}
                        page = self._match_category_to_page(cat, pages)
                        if page is None:
                            page = self._match_page_by_post_overlap(pages, post_slugs_set)
                        return page, cat, posts
            return None, None, []

        # Page URL (or unknown): treat last segment as page slug.
        page_slug = path.rsplit("/", 1)[-1].lower() if path else ""
        page = self._find_page_by_slug(page_slug)
        if page and self._is_novel_page(page):
            cat = self._match_page_to_category(page, self._fetch_categories())
            posts = self._fetch_posts_for_category(str(cat.get("slug") or "")) if cat else []
            return page, cat, posts

        # Maybe it's a page-like URL that didn't match _is_novel_page strictly; still try.
        if page:
            cat = self._match_page_to_category(page, self._fetch_categories())
            posts = self._fetch_posts_for_category(str(cat.get("slug") or "")) if cat else []
            return page, cat, posts

        # Last resort: try as a category slug.
        cat = self._find_category_by_slug(page_slug)
        if cat and self._is_novel_category(cat):
            posts = self._fetch_posts_for_category(page_slug)
            pages = self._fetch_pages()
            matched_page = self._match_category_to_page(cat, pages)
            if matched_page is None:
                post_slugs = {_slug(str(p.get("URL") or "")) for p in posts}
                post_slugs.discard("")
                matched_page = self._match_page_by_post_overlap(pages, post_slugs)
            return matched_page, cat, posts

        return None, None, []

    def _post_is_locked(self, post: Dict[str, Any]) -> bool:
        if post.get("password"):
            return True
        content = str(post.get("content") or "")
        return "post-password-form" in content.lower()

    def _post_word_count(self, post: Dict[str, Any]) -> int:
        content = str(post.get("content") or "")
        return len(re.sub(r"<[^>]+>", " ", unescape(content)).split())

    @staticmethod
    def _has_chapter_marker(title: str) -> bool:
        return bool(
            re.search(
                r"\b(?:chapter|episode|ch\.?\s*\d|prologue|epilogue|interlude"
                r"|afterword|finale|part\s+\d|side\s+story|extra\b|short\s+story"
                r"|volume\s+\d+\s+chapter)\b",
                title or "",
                re.IGNORECASE,
            )
        )

    def _is_index_like_post(self, post: Dict[str, Any]) -> bool:
        """True for TOC/index/meta posts that should not become chapters."""
        title = squash_html_text(str(post.get("title") or ""))
        slug = str(post.get("slug") or "").lower()
        if not title and not slug:
            return True
        if slug == "__trashed":
            return True
        # Explicit non-story titles.
        if re.search(
            r"^(?:new\s+project|updates?\s+so\s+far|greeting|nothing\s+to\s+post"
            r"|announcement|about|contact|table\s+of\s+contents|toc)$",
            title,
            re.IGNORECASE,
        ):
            return True
        content = str(post.get("content") or "")
        wc = self._post_word_count(post)
        # Very short posts are usually announcements.
        if wc < 80:
            return True
        # A post that is mostly links to same-host chapter posts is an index.
        soup = self.scraper.make_soup(content)
        post_links = [
            a for a in soup.find_all("a", href=True) if _is_post_url(str(a.get("href") or ""))
        ]
        if len(post_links) >= 5 and wc < 600:
            return True
        # No chapter marker and short-ish: likely an intro/announcement post.
        return not self._has_chapter_marker(title) and wc < 400

    def read_novel(self, novel: Novel) -> None:
        page, cat, cat_posts = self._resolve_novel_context(novel.url)
        if not page and not cat:
            raise LNException(f"No novel page/category found for {novel.url}")

        # Metadata from index page when available.
        if page:
            content = str(page.get("content") or "")
            soup = self.scraper.make_soup(content)
            title = self._page_title(page)
            if not title:
                title = squash_html_text(str((cat or {}).get("name") or ""))
            if not title:
                raise LNException(f"Novel page has no title: {novel.url}")
            novel.title = title
            novel.author = self._page_author(page, soup) or ""
            cover = self._page_cover(soup)
            if cover:
                novel.cover_url = cover
            novel.synopsis = _extract_synopsis(soup) or ""
            alts = self._page_alt_titles(soup)
            if alts:
                novel.alternative_titles = alts
            status = self._page_status(page)
            if status is not None:
                novel.status = status.value
            # Canonicalize to the index page URL.
            page_url = str(page.get("URL") or "").strip()
            if page_url:
                novel.url = page_url
            toc_links = self._extract_toc_links(content)
        else:
            # Category-only fallback.
            cat = require(cat, "novel category", novel.url)
            title = squash_html_text(str(cat.get("name") or ""))
            if not title:
                raise LNException(f"Novel category has no name: {novel.url}")
            novel.title = title
            cat_slug = str(cat.get("slug") or "")
            novel.url = f"{self._home()}category/{cat_slug}/"
            toc_links = []

        # Build post maps from category posts (ID/content source).
        posts_by_slug: Dict[str, Dict[str, Any]] = {}
        posts_by_url: Dict[str, Dict[str, Any]] = {}
        for post in cat_posts:
            slug = str(post.get("slug") or "").lower()
            if slug:
                posts_by_slug.setdefault(slug, post)
            url = str(post.get("URL") or "").strip()
            if url:
                norm = unquote(url).casefold().rstrip("/")
                posts_by_url.setdefault(norm, post)

        self._bodies = {}
        self._post_id_by_url = {}

        def register_post(url: str, post: Dict[str, Any]) -> None:
            self._bodies[url] = str(post.get("content") or "")
            pid = post.get("ID")
            if isinstance(pid, int):
                self._post_id_by_url[url] = pid

        def find_post_for_url(url: str) -> Optional[Dict[str, Any]]:
            norm = unquote(url).casefold().rstrip("/")
            found = posts_by_url.get(norm)
            if found is not None:
                return found
            return posts_by_slug.get(_slug(url).lower())

        # Build chapters in TOC order when available.
        vol_ids: Dict[str, int] = {}

        def ensure_volume(label: Optional[str]) -> int:
            key = label or "__default__"
            if key in vol_ids:
                return vol_ids[key]
            vid = len(vol_ids) + 1
            vol_ids[key] = vid
            vol_title = label or novel.title
            novel.add_volume(id=vid, title=vol_title)
            return vid

        seen_urls: Set[str] = set()
        seen_slugs: Set[str] = set()
        missing_toc = 0

        if toc_links:
            for url, ch_title, vol_label in toc_links:
                norm = unquote(url).casefold().rstrip("/")
                if norm in seen_urls:
                    continue
                found = find_post_for_url(url)
                if found is None:
                    # TOC may contain stale/trashed/offline links.
                    missing_toc += 1
                    logger.debug("TOC link has no matching post, skipping: %s", url)
                    continue
                slug = str(found.get("slug") or "").lower()
                if not slug or slug == "__trashed":
                    missing_toc += 1
                    continue
                if slug in seen_slugs:
                    continue
                if self._post_is_locked(found):
                    logger.info("Skipping locked chapter: %s", url)
                    continue
                seen_urls.add(norm)
                seen_slugs.add(slug)
                post_url = str(found.get("URL") or "").strip()
                if post_url:
                    seen_urls.add(unquote(post_url).casefold().rstrip("/"))
                vid = ensure_volume(vol_label)
                chapter_url = _normalize_post_url(post_url or url)
                register_post(chapter_url, found)
                novel.add_chapter(
                    url=chapter_url,
                    title=ch_title,
                    volume=vid,
                )

            # Add category posts missing from TOC (if they look like real chapters).
            # Place them in chronological order relative to existing chapters by date.
            missing_posts: List[Dict[str, Any]] = []
            for post in cat_posts:
                url = str(post.get("URL") or "").strip()
                if not url:
                    continue
                norm = unquote(url).casefold().rstrip("/")
                if norm in seen_urls:
                    continue
                if self._post_is_locked(post):
                    logger.info("Skipping locked chapter: %s", url)
                    continue
                if self._is_index_like_post(post):
                    continue
                missing_posts.append(post)

            if missing_posts:
                # Insert missing posts by date. Build date-ordered full list.
                # Simple approach: append in chronological order but only if they
                # fall at the end; otherwise insert by date.
                existing_dates: Dict[str, str] = {}
                for post in cat_posts:
                    url = str(post.get("URL") or "").strip()
                    if url:
                        existing_dates[unquote(url).casefold().rstrip("/")] = str(
                            post.get("date") or ""
                        )

                def chapter_date(ch: Chapter) -> str:
                    return existing_dates.get(unquote(ch.url).casefold().rstrip("/"), "")

                for post in missing_posts:
                    url = _normalize_post_url(str(post.get("URL") or ""))
                    norm = unquote(url).casefold().rstrip("/")
                    slug = str(post.get("slug") or "").lower()
                    if norm in seen_urls or (slug and slug in seen_slugs):
                        continue
                    post_date = str(post.get("date") or "")
                    ch_title = squash_html_text(str(post.get("title") or "")) or url
                    # Find insertion point: after last chapter with date <= post_date.
                    insert_at = len(novel.chapters)
                    for i, ch in enumerate(novel.chapters):
                        if chapter_date(ch) > post_date and post_date:
                            insert_at = i
                            break
                    prev_vol = (
                        novel.chapters[insert_at - 1].volume
                        if insert_at > 0 and novel.chapters
                        else None
                    )
                    vid = prev_vol if prev_vol is not None else ensure_volume(None)
                    seen_urls.add(norm)
                    if slug:
                        seen_slugs.add(slug)
                    register_post(url, post)
                    ch = novel.add_chapter(
                        url=url,
                        title=ch_title,
                        volume=vid,
                    )
                    novel.chapters.pop()
                    novel.chapters.insert(insert_at, ch)
                # Renumber ids sequentially.
                for i, ch in enumerate(novel.chapters, 1):
                    ch["id"] = i

        else:
            # No TOC: fall back to chronological category posts.
            chapter_posts = []
            for post in cat_posts:
                if self._post_is_locked(post):
                    logger.info("Skipping locked chapter: %s", str(post.get("URL") or ""))
                    continue
                if self._is_index_like_post(post):
                    continue
                chapter_posts.append(post)
            chapter_posts.sort(key=lambda p: (str(p.get("date") or ""), int(p.get("ID") or 0)))
            for post in chapter_posts:
                url = _normalize_post_url(str(post.get("URL") or ""))
                norm = unquote(url).casefold().rstrip("/")
                slug = str(post.get("slug") or "").lower()
                if not url or norm in seen_urls or (slug and slug in seen_slugs):
                    continue
                seen_urls.add(norm)
                if slug:
                    seen_slugs.add(slug)
                vid = ensure_volume(None)
                register_post(url, post)
                novel.add_chapter(
                    url=url,
                    title=squash_html_text(str(post.get("title") or "")) or url,
                    volume=vid,
                )

        if missing_toc:
            logger.info(
                "Skipped %d TOC link(s) with no matching post for %s",
                missing_toc,
                novel.url,
            )

        if not novel.chapters:
            raise LNException(f"No readable chapter posts found for {novel.url}")

    def _clean_body_html(self, html: str, chapter_url: str) -> str:
        if not html.strip():
            raise LNException(f"No chapter body at {chapter_url}")
        soup = self.scraper.make_soup(html)
        # API content is the post body HTML fragment.
        body = soup.body or soup
        if _is_locked_body(str(body)):
            logger.info("Skipping locked chapter body: %s", chapter_url)
            raise LNException(f"Locked chapter: {chapter_url}")
        # Drop common trailing promo/share junk.
        for junk in body.select(
            ".sharedaddy, .jp-relatedposts, .wpcnt, #jp-post-flair, "
            ".wp-block-buttons, .wp-block-jetpack-subscriptions"
        ):
            junk.decompose()
        # Remove "Author's Box" / editor/patreon/discord tail blocks.
        for el in list(body.find_all(["p", "h2", "h3", "h4", "div"])):
            text = squash_html_text(el.get_text(" ", strip=True)).casefold()
            if not text:
                continue
            raw_el = el.tag
            if raw_el is None:
                continue
            if _norm_apos(text).startswith(("author's box", "authors box")):
                for sib in list(raw_el.find_all_next()):
                    if hasattr(sib, "decompose"):
                        sib.decompose()
                el.decompose()
                break
            if text in {"editors", "editor"} and raw_el.find_next_sibling("ul"):
                for sib in list(raw_el.find_all_next()):
                    if hasattr(sib, "decompose"):
                        sib.decompose()
                el.decompose()
                break
        # Remove nav-only paragraphs (e.g. "<<Previous Next>>").
        nav_re = re.compile(
            r"^(?:[<«]+\s*)?(?:previous|prev|next)(?:\s*[|/]?\s*(?:previous|prev|next|chapter))*"
            r"(?:\s*[>»]+)?\s*$",
            re.IGNORECASE,
        )
        for el in list(body.find_all(["p", "div", "span"])):
            t = squash_html_text(el.get_text(" ", strip=True))
            if t and nav_re.match(t):
                el.decompose()
        return self.cleaner.extract_contents(body)

    def download_chapter(self, chapter: Chapter) -> None:
        url = chapter.url
        html = getattr(self, "_bodies", {}).pop(url, "")
        if not html:
            post_id = getattr(self, "_post_id_by_url", {}).get(url)
            if post_id is not None:
                data = self._fetch_post_by_id(post_id)
                if data.get("password"):
                    raise LNException(f"Password-protected chapter: {url}")
                html = str(data.get("content") or "")
            else:
                # Last resort: resolve by slug (single lookup).
                slug = _slug(url)
                if not slug:
                    raise LNException(f"No chapter slug in URL: {url}")
                data = self._get(
                    f"/posts/slug:{quote(slug, safe='')}",
                    {"fields": "ID,title,URL,content,password,type"},
                )
                if not isinstance(data, dict) or not data.get("ID"):
                    raise LNException(f"Chapter not found: {url}")
                if data.get("password"):
                    raise LNException(f"Password-protected chapter: {url}")
                html = str(data.get("content") or "")

        if _is_locked_body(html):
            logger.info("Skipping locked chapter body: %s", url)
            raise LNException(f"Locked chapter: {url}")
        chapter.body = self._clean_body_html(html, url)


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
    # Short gated notice (no real story content).
    return len(text) < 300 and bool(_SHORT_LOCK_RE.search(text))
