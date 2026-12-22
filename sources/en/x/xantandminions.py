"""Xant & Minions (xantandminions.wordpress.com) — fan translations of
Japanese/Chinese/Korean web and light novels, read through the public
WordPress.com API (``public-api.wordpress.com/rest/v1.1``). The blog mixes
hierarchical pages (newer chapters) and dated posts (older chapters), so a
chapter is resolved from the novel index page's table of contents against the
site's page/post index (slug match, tolerant of wrong paths and date-format
mismatches); off-site links are logged and never followed. Some series host
only a few chapters on-site (the rest on other translators' sites) and some
novel pages list deleted/unindexed chapters — those unresolved entries are
skipped with a warning. Password-protected chapters are skipped (or raise
``LockedChapter`` when downloaded directly)."""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, cast
from urllib.parse import unquote, urlparse

from bs4 import BeautifulSoup, Tag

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


def squash_html_text(text: str | None) -> str:
    return " ".join(unescape(text or "").split())


def _make_soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html or "", "lxml")


_HOST = "xantandminions.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST
_SERIES_SLUG = "series"
_MAX_PAGES = 20
# Bump when the index shape changes.
_INDEX_VERSION = 1
# Bump when catalog enrichment/filtering changes.
_CATALOG_VERSION = 2

# MTL disclosure markers (generic). Checked against chapter excerpts/titles.
_MTL_RE = re.compile(
    r"\b(?:"
    r"machine[- ]translat(?:ed|ion)?"
    r"|edited\s+MTL"
    r"|\bMTL\b"
    r"|AI[- ]translat(?:ed|ion)?"
    r"|google\s+translat(?:e|ed|ion)?"
    r"|deepl\s+translat(?:e|ed|ion)?"
    r"|chatgpt"
    r")\b",
    re.IGNORECASE,
)

# Metadata labels on novel index pages.
_META_LABEL_RE = re.compile(
    r"^(?:raw|author|synopsis|summary|translator|editor|tl/?edit|illustrator|"
    r"artist|status|genre|tags?|chapters?|volumes?|original\s+title|"
    r"alternate\s+title|support\s+the\s+novel|manga\s+raw|mangadex\s+link|"
    r"title\s+suggested\s+by)\s*:?\s*",
    re.IGNORECASE,
)

# A link text that looks like a chapter/part entry.
_CHAPTERISH_RE = re.compile(
    r"\b(?:chapter|ch\.?|part|prologue|epilogue|afterword|extra|interlude|"
    r"side\s*story|volume|vol\.?|track\s*no\.?|episode|arc|act|book|"
    r"finale|end|opening\s+chapter|introduction|section)\b|^\s*\d+",
    re.IGNORECASE,
)

# Obvious non-story / non-chapter slugs or titles.
_META_SLUG_RE = re.compile(
    r"(?:^announcement\b|password[- ]chapters?[- ]summary|^about$|^contact\b|"
    r"^staff$|^apply\b|^downloads?$|^series$|^hosted-?works$|^current-?poll$|"
    r"\b(?:rant|farewell|poll|podcast|art(?:work|book)?|illustrations?)\b)",
    re.IGNORECASE,
)

# Status signals.
_STATUS_RE = {
    NovelStatus.completed: re.compile(r"\b(?:completed?|finished|ended)\b", re.IGNORECASE),
    NovelStatus.cancelled: re.compile(
        r"\b(?:dropped|cancelled|canceled|discontinued|will\s+not\s+be\s+continued)\b",
        re.IGNORECASE,
    ),
    NovelStatus.hiatus: re.compile(r"\b(?:hiatus|on\s+hold)\b", re.IGNORECASE),
    NovelStatus.ongoing: re.compile(r"\b(?:ongoing|active|slow\s+series)\b", re.IGNORECASE),
}

# Generic cover/placeholder names to reject.
_BAD_COVER_RE = re.compile(
    r"(?:gravatar|wpcom-smileys|pixel\.wp\.com|emoji|s\.w\.org|"
    r"googleusercontent\.com/(?:proxy|gadgets)|"
    r"(?:^|/)(?:fireworks|placeholder|default|no-?image|logo)\b|"
    r"[?&]w=\d{1,2}(?:&|$))",
    re.IGNORECASE,
)


def _norm_url(url: str) -> str:
    u = (url or "").strip().split("#")[0].rstrip("/")
    parsed = urlparse(u)
    path = unquote(parsed.path).rstrip("/").lower()
    host = (parsed.netloc or "").lower()
    host = host.removeprefix("www.")
    return f"{host}{path}"


def _slug_of(url: str) -> str:
    path = unquote(urlparse(url or "").path).rstrip("/")
    return path.rsplit("/", 1)[-1].lower()


def _normalize_slug(slug: str) -> str:
    # Collapse whitespace and stray spaces seen in malformed TOC links.
    slug = re.sub(r"[\s_]+", "-", (slug or "").strip().lower()).strip("-")
    return re.sub(r"-{2,}", "-", slug)


