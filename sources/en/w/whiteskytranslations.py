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

_HOME = "https://whiteskytranslations.wordpress.com/"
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


_HOST = "whiteskytranslations.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_SCAN_FIELDS = "ID,title,URL,slug,parent,date,type"
_PAGE_FIELDS = "ID,title,URL,slug,parent,content,date,type,featured_image"
_POST_SCAN_FIELDS = "ID,title,URL,slug,date,categories,type"
_MAX_PAGES = 10
# Part of the catalog cache key: bump it when the catalog shape changes.
_CATALOG_VERSION = 2
_MIN_CATALOG = 5

# Root pages that are never novels (site chrome / meta / container).
_NON_NOVEL_SLUGS = frozenset(
    {
        "contact",
        "novel-translations",
        "novel-recommendations-raws",
        "recs-raws",
        "how-i-translate-do-i-use-mtl",
        "home",
        "about",
    }
)

_STATUS_RE = {
    NovelStatus.completed: re.compile(r"\b(?:complete|completed|finished)\b", re.IGNORECASE),
    NovelStatus.cancelled: re.compile(r"\b(?:dropped|cancelled|canceled)\b", re.IGNORECASE),
    NovelStatus.hiatus: re.compile(r"\b(?:hiatus|on\s+hold)\b", re.IGNORECASE),
    NovelStatus.ongoing: re.compile(r"\b(?:ongoing|wip|work\s+in\s+progress)\b", re.IGNORECASE),
}

# MTL disclosure on a novel index page or the site-wide translation-method page.
_MTL_RE = re.compile(
    r"\b(?:MTL|machine[\s-]*translat(?:ed|ion)?|google\s+translat(?:e|ion)|"
    r"edited\s+MTL|AI[\s-]*translat(?:ed|ion)?)\b",
    re.IGNORECASE,
)
# Stronger "this work uses MTL" phrasing (avoids matching a generic mention).
_MTL_METHOD_RE = re.compile(
    r"\b(?:use\s+MTL|using\s+MTL|MTL\s+first|combination\s+of\s+MTL|"
    r"machine[\s-]*translat(?:ed|ion)|google\s+translat(?:e|ion))\b",
    re.IGNORECASE,
)
_ADULT_RE = re.compile(
    r"\b(?:adults?\s+only!?|18\s+and\s+over|adult\s*/\s*explicit|"
    r"rated?\s*:?\s*adult|r-?18\b|nsfw\b)\b",
    re.IGNORECASE,
)

_CHAPTERISH_RE = re.compile(
    r"\b(?:chapters?|ch(?:\.|\s)\s*\d|part\s+\d|episode|extras?|epilogue|prologue|"
    r"afterword|finale|end)\b",
    re.IGNORECASE,
)
_CHAPTER_NUM_RE = re.compile(
    r"\b(?:chapters?|ch\.?)\s*(\d+(?:\.\d+)?(?:\s*[-–]\s*\d+(?:\.\d+)?)?)"
    r"|\b(?:extras?|epilogue|prologue|afterword|finale)\b",
    re.IGNORECASE,
)

