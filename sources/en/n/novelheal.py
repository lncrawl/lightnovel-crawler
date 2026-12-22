"""NovelHeal (novelheal.wordpress.com) — English fan translations of Korean web
novels (sports), read through the WordPress.com public REST API
(``public-api.wordpress.com/rest/v1.1/sites/<host>/``).

Novels are WordPress pages whose table of contents links to dated chapter posts.
Chapter lists are supplemented from the matching category posts because some page
TOCs are incomplete. Some chapters are split across a secondary category; TOC-linked
posts from other categories are merged in. Hiatus-notice/recap posts are skipped;
password-gated chapters are skipped at download time. The site has no search API,
so the small catalog is built once from the pages API and cached in memory for the session.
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

_HOST = "novelheal.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_PAGE_FIELDS = "ID,title,URL,slug,content,parent,type"
_POST_SCAN_FIELDS = "ID,title,URL,slug,date,categories,type,content,password"
_MAX_PAGES = 10
_CATALOG_VERSION = 3
_MIN_CATALOG = 3

# A dated WordPress post URL on this host.
_POST_PATH_RE = re.compile(r"^/\d{4}/\d{2}/\d{2}/[^/]+/?$")

# Obvious non-novel/meta pages (site-level, not novel names).
_NON_NOVEL_PAGE_RE = re.compile(
    r"^(?:home|about(?:-us)?|contact|donat(?:e|ions)?|blog|novels?|"
    r"posted|stuff|dropped|coming-soon)$",
    re.IGNORECASE,
)
_NON_NOVEL_TITLE_RE = re.compile(
    r"^(?:home|about(?:\s+us)?|contact|donations?|blog|novels?|posted|stuff|"
    r"dropped|coming\s+soon)$",
    re.IGNORECASE,
)

# Categories that are not novels.
_NON_NOVEL_CAT_RE = re.compile(r"^(?:uncategorized)$", re.IGNORECASE)

# TOC/link text markers.
_NON_STORY_RE = re.compile(
    r"\b(?:illustrations?|character\s+pictures?|character\s+arts?|artworks?)\b",
    re.IGNORECASE,
)

# Metadata extraction.
_AUTHOR_LINE_RE = re.compile(r"^(?:Raw\s+)?Author\s*[:：]\s*(.+)$", re.IGNORECASE)
_ALT_VALUE_RE = re.compile(
    r"^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?|"
    r"Associated\s+Names?|Also\s+Known\s+As|AKA)\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)
_STATUS_WIP_RE = re.compile(
    r"\b(?:w\.?\s*i\.?\s*p\.?|work\s+in\s+progress|ongoing)\b", re.IGNORECASE
)
_STATUS_COMPLETE_RE = re.compile(r"\b(?:completed?|finished)\b", re.IGNORECASE)
_STATUS_DROPPED_RE = re.compile(r"\b(?:dropped|cancelled|canceled|abandoned)\b", re.IGNORECASE)
_STATUS_HIATUS_RE = re.compile(r"\b(?:hiatus|on\s+hold)\b", re.IGNORECASE)

_SYN_STOP_RE = re.compile(
    r"^(?:chapter\s+list|table\s+of\s+contents|toc|chapters?\b|volume\s+\d+\b|"
    r"read\s+online\b|links?\b|raw(?:\s+link)?\b|"
    r"available\s+in\s+other\s+languages?)\s*[:：]?$",
    re.IGNORECASE,
)
_CHAPTER_ENTRY_RE = re.compile(
    r"^(?:chapter|episode|ch)\.?\s*\d+(?:\.\d+)?(?:\s*[:.)\(\-–—].*)?\s*$",
    re.IGNORECASE,
)
_VOLUME_LABEL_RE = re.compile(r"^(?:volume|arc|book|season|part)\s+\S+", re.IGNORECASE)
_BARE_CHAPTER_SECTION_RE = re.compile(r"^(?:chapter|volume)\s+\d+\s*$", re.IGNORECASE)

# Post body nav like "Prev I TOC I Next" / "TOC I Next".
_NAV_RE = re.compile(
    r"^(?:(?:prev(?:ious)?|next)\s*(?:[|I·•\-–—]\s*)?)?"
    r"toc"
    r"(?:\s*(?:[|I·•\-–—]\s*)?(?:prev(?:ious)?|next))?"
    r"(?:\s*(?:[|I·•\-–—]\s*)?(?:prev(?:ious)?|next))?$",
    re.IGNORECASE,
)

_COVER_BAD_RE = re.compile(
    r"logo|icon|avatar|gravatar|blavatar|placeholder|site-icon|"
    r"patreon|discord|paypal|kofi|ko-fi|buymeacoffee|buy-me-a-coffee|"
    r"donat(?:e|ion)|button",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(r"-(\d{2,4})x(\d{2,4})(\.[a-z0-9]+)$", re.IGNORECASE)

# Generic hiatus/announcement notice detection (evidence: this site posts notices).
_NOTICE_SIGNAL_RE = re.compile(
    r"\b(?:apologize\s+for\s+the\s+(?:long\s+)?(?:break|hiatus|delay|absence|wait)"
    r"|thank\s+you\s+for\s+your\s+patience"
    r"|resuming\s+(?:uploads?|updates?|chapters?|releases?)"
    r"|sorry\s+for\s+(?:the\s+)?(?:long\s+)?(?:break|hiatus|delay|absence|wait))\b",
    re.IGNORECASE,
)
_STORY_RECAP_RE = re.compile(r"^\s*story\s+recap\s*$", re.IGNORECASE)


def _norm_apos(text: str) -> str:
    """Normalize common Unicode apostrophes to ASCII for matching."""
    return text.replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")


def _slug(text: str) -> str:
    return unquote(urlparse(text or "").path).rstrip("/").rsplit("/", 1)[-1]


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
    return bool(
        re.match(
            r"^(?:Raw\s+)?Author\s*[:：]|^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?"
            r"|Associated\s+Names?|Also\s+Known\s+As|AKA)\s*[:：]?"
            r"|^Available\s+in\s+Other\s+Languages?\s*[:：]?$|^Characters?\s*[:：]"
            r"|^Status\s*[:：]|^Genre\s*[:：]|^Tags?\s*[:：]|^Source\s*[:：]"
            r"|^Translator\s*[:：]|^Raws?\s*[:：]",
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
    return bool(low_norm.startswith("click icon"))


def _is_password(post: dict[str, Any]) -> bool:
    content = str(post.get("content") or "")
    return bool(post.get("password")) or "post-password-form" in content.lower()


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
    return len(text) < 300 and bool(_SHORT_LOCK_RE.search(text))


def _title_of(item: dict[str, Any]) -> str:
    return _squash(str(item.get("title") or ""))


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


def _word_count(html: str) -> int:
    return len(re.sub(r"<[^>]+>", " ", unescape(html or "")).split())


def _is_notice_post(content: str) -> bool:
    """True for hiatus/announcement posts that are not story chapters.

    Evidence on this site: some posts titled like normal chapters are actually
    hiatus notices and/or story recaps (they contain an apology/return notice and
    a "Story Recap" heading instead of chapter prose).
    """
    lines = _lines_from_html(content or "")
    if not lines:
        return False
    head = " ".join(lines[:12])
    head_lower = head.casefold()
    notice_hits = len(_NOTICE_SIGNAL_RE.findall(head_lower))
    has_recap = any(_STORY_RECAP_RE.match(line) for line in lines[:20])
    if has_recap and notice_hits >= 1:
        return True
    # Strong notice-only signal: multiple notice phrases and no story-like length.
    if notice_hits >= 2:
        # A real chapter may carry a short notice header; require recap or very
        # short remaining text to avoid dropping real chapters.
        if has_recap:
            return True
        # If the post is mostly the notice (short overall), treat as non-story.
        if _word_count(content or "") < 500:
            return True
    return False


def _strip_nav_blocks(soup: Any) -> None:
    """Remove top/bottom TOC/Prev/Next nav paragraphs."""
    for el in list(soup.find_all(["p", "div", "span", "nav"])):
        text = _squash(el.get_text(" ", strip=True))
        if not text:
            continue
        if _NAV_RE.match(text):
            el.decompose()
            continue
        # Some nav blocks are just links separated by whitespace.
        links = el.find_all("a")
        if links:
            rest = _squash(el.get_text(" ", strip=True))
            # "TOC I Next" / "Prev I TOC I Next" (links text joined by spaces)
            if _NAV_RE.match(rest):
                el.decompose()


def _strip_notice_blocks(soup: Any) -> None:
    """Remove repeated hiatus/announcement notice paragraphs at the start."""
    body = soup.select_one("body") or soup
    children = list(body.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6"], recursive=True))
    seen_notice = False
    to_remove: list[Any] = []
    for el in children[:12]:
        text = _squash(el.get_text(" ", strip=True))
        if not text:
            continue
        low = text.casefold()
        if _NOTICE_SIGNAL_RE.search(low) or low == "hello everyone,":
            seen_notice = True
            to_remove.append(el)
            continue
        if seen_notice:
            # Stop at the first real chapter/content heading or story paragraph.
            # Chapter headings like "207. A Life Called Football (3)" should stay.
            break
    if not seen_notice:
        return
    # Only strip when we actually saw notice signals (not just "hello everyone").
    if not any(
        _NOTICE_SIGNAL_RE.search(_squash(el.get_text(" ", strip=True)).casefold())
        for el in to_remove
    ):
        return
    for el in to_remove:
        el.decompose()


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

    def _stop(text: str, kind: str) -> bool:
        if kind == "link":
            return True
        if kind == "linked" and _CHAPTER_ENTRY_RE.match(text):
            return True
        if _SYN_STOP_RE.match(text):
            return True
        if _CHAPTER_ENTRY_RE.match(text):
            return True
        if _VOLUME_LABEL_RE.match(text) and len(text) < 60:
            return True
        return bool(_BARE_CHAPTER_SECTION_RE.match(text))

    if start_idx is not None:
        for kind, text in blocks[start_idx + 1 :]:
            if _stop(text, kind):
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
            if _stop(text, kind):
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
                    r"^(?:Alternative\s+Titles?|Alt(?:ernate)?\s+Names?"
                    r"|Associated\s+Names?|Also\s+Known\s+As|AKA"
                    r"|Available\s+in\s+Other\s+Languages?)\s*[:：]?\s*$",
                    text,
                    re.IGNORECASE,
                ):
                    skip_alt_value = True
                continue
            if skip_alt_value:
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
    return result[:4000]


class NovelHealCrawler(CrawlerTemplate):
    base_url = ["https://novelheal.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._pages_cache: list[dict[str, Any]] | None = None
        self._posts_cache: list[dict[str, Any]] | None = None
        self._categories_cache: list[dict[str, Any]] | None = None
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._bodies: dict[str, str] = {}
        self._post_ids: dict[str, int] = {}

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

    def _fetch_categories(self) -> list[dict[str, Any]]:
        if self._categories_cache is None:
            data = self._get(
                "/categories/",
                {"number": 100, "fields": "ID,name,slug,post_count,description,parent"},
            )
            cats = data.get("categories") if isinstance(data, dict) else None
            self._categories_cache = [c for c in (cats or []) if isinstance(c, dict)]
        return self._categories_cache

    def _fetch_all_posts(self) -> list[dict[str, Any]]:
        if self._posts_cache is not None:
            return self._posts_cache
        posts: list[dict[str, Any]] = []
        seen_ids: set[Any] = set()
        for page_no in range(1, _MAX_PAGES + 1):
            data = self._get(
                "/posts/",
                {
                    "number": 100,
                    "page": page_no,
                    "order": "ASC",
                    "fields": _POST_SCAN_FIELDS,
                },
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
        self._posts_cache = posts
        return posts

    def _fetch_post_by_id(self, post_id: int) -> dict[str, Any]:
        data = self._get(
            f"/posts/{post_id}",
            {"fields": "ID,title,URL,content,slug,type,password"},
        )
        if not isinstance(data, dict) or not data.get("ID"):
            raise LNException(f"Post not found: {post_id}")
        return data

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

    def _is_novel_page(self, page: dict[str, Any]) -> bool:
        slug = str(page.get("slug") or "").strip().lower()
        title = _squash(str(page.get("title") or ""))
        if not slug or not title:
            return False
        if _NON_NOVEL_PAGE_RE.match(slug) or _NON_NOVEL_TITLE_RE.match(title):
            return False
        # A novel page corresponds to a novel category.
        cat = self._category_by_slug(slug)
        return bool(cat and self._is_novel_category(cat))

    def _extract_toc_links(self, html: str) -> list[tuple[str, str]]:
        """Return (url, label) in TOC order for same-host dated chapter links."""
        soup = self.scraper.make_soup(html or "")
        seen: set[str] = set()
        items: list[tuple[str, str]] = []
        for a in soup.find_all("a", href=True):
            href = str(a.get("href") or "").strip()
            if not _is_post_url(href):
                continue
            url = _normalize_post_url(href)
            if url in seen:
                continue
            label = _squash(a.get_text(" ", strip=True))
            if not label:
                continue
            if _NON_STORY_RE.search(label):
                continue
            seen.add(url)
            items.append((url, label))
        return items

    def _page_title(self, page: dict[str, Any]) -> str:
        title = _squash(str(page.get("title") or ""))
        title = re.sub(r"&#\d+;?", "", title).strip()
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
        for line in _lines_from_html(str(soup)):
            m = _ALT_VALUE_RE.match(line)
            if not m:
                continue
            value = _squash(m.group(1))
            if not value:
                continue
            alts.extend(
                [_squash(x) for x in re.split(r"\s*/\s*|\s*;\s*|\s*\|\s*", value) if _squash(x)]
            )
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
        pages = self._fetch_pages()
        novels: list[dict[str, Any]] = []
        for page in pages:
            if not self._is_novel_page(page):
                continue
            soup = self.scraper.make_soup(str(page.get("content") or ""))
            title = self._page_title(page)
            if not title:
                continue
            slug = str(page.get("slug") or "").strip().lower()
            status = self._page_status(page)
            novels.append(
                {
                    "title": title,
                    "url": f"{self.scraper.origin}category/{slug}/",
                    "page_url": str(page.get("URL") or ""),
                    "slug": slug,
                    "cover": self._page_cover(soup),
                    "author": self._page_author(page, soup),
                    "status": status.value if status else None,
                }
            )
        novels.sort(key=lambda r: str(r["title"]).casefold())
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

    def _resolve_category_slug(self, url: str) -> str:
        path = unquote(urlparse(url or "").path).strip("/")
        # /category/<slug>/...
        m = re.match(r"^category/([^/]+)", path, re.IGNORECASE)
        if m:
            return m.group(1).lower()

        # /YYYY/MM/DD/<post-slug>/ -> find which novel category it belongs to.
        m = re.match(r"^\d{4}/\d{2}/\d{2}/([^/]+)", path)
        if m:
            post_slug = m.group(1).lower()
            return self._category_slug_for_post_slug(post_slug)

        # Fallback: a page slug that matches a novel category.
        slug = path.rsplit("/", 1)[-1].lower() if path else ""
        if slug:
            cat = self._category_by_slug(slug)
            if cat and self._is_novel_category(cat):
                return slug
            # Also accept a page slug that is a known novel page.
            for page in self._fetch_pages():
                if str(page.get("slug") or "").lower() == slug and self._is_novel_page(page):
                    return slug
        raise LNException(f"No novel category in URL: {url}")

    def _category_slug_for_post_slug(self, post_slug: str) -> str:
        posts = self._fetch_all_posts()
        novel_cats = self._novel_category_slugs()
        want = post_slug.lower()

        # Direct match by slug in a novel category.
        for post in posts:
            if str(post.get("slug") or "").lower() != want:
                continue
            slugs = _cat_slugs(post)
            for s in slugs:
                if s in novel_cats and self._find_page_by_slug(s) is not None:
                    # Prefer a category that has a matching novel page.
                    return s
            # If no page-matching category, return the first novel category.
            for s in slugs:
                if s in novel_cats:
                    return s
            break

        # Fallback: find via TOC links on novel pages.
        for post in posts:
            if str(post.get("slug") or "").lower() != want:
                continue
            url = _normalize_post_url(str(post.get("URL") or ""))
            for page in self._fetch_pages():
                if not self._is_novel_page(page):
                    continue
                toc_urls = {
                    _normalize_post_url(u)
                    for u, _ in self._extract_toc_links(str(page.get("content") or ""))
                }
                if url in toc_urls:
                    return str(page.get("slug") or "").lower()
            break

        raise LNException(f"No novel category for post: {post_slug}")

    def _find_page_by_slug(self, slug: str) -> dict[str, Any] | None:
        want = slug.lower()
        for page in self._fetch_pages():
            if str(page.get("slug") or "").lower() == want:
                return page
        # Try direct fetch.
        data = self._get(f"/posts/slug:{want}", {"type": "page", "fields": _PAGE_FIELDS})
        if isinstance(data, dict) and data.get("ID"):
            return data
        return None

    def _chapter_posts_for_novel(
        self, page: dict[str, Any], cat_slug: str
    ) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """Return (posts_in_reading_order, toc_label_by_url)."""
        toc_links = self._extract_toc_links(str(page.get("content") or ""))
        toc_by_url: dict[str, str] = {}
        toc_by_slug: dict[str, str] = {}
        for url, label in toc_links:
            norm = _normalize_post_url(url)
            toc_by_url[norm] = label
            toc_by_slug[_slug(url)] = label

        primary = cat_slug.lower()
        all_posts = self._fetch_all_posts()
        novel_page_slugs = {
            str(p.get("slug") or "").lower() for p in self._fetch_pages() if self._is_novel_page(p)
        }

        candidates: list[dict[str, Any]] = []
        seen_ids: set[Any] = set()

        def add(post: dict[str, Any]) -> None:
            pid = post.get("ID")
            if pid in seen_ids:
                return
            seen_ids.add(pid)
            candidates.append(post)

        for post in all_posts:
            url = _normalize_post_url(str(post.get("URL") or ""))
            slug = str(post.get("slug") or "").lower()
            post_slugs = set(_cat_slugs(post))

            in_primary = primary in post_slugs
            in_toc = url in toc_by_url or slug in toc_by_slug

            if in_primary:
                add(post)
                continue

            # Include TOC-linked posts that are split into a secondary category
            # (no own novel page) rather than belonging to a different novel.
            if in_toc and not (post_slugs & (novel_page_slugs - {primary})):
                add(post)

        # Sort by date then ID (reading order).
        candidates.sort(key=lambda p: (str(p.get("date") or ""), int(p.get("ID") or 0)))

        # Filter out notice/recap posts and non-story posts.
        filtered: list[dict[str, Any]] = []
        for post in candidates:
            url = _normalize_post_url(str(post.get("URL") or ""))
            slug = str(post.get("slug") or "").lower()
            content = str(post.get("content") or "")

            # Skip obvious non-story illustration posts.
            title = _title_of(post)
            if (
                title
                and _NON_STORY_RE.search(title)
                and not (url in toc_by_url or slug in toc_by_slug)
            ):
                continue

            # Skip hiatus/recap announcement posts.
            if _is_notice_post(content) and url not in toc_by_url and slug not in toc_by_slug:
                continue
            # Also skip if it's a recap post even if somehow linked (safety).
            if _is_notice_post(content):
                lines = _lines_from_html(content)
                has_recap = any(_STORY_RECAP_RE.match(line) for line in lines[:20])
                if has_recap:
                    logger.info("Skipping recap/notice post: %s", url)
                    continue

            filtered.append(post)

        # Build title map keyed by normalized URL and slug.
        label_by_url: dict[str, str] = {}
        for post in filtered:
            url = _normalize_post_url(str(post.get("URL") or ""))
            slug = str(post.get("slug") or "").lower()
            matched_label = toc_by_url.get(url) or toc_by_slug.get(slug)
            if matched_label:
                label_by_url[url] = matched_label

        return filtered, label_by_url

    def read_novel(self, novel: Novel) -> None:
        cat_slug = self._resolve_category_slug(novel.url)
        cat = self._category_by_slug(cat_slug)
        if not cat or not self._is_novel_category(cat):
            raise LNException(f"No novel category for {novel.url}")

        page = self._find_page_by_slug(cat_slug)
        if not page or not self._is_novel_page(page):
            for candidate in self._fetch_pages():
                if str(candidate.get("slug") or "").lower() == cat_slug:
                    page = candidate
                    break
        if not page:
            raise LNException(f"No novel page for {novel.url}")

        content = str(page.get("content") or "")
        soup = self.scraper.make_soup(content)

        title = self._page_title(page)
        if not title:
            raise LNException(f"Novel page has no title: {novel.url}")
        novel.title = title

        author = self._page_author(page, soup)
        if author:
            novel.author = author

        cover = self._page_cover(soup)
        if cover:
            novel.cover_url = cover

        synopsis = _extract_synopsis(soup)
        if synopsis:
            novel.synopsis = synopsis

        alts = self._page_alt_titles(soup)
        if alts:
            novel.alternative_titles = alts

        status = self._page_status(page)
        novel.status = status.value if status is not None else NovelStatus.unknown.value

        chapter_posts, label_by_url = self._chapter_posts_for_novel(page, cat_slug)
        if not chapter_posts:
            raise LNException(f"No readable chapter posts for {novel.url}")

        novel.url = f"{self.scraper.origin}category/{cat_slug}/"

        self._bodies = {}
        self._post_ids = {}
        seen: set[str] = set()
        locked = 0
        for post in chapter_posts:
            url = str(post.get("URL") or "").strip()
            if not url:
                continue
            norm_url = _normalize_post_url(url)
            if norm_url in seen:
                continue
            seen.add(norm_url)

            if _is_password(post):
                locked += 1
                logger.info("Skipped locked chapter: %s", url)
                continue

            content_html = str(post.get("content") or "").strip()
            if content_html and _is_locked_body(content_html):
                locked += 1
                logger.info("Skipped locked chapter body: %s", url)
                continue

            toc_label = label_by_url.get(norm_url)
            chapter_title = toc_label or _title_of(post)
            chapter_title = _squash(chapter_title)

            post_id = post.get("ID")
            if isinstance(post_id, int):
                self._post_ids[norm_url] = post_id
            self._bodies[norm_url] = content_html

            novel.add_chapter(
                id=len(novel.chapters) + 1,
                url=norm_url,
                title=chapter_title,
                volume=1,
            )

        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)
        if not novel.chapters:
            raise LNException(f"No readable chapter posts for {novel.url}")

        novel.add_volume(id=1)

    def download_chapter(self, chapter: Chapter) -> None:
        url = _normalize_post_url(chapter.url or "")
        html = getattr(self, "_bodies", {}).pop(url, "")
        if not html:
            post_id = getattr(self, "_post_ids", {}).get(url)
            if isinstance(post_id, int):
                data = self._fetch_post_by_id(post_id)
            else:
                # Fallback: resolve by slug from the already-scanned posts.
                slug = _slug(url)
                post = None
                for candidate in self._fetch_all_posts():
                    if str(candidate.get("slug") or "").lower() == slug.lower():
                        post = candidate
                        break
                if post is None:
                    raise LNException(f"Chapter not found: {chapter.url}")
                post_id_val = post.get("ID")
                if isinstance(post_id_val, int):
                    data = self._fetch_post_by_id(post_id_val)
                else:
                    raise LNException(f"Chapter not found: {chapter.url}")
            if _is_password(data):
                raise LNException(f"Password-protected chapter: {chapter.url}")
            html = str(data.get("content") or "")

        if not html.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")

        if _is_locked_body(html):
            logger.info("Skipping locked chapter body: %s", chapter.url)
            raise LNException(chapter.url)

        soup = self.scraper.make_soup(html)
        body = soup.select_one("body") or soup

        # Remove WP.com junk.
        for junk in body.select(
            ".sharedaddy, .jp-relatedposts, .wpcnt, #jp-post-flair, "
            ".wp-block-buttons, .wp-block-jetpack-subscriptions, "
            ".wp-block-post-navigation-link, nav"
        ):
            junk.decompose()

        _strip_nav_blocks(body)
        _strip_notice_blocks(body)

        # Remove empty paragraphs left behind by nav/notice stripping.
        for el in list(body.find_all("p")):
            if not el.get_text(strip=True) and not el.find("img"):
                el.decompose()

        chapter.body = self.cleaner.extract_contents(body)