def _text_lines(html: str) -> list[str]:
    text = re.sub(r"<br\s*/?>", "\n", html or "", flags=re.IGNORECASE)
    text = re.sub(r"</(?:p|div|li|h\d|tr|td|blockquote)>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    lines: list[str] = []
    for raw in unescape(text).split("\n"):
        line = " ".join(raw.split()).strip()
        if line:
            lines.append(line)
    return lines


def _is_meta_chapter(url: str = "", title: str = "", slug: str = "") -> bool:
    s = slug or _slug_of(url)
    t = (title or "").strip()
    if _META_SLUG_RE.search(s) or _META_SLUG_RE.search(t):
        return True
    tl = t.lower()
    if tl.startswith("announcement"):
        return True
    return bool("password chapter" in tl and "summary" in tl)


def _is_offsite_nonchapter(url: str, anchor_text: str) -> bool:
    host = (urlparse(url).netloc or "").lower()
    text = (anchor_text or "").lower()
    if not host:
        return True
    # obvious assets / stores / raw / reference links
    if any(
        x in host
        for x in (
            "i.imgur.com",
            "imgur.com",
            "i0.wp.com",
            "i1.wp.com",
            "i2.wp.com",
            "cdn",
            "images-amazon.com",
            "amazon.",
            "cdjapan.",
            "ncode.syosetu.com",
            "syosetu.com",
            "novelupdates.com",
            "mangadex.org",
            "comicpash.jp",
            "docs.google.com",
        )
    ):
        return True
    if re.search(r"\.(?:jpg|jpeg|png|gif|webp|pdf)(?:$|\?)", url, re.IGNORECASE):
        return True
    # "raw", "support the novel here" etc.
    return text.strip().lower() in {
        "raw",
        "here",
        "manga raw",
        "support the novel here!",
    }


def _parse_status(text: str) -> NovelStatus | None:
    for status, rx in _STATUS_RE.items():
        if rx.search(text or ""):
            return status
    return None


class XantAndMinionsCrawler(SoupTemplate):
    base_url = ["https://xantandminions.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._page_index: list[dict[str, Any]] | None = None
        self._post_index: list[dict[str, Any]] | None = None
        self._series_status: dict[str, NovelStatus] = {}
        self._catalog_cache: list[dict[str, Any]] | None = None

    # -- WP.com API ------------------------------------------------------ #

    def _api_get(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        url = _API + path
        if params:
            from urllib.parse import urlencode

            url = url + "?" + urlencode(params)
        return cast("dict[str, Any]", self.scraper.get_json(url) or {})

    def _paged_posts(
        self,
        *,
        post_type: str = "post",
        fields: str,
        category: str | None = None,
        parent_id: int | None = None,
        search: str | None = None,
        max_pages: int = _MAX_PAGES,
        extra: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page = 1
        while page <= max_pages:
            params: dict[str, str] = {
                "type": post_type,
                "number": "100",
                "page": str(page),
                "fields": fields,
                "order": "ASC",
            }
            if category:
                params["category"] = category
            if parent_id is not None:
                params["parent_id"] = str(parent_id)
            if search:
                params["search"] = search
            if extra:
                params.update(extra)
            data = self._api_get("/posts/", params)
            batch = data.get("posts") or []
            if not isinstance(batch, list) or not batch:
                break
            items.extend(batch)
            found = int(data.get("found") or 0)
            if len(items) >= found or len(batch) < 100:
                break
            page += 1
        return items

    def _fetch_post(self, post_id: int, fields: str) -> dict[str, Any]:
        return cast(
            "dict[str, Any]",
            self.scraper.get_json(f"{_API}/posts/{post_id}?fields={fields}") or {},
        )

    def _fetch_by_slug(self, slug: str, post_type: str, fields: str) -> dict[str, Any] | None:
        # WP.com API: slug=... works for posts; for pages we also try type=page.
        params = {"type": post_type, "number": "1", "fields": fields, "slug": slug}
        data = self._api_get("/posts/", params)
        batch = data.get("posts") or []
        if isinstance(batch, list) and batch:
            item = batch[0]
            if isinstance(item, dict):
                return item
        return None

    # -- index ----------------------------------------------------------- #

    def _ensure_index(self) -> None:
        if self._page_index is not None and self._post_index is not None:
            return
        fields = "ID,title,URL,slug,date,parent,type,status,password,excerpt,menu_order"
        self._page_index = self._paged_posts(post_type="page", fields=fields)
        self._post_index = self._paged_posts(post_type="post", fields=fields)
        logger.info(
            "xantandminions: indexed %d pages, %d posts",
            len(self._page_index),
            len(self._post_index),
        )

    def _all_indexed(self) -> list[dict[str, Any]]:
        self._ensure_index()
        if self._page_index is None or self._post_index is None:
            raise LNException("Xant & Minions index was not initialized")
        return [*self._page_index, *self._post_index]

    def _build_lookup(
        self,
    ) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
        by_url: dict[str, dict[str, Any]] = {}
        by_slug: dict[str, list[dict[str, Any]]] = {}
        for item in self._all_indexed():
            url = _norm_url(str(item.get("URL") or ""))
            if url:
                by_url[url] = item
            slug = _normalize_slug(str(item.get("slug") or ""))
            if slug:
                by_slug.setdefault(slug, []).append(item)
        return by_url, by_slug

    # -- series / catalog ------------------------------------------------ #

    def _fetch_series_html(self) -> str:
        data = self._api_get(
            "/posts/slug:" + _SERIES_SLUG,
            {"type": "page", "fields": "content,title,URL"},
        )
        content = data.get("content")
        if not isinstance(content, str) or not content.strip():
            raise LNException("Xant & Minions series page is empty or missing")
        return content

    def _parse_series(self, html: str) -> list[dict[str, Any]]:
        soup = _make_soup(html)
        novels: list[dict[str, Any]] = []
        current_status = NovelStatus.unknown
        seen: set[str] = set()

        # Walk elements in document order to capture section headings.
        body = soup.body or soup
        for el in body.descendants:
            if not isinstance(el, Tag):
                continue
            if el.name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                heading = squash_html_text(el.get_text(" ", strip=True)).lower()
                if "active series" in heading or "slow series" in heading:
                    current_status = NovelStatus.ongoing
                elif "dropped" in heading or "hiatus" in heading:
                    # Mixed section: default to hiatus; refined per novel later.
                    current_status = NovelStatus.hiatus
                continue
            if el.name != "a":
                continue
            href = str(el.get("href") or "").strip()
            if not href:
                continue
            if href.startswith("/"):
                href = "https://xantandminions.wordpress.com" + href
            parsed = urlparse(href)
            host = (parsed.netloc or "").lower()
            host = host.removeprefix("www.")
            if host != _HOST:
                continue
            path = unquote(parsed.path).rstrip("/")
            # Only top-level novel pages like /isekai-izakaya-nobu/
            if not path or path == "/series":
                continue
            parts = [p for p in path.split("/") if p]
            if len(parts) != 1:
                continue
            slug = parts[0].lower()
            if slug == _SERIES_SLUG:
                continue
            url = f"https://{_HOST}/{slug}/"
            key = _norm_url(url)
            if key in seen:
                continue
            seen.add(key)
            title = squash_html_text(el.get_text(" ", strip=True))
            if not title:
                continue
            novels.append(
                {
                    "title": title,
                    "url": url,
                    "slug": slug,
                    "status": current_status,
                }
            )
        return novels

    def _load_catalog(self) -> list[dict[str, Any]]:
        html = self._fetch_series_html()
        novels = self._parse_series(html)
        if not novels:
            raise LNException("No novels found on Xant & Minions series page")
        # Store section status for read_novel fallback.
        self._series_status = {_norm_url(n["url"]): n["status"] for n in novels}
        return novels

    def _build_catalog(self) -> list[dict[str, Any]]:
        novels = self._load_catalog()
        by_url, by_slug = self._build_lookup()
        out: list[dict[str, Any]] = []
        for novel in novels:
            slug = str(novel["slug"])
            page_item = by_url.get(_norm_url(novel["url"]))
            if not isinstance(page_item, dict):
                candidates = by_slug.get(_normalize_slug(slug), [])
                pages = [c for c in candidates if c.get("type") == "page"]
                pick = pages or candidates
                page_item = pick[0] if pick else None

            if isinstance(page_item, dict) and page_item.get("ID"):
                data = self._fetch_post(
                    int(page_item["ID"]),
                    "ID,title,URL,content,excerpt,parent,type,status,password,featured_image",
                )
            else:
                data = self._fetch_novel_page(slug)

            content = str((data or {}).get("content") or "")
            if not content:
                raise LNException(f"Empty novel page content for catalog enrichment: {slug}")

            toc_links = self._extract_toc_links(content, str(novel["url"]))
            resolved = self._resolve_chapters(data or {}, toc_links, by_url, by_slug, slug)

            chapter_items: list[dict[str, Any]] = []
            for item in resolved:
                title = self._chapter_title(item, "")
                if _is_meta_chapter(
                    url=str(item.get("URL") or ""),
                    title=title,
                    slug=str(item.get("slug") or ""),
                ):
                    continue
                if item.get("password"):
                    continue
                chapter_items.append(item)

            status = novel["status"]
            out.append(
                {
                    "title": novel["title"],
                    "url": novel["url"],
                    "slug": slug,
                    "status": status.name if isinstance(status, NovelStatus) else str(status),
                    "resolvable": len(chapter_items),
                    "has_mtl": self._detect_mtl(chapter_items),
                }
            )
        if not out:
            raise LNException("No novels found on Xant & Minions series page")
        return out

    def _catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _catalog_result(self, novel: dict[str, Any]) -> SearchResult:
        status = str(novel.get("status") or "")
        info = ""
        if status:
            try:
                info = NovelStatus[status].name
            except KeyError:
                info = status
        return SearchResult(
            title=str(novel.get("title") or ""),
            url=str(novel.get("url") or ""),
            info=info,
        )

    # -- browse / search ------------------------------------------------- #

    def search(self, query: str) -> list[SearchResult]:
        """Search the Series index by title (no on-site search endpoint)."""
        q = (query or "").strip().lower()
        if not q:
            return []
        results: list[SearchResult] = []
        for novel in self._catalog():
            if not novel.get("resolvable") or novel.get("has_mtl"):
                continue
            hay = f"{novel.get('title', '')} {novel.get('slug', '')}".lower()
            if q in hay:
                results.append(self._catalog_result(novel))
        return results

    # -- novel info ------------------------------------------------------ #

    def _novel_slug_from_url(self) -> str:
        parts = [p for p in urlparse(self.novel_url).path.split("/") if p]
        if not parts:
            raise LNException(f"Invalid Xant & Minions novel URL: {self.novel_url}")
        return parts[0].lower()

    def _fetch_novel_page(self, slug: str) -> dict[str, Any]:
        # Try direct slug endpoint first.
        try:
            data = self._api_get(
                f"/posts/slug:{slug}",
                {
                    "type": "page",
                    "fields": "ID,title,URL,slug,content,excerpt,parent,type,status,password,featured_image",
                },
            )
            if isinstance(data, dict) and data.get("ID"):
                return data
        except Exception:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            logger.debug("slug endpoint failed for %s, falling back to search", slug)
        # Fallback: search by slug in pages.
        item = self._fetch_by_slug(
            slug,
            "page",
            "ID,title,URL,slug,content,excerpt,parent,type,status,password,featured_image",
        )
        if item and item.get("ID"):
            return item
        raise LNException(f"Novel page not found on Xant & Minions: {slug}")

    def _parse_novel_meta(
        self, page: dict[str, Any], section_status: NovelStatus, novel: Novel
    ) -> None:
        html = str(page.get("content") or "")
        soup = _make_soup(html)
        lines = _text_lines(html)

        # Title: prefer page title, cleaned.
        title = squash_html_text(str(page.get("title") or ""))
        # Remove common decorative suffixes.
        title = re.sub(r"\s*[–—-]\s*Xant\s*&\s*Minions\s*$", "", title, flags=re.IGNORECASE).strip()
        novel.title = title or self._novel_slug_from_url()
        novel.language = self.language

        # Synopsis: lines after "Synopsis"/"Summary" until TOC/meta-ish lines.
        synopsis = self._extract_synopsis(lines)
        if synopsis:
            novel.synopsis = synopsis

        # Cover: featured image, else first content image.
        cover = str(page.get("featured_image") or "").strip()
        if not cover:
            cover = self._first_content_image(soup) or ""
        if cover and not _BAD_COVER_RE.search(cover):
            cover = self.absolute_url(cover)
            if cover:
                novel.cover_url = cover

        # Authors.
        authors = self._extract_authors(lines)
        if authors:
            novel.author = ", ".join(authors)

        # Status: explicit page signal wins; else section status.
        page_status = self._extract_status(lines)
        status = page_status or section_status
        novel.status = status.value if isinstance(status, NovelStatus) else "Unknown"

        # Tags/genres - keep minimal; only if clearly labeled.
        tags = self._extract_tags(lines)
        if tags:
            novel.tags = tags

        # Alternative titles: original title / alternate title labels.
        alts = self._extract_alt_titles(lines, novel.title)
        if alts:
            novel.alternative_titles = alts

    def _first_content_image(self, soup: Any) -> str | None:
        for img in soup.select("img[src], img[data-src], img[data-orig-file]"):
            if not isinstance(img, Tag):
                continue
            src = str(
                img.get("data-orig-file")
                or img.get("data-large-file")
                or img.get("data-src")
                or img.get("src")
                or ""
            ).strip()
            if not src or src.startswith("data:") or _BAD_COVER_RE.search(src):
                continue
            width = str(img.get("width") or "")
            height = str(img.get("height") or "")
            if width.isdigit() and int(width) <= 60:
                continue
            if height.isdigit() and int(height) <= 60:
                continue
            return src
        return None

    def _extract_synopsis(self, lines: list[str]) -> str:
        # Find "Synopsis" / "Summary" marker.
        start = None
        collected: list[str] = []
        for i, line in enumerate(lines):
            low = line.lower().strip()
            if re.match(r"^(?:synopsis|summary|description)\b", low):
                # if the line is just the label, start after it
                rest = re.sub(
                    r"^(?:synopsis|summary|description)\s*(?:\([^)]*\))?\s*:?\s*",
                    "",
                    line,
                    flags=re.IGNORECASE,
                ).strip()
                if rest:
                    # inline synopsis on same line
                    collected = [rest]
                    start = i + 1
                else:
                    collected = []
                    start = i + 1
                break
        if start is None:
            return ""

        out: list[str] = list(collected)
        for line in lines[start:]:
            low = line.lower().strip()
            # Stop at TOC / chapter list / metadata labels.
            if not low:
                if out:
                    break
                continue
            if re.match(
                r"^(?:table of contents|toc|chapter\s+list|chapters?\s*:?\s*$|"
                r"full\s+chapter\s+list|index|volume\s+\d|arc\s+\d|book\s+\d|"
                r"prologue\s*:?\s*$|section\s+\d)\b",
                low,
            ):
                break
            if re.match(
                r"^(?:raw|author|translator|editor|tl/?edit|illustrator|artist|"
                r"status|genre|tags?|original\s+title|alternate\s+title|"
                r"support\s+the\s+novel|manga\s+raw|mangadex|title\s+suggested\s+by|"
                r"chapters?\s+1|prologue\s*:?$)\b",
                low,
            ):
                # metadata line or start of TOC
                if out:
                    break
                continue
            # A line that is just a chapter link text like "Chapter 1" / "Prologue 1"
            if (
                re.match(
                    r"^(?:(?:chapter|part|prologue|epilogue|volume|track\s+no\.?|episode)\b"
                    r"|ch\.\s*\d|\d+\s*[-–—.])",
                    low,
                )
                and len(line) < 120
            ):
                # likely start of TOC
                if out:
                    break
                # if no synopsis collected yet, don't start collecting chapter names
                continue
            # Stop at raw/support links rendered as text
            if low.startswith(("http://", "https://")):
                if out:
                    break
                continue
            out.append(line)
            if len(out) >= 30:  # safety cap
                break

        # Clean up: drop trailing "..." placeholder-only lines.
        text = "\n".join(out).strip()
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    def _extract_authors(self, lines: list[str]) -> list[str]:
        authors: list[str] = []
        for line in lines:
            m = re.match(r"^author\s*:\s*(.+)$", line, re.IGNORECASE)
            if not m:
                continue
            raw = m.group(1).strip()
            # strip trailing parenthesized romanization/note only when there are names before
            # but keep "Name (Romaji)" as part of name is risky; better keep as-is but split
            # on common separators.
            raw = re.sub(r"\s+", " ", raw).strip()
            if not raw or raw.lower() in {"unknown", "n/a", "none"}:
                continue
            # split on commas/and/& but not inside parens
            parts = re.split(r"\s*(?:,|&| and )\s*", raw)
            for part in parts:
                name = part.strip().strip(" .")
                if name and name.lower() not in {"unknown", "n/a", "none"}:
                    authors.append(name)
            if authors:
                break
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

    def _extract_status(self, lines: list[str]) -> NovelStatus | None:
        # Explicit status label first.
        for line in lines[:80]:
            m = re.match(
                r"^(?:status|translation\s+status|tl\s+status)\s*:\s*(.+)$",
                line,
                re.IGNORECASE,
            )
            if m:
                st = _parse_status(m.group(1))
                if st is not None:
                    return st
        # Strong inline signals.
        for line in lines[:40]:
            low = line.lower()
            if "this has been dropped" in low or "dropped due to" in low:
                return NovelStatus.cancelled
            if "will not be continued" in low or "discontinued" in low:
                return NovelStatus.cancelled
        return None

    def _extract_tags(self, lines: list[str]) -> list[str]:
        tags: list[str] = []
        for line in lines:
            m = re.match(r"^(?:genre|genres|tags?)\s*:\s*(.+)$", line, re.IGNORECASE)
            if not m:
                continue
            raw = m.group(1)
            parts = re.split(r"\s*[,/|]\s*", raw)
            for part in parts:
                t = part.strip().strip(".")
                if not t:
                    continue
                if len(t) > 40:
                    continue
                if re.match(r"^(?:unknown|n/?a|none)$", t, re.IGNORECASE):
                    continue
                tags.append(t)
        # dedupe
        seen: set[str] = set()
        out: list[str] = []
        for t in tags:
            k = t.lower()
            if k in seen:
                continue
            seen.add(k)
            out.append(t)
        return out

    def _extract_alt_titles(self, lines: list[str], main_title: str = "") -> list[str]:
        alts: list[str] = []
        for line in lines[:60]:
            m = re.match(
                r"^(?:original\s+title|alternate\s+title|alternative\s+title|"
                r"alt(?:ernate)?\s+titles?|japanese\s+title|chinese\s+title|korean\s+title)\s*:\s*(.+)$",
                line,
                re.IGNORECASE,
            )
            if m:
                val = m.group(1).strip()
                if val and val.lower() not in {"n/a", "none", "unknown"}:
                    alts.append(val)
                continue
            # bracketed original title like "[ガルディナ王国興国記]"
            if re.match(r"^[\[(（【].+[\])）】]$", line) and len(line) < 120:
                val = line.strip("[]()（）【】").strip()
                if val and any("\u3000" <= c <= "\u9fff" or "\uac00" <= c <= "\ud7af" for c in val):
                    alts.append(val)
        # dedupe
        seen: set[str] = set()
        out: list[str] = []
        for a in alts:
            k = a.lower()
            if k in seen or k == (main_title or "").lower():
                continue
            seen.add(k)
            out.append(a)
        return out

    # -- TOC / chapter resolution ---------------------------------------- #

    def _extract_toc_links(self, html: str, novel_url: str) -> list[dict[str, str]]:
        soup = _make_soup(html)
        novel_norm = _norm_url(novel_url)
        links: list[dict[str, str]] = []
        seen: set[str] = set()
        for a in soup.select("a[href]"):
            if not isinstance(a, Tag):
                continue
            href = str(a.get("href") or "").strip()
            if not href or href.startswith("#"):
                continue
            if href.startswith("/"):
                href = "https://xantandminions.wordpress.com" + href
            href = href.split("#")[0]
            text = squash_html_text(a.get_text(" ", strip=True))
            if not text:
                continue
            parsed = urlparse(href)
            if parsed.scheme not in {"http", "https"}:
                continue
            host = (parsed.netloc or "").lower()
            host = host.removeprefix("www.")
            norm = _norm_url(href)
            if norm in seen or norm == novel_norm:
                continue

            if host != _HOST:
                # Off-site: only log if it looks like a chapter link.
                if not _is_offsite_nonchapter(href, text) and (
                    _CHAPTERISH_RE.search(text) or _CHAPTERISH_RE.search(_slug_of(href))
                ):
                    logger.warning("Off-site TOC link skipped: %s (%s)", text, href)
                continue

            # On-site but not a content page.
            path = unquote(parsed.path).rstrip("/")
            if not path or path == "/":
                continue
            if "/wp-content/" in path:
                continue
            parts = [p for p in path.split("/") if p]
            # Skip utility pages.
            if len(parts) == 1 and parts[0].lower() in {
                "series",
                "hostedworks",
                "downloads",
                "staff",
                "contact-us",
                "apply-today",
                "about",
                "home",
            }:
                continue
            # Skip category/tag/author/feed links.
            if parts[0].lower() in {"category", "tag", "author", "feed", "wp-admin"}:
                continue

            # It's an on-site candidate.
            seen.add(norm)
            links.append({"url": href, "text": text, "slug": _normalize_slug(_slug_of(href))})
        return links

    def _resolve_toc_link(
        self,
        link: dict[str, str],
        by_url: dict[str, dict[str, Any]],
        by_slug: dict[str, list[dict[str, Any]]],
        novel_page_id: int,
        novel_slug: str,
    ) -> dict[str, Any] | None:
        href = link["url"]
        norm = _norm_url(href)
        # 1) Exact URL match.
        item = by_url.get(norm)
        if item is not None:
            return item

        slug = _normalize_slug(link.get("slug") or _slug_of(href))
        if not slug:
            return None

        candidates = list(by_slug.get(slug, []))

        # 2) Numeric suffix fallback for stale slugs (e.g. foo -> foo-2).
        if not candidates:
            m = re.match(r"^(.*?)(?:-(\d+))?$", slug)
            if m and m.group(2) is None:
                # Try -2 as a stale-slug fallback.
                candidates = list(by_slug.get(slug + "-2", []))
            elif m and m.group(2) == "2":
                base = m.group(1)
                candidates = list(by_slug.get(base, []))

        if not candidates:
            return None

        # Disambiguate.
        if len(candidates) == 1:
            return candidates[0]

        # Prefer child page of this novel.
        child_pages = [
            c
            for c in candidates
            if c.get("type") == "page"
            and isinstance(c.get("parent"), dict)
            and c["parent"].get("ID") == novel_page_id
        ]
        if len(child_pages) == 1:
            return child_pages[0]
        if len(child_pages) > 1:
            candidates = child_pages

        # Prefer page whose URL is under the novel path.
        novel_prefix = f"{_HOST}/{novel_slug}/"
        under_novel = [
            c for c in candidates if _norm_url(str(c.get("URL") or "")).startswith(novel_prefix)
        ]
        if len(under_novel) == 1:
            return under_novel[0]
        if len(under_novel) > 1:
            candidates = under_novel

        # Prefer pages over posts.
        pages = [c for c in candidates if c.get("type") == "page"]
        if len(pages) == 1:
            return pages[0]
        if len(pages) > 1:
            candidates = pages

        # Still ambiguous.
        logger.warning(
            "Ambiguous chapter slug %r (%d candidates), dropping: %s",
            slug,
            len(candidates),
            href,
        )
        return None

    def _is_probable_chapter(self, item: dict[str, Any], title: str) -> bool:
        url = str(item.get("URL") or "")
        slug = str(item.get("slug") or "")
        if _is_meta_chapter(url=url, title=title, slug=slug):
            return False
        # Reject obvious non-story pages.
        if item.get("type") == "page":
            # Child pages under a novel are almost always chapters.
            # But still reject meta slugs.
            pass
        # Reject empty/password-protected placeholder with no content? can't know here.
        return True

    def _chapter_title(self, item: dict[str, Any], fallback: str) -> str:
        title = squash_html_text(str(item.get("title") or "")) or squash_html_text(fallback)
        # Remove site name suffixes if any.
        title = re.sub(r"\s*[–—|]\s*Xant\s*&\s*Minions\s*$", "", title, flags=re.IGNORECASE).strip()
        # Collapse whitespace.
        title = " ".join(title.split())
        return title

    def _resolve_chapters(
        self,
        novel_page: dict[str, Any],
        toc_links: list[dict[str, str]],
        by_url: dict[str, dict[str, Any]],
        by_slug: dict[str, list[dict[str, Any]]],
        novel_slug: str,
    ) -> list[dict[str, Any]]:
        novel_page_id = int(novel_page.get("ID") or 0)
        resolved: list[dict[str, Any]] = []
        seen_ids: set[tuple[str, int]] = set()
        seen_urls: set[str] = set()
        unresolved: list[str] = []

        def add_item(item: dict[str, Any], source_url: str) -> bool:
            key = (str(item.get("type") or ""), int(item.get("ID") or 0))
            url_norm = _norm_url(str(item.get("URL") or source_url))
            if key in seen_ids or (url_norm and url_norm in seen_urls):
                return False
            if key[1]:
                seen_ids.add(key)
            if url_norm:
                seen_urls.add(url_norm)
            resolved.append(item)
            return True

        for link in toc_links:
            item = self._resolve_toc_link(link, by_url, by_slug, novel_page_id, novel_slug)
            if item is None:
                unresolved.append(f"{link.get('text', '')} -> {link.get('url', '')}")
                continue
            title = self._chapter_title(item, link.get("text", ""))
            if not self._is_probable_chapter(item, title):
                logger.warning("Skipping non-chapter TOC entry: %s (%s)", title, item.get("URL"))
                continue
            add_item(item, link["url"])

        # Add child pages not linked from TOC (real chapters that exist).
        child_pages: list[dict[str, Any]] = []
        for item in self._all_indexed():
            if item.get("type") != "page":
                continue
            parent = item.get("parent")
            parent_id = parent.get("ID") if isinstance(parent, dict) else None
            if parent_id == novel_page_id:
                child_pages.append(item)
        # stable order: menu_order then title then date
        child_pages.sort(
            key=lambda x: (
                int(x.get("menu_order") or 0),
                str(x.get("date") or ""),
                str(x.get("title") or ""),
            )
        )
        for item in child_pages:
            key = (str(item.get("type") or ""), int(item.get("ID") or 0))
            url_norm = _norm_url(str(item.get("URL") or ""))
            if key in seen_ids or (url_norm and url_norm in seen_urls):
                continue
            title = self._chapter_title(item, "")
            if not self._is_probable_chapter(item, title):
                logger.warning("Skipping non-chapter child page: %s (%s)", title, item.get("URL"))
                continue
            add_item(item, str(item.get("URL") or ""))
            logger.debug("Added unlinked child page as chapter: %s", item.get("URL"))

        if unresolved:
            for entry in unresolved[:20]:
                logger.warning("Unresolved TOC link (skipped): %s", entry)
            if len(unresolved) > 20:
                logger.warning("... and %d more unresolved TOC links", len(unresolved) - 20)

        return resolved

    def _detect_mtl(self, items: list[dict[str, Any]]) -> bool:
        for item in items:
            text = f"{item.get('title') or ''} {item.get('excerpt') or ''}"
            if _MTL_RE.search(text):
                return True
        return False

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        slug = self._novel_slug_from_url()
        novel_page = self._fetch_novel_page(slug)
        novel_url = str(novel_page.get("URL") or novel.url)

        # Status from series section (best effort).
        section_status = NovelStatus.unknown
        try:
            # Only parse series page if we don't have it cached on instance.
            if not self._series_status:
                for n in self._load_catalog():
                    self._series_status[_norm_url(n["url"])] = n["status"]
            section_status = self._series_status.get(_norm_url(novel_url), NovelStatus.unknown)
        except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            logger.warning("Could not load series status map: %s", e)

        self._parse_novel_meta(novel_page, section_status, novel)

        html = str(novel_page.get("content") or "")
        toc_links = self._extract_toc_links(html, novel_url)
        by_url, by_slug = self._build_lookup()
        resolved = self._resolve_chapters(novel_page, toc_links, by_url, by_slug, slug)

        # Filter locked / empty / meta.
        chapters: list[dict[str, Any]] = []
        locked = 0
        for item in resolved:
            title = self._chapter_title(item, "")
            if _is_meta_chapter(
                url=str(item.get("URL") or ""),
                title=title,
                slug=str(item.get("slug") or ""),
            ):
                logger.warning("Skipping meta/non-chapter page: %s", item.get("URL"))
                continue
            if item.get("password"):
                locked += 1
                logger.warning("Skipping locked/password-protected chapter: %s", item.get("URL"))
                continue
            chapters.append(item)

        if locked:
            logger.warning("Skipped %d locked chapter(s) for %s", locked, novel_url)

        # MTL detection (generic, from chapter excerpts).
        if self._detect_mtl(chapters):
            novel.is_mtl = True
            logger.warning("MTL marker detected in chapter excerpts for %s", novel_url)

        if not chapters:
            raise LNException(f"No resolvable chapters found for {novel_url}")

        self._chapter_ids: dict[str, int] = {}
        self._chapter_meta: dict[str, dict[str, Any]] = {}
        novel.chapters = []
        for i, item in enumerate(chapters):
            url = str(item.get("URL") or "")
            cid = int(item.get("ID") or 0)
            title = self._chapter_title(item, f"Chapter {i + 1}")
            novel.chapters.append(Chapter(id=i + 1, title=title, url=url))
            if url:
                self._chapter_ids[url] = cid
                self._chapter_meta[url] = item

        novel.volumes = [Volume(id=1, title="Chapters")]

    # -- chapter download ------------------------------------------------ #

    def download_chapter(self, chapter: Chapter) -> None:
        url = chapter.url
        post_id = getattr(self, "_chapter_ids", {}).get(url)
        html = ""
        if post_id:
            data = self._fetch_post(
                post_id,
                "ID,title,URL,content,type,status,password",
            )
            if data.get("password"):
                raise LNException(f"Password-protected chapter: {url}")
            html = str(data.get("content") or "")
        if not html:
            # Fallback: fetch by slug.
            slug = _normalize_slug(_slug_of(url))
            for post_type in ("page", "post"):
                item = self._fetch_by_slug(
                    slug, post_type, "ID,title,URL,content,type,status,password"
                )
                if item and _norm_url(str(item.get("URL") or "")) == _norm_url(url):
                    if item.get("password"):
                        raise LNException(f"Password-protected chapter: {url}")
                    html = str(item.get("content") or "")
                    break
            if not html:
                # Last resort: try by slug regardless of exact URL match.
                for post_type in ("page", "post"):
                    item = self._fetch_by_slug(
                        slug, post_type, "ID,title,URL,content,type,status,password"
                    )
                    if item and str(item.get("content") or ""):
                        if item.get("password"):
                            raise LNException(f"Password-protected chapter: {url}")
                        html = str(item.get("content") or "")
                        break
        if not html:
            raise LNException(f"No chapter body found: {url}")

        soup = _make_soup(html)
        root = soup.body or soup
        self._clean_chapter_body(root)
        chapter.body = self.cleaner.extract_contents(root)

    def _clean_chapter_body(self, root: Any) -> None:
        # Remove WordPress/share/nav junk.
        for sel in [
            ".sharedaddy",
            ".wpcnt",
            ".jp-relatedposts",
            ".post-navigation",
            ".nav-links",
            "#jp-post-flair",
            ".wp-block-buttons",
            ".wp-block-post-navigation-link",
        ]:
            for el in root.select(sel):
                el.decompose()

        # Remove prev/index/next nav paragraphs/links and empty paragraphs.
        nav_re = re.compile(
            r"^(?:prev(?:ious)?|next|index|table of contents|toc|home)\s*$",
            re.IGNORECASE,
        )
        for el in list(root.find_all(["p", "div", "span"])):
            if not isinstance(el, Tag):
                continue
            text = squash_html_text(el.get_text(" ", strip=True))
            if not text:
                # keep images/hrs
                if el.find(["img", "hr", "figure", "iframe"]):
                    continue
                # remove empty containers
                if el.name in {"p", "div"}:
                    el.decompose()
                continue
            # Pure nav line like "Prev – Index – Next"
            links = el.find_all("a")
            if links:
                link_texts = [squash_html_text(a.get_text(" ", strip=True)) for a in links]
                if link_texts and all(
                    nav_re.match(t) or t in {"←", "→", "«", "»"} for t in link_texts if t
                ):
                    # also ensure there's no other meaningful text
                    rest = text
                    for t in link_texts:
                        rest = rest.replace(t, " ")
                    rest = re.sub(r"[\s\-–—|•·/\\]+", " ", rest).strip()
                    if not rest:
                        el.decompose()
                        continue
            # Standalone nav text without links
            if nav_re.match(text) and len(text) < 40:
                el.decompose()
                continue
            # "Prev – Index – Next" as plain text
            if re.match(
                r"^(?:prev(?:ious)?\s*[–—\-|/]\s*)?(?:index|toc|table of contents)"
                r"(\s*[–—\-|/]\s*next)?\s*$",
                text,
                re.IGNORECASE,
            ):
                el.decompose()
                continue
            if re.match(
                r"^prev(?:ious)?\s*[–—\-|/]\s*index\s*[–—\-|/]\s*next\s*$",
                text,
                re.IGNORECASE,
            ):
                el.decompose()
                continue

        # Remove "This series was dropped due to..." / licensing notices? No - not generic.
        # But remove obvious "Xant & Minion team note" promo/meta blocks? The prompt says
        # "strip WP junk/nav and generic promo/meta leaks..." A licensing takedown note
        # is meta; keep it only if it's clearly not story. Better to strip specific
        # "team note" style blocks that are short and non-story.
        for el in list(root.find_all(["p", "div", "blockquote"])):
            if not isinstance(el, Tag):
                continue
            text = squash_html_text(el.get_text(" ", strip=True))
            if not text:
                continue
            if len(text) > 500:
                continue
            if re.match(r"^(?:xant\s*&\s*minion(?:s)?\s+team\s+note)\s*:", text, re.IGNORECASE):
                # remove this and following siblings that look like the note
                # but be conservative - just remove this block
                el.decompose()
                continue
            if re.search(
                r"\bthis series was dropped due to it being officially licensed\b",
                text,
                re.IGNORECASE,
            ):
                el.decompose()
                continue
            if (
                re.search(r"\bplease do not pick up the translation\b", text, re.IGNORECASE)
                and len(text) < 300
            ):
                el.decompose()
                continue

        # Remove trailing "for the full farewell message see here" style leftover links
        for el in list(root.find_all(["p", "div"])):
            if not isinstance(el, Tag):
                continue
            text = squash_html_text(el.get_text(" ", strip=True)).lower()
            if not text:
                continue
            if re.match(r"^for the full farewell message see here\.?$", text):
                el.decompose()