_BAD_COVER_RE = re.compile(
    r"logo|icon|avatar|gravatar|blavatar|placeholder|site-icon|cropped-|"
    r"kofi|ko-fi|buymeacoffee|buy-me-a-coffee|paypalobjects|donat(?:e|ion)|"
    r"support-button|become-a-patron",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(r"-(\d{2,4})x(\d{2,4})(\.[a-z0-9]+)$", re.IGNORECASE)

_SYN_START_RE = re.compile(
    r"^(?:synopsis|description|summary)(?:\s*[:：]\s*(.*)|\s*)$",
    re.IGNORECASE,
)
_SYN_STOP_RE = re.compile(
    r"^(?:chapters?\b|table\s+of\s+contents|toc\b|contents\b|index\b|"
    r"links?\b|raws?\b|translation\b|release\s+schedule\b|notes?\b|"
    r"join\s+my\s+discord|discord\b|ko-?fi\b|patreon\b|buy\s+me\s+a\s+coffee\b|"
    r"support\s+me\b|warning\b|rating\b|tags?\b|genre\b|author\b|status\b|"
    r"original\s+title\b|novelupdates\b|nu\s+link\b)\s*[:：]?",
    re.IGNORECASE,
)
_META_LINE_RE = re.compile(
    r"^(?:raws?\s*[:：]|author\s*[:：]|translator\s*[:：]|status\s*[:：]|"
    r"genre\s*[:：]|tags?\s*[:：]|rating\s*[:：]|chapters?\s*[:：]|"
    r"name\s*[:：]|title\s*[:：]|original\s+title\s*[:：]|associated\s+names?\s*[:：]|"
    r"source\s*[:：]|description\s+from\b|novelupdates\s*[:：]|nu\s+link\s*[:：]|"
    r"total\s+number\s+of\s+chapters\s*[:：]|release\s+schedule\s*[:：]|"
    r"indonesian\s+translation|french\s*:|english\s+translation\s*:)",
    re.IGNORECASE,
)


def _norm(text: str) -> str:
    text = squash_html_text(text).casefold()
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = re.sub(r"[‐‑‒–—―\-]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _slug(text: str) -> str:
    return unquote(urlparse(text or "").path).rstrip("/").rsplit("/", 1)[-1].lower()


def _title_of(item: dict[str, Any]) -> str:
    return squash_html_text(str(item.get("title") or ""))


def _status_from_text(*parts: str) -> NovelStatus | None:
    text = " ".join(p for p in parts if p)
    for status, rx in _STATUS_RE.items():
        if rx.search(text):
            return status
    return None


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


def _lines_from_html(html: str) -> list[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|h\d|li|div|figure|figcaption|ul|ol|tr|blockquote|pre)>",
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


def _same_host(url: str, host: str) -> bool:
    try:
        p = urlparse(url or "")
    except ValueError:
        return False
    netloc = (p.hostname or "").lower()
    return netloc in {host, "www." + host}


def _normalize_url(url: str) -> str:
    p = urlparse(url or "")
    scheme = p.scheme or "https"
    netloc = (p.hostname or "").lower()
    path = p.path or "/"
    if not path.endswith("/"):
        path += "/"
    return f"{scheme}://{netloc}{path}"


def _is_chapterish_link(text: str, href: str) -> bool:
    hay = f"{text} {_slug(href)}"
    return bool(_CHAPTERISH_RE.search(hay))


def _chapter_sort_key(text: str, url: str, fallback: int) -> tuple[float, float, int, str]:
    """Sort chapters by the first number in title/slug; stable fallback."""
    hay = f"{text} {_slug(url)}"
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", hay)]
    if nums:
        # Use first number as primary, second as secondary (chapter 2 part 1).
        primary = nums[0]
        secondary = nums[1] if len(nums) > 1 else 0.0
        return (primary, secondary, fallback, url)
    return (1e9, 0.0, fallback, url)


def _strip_status_marker(title: str) -> str:
    # Remove trailing status/notes like "(Complete)", "(Dropped)", "(Hiatus)".
    t = squash_html_text(title)
    t = re.sub(
        r"\s*[\(\[]\s*(?:complete|completed|dropped|hiatus|ongoing)\s*[\)\]]\s*$",
        "",
        t,
        flags=re.IGNORECASE,
    )
    # Remove trailing Chinese title segment after " / " only for matching purposes? keep as-is.
    return t.strip()


def _title_core(title: str) -> str:
    t = _strip_status_marker(title)
    # Drop a leading Chinese/English bilingual separator chunk if present? No.
    # Drop trailing "by ..." not present here.
    # Remove parenthesized notes
    t = re.sub(r"\s*[\(\[][^)\]]*[\)\]]\s*", " ", t).strip()
    # take the main english-ish part: split on " / " and keep the longer latin segment
    parts = [p.strip() for p in re.split(r"\s+/\s+", t) if p.strip()]
    if parts:
        latin = [p for p in parts if re.search(r"[A-Za-z]{3}", p)]
        if latin:
            t = max(latin, key=len)
    return _norm(t)


def _titles_match(a: str, b: str) -> bool:
    ca = _title_core(a)
    cb = _title_core(b)
    if not ca or not cb:
        return False
    if ca == cb:
        return True
    # containment for near-duplicates (e.g. "Rebirth of a Movie Star" vs
    # "Rebirth of a Movie Star (Complete)")
    shorter, longer = (ca, cb) if len(ca) <= len(cb) else (cb, ca)
    return len(shorter) >= 8 and shorter in longer


def _title_probe_keys(title: str) -> list[str]:
    """Normalized title fragments to look for in the site-wide MTL disclosure."""
    keys: list[str] = []
    plain = _norm(_strip_status_marker(title))
    if len(plain) >= 8:
        keys.append(plain)
    core = _title_core(title)
    if core and len(core) >= 6 and core not in keys:
        keys.append(core)
    # Distinct Latin segments (handles "中文 – English Title" / subtitles).
    base = _strip_status_marker(title)
    for m in re.finditer(r"[A-Za-z][A-Za-z0-9\s'’,.!?:-]{5,}", base):
        segment = m.group(0).strip(" -:!?,'\u2019\u2018.")
        for candidate in (
            segment,
            re.split(r"\s*[:!?]\s*", segment, maxsplit=1)[0],
            re.split(r"\s*,\s+(?=[A-Z])", segment, maxsplit=1)[0],
        ):
            k = _norm(candidate)
            if len(k) >= 8 and k not in keys:
                keys.append(k)
    return keys


def _novel_status_from_index_text(text: str) -> NovelStatus:
    # Prefer explicit markers; default unknown.
    # Check "dropped" before "complete" (some pages mention both).
    if _STATUS_RE[NovelStatus.cancelled].search(text):
        return NovelStatus.cancelled
    if _STATUS_RE[NovelStatus.hiatus].search(text):
        return NovelStatus.hiatus
    if _STATUS_RE[NovelStatus.completed].search(text):
        return NovelStatus.completed
    if _STATUS_RE[NovelStatus.ongoing].search(text):
        return NovelStatus.ongoing
    return NovelStatus.unknown


class WhiteSkyTranslationsCrawler(SoupTemplate):
    base_url = ["https://whiteskytranslations.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog_cache: list[dict[str, Any]] | None = None
        self._pages_meta_cache: list[dict[str, Any]] | None = None
        self._posts_meta_cache: list[dict[str, Any]] | None = None
        self._page_content_cache: dict[str, dict[str, Any]] = {}
        self._post_content_cache: dict[str, str] = {}

    # -- API ------------------------------------------------------------- #

    def _api_get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = _API + path
        if params:
            url += "?" + "&".join(
                f"{quote(str(k), safe='')}={quote(str(v), safe=':,')}" for k, v in params.items()
            )
        return self.scraper.get_json(url)

    def _fetch_all_pages_meta(self) -> list[dict[str, Any]]:
        if self._pages_meta_cache is not None:
            return self._pages_meta_cache
        pages: list[dict[str, Any]] = []
        page_handle: str | None = None
        seen_handles: set[str] = set()
        for _ in range(_MAX_PAGES):
            params: dict[str, Any] = {
                "type": "page",
                "number": 100,
                "order": "ASC",
                "fields": _SCAN_FIELDS,
            }
            if page_handle:
                params["page_handle"] = page_handle
            data = self._api_get("/posts/", params)
            batch = data.get("posts") if isinstance(data, dict) else None
            batch_list = [p for p in (batch or []) if isinstance(p, dict)]
            pages.extend(batch_list)
            meta = (data or {}).get("meta") or {}
            next_handle = meta.get("next_page")
            if not next_handle:
                self._pages_meta_cache = pages
                return pages
            if not batch_list or next_handle in seen_handles:
                raise LNException(
                    f"Page list of {_HOME} ended unexpectedly after {len(pages)} pages"
                )
            seen_handles.add(next_handle)
            page_handle = str(next_handle)
        raise LNException(f"Page listing hit the cap ({len(pages)} pages)")

    def _fetch_all_posts_meta(self) -> list[dict[str, Any]]:
        if self._posts_meta_cache is not None:
            return self._posts_meta_cache
        posts: list[dict[str, Any]] = []
        seen_ids: set[Any] = set()
        for page_no in range(1, _MAX_PAGES + 1):
            data = self._api_get(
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
                    raise LNException(f"No posts returned by {_HOME}")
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
            raise LNException(f"Post listing hit the cap ({len(posts)} posts)")
        self._posts_meta_cache = posts
        return posts

    def _fetch_page_by_slug(self, slug: str) -> dict[str, Any]:
        if slug in self._page_content_cache:
            return self._page_content_cache[slug]
        data = self._api_get(
            f"/posts/slug:{quote(slug, safe='%-_.~')}",
            {"fields": _PAGE_FIELDS},
        )
        rec = data if isinstance(data, dict) and data.get("ID") else {}
        if rec:
            self._page_content_cache[str(rec.get("slug") or slug)] = rec
        return rec

    def _fetch_page_by_id(self, page_id: int) -> dict[str, Any]:
        key = f"id:{page_id}"
        if key in self._page_content_cache:
            return self._page_content_cache[key]
        data = self._api_get(f"/posts/{int(page_id)}", {"fields": _PAGE_FIELDS})
        rec = data if isinstance(data, dict) and data.get("ID") else {}
        if rec:
            slug = str(rec.get("slug") or "")
            self._page_content_cache[key] = rec
            if slug:
                self._page_content_cache.setdefault(slug, rec)
        return rec

    def _fetch_post_content_by_slug(self, slug: str) -> str:
        if slug in self._post_content_cache:
            return self._post_content_cache[slug]
        data = self._api_get(
            f"/posts/slug:{quote(slug, safe='%-_.~')}",
            {"fields": "ID,slug,content,type"},
        )
        content = ""
        if isinstance(data, dict):
            content = str(data.get("content") or "")
        self._post_content_cache[slug] = content
        return content

    # -- page helpers ---------------------------------------------------- #

    @staticmethod
    def _page_parent_id(page: dict[str, Any]) -> int | None:
        parent = page.get("parent")
        if isinstance(parent, dict):
            pid = parent.get("ID")
            return int(pid) if pid is not None else None
        return None

    @staticmethod
    def _is_root_page(page: dict[str, Any]) -> bool:
        return WhiteSkyTranslationsCrawler._page_parent_id(page) is None

    @staticmethod
    def _content_links(html: str, host: str) -> list[tuple[str, str]]:
        """Same-host links from HTML content as (url, label)."""
        out: list[tuple[str, str]] = []
        for m in re.finditer(
            r"""<a\b[^>]*href\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""",
            html or "",
            flags=re.IGNORECASE | re.DOTALL,
        ):
            href = unescape(m.group(1) or "").strip()
            label = squash_html_text(re.sub(r"<[^>]+>", " ", m.group(2) or ""))
            if not href or not _same_host(href, host):
                continue
            out.append((href, label))
        return out

    def _chapter_links_from_content(self, page: dict[str, Any]) -> list[dict[str, str]]:
        html = str(page.get("content") or "")
        page_url = _normalize_url(str(page.get("URL") or ""))
        page_slug = str(page.get("slug") or "").lower()
        seen: set[str] = set()
        items: list[dict[str, str]] = []
        for href, label in self._content_links(html, _HOST):
            url = _normalize_url(href)
            if url == page_url:
                continue
            slug = _slug(url)
            if not slug or slug == page_slug:
                continue
            # Skip obvious non-chapter destinations.
            if slug in _NON_NOVEL_SLUGS:
                continue
            if "/tag/" in url or "/category/" in url or "/author/" in url:
                continue
            # Skip generic link labels that accidentally match because the URL
            # slug contains "chapter" (e.g. "this post" linking to a chapter URL).
            norm_label = _norm(label).rstrip(".! ")
            if norm_label in {
                "this post",
                "here",
                "click here",
                "link",
                "this",
                "this page",
                "this chapter",
                "read here",
            }:
                continue
            # Skip links to dated posts that are clearly not chapter content
            # (announcements) unless they look chapterish.
            is_chapterish = _is_chapterish_link(label, url) or bool(_CHAPTER_NUM_RE.search(label))
            if not is_chapterish:
                # For TOC pages with creative titles (e.g. "Digital Clock"),
                # accept non-empty labels when the link points to a same-host page
                # under a plausible chapter path.
                if not label:
                    continue
                # Skip obvious external-looking navigational labels.
                if _norm(label) in {"home", "index", "index page", "table of contents"}:
                    continue
                # Accept only when the URL slug itself smells like a chapter page.
                if not re.search(
                    r"\b(?:chapters?|ch-\d|part-\d|extras?|epilogue|prologue|finale)\b",
                    slug,
                    re.IGNORECASE,
                ):
                    continue
            if url in seen:
                continue
            seen.add(url)
            items.append({"url": url, "title": label})
        return items

    def _chapterish_children(self, children: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for c in children:
            title = _title_of(c)
            slug = str(c.get("slug") or "")
            if _is_chapterish_link(title, slug) or _CHAPTER_NUM_RE.search(title):
                out.append(c)
        return out

    @staticmethod
    def _looks_like_announcement(page: dict[str, Any]) -> bool:
        title = _title_of(page)
        return bool(
            re.match(r"^(?:new\s+translation|announcement|welcome\b)", title, re.IGNORECASE)
        )

    @staticmethod
    def _looks_like_chapter_page(page: dict[str, Any]) -> bool:
        """True for obvious chapter leaf pages (not novel index pages).

        Cheap plausibility filter during discovery and a guard when resolving
        pages under the novel-translations container.
        """
        slug = str(page.get("slug") or "").lower()
        title = _title_of(page)
        if re.search(r"(?:chapter|ch)-\d+", slug):
            return True
        if (
            re.search(r"-(?:extra|epilogue|prologue|afterword|finale|end)(?:-\d+|$)", slug)
            and len(slug) <= 30
        ):
            return True
        return bool(
            re.match(
                r"^[A-Za-z0-9 ]{1,20}[–—-]\s*"
                r"(?:chapter|ch\.?|extra|epilogue|prologue|afterword|finale|end)\b",
                title,
                re.IGNORECASE,
            )
        )

    def _is_novel_candidate(
        self,
        page: dict[str, Any],
        children: list[dict[str, Any]],
        content: str,
    ) -> bool:
        slug = str(page.get("slug") or "").lower()
        if slug in _NON_NOVEL_SLUGS:
            return False
        if self._looks_like_announcement(page):
            return False
        chapter_children = self._chapterish_children(children)
        if len(chapter_children) >= 2:
            return True
        # Index page with chapter links in content.
        links = self._chapter_links_from_content({**page, "content": content})
        # Count links that actually look like chapters.
        chapter_links = [
            it
            for it in links
            if _is_chapterish_link(it["title"], it["url"]) or _CHAPTER_NUM_RE.search(it["title"])
        ]
        if len(chapter_links) >= 3:
            return True
        # Some index pages (ROAMS) use creative chapter titles without "chapter" in
        # the label but still link to chapter pages; accept if there are many
        # same-site content links and the page text looks like a TOC/index.
        if len(links) >= 5 and re.search(
            r"\b(?:contents?|chapter\s+list|index)\b", content, re.IGNORECASE
        ):
            return True
        # A page with no links but a decent number of children that are
        # chapter-like was handled above; also accept if content is empty but it
        # has child pages (AWoE/TSSSG roots have empty content).
        if len(chapter_children) >= 1 and not content.strip():
            # a novel root with at least one chapter child and no content is plausible
            # but too weak alone; require >=2 above.
            return False
        return False

    # -- novel discovery / catalog --------------------------------------- #

    def _fetch_mtl_disclosure_text(self) -> str:
        """Site-wide translation-method disclosure (if present)."""
        # Known slug on this site; lookup is generic (slug name is a site page).
        for slug in ("how-i-translate-do-i-use-mtl", "how-i-translate", "about"):
            rec = self._fetch_page_by_slug(slug)
            content = str(rec.get("content") or "")
            if content and _MTL_METHOD_RE.search(
                squash_html_text(re.sub(r"<[^>]+>", " ", content))
            ):
                return " ".join(_lines_from_html(content))
        return ""

    def _is_mtl_novel(self, title: str, index_text: str, disclosure_text: str) -> bool:
        # Strong signal: the novel's own index page declares MTL usage.
        if _MTL_METHOD_RE.search(index_text):
            return True
        # Site-wide disclosure page names the novel in an MTL context.
        if disclosure_text:
            disclosure_norm = _norm(disclosure_text)
            for probe in _title_probe_keys(title):
                if len(probe) >= 8 and probe in disclosure_norm:
                    return True
        return False

    def _extract_synopsis(self, page: dict[str, Any]) -> str:
        html = str(page.get("content") or "")
        lines = _lines_from_html(html)
        if not lines:
            return ""
        # Skip leading title echo / "From the translator" / metadata.
        start = 0
        # Find synopsis anchor if present.
        for i, line in enumerate(lines):
            m = _SYN_START_RE.match(line)
            if m:
                rest = squash_html_text(m.group(1) or "")
                if rest:
                    lines[i] = rest
                    start = i
                else:
                    start = i + 1
                break
        out: list[str] = []
        for line in lines[start:]:
            # Skip metadata lines (Author/Raws/Name/links), even mid-synopsis.
            if _META_LINE_RE.match(line):
                continue
            if re.match(r"^\(?please\s+support\b", line, re.IGNORECASE):
                continue
            # Skip bare URL lines (often orphaned raw/source links).
            if re.match(r"https?://\S+$", line):
                continue
            # Translator notes are not synopsis.
            if re.match(r"^\(?(?:from the translator)\)?\s*:?\s*$", line, re.IGNORECASE):
                if out:
                    break
                # out is empty: let the post-processing below handle the block.
                out.append(line)
                continue
            # "From the author:" is a label; skip it but keep collecting blurb.
            if re.match(r"^\(?(?:from the author)\)?\s*:?\s*$", line, re.IGNORECASE):
                continue
            if _SYN_STOP_RE.match(line):
                if out:
                    break
                continue
            # Skip obvious nav / link-only lines.
            if re.match(
                r"^(?:previous chapter|next chapter|table of contents|index|click here)\b",
                line,
                re.IGNORECASE,
            ):
                continue
            # Skip very short lines that are just labels.
            if len(line) < 2:
                continue
            out.append(line)
            if sum(len(x) for x in out) > 4000:
                break
        # Trim leading metadata-like lines (Author:, Raws: etc.)
        while out and _META_LINE_RE.match(out[0]):
            out.pop(0)
        # Drop common leading "From the translator:" blocks? Keep them out of
        # synopsis; they are translator notes. But detecting boundary is hard.
        # Heuristic: if we see "From the translator" near start, skip until a
        # blank-ish boundary (next paragraph-like line that looks like story
        # synopsis marker or a long paragraph).
        if out and re.match(r"^from the translator\s*:?\s*$", out[0], re.IGNORECASE):
            # skip translator note block until "Description"/"Synopsis" or a
            # paragraph that looks like the actual blurb after "Warning:" block.
            # Simpler: drop the first block up to a synopsis marker or until we
            # hit a long paragraph after a metadata/warning section.
            cleaned: list[str] = []
            skipping = True
            for line in out[1:]:
                if _SYN_START_RE.match(line):
                    skipping = False
                    m = _SYN_START_RE.match(line)
                    rest = squash_html_text((m.group(1) if m else "") or "")
                    if rest:
                        cleaned.append(rest)
                    continue
                if skipping:
                    # end translator note when we hit a real blurb-ish paragraph
                    if (
                        len(line) > 80
                        and not _META_LINE_RE.match(line)
                        and not line.lower().startswith(
                            ("warning", "note", "disclaimer", "this is")
                        )
                        and not re.match(r"^(?:i\b|i'll|i've|my\b|hello\b)", line, re.IGNORECASE)
                    ):
                        skipping = False
                        cleaned.append(line)
                    continue
                if _SYN_STOP_RE.match(line):
                    if cleaned:
                        break
                    continue
                if not _META_LINE_RE.match(line):
                    cleaned.append(line)
            if cleaned:
                out = cleaned
        synopsis = "\n".join(out).strip()
        # Drop obvious non-synopsis stubs.
        if re.match(
            r"^(?:parent page\b|this is the parent page\b|index\b|contents?\b|chapters?\b|$)",
            synopsis.strip(),
            re.IGNORECASE,
        ):
            return ""
        if len(synopsis) > 4000:
            synopsis = synopsis[:3997].rsplit(" ", 1)[0] + "..."
        return synopsis

    def _extract_author(self, page: dict[str, Any]) -> str:
        lines = _lines_from_html(str(page.get("content") or ""))
        for line in lines[:25]:
            m = re.match(r"^(?:raw\s+)?author\s*[:：]\s*(.+)$", line, re.IGNORECASE)
            if m:
                name = squash_html_text(m.group(1))
                # Drop trailing parenthesized notes / links.
                name = re.sub(r"\s*\([^)]*\)\s*$", "", name).strip()
                return name
        # Fallback: "Title ... by <author>" in the opening title line.
        for line in lines[:2]:
            if line.startswith("("):
                continue
            m = re.search(
                r"(?<!translated )(?<!written )(?<!edited )\bby\s+([^:]+)$",
                line,
                re.IGNORECASE,
            )
            if m:
                name = squash_html_text(m.group(1))
                name = re.sub(r"\s*\([^)]*\)\s*$", "", name).strip().rstrip(".!)")
                words = [w for w in name.split() if w]
                if (
                    name
                    and 1 <= len(name) <= 50
                    and 1 <= len(words) <= 5
                    and not re.search(r"https?://", name)
                    and not re.search(
                        r"\b(?:book|link|chapter|read|support|visit|click|buy|purchas|author)\b",
                        name,
                        re.IGNORECASE,
                    )
                ):
                    return name
        return ""

    def _extract_cover(self, page: dict[str, Any]) -> str | None:
        # Featured image first.
        featured = str(page.get("featured_image") or "").strip()
        if featured:
            url = _img_url(featured)
            if url:
                return url
        # First content image.
        html = str(page.get("content") or "")
        for m in re.finditer(r"""<img\b[^>]*\bsrc\s*=\s*["']([^"']+)["']""", html, re.IGNORECASE):
            url = _img_url(m.group(1))
            if url:
                return url
        return None

    @staticmethod
    def _post_category_slugs(post: dict[str, Any]) -> list[str]:
        cats = post.get("categories")
        if isinstance(cats, dict):
            return [
                str(v.get("slug") or "").lower()
                for v in cats.values()
                if isinstance(v, dict) and v.get("slug")
            ]
        if isinstance(cats, list):
            return [
                str(v.get("slug") or "").lower()
                for v in cats
                if isinstance(v, dict) and v.get("slug")
            ]
        return []

    @staticmethod
    def _is_chapter_like_item(title: str, url: str) -> bool:
        return bool(_is_chapterish_link(title, url) or _CHAPTER_NUM_RE.search(title))

    def _match_posts_for_novel(
        self,
        novel: dict[str, Any],
        posts: list[dict[str, Any]],
    ) -> list[dict[str, str]]:
        """Posts that belong to this novel (fallback/supplement)."""
        novel_slug = str(novel.get("slug") or "").lower()
        title_core = _title_core(str(novel.get("title") or ""))
        out: list[dict[str, str]] = []
        for post in posts:
            url = str(post.get("URL") or "")
            if not url:
                continue
            title = _title_of(post)
            slug = str(post.get("slug") or "").lower()
            cats = self._post_category_slugs(post)
            belongs = False
            if (
                novel_slug
                and novel_slug in cats
                or novel_slug
                and novel_slug in slug
                or title_core
                and len(title_core) >= 8
                and title_core in _norm(title)
            ):
                belongs = True
            if not belongs:
                continue
            if not self._is_chapter_like_item(title, url):
                continue
            # Skip obvious announcement/meta posts.
            if re.match(r"^(?:announcement|welcome\b|buy me a coffee)\b", title, re.IGNORECASE):
                continue
            out.append({"url": _normalize_url(url), "title": title, "source": "post"})
        return out

    def _merge_chapters(
        self,
        primary: list[dict[str, str]],
        secondary: list[dict[str, str]],
    ) -> list[dict[str, str]]:
        """Merge chapter lists, preferring primary (pages/TOC). Dedupe by URL and
        by normalized chapter identity to avoid post/page duplicates."""
        seen_urls: set[str] = set()
        seen_keys: set[str] = set()
        covered_numbers: set[str] = set()
        merged: list[dict[str, str]] = []

        def _num_token(title: str) -> tuple[str, str, str]:
            t = _norm(title)
            m = re.search(
                r"\b(?:chapters?|ch\.?)\s*"
                r"(\d+(?:\.\d+)?)(?:\s*[-–]\s*(\d+(?:\.\d+)?))?\s*([a-d](?![a-z]))?",
                t,
            )
            if not m:
                # Also match "chapters 57-58" / "extras 1 & 2" style ranges.
                m2 = re.search(r"\b(\d+(?:\.\d+)?)\s*[-–&]\s*(\d+(?:\.\d+)?)\b", t)
                if m2:
                    return (m2.group(1), m2.group(2), "")
                m3 = re.search(r"\b(\d+(?:\.\d+)?)\s*([a-d](?![a-z]))?\b", t)
                if m3:
                    return (m3.group(1), "", (m3.group(2) or "").lower())
                return ("", "", "")
            return (
                m.group(1),
                (m.group(2) or ""),
                (m.group(3) or "").lower(),
            )

        def key_for(item: dict[str, str]) -> str:
            title = squash_html_text(str(item.get("title") or ""))
            t = _norm(title)
            n1, n2, suf = _num_token(title)
            kind = ""
            if re.search(r"\bextra\b", t):
                kind = "extra"
            elif re.search(r"\bend\b", t):
                kind = "end"
            elif re.search(r"\bprologue\b", t):
                kind = "prologue"
            elif re.search(r"\bepilogue\b", t):
                kind = "epilogue"
            elif re.search(r"\bafterword\b", t):
                kind = "afterword"
            if n1:
                return f"n:{n1}:{n2}:{suf}:{kind}"
            return "t:" + re.sub(r"[^a-z0-9]+", " ", t).strip()[:80]

        def covers(item: dict[str, str]) -> list[str]:
            n1, n2, suf = _num_token(squash_html_text(str(item.get("title") or "")))
            if not n1:
                return []
            if n2:
                try:
                    a = int(float(n1))
                    b = int(float(n2))
                    if 0 < b - a <= 10:
                        return [str(i) for i in range(a, b + 1)]
                except ValueError:
                    pass
                return [f"{n1}-{n2}"]
            return [f"{n1}{suf}"]

        def add(item: dict[str, str], *, allow_range_overlap: bool = False) -> None:
            url = _normalize_url(str(item.get("url") or ""))
            if not url or url in seen_urls:
                return
            k = key_for(item)
            if k in seen_keys:
                return
            nums = covers(item)
            # Skip a range item if all its numbers are already covered by singles.
            if (
                not allow_range_overlap
                and len(nums) > 1
                and all(n in covered_numbers for n in nums)
            ):
                return
            # Skip a single if it is already inside a covered range.
            if len(nums) == 1 and nums[0] in covered_numbers:
                return
            seen_urls.add(url)
            seen_keys.add(k)
            for n in nums:
                covered_numbers.add(n)
            merged.append({"url": url, "title": squash_html_text(str(item.get("title") or ""))})

        for item in primary:
            add(item, allow_range_overlap=True)
        for item in secondary:
            add(item)
        return merged

    def _build_catalog(self) -> list[dict[str, Any]]:
        pages = self._fetch_all_pages_meta()
        children_by_parent: dict[int, list[dict[str, Any]]] = {}
        root_pages: list[dict[str, Any]] = []
        by_id: dict[int, dict[str, Any]] = {}
        for p in pages:
            pid = p.get("ID")
            if pid is not None:
                by_id[int(pid)] = p
            parent_id = self._page_parent_id(p)
            if parent_id is None:
                root_pages.append(p)
            else:
                children_by_parent.setdefault(parent_id, []).append(p)

        disclosure_text = self._fetch_mtl_disclosure_text()

        # Status hints from the "Novel Translations" index page.
        status_hints: list[str] = []
        for p in root_pages:
            if str(p.get("slug") or "").lower() == "novel-translations":
                nt = self._fetch_page_by_id(int(p["ID"]))
                if nt:
                    status_hints = _lines_from_html(str(nt.get("content") or ""))
                break

        # Identify novel candidates (roots or direct children of a site-chrome
        # container like "Novel Translations"). Chapter leaf pages are skipped
        # cheaply; real novel indexes keep their chapter TOC links / children.
        candidates: list[dict[str, Any]] = []
        for page in pages:
            slug = str(page.get("slug") or "").lower()
            if slug in _NON_NOVEL_SLUGS:
                continue
            if self._looks_like_announcement(page):
                continue
            children = children_by_parent.get(int(page["ID"]), [])
            chapter_children = self._chapterish_children(children)
            if not chapter_children:
                if self._looks_like_chapter_page(page):
                    continue
                parent_id = self._page_parent_id(page)
                if parent_id is not None:
                    parent_slug = str((by_id.get(parent_id) or {}).get("slug") or "").lower()
                    if parent_slug not in _NON_NOVEL_SLUGS:
                        continue
            content = ""
            rec = self._fetch_page_by_id(int(page["ID"]))
            if rec:
                content = str(rec.get("content") or "")
            if not self._is_novel_candidate(page, children, content):
                continue
            candidates.append(
                {
                    "page": page,
                    "children": children,
                    "content": content,
                    "rec": rec or {},
                }
            )

        # Dedupe candidates by normalized title (ROAMS has two root pages).
        deduped: list[dict[str, Any]] = []
        for cand in candidates:
            title = _title_of(cand["page"])
            found = False
            for existing in deduped:
                if _titles_match(title, _title_of(existing["page"])):
                    # Keep the one with more chapter links / richer content.
                    existing_links = len(
                        self._chapter_links_from_content(
                            {**existing["page"], "content": existing["content"]}
                        )
                    )
                    new_links = len(
                        self._chapter_links_from_content(
                            {**cand["page"], "content": cand["content"]}
                        )
                    )
                    existing_children = len(self._chapterish_children(existing["children"]))
                    new_children = len(self._chapterish_children(cand["children"]))
                    if (new_links, new_children) > (existing_links, existing_children):
                        existing.update(cand)
                    else:
                        # merge children (ROAMS: id=1138 has ch1-3, id=1122 has links)
                        existing["children"] = existing["children"] + cand["children"]
                    found = True
                    break
            if not found:
                deduped.append(cand)

        # Only fetch posts if some candidate needs post supplementation (no TOC links).
        needs_posts = False
        for cand in deduped:
            links = self._chapter_links_from_content({**cand["page"], "content": cand["content"]})
            chapter_links = [
                it
                for it in links
                if _is_chapterish_link(it["title"], it["url"])
                or _CHAPTER_NUM_RE.search(it["title"])
                or re.search(
                    r"\b(?:chapters?|ch-\d|part-\d|extras?|epilogue|prologue|finale)\b",
                    _slug(it["url"]),
                    re.IGNORECASE,
                )
            ]
            if len(chapter_links) < 2:
                needs_posts = True
                break
        posts: list[dict[str, Any]] = self._fetch_all_posts_meta() if needs_posts else []

        novels: list[dict[str, Any]] = []
        for cand in deduped:
            page = cand["page"]
            rec = cand["rec"] or page
            content = str(cand["content"] or rec.get("content") or "")
            title = _title_of(page)
            slug = str(page.get("slug") or "")
            url = _normalize_url(str(page.get("URL") or ""))

            # Chapter list: prefer TOC links from index content.
            toc_items = self._chapter_links_from_content({**page, "content": content})
            chapter_links = [
                it
                for it in toc_items
                if _is_chapterish_link(it["title"], it["url"])
                or _CHAPTER_NUM_RE.search(it["title"])
                or re.search(
                    r"\b(?:chapters?|ch-\d|part-\d|extras?|epilogue|prologue|finale|end)\b",
                    _slug(it["url"]),
                    re.IGNORECASE,
                )
            ]
            # Fallback: child pages.
            child_items: list[dict[str, str]] = []
            if len(chapter_links) < 2:
                for c in self._chapterish_children(cand["children"]):
                    child_items.append(
                        {
                            "url": _normalize_url(str(c.get("URL") or "")),
                            "title": _title_of(c),
                            "source": "page",
                        }
                    )
                child_items.sort(key=lambda it: _chapter_sort_key(it["title"], it["url"], 0))

            post_items = self._match_posts_for_novel({"slug": slug, "title": title}, posts)
            post_items.sort(key=lambda it: _chapter_sort_key(it["title"], it["url"], 0))

            if len(chapter_links) >= 2:
                # Index TOC is authoritative order.
                primary = [
                    {
                        "url": _normalize_url(it["url"]),
                        "title": it["title"],
                        "source": "toc",
                    }
                    for it in chapter_links
                ]
                # Supplement with child pages not in TOC (rare). Posts are not
                # merged when a TOC exists to avoid pulling in unrelated matches.
                chapters = self._merge_chapters(primary, child_items)
            else:
                # Merge child pages and posts (AWoE/TSSSG style).
                # Sort merged result by chapter number.
                merged = self._merge_chapters(child_items, post_items)
                merged.sort(key=lambda it: _chapter_sort_key(it["title"], it["url"], 0))
                chapters = merged

            if not chapters:
                continue

            index_text = " ".join(_lines_from_html(content))
            has_mtl = self._is_mtl_novel(title, index_text, disclosure_text)
            status = _novel_status_from_index_text(f"{title} {index_text[:2000]}")
            if status == NovelStatus.unknown and status_hints:
                # Match the novel by title against index lines like
                # "A Wave of Exes ... (Complete)"
                core = _title_core(title)
                core_norm = _norm(core)
                for line in status_hints:
                    line_norm = _norm(line)
                    matched = False
                    if core_norm and len(core_norm) >= 6 and core_norm in line_norm:
                        matched = True
                    elif core_norm:
                        words = [w for w in re.findall(r"[a-z0-9]+", core_norm) if len(w) > 2]
                        if len(words) >= 3:
                            hits = sum(1 for w in words if w in line_norm)
                            if hits >= max(3, len(words) - 1):
                                matched = True
                    if matched:
                        st = _novel_status_from_index_text(line)
                        if st != NovelStatus.unknown:
                            status = st
                            break

            novels.append(
                {
                    "title": _strip_status_marker(title),
                    "url": url,
                    "slug": slug,
                    "status": status.name,
                    "author": self._extract_author(rec),
                    "cover": self._extract_cover(rec),
                    "synopsis": self._extract_synopsis(rec),
                    "has_mtl": has_mtl,
                    "is_adult": bool(_ADULT_RE.search(index_text[:4000])),
                    "chapters": chapters,
                }
            )

        # Deterministic order.
        novels.sort(key=lambda n: _norm(str(n.get("title") or "")))

        if len(novels) < _MIN_CATALOG:
            raise LNException(
                f"Only {len(novels)} novels found on {_HOME}; refusing to cache partial catalog"
            )
        return novels

    def _catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _public_rows(self) -> list[dict[str, Any]]:
        return [r for r in self._catalog() if not r.get("has_mtl")]

    def _result(self, row: dict[str, Any]) -> SearchResult:
        chapters = row.get("chapters") or []
        info = f"{len(chapters)} chapters"
        status = str(row.get("status") or "unknown")
        if status and status != "unknown":
            info = f"{status} · {info}"
        cover = str(row.get("cover") or "").strip()
        return SearchResult(
            title=str(row.get("title") or ""),
            url=str(row.get("url") or ""),
            info=info,
            cover=cover,
        )

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        rows = self._public_rows()
        scored: list[tuple[int, dict[str, Any]]] = []
        for row in rows:
            hay = _norm(str(row.get("title") or ""))
            if all(t in hay for t in terms):
                scored.append((0, row))
            elif any(t in hay for t in terms):
                scored.append((1, row))
        scored.sort(key=lambda x: (x[0], x[1].get("title") or ""))
        return [self._result(r) for _, r in scored[:20]]

    # -- novel info ------------------------------------------------------ #

    def _page_id_for_slug(self, slug: str) -> int | None:
        slug = (slug or "").lower()
        if not slug:
            return None
        for page in self._fetch_all_pages_meta():
            if str(page.get("slug") or "").lower() == slug:
                pid = page.get("ID")
                return int(pid) if pid is not None else None
        return None

    def _resolve_novel_page(self, url: str) -> dict[str, Any]:
        slug = _slug(url)
        if not slug:
            raise LNException(f"No slug in URL: {url}")
        # Resolve by numeric page ID from the pages scan to avoid
        # /posts/slug: collisions with same-slug posts (e.g. DS/NPM).
        page_id = self._page_id_for_slug(slug)
        if page_id is not None:
            rec = self._fetch_page_by_id(page_id)
            if rec and str(rec.get("type") or "page") == "page":
                return rec
        rec = self._fetch_page_by_slug(slug)
        if not rec or str(rec.get("type") or "") != "page":
            raise LNException(f"Could not resolve page: {url}")
        return rec

    def _find_catalog_novel(self, url: str) -> dict[str, Any] | None:
        # Try catalog first (read-only) if available.
        try:
            rows = self._catalog_cache or []
        except LNException:
            rows = []
        target = _normalize_url(url)
        for row in rows:
            if _normalize_url(str(row.get("url") or "")) == target:
                return row
            for ch in row.get("chapters") or []:
                if _normalize_url(str(ch.get("url") or "")) == target:
                    return row
        return None

    def _novel_from_page_record(self, page: dict[str, Any]) -> dict[str, Any]:
        """Build a novel record from a resolved page (no catalog required)."""
        title = _title_of(page)
        slug = str(page.get("slug") or "")
        url = _normalize_url(str(page.get("URL") or ""))
        content = str(page.get("content") or "")
        parent_id = self._page_parent_id(page)

        # If this is a chapter page (has a parent), try to resolve the parent as
        # the novel root.
        if parent_id is not None:
            parent = self._fetch_page_by_id(parent_id)
            if parent:
                parent_slug = str(parent.get("slug") or "").lower()
                # Parent is a site-chrome container: chapter pages under it need
                # catalog lookup, but novel index pages hosted under it (e.g.
                # DS/NPM under "novel-translations") should be read as indexes.
                if parent_slug in _NON_NOVEL_SLUGS:
                    cat = self._find_catalog_novel(url)
                    if cat:
                        return cat
                    if self._looks_like_chapter_page(page):
                        raise LNException(
                            "Chapter belongs to a container page; "
                            f"open the novel index page instead: {url}"
                        )
                    # Not a chapter leaf: fall through and treat as a novel index.
                else:
                    # Parent is a novel root.
                    return self._novel_from_page_record(parent)
            # Parent not fetchable; fall through and treat as best effort.

        # This is a novel index page. Build chapter list.
        children = self._fetch_children_of(int(page["ID"]))
        toc_items = self._chapter_links_from_content({**page, "content": content})
        chapter_links = [
            it
            for it in toc_items
            if _is_chapterish_link(it["title"], it["url"])
            or _CHAPTER_NUM_RE.search(it["title"])
            or re.search(
                r"\b(?:chapters?|ch-\d|part-\d|extras?|epilogue|prologue|finale|end)\b",
                _slug(it["url"]),
                re.IGNORECASE,
            )
        ]
        child_items: list[dict[str, str]] = []
        if len(chapter_links) < 2:
            for c in self._chapterish_children(children):
                child_items.append(
                    {
                        "url": _normalize_url(str(c.get("URL") or "")),
                        "title": _title_of(c),
                        "source": "page",
                    }
                )
            child_items.sort(key=lambda it: _chapter_sort_key(it["title"], it["url"], 0))

        # Supplement with matching posts when no TOC.
        post_items: list[dict[str, str]] = []
        if len(chapter_links) < 2:
            try:
                posts = self._fetch_all_posts_meta()
            except LNException:
                posts = []
            post_items = self._match_posts_for_novel({"slug": slug, "title": title}, posts)
            post_items.sort(key=lambda it: _chapter_sort_key(it["title"], it["url"], 0))

        if len(chapter_links) >= 2:
            primary = [
                {
                    "url": _normalize_url(it["url"]),
                    "title": it["title"],
                    "source": "toc",
                }
                for it in chapter_links
            ]
            chapters = self._merge_chapters(primary, child_items)
        else:
            chapters = self._merge_chapters(child_items, post_items)
            chapters.sort(key=lambda it: _chapter_sort_key(it["title"], it["url"], 0))

        index_text = " ".join(_lines_from_html(content))
        disclosure_text = self._fetch_mtl_disclosure_text()
        has_mtl = self._is_mtl_novel(title, index_text, disclosure_text)
        status = _novel_status_from_index_text(f"{title} {index_text[:2000]}")
        return {
            "title": _strip_status_marker(title),
            "url": url,
            "slug": slug,
            "status": status.name,
            "author": self._extract_author(page),
            "cover": self._extract_cover(page),
            "synopsis": self._extract_synopsis(page),
            "has_mtl": has_mtl,
            "is_adult": bool(_ADULT_RE.search(index_text[:4000])),
            "chapters": chapters,
        }

    def _fetch_children_of(self, parent_id: int) -> list[dict[str, Any]]:
        """Fetch child pages of a given parent (all pages, filtered)."""
        # Use the full pages meta if we have it.
        if self._pages_meta_cache is not None:
            return [p for p in self._pages_meta_cache if self._page_parent_id(p) == parent_id]
        # Otherwise fetch via API (parent filter is not supported by WP.com v1.1
        # posts endpoint reliably, so scan pages and cache).
        pages = self._fetch_all_pages_meta()
        return [p for p in pages if self._page_parent_id(p) == parent_id]

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        url = novel.url or _HOME
        # Try catalog first.
        row = self._find_catalog_novel(url)
        if row is None:
            # Resolve directly from the page.
            rec = self._resolve_novel_page(url)
            # If it's a post, try to map to catalog by category/title.
            if str(rec.get("type") or "") == "post":
                # unlikely given our usage, but be safe
                cat = self._find_catalog_novel(url)
                if cat:
                    row = cat
                else:
                    raise LNException(f"Post URL is not a novel index page: {url}")
            else:
                row = self._novel_from_page_record(rec)

        novel.title = str(row.get("title") or "").strip() or "Untitled"
        novel.language = self.language
        novel.author = str(row.get("author") or "").strip()
        novel.cover_url = str(row.get("cover") or "")
        novel.synopsis = str(row.get("synopsis") or "").strip()
        novel.is_rtl = False
        novel.tags = []
        novel.is_mtl = bool(row.get("has_mtl"))
        novel.is_adult = bool(row.get("is_adult"))

        status_name = str(row.get("status") or "unknown")
        try:
            novel.status = NovelStatus[status_name].value
        except KeyError:
            novel.status = "Unknown"

        chapters = row.get("chapters") or []
        if not chapters:
            raise LNException(f"No chapters found for {url}")

        vol_id = 1
        novel.volumes = [Volume(id=vol_id, title="Chapters")]
        for idx, ch in enumerate(chapters, 1):
            ch_url = str(ch.get("url") or "")
            ch_title = squash_html_text(str(ch.get("title") or "")) or f"Chapter {idx}"
            novel.chapters.append(
                Chapter(
                    id=idx,
                    volume=vol_id,
                    title=ch_title,
                    url=ch_url,
                )
            )

    # -- chapter download ------------------------------------------------ #

    def _fetch_chapter_content(self, url: str) -> str:
        slug = _slug(url)
        if not slug:
            raise LNException(f"No slug in chapter URL: {url}")
        # Try page endpoint first, then post endpoint.
        rec = self._fetch_page_by_slug(slug)
        content = str(rec.get("content") or "") if rec else ""
        if not content:
            data = self._api_get(
                f"/posts/slug:{quote(slug, safe='%-_.~')}",
                {"fields": "ID,slug,content,type,URL"},
            )
            if isinstance(data, dict):
                content = str(data.get("content") or "")
        return content

    @staticmethod
    def _is_nav_text(text: str) -> bool:
        t = _norm(text)
        if not t:
            return True
        t2 = re.sub(r"[<>\[\]«»|~\s]+", " ", t).strip()
        nav_words = {
            "previous",
            "prev",
            "next",
            "chapter",
            "table",
            "of",
            "contents",
            "toc",
            "index",
            "home",
            "back",
            "to",
        }
        tokens = t2.split()
        if tokens and all(tok in nav_words for tok in tokens):
            return True
        # Short nav lines like "Index | Chapter 2" / "Chapter 1 | Index".
        t_nav = re.sub(r"[|/\\<>«»\[\]~]+", " ", t).strip()
        if len(t_nav) < 80 and re.fullmatch(
            r"(?:(?:prev(?:ious)?(?:\s+chapters?)?|next(?:\s+chapters?)?|index|toc|"
            r"table\s+of\s+contents|home|chapters?\s+\d+(?:\.\d+)?[a-z]?)\s*)+",
            t_nav,
        ):
            return True
        if re.fullmatch(
            r"(?:previous chapters?|next chapters?|table of contents|index|"
            r"prev chapters?|previous|next|toc|home|"
            r"previous chapters?\s*\|\s*table of contents\s*\|\s*next chapters?|"
            r"previous chapters?\s*\|\s*index\s*\|\s*next chapters?)",
            t,
        ):
            return True
        # Lines that are just nav links joined by pipes.
        return bool(
            re.fullmatch(
                r"(?:previous chapters?|next chapters?|table of contents|index|prev|next|\||\s)+",
                t,
            )
        )

    @staticmethod
    def _is_promo_text(text: str) -> bool:
        t = text.strip()
        if not t:
            return False
        if re.search(
            r"\b(?:buy me a coffee|ko-?fi|patreon|join my discord|"
            r"like what i.?m doing|consider supporting|support me on)\b",
            t,
            re.IGNORECASE,
        ):
            return True
        return bool(re.search(r"\b(?:share this|like this|related)\s*:?\s*$", t, re.IGNORECASE))

    def _clean_chapter_html(self, html: str, chapter_title: str) -> str:
        soup = _make_soup(html)
        # Remove scripts/styles/forms.
        for tag in soup.find_all(["script", "style", "noscript", "iframe", "form"]):
            tag.decompose()
        # Remove WordPress sharing/like blocks if present.
        for tag in soup.find_all(
            class_=re.compile(r"sharedaddy|jp-relatedposts|wpcnt|sd-sharing", re.IGNORECASE)
        ):
            tag.decompose()

        # Collect content blocks.
        root = soup.body or soup
        norm_title = _norm(chapter_title)
        blocks: list[Any] = []
        title_seen = False
        for el in list(
            root.find_all(
                [
                    "p",
                    "h1",
                    "h2",
                    "h3",
                    "h4",
                    "h5",
                    "h6",
                    "hr",
                    "ul",
                    "ol",
                    "blockquote",
                    "pre",
                ]
            )
        ):
            text = squash_html_text(el.get_text(" ", strip=True))
            # Drop empty paragraphs.
            if not text and not el.find("img"):
                continue
            # Drop nav blocks.
            if self._is_nav_text(text):
                continue
            # Drop promo blocks.
            if self._is_promo_text(text):
                continue
            # Drop a leading duplicate chapter-title line.
            if not title_seen and norm_title and _norm(text) == norm_title:
                title_seen = True
                continue
            if text:
                title_seen = True
            blocks.append(el)

        # Trim leading/trailing nav/promo paragraphs that survived as non-pure-nav.
        def _is_navish_para(el: Any) -> bool:
            text = squash_html_text(el.get_text(" ", strip=True))
            if not text:
                return True
            if self._is_nav_text(text):
                return True
            # A paragraph that is just links to prev/next/index.
            links = el.find_all("a")
            if links:
                link_text = _norm(" ".join(a.get_text(" ", strip=True) for a in links))
                if (
                    re.fullmatch(
                        r"(?:previous chapter|next chapter|table of contents|index|prev|next|\s|\|)+",
                        link_text,
                    )
                    and len(_norm(el.get_text(" ", strip=True))) <= len(link_text) + 5
                ):
                    return True
            return False

        while blocks and _is_navish_para(blocks[0]):
            blocks.pop(0)
        while blocks and _is_navish_para(blocks[-1]):
            blocks.pop()

        # Also remove promo at end.
        while blocks and self._is_promo_text(
            squash_html_text(blocks[-1].get_text(" ", strip=True))
        ):
            blocks.pop()

        if not blocks:
            # Fallback to cleaner on the page body.
            body = self.cleaner.extract_contents(soup.body or soup)
            return str(body) if body else ""

        # Rebuild a small soup fragment.
        fragment = _make_soup("<div></div>")
        container = fragment.find("div")
        if container is None:
            return ""
        for b in blocks:
            container.append(b.extract() if b.parent else b)
        body = self.cleaner.extract_contents(container)
        return str(body) if body else ""

    def download_chapter(self, chapter: Chapter) -> None:
        url = str(chapter.url or "")
        content = self._fetch_chapter_content(url)
        if not content:
            raise LNException(f"Empty chapter content: {url}")
        if "post-password-form" in content:
            raise LNException(f"Password-protected chapter: {url}")

        # Some old posts are stubs linking to the real page.
        stripped = squash_html_text(re.sub(r"<[^>]+>", " ", content))
        if len(stripped) < 200:
            # Look for a same-host link that might be the real chapter.
            links = self._content_links(content, _HOST)
            for href, label in links:
                if _slug(href) != _slug(url) and _is_chapterish_link(label, href):
                    real = self._fetch_chapter_content(_normalize_url(href))
                    if real and len(squash_html_text(re.sub(r"<[^>]+>", " ", real))) > len(
                        stripped
                    ):
                        content = real
                        break

        cleaned = self._clean_chapter_html(content, str(chapter.title or ""))
        if not cleaned or len(squash_html_text(re.sub(r"<[^>]+>", " ", cleaned))) < 30:
            raise LNException(f"No readable chapter body: {url}")
        chapter.body = cleaned
