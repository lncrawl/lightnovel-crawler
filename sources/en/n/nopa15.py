"""Nopa15 (nopa15.wordpress.com) — English fan translations of Korean web
novels, hosted on WordPress.com.

Novels are WordPress pages (type=page); each page holds the novel title and a
table of contents linking to chapter posts. Chapters are standard WordPress
posts discovered by resolving those TOC links against the site's post index
(public-api.wordpress.com). Off-site TOC links (e.g. volumes hosted elsewhere)
are logged and skipped, never followed. Password-protected posts are not
listed by the API and, if encountered, are treated as locked.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, List
from urllib.parse import unquote, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.exceptions import LNException


def _squash(text: Any) -> str:
    return " ".join(unescape(str(text or "")).split())


def _norm_key(text: Any) -> str:
    return " ".join(_squash(text).split()).casefold()


logger = logging.getLogger(__name__)

_HOST = "nopa15.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/" + _HOST

_PAGE_FIELDS = "ID,slug,title,URL,date,modified,type,status,password,parent,content,excerpt"
_POST_SCAN_FIELDS = "ID,slug,title,URL,date,type,status,password"
_MAX_POST_PAGES = 30
_MIN_CATALOG = 3
_CATALOG_TTL_DAYS = 7

# A dated WordPress post permalink on this host.
_POST_PATH_RE = re.compile(r"^/\d{4}/\d{2}/\d{2}/[^/]+/?$")

# Decorative separator lines on pages/chapters ("." / "..." / em dashes).
_SEP_RE = re.compile(r"^[.\s·•\-–—_~]+$")

# Explicit end-of-story markers.
_END_RE = re.compile(
    r"(?:\[END\]|\(END\)|<END>|\bTHE\s+END\b|–\s*THE\s+END\s*–)",
    re.IGNORECASE,
)

# Section/volume heading markers (standalone TOC labels).
_VOL_MARK_RE = re.compile(
    r"^(?:volume|vol\.?|arc|book|season|part|act|episode|side\s+stor(?:y|ies)"
    r"|extra(?:s)?|specials?|bonus|interlude|prologue|epilogue)\b",
    re.IGNORECASE,
)
_NUMBERED_SECTION_RE = re.compile(r"^\d+\s*[.．–—\-:]\s*\S")

# Generic TOC headings that are not novel titles and not volume names.
_GENERIC_TOC_RE = re.compile(
    r"^(?:table\s+of\s+contents|toc|contents?|chapters?|chapter\s+list"
    r"|index|here)\s*[:：]?$",
    re.IGNORECASE,
)

# Chapter body navigation lines.
_NAV_LINE_RE = re.compile(
    r"^(?:[<«←❮‹]+\s*)?"
    r"(?:previous|prev|next|first|last|home|table\s+of\s+contents|toc|index|end|the\s+end)"
    r"(?:\s*(?:chapter|part|post))?"
    r"(?:(?:\s*[|/»>→❯›\-\u2013\u2014]+\s*|\s+)"
    r"(?:previous|prev|next|first|last|home|table\s+of\s+contents|toc|index|end|the\s+end)"
    r"(?:\s*(?:chapter|part|post))?)*"
    r"(?:\s*[>»→❯›]+)?\s*$",
    re.IGNORECASE,
)

# Locked/password content markers in a body.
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

# Obvious non-story post slugs/titles.
_META_SLUG_RE = re.compile(
    r"^(?:announcement|announcements?|news|site-?update|hiatus-?notice"
    r"|schedule|poll|giveaway|recruit(?:ment)?)\b",
    re.IGNORECASE,
)
_META_TITLE_RE = re.compile(
    r"^\s*\[(?:announcement|notice|site\s+update|schedule)\]",
    re.IGNORECASE,
)


def _normalize_post_path(url: str) -> str | None:
    """Return the normalized on-site post permalink path, or None."""
    try:
        parsed = urlparse(unescape((url or "").strip()))
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if host not in {_HOST, "www." + _HOST}:
        return None
    path = unquote(parsed.path or "")
    # Strip trailing junk such as "[]" from malformed links.
    path = re.sub(r"\[[^\]]*\]\s*$", "", path).rstrip("/")
    if not path:
        return None
    if not _POST_PATH_RE.match(path + "/"):
        return None
    return path.lower()


def _post_slug_from_path(path: str) -> str:
    return (path or "").rstrip("/").rsplit("/", 1)[-1].lower()


def _normalize_page_url(url: str) -> str:
    try:
        parsed = urlparse((url or "").strip())
    except ValueError:
        return url
    path = unquote(parsed.path or "/").rstrip("/")
    if not path:
        path = ""
    slug = path.rsplit("/", 1)[-1].lower() if path else ""
    return f"https://{_HOST}/{slug}/" if slug else f"https://{_HOST}/"


def _page_slug(url: str) -> str:
    try:
        path = unquote(urlparse((url or "").strip()).path or "")
    except ValueError:
        path = url or ""
    return path.rstrip("/").rsplit("/", 1)[-1].lower()


def _is_sep_text(text: str) -> bool:
    stripped = (text or "").strip()
    return not stripped or bool(_SEP_RE.match(stripped))


def _is_generic_toc_heading(text: str) -> bool:
    t = _squash(text)
    if not t:
        return True
    if _GENERIC_TOC_RE.match(t):
        return True
    # "Chapters 1-7 :" / "Chapters 1-7:" style labels.
    return bool(re.match(r"^chapters?\s+\d+[\s\-–—to]+\d+\s*[:：]?$", t, re.IGNORECASE))


def _is_section_heading(text: str) -> bool:
    t = _squash(text)
    if not t or len(t) > 160:
        return False
    if _is_generic_toc_heading(t):
        return False
    if _VOL_MARK_RE.match(t):
        return True
    if _NUMBERED_SECTION_RE.match(t):
        return True
    # Short "Fanfiction:" / "Side Story:" style labels.
    return bool(re.match(r"^[A-Za-z][A-Za-z\s'\-]{0,40}:\s*$", t) and len(t) <= 40)


def _is_title_candidate(text: str, page_title: str) -> bool:
    t = _squash(text)
    if not t or len(t) > 160:
        return False
    if _is_sep_text(t):
        return False
    if _is_generic_toc_heading(t):
        return False
    if _is_section_heading(t):
        return False
    # URLs are not titles.
    if re.match(r"^https?://", t, re.IGNORECASE):
        return False
    return _norm_key(t) != _norm_key(page_title)


def _looks_like_novel_page(slug: str, title: str) -> bool:
    if not slug:
        return False
    # Reject obvious non-novel utility pages.
    if slug in {"about", "contact", "home", "blog", "privacy-policy"}:
        return False
    if _META_SLUG_RE.match(slug):
        return False
    return not _META_TITLE_RE.match(_squash(title))


def _page_display_title(page_title: str, page_html: str) -> tuple[str, str | None]:
    """Return (display_title, alt_title_or_none)."""
    soup = PageSoup.create(page_html or "", parser="html.parser")
    page_title_clean = _squash(page_title)
    # Collect candidate text blocks in order, skipping link-bearing blocks.
    for el in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li"]):
        # Skip elements nested inside another block we'll visit separately
        # by only considering elements that don't contain chapter links and
        # have direct meaningful text.
        if el.find("a", href=True):
            # If this block contains links, it may still be the title block
            # only in degenerate cases; skip.
            # But also stop once we hit chapter links.
            if any(
                _normalize_post_path(str(a.get("href") or "")) for a in el.find_all("a", href=True)
            ):
                break
            # Non-chapter links (offsite) - don't treat as title.
            continue
        text = _squash(el.get_text(" ", strip=True))
        if not text or _is_sep_text(text):
            continue
        # Skip empty structural blocks
        if not el.get_text(strip=True):
            continue
        if _is_title_candidate(text, page_title_clean):
            # Use it as display title when it's meaningfully different.
            if _norm_key(text) != _norm_key(page_title_clean):
                return text, page_title_clean
            return page_title_clean, None
        # If it's the same as page title, keep scanning (might be a heading repeat).
        if _norm_key(text) == _norm_key(page_title_clean):
            continue
        # Section marker / generic heading before first chapter link: stop title scan.
        if _is_section_heading(text) or _is_generic_toc_heading(text):
            break
    return page_title_clean, None


def _extract_post_links(page_html: str) -> list[str]:
    """Return normalized on-site post permalink paths found in page HTML."""
    soup = PageSoup.create(page_html or "", parser="html.parser")
    out: list[str] = []
    for a in soup.find_all("a", href=True):
        path = _normalize_post_path(str(a.get("href") or ""))
        if path:
            out.append(path)
    return out


class Nopa15Crawler(CrawlerTemplate):
    base_url = ["https://nopa15.wordpress.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._post_index: dict[str, dict[str, Any]] | None = None
        self._post_index_by_slug: dict[str, dict[str, Any]] | None = None
        self._pages_cache: list[dict[str, Any]] | None = None
        self._catalog_cache: list[dict[str, str]] | None = None

    # ------------------------------------------------------------------
    # Catalog
    # ------------------------------------------------------------------

    def _fetch_pages(self) -> list[dict[str, Any]]:
        if self._pages_cache is not None:
            return self._pages_cache
        pages: list[dict[str, Any]] = []
        offset = 0
        while True:
            data = self.scraper.get_json(
                f"{_API}/posts/?type=page&number=100&offset={offset}"
                f"&fields={_PAGE_FIELDS}&order=ASC"
            )
            batch = data.get("posts") or []
            if not batch:
                break
            pages.extend(batch)
            offset += len(batch)
            if len(batch) < 100:
                break
            if offset >= 500:
                break

        out: list[dict[str, Any]] = []
        for p in pages:
            if (p.get("type") or "page") != "page":
                continue
            if p.get("status") and p.get("status") != "publish":
                continue
            if p.get("password"):
                continue
            if p.get("parent"):
                continue
            slug = (p.get("slug") or "").strip().lower()
            title = _squash(p.get("title") or "")
            if not _looks_like_novel_page(slug, title):
                continue
            out.append(p)
        self._pages_cache = out
        return out

    def _build_catalog(self) -> list[dict[str, str]]:
        pages = self._fetch_pages()
        novels: list[dict[str, str]] = []
        seen: set[str] = set()
        for p in pages:
            slug = (p.get("slug") or "").strip().lower()
            url = (p.get("URL") or f"https://{_HOST}/{slug}/").strip()
            norm_url = _normalize_page_url(url)
            if norm_url in seen:
                continue
            seen.add(norm_url)
            page_title = _squash(p.get("title") or slug)
            content = p.get("content") or ""
            display_title, alt = _page_display_title(page_title, content)
            chapter_links = _extract_post_links(content)
            # Exclude empty/teaser pages (lone fragment or no on-site chapters).
            if len(chapter_links) < 2:
                logger.warning(
                    "Skipping page with too few chapter links (%d): %s",
                    len(chapter_links),
                    url,
                )
                continue
            novels.append(
                {
                    "title": display_title,
                    "url": norm_url,
                    "page_title": page_title,
                    "alt_title": alt or "",
                    "slug": slug,
                }
            )
        if not novels:
            raise LNException(f"No novels found on {_HOST}")
        if len(novels) < _MIN_CATALOG:
            raise LNException(f"Catalog too small on {_HOST}: {len(novels)} entries")
        return novels

    def _catalog(self) -> list[dict[str, str]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def search(self, query: str) -> List[SearchResult]:
        if not query or not query.strip():
            return []
        terms = [t for t in query.lower().split() if t]
        catalog = self._catalog()
        results: list[SearchResult] = []
        for item in catalog:
            hay = " ".join(
                [
                    item.get("title", ""),
                    item.get("alt_title", ""),
                    item.get("page_title", ""),
                ]
            ).lower()
            if all(t in hay for t in terms):
                results.append(
                    SearchResult(
                        title=item["title"],
                        url=item["url"],
                        info=_squash(item.get("page_title", "")),
                    )
                )
        return results[:50]

    # ------------------------------------------------------------------
    # Post index (for resolving TOC links)
    # ------------------------------------------------------------------

    def _build_post_index(
        self,
    ) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        by_path: dict[str, dict[str, Any]] = {}
        by_slug: dict[str, dict[str, Any]] = {}
        page = 1
        total = 0
        while page <= _MAX_POST_PAGES:
            data = self.scraper.get_json(
                f"{_API}/posts/?number=100&page={page}&fields={_POST_SCAN_FIELDS}&order=DESC"
            )
            batch = data.get("posts") or []
            if not batch:
                break
            for p in batch:
                total += 1
                if p.get("status") and p.get("status") != "publish":
                    continue
                # Skip obvious non-story posts.
                slug = (p.get("slug") or "").strip().lower()
                title = _squash(p.get("title") or "")
                if _META_SLUG_RE.match(slug) or _META_TITLE_RE.match(title):
                    continue
                path = _normalize_post_path(p.get("URL") or "")
                if not path:
                    continue
                rec = {
                    "id": p.get("ID"),
                    "slug": slug,
                    "title": title,
                    "url": f"https://{_HOST}{path}/",
                    "path": path,
                    "password": bool(p.get("password")),
                }
                by_path.setdefault(path, rec)
                if slug:
                    by_slug.setdefault(slug, rec)
            if len(batch) < 100:
                break
            page += 1

        logger.info("Built post index for %s: %d posts", _HOST, len(by_path))
        return by_path, by_slug

    def _ensure_post_index(self) -> None:
        if self._post_index is None or self._post_index_by_slug is None:
            self._post_index, self._post_index_by_slug = self._build_post_index()

    def _resolve_post_link(self, href: str) -> dict[str, Any] | None:
        """Resolve a TOC href to a post record, or None if not resolvable."""
        self._ensure_post_index()
        if self._post_index is None or self._post_index_by_slug is None:
            raise LNException("Post index not initialized")

        path = _normalize_post_path(href)
        if path:
            hit = self._post_index.get(path)
            if hit:
                return hit
            # Fallback: slug lookup (handles malformed links / stale path forms).
            slug = _post_slug_from_path(path)
            if slug:
                hit = self._post_index_by_slug.get(slug)
                if hit:
                    return hit
        return None

    # ------------------------------------------------------------------
    # Page parsing
    # ------------------------------------------------------------------

    def _parse_page(
        self, page_title: str, page_html: str
    ) -> tuple[str, list[str], list[dict[str, str]], NovelStatus]:
        soup = PageSoup.create(page_html or "", parser="html.parser")
        page_title_clean = _squash(page_title)

        display_title = page_title_clean
        alt_titles: list[str] = []
        title_picked = False

        chapters: list[dict[str, str]] = []
        seen_paths: set[str] = set()
        current_volume = ""
        status = NovelStatus.unknown

        # Track end markers in full page text as a fallback.
        page_text = _squash(soup.get_text(" ", strip=True))
        has_end_marker = bool(_END_RE.search(page_text))

        blocks = soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li"])
        for el in blocks:
            # Skip nested blocks that will be visited as their own block.
            # (A p inside another p is invalid, but divs can nest; we don't
            # iterate divs here.)
            anchors = el.find_all("a", href=True)
            post_links: list[tuple[str, str]] = []  # (href, link_text)
            offsite_links: list[tuple[str, str]] = []
            for a in anchors:
                href = str(a.get("href") or "").strip()
                if not href:
                    continue
                try:
                    host = (urlparse(unescape(href)).hostname or "").lower()
                except ValueError:
                    host = ""
                norm_path = _normalize_post_path(href)
                if norm_path:
                    link_text = _squash(a.get_text(" ", strip=True))
                    post_links.append((href, link_text))
                    continue
                # On-site but not a post permalink.
                if host in {_HOST, "www." + _HOST}:
                    continue
                # Off-site link.
                if host:
                    link_text = _squash(a.get_text(" ", strip=True))
                    offsite_links.append((href, link_text))

            if post_links:
                for href, link_text in post_links:
                    resolved = self._resolve_post_link(href)
                    if not resolved:
                        # Try to classify unresolved link.
                        slug = _post_slug_from_path(
                            _normalize_post_path(href) or unquote(urlparse(href).path)
                        )
                        logger.warning(
                            "Skipped unresolved TOC link on %s: %s (slug=%s)",
                            page_title_clean,
                            href,
                            slug,
                        )
                        continue
                    if resolved.get("password"):
                        logger.warning(
                            "Skipped locked TOC link on %s: %s",
                            page_title_clean,
                            resolved.get("url"),
                        )
                        continue
                    path = resolved["path"]
                    if path in seen_paths:
                        continue
                    seen_paths.add(path)

                    # Title: prefer TOC link text, fall back to post title.
                    chap_title = link_text or resolved.get("title") or ""
                    chap_title = _squash(chap_title)
                    if not chap_title:
                        chap_title = _squash(resolved.get("title") or "")

                    # Detect volume from chapter title (e.g. "Volume 4 Chapter 11").
                    vol = current_volume
                    m = re.match(
                        r"^(Volume\s+\d+|Vol\.?\s*\d+|Book\s+\d+|Arc\s+\d+)\b",
                        chap_title,
                        re.IGNORECASE,
                    )
                    if m:
                        vol = _squash(m.group(1))
                        current_volume = vol

                    chapters.append(
                        {
                            "title": chap_title,
                            "url": resolved["url"],
                            "volume": vol,
                            "post_title": _squash(resolved.get("title") or ""),
                        }
                    )
                continue

            # No post links in this block. Log off-site links (they may be
            # off-site chapter references).
            for href, link_text in offsite_links:
                logger.warning(
                    "Skipped off-site TOC link on %s: %s (%s)",
                    page_title_clean,
                    href,
                    link_text or "no text",
                )
            if offsite_links:
                # Don't interpret a block that contained off-site links as a
                # title/volume heading.
                continue

            # Text-only block: maybe title or volume heading.
            text = _squash(el.get_text(" ", strip=True))
            if not text or _is_sep_text(text):
                continue

            if not title_picked:
                if _norm_key(text) == _norm_key(page_title_clean):
                    # Same as page title (acronym heading) - skip.
                    continue
                if _is_title_candidate(text, page_title_clean):
                    display_title = text
                    alt_titles = [page_title_clean]
                    title_picked = True
                    continue
                if _is_section_heading(text) or _is_generic_toc_heading(text):
                    # A section heading before any title candidate - unusual,
                    # but treat as volume heading.
                    title_picked = True
                    if _is_section_heading(text):
                        current_volume = text
                    continue
                # Unknown text before chapters; skip.
                continue

            # After title is picked: detect volume/section headings.
            if _is_section_heading(text):
                current_volume = text
                continue

            # Ignore other non-link text (e.g. stray notes) but keep END marker detection.

        # Status detection.
        if has_end_marker:
            status = NovelStatus.completed
        else:
            # Also check chapter titles (TOC label and post title) near the end.
            for row in chapters[-10:]:
                for key in ("title", "post_title"):
                    if _END_RE.search(row.get(key) or ""):
                        status = NovelStatus.completed
                        break
                if status == NovelStatus.completed:
                    break

        # If no explicit end marker, leave as unknown.

        # Deduplicate alt titles and don't duplicate display title.
        deduped_alts: list[str] = []
        seen_alt: set[str] = set()
        for alt in alt_titles:
            n = _norm_key(alt)
            if not n or n == _norm_key(display_title) or n in seen_alt:
                continue
            seen_alt.add(n)
            deduped_alts.append(_squash(alt))

        return display_title, deduped_alts, chapters, status

    # ------------------------------------------------------------------
    # Novel info
    # ------------------------------------------------------------------

    def _find_page(self, url: str) -> dict[str, Any]:
        slug = _page_slug(url)
        pages = self._fetch_pages()
        for p in pages:
            if (p.get("slug") or "").strip().lower() == slug:
                return p
        # Fallback: direct lookup.
        data = self.scraper.get_json(f"{_API}/posts/slug:{slug}?type=page&fields={_PAGE_FIELDS}")
        if not isinstance(data, dict) or not data.get("ID"):
            raise LNException(f"Novel page not found: {url}")
        if data.get("password"):
            raise LNException(f"Novel page is password-protected: {url}")
        return data

    def read_novel(self, novel: Novel) -> None:
        page = self._find_page(novel.url)
        page_title = _squash(page.get("title") or page.get("slug") or "")
        page_url = (page.get("URL") or novel.url).strip()
        novel.url = _normalize_page_url(page_url)

        content = page.get("content") or ""
        display_title, alt_titles, chapter_rows, status = self._parse_page(page_title, content)

        novel.title = display_title or page_title
        if alt_titles:
            novel.alternative_titles = alt_titles
        novel.status = status.value

        if not chapter_rows:
            raise LNException(f"No chapters found for {novel.url}")

        vol_ids: dict[str, int] = {}

        def ensure_volume(name: str) -> int:
            key = name or ""
            if key in vol_ids:
                return vol_ids[key]
            vid = len(vol_ids) + 1
            vol_ids[key] = vid
            title = key if key else (novel.title or "Chapters")
            novel.add_volume(id=vid, title=title)
            return vid

        has_named = any((row.get("volume") or "").strip() for row in chapter_rows)
        default_vol = novel.title or "Chapters"

        for idx, row in enumerate(chapter_rows, start=1):
            vol_name = (row.get("volume") or "").strip()
            if not vol_name:
                vol_name = default_vol if not has_named else "Chapters"
            vid = ensure_volume(vol_name)
            novel.add_chapter(
                id=idx,
                volume=vid,
                title=row["title"],
                url=row["url"],
            )

    # ------------------------------------------------------------------
    # Chapter download
    # ------------------------------------------------------------------

    def download_chapter(self, chapter: Chapter) -> None:
        slug = _post_slug_from_path(urlparse(chapter.url).path)
        if not slug:
            raise LNException(f"Cannot extract slug from chapter URL: {chapter.url}")

        data = None
        try:
            data = self.scraper.get_json(
                f"{_API}/posts/slug:{slug}?fields=ID,slug,title,URL,type,status,password,content"
            )
        except Exception as exc:
            # WP.com API may return 403 for password-protected/private posts.
            status_code = getattr(getattr(exc, "response", None), "status_code", None)
            msg = str(exc).lower()
            if status_code in (401, 403) or "403" in msg or "401" in msg:
                raise LNException("Chapter is locked/password-protected on the source") from exc
            raise

        if not isinstance(data, dict) or not data.get("ID"):
            raise LNException(f"Chapter not found: {chapter.url}")

        if data.get("password"):
            raise LNException("Chapter is password-protected on the source")

        content = data.get("content") or ""
        if not content.strip():
            # Some locked/private posts may return empty content.
            raise LNException(f"Empty chapter content: {chapter.url}")

        soup = self.scraper.make_soup(content)
        body = soup.find("body") or soup

        # Remove junk tags.
        for tag in body.find_all(
            ["script", "style", "noscript", "iframe", "form", "svg", "button"]
        ):
            tag.decompose()

        # Remove WordPress block separators / decorative elements.
        for tag in body.find_all("hr"):
            tag.decompose()

        # Remove sharing/like blocks.
        for tag in body.find_all(
            class_=re.compile(r"(?:sharedaddy|sd-sharing|jp-relatedposts|wpcnt)", re.IGNORECASE)
        ):
            tag.decompose()

        # Detect password form marker.
        text_all = _squash(body.get_text(" ", strip=True))
        if _LOCKED_BODY_RE.search(text_all):
            raise LNException("Chapter is password-protected on the source")

        # Remove navigation paragraphs/lines.
        for el in list(body.find_all(["p", "div", "nav"])):
            text = _squash(el.get_text(" ", strip=True))
            if not text:
                continue
            if _NAV_LINE_RE.match(text) and len(text) <= 120:
                # Only remove if it's short (nav-like), not real content.
                el.decompose()
                continue
            # Also remove nav blocks that are just links to prev/next/home.
            if len(text) <= 120:
                links = el.find_all("a", href=True)
                if links:
                    link_texts = [_norm_key(a.get_text(" ", strip=True)) for a in links]
                    nav_words = {
                        "previous",
                        "prev",
                        "next",
                        "home",
                        "end",
                        "first",
                        "last",
                        "the end",
                    }
                    if link_texts and all(t in nav_words for t in link_texts if t):
                        # And the remaining text is just separators.
                        remainder = text
                        for a in links:
                            remainder = remainder.replace(a.get_text(" ", strip=True), " ")
                        remainder = re.sub(r"[\s|/»>→❯‹«<>\-–—]+", " ", remainder).strip()
                        if not remainder:
                            el.decompose()
                            continue

        # Remove standalone decorative dot separators at start/end.
        for el in list(body.find_all(["p", "div"])):
            text = _squash(el.get_text(" ", strip=True))
            # Only remove if truly empty/decorative (no images).
            if _is_sep_text(text) and not el.find(["img", "video", "audio", "iframe"]):
                el.decompose()

        # Remove empty paragraphs.
        for el in list(body.find_all(["p", "div"])):
            if el.find(["img", "video", "audio", "iframe", "hr"]):
                continue
            if not _squash(el.get_text(" ", strip=True)):
                # Avoid removing containers that hold meaningful children.
                if el.name == "div" and el.find(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li"]):
                    continue
                el.decompose()

        # Ensure absolute image URLs.
        for img in body.find_all("img"):
            src = img.get("src") or img.get("data-src") or img.get("data-lazy-src")
            if src:
                img.attrs = {**img.attrs, "src": self.absolute_url(str(src))}

        # Final safety: if body is effectively empty, fail.
        final_text = _squash(body.get_text(" ", strip=True))
        if not final_text:
            raise LNException(f"Empty chapter content after cleaning: {chapter.url}")
        # If it was just a locked marker.
        if len(final_text) < 40 and _SHORT_LOCK_RE.search(final_text):
            raise LNException("Chapter appears to be locked on the source")

        if getattr(body, "name", None) == "body":
            chapter.body = "".join(str(c) for c in body.contents)
        else:
            chapter.body = str(body)
