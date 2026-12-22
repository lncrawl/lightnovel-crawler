"""imoutosite.wordpress.com (Estelion's Secret Imouto) - English fan translations.

WordPress.com site; novels are TOC pages (type=page) and chapters are dated posts.
Discovery uses the public WP.com REST API (posts index + page list). Chapter links on
each TOC page are resolved against the on-site posts index; off-site links (e.g.
darkimoutosite, imoutosite.com, other translators) are never followed and are logged
as skipped. Chapters hosted off-site (Patreon, Google Docs, another domain) are not read.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import unquote, urlparse

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_SITE = "imoutosite.wordpress.com"
_API = f"https://public-api.wordpress.com/rest/v1.1/sites/{_SITE}/"

# A post URL on the same WP.com site: /YYYY/MM/DD/slug/
_POST_PATH_RE = re.compile(r"/20\d\d/\d\d/\d\d/[^/]+/?$", re.IGNORECASE)

# Chapter-like marker in a post title (used only for TOC-supplement candidates).
_CHAPTER_MARKER_RE = re.compile(
    r"chapter\s*\d|ch\.?\s*\d|"
    r"\b(?:vol\.?|volume|prologue|epilogue|interlude|side\s*story|extra|arc|afterword)\b",
    re.IGNORECASE,
)

_MANGA_TITLE_RE = re.compile(r"\bmanga\b", re.IGNORECASE)
_ILLUSTRATION_RE = re.compile(r"\b(?:illustration|images?)\b", re.IGNORECASE)
_TOC_SUFFIX_RE = re.compile(r"\s*(?:table\s+of\s+contents|toc)\s*$", re.IGNORECASE)
# Cover filenames that are not a novel cover.
_BAD_COVER_RE = re.compile(
    r"table-of-contents|cropped-cropped|logo|avatar|icon|placeholder|no[-_]?image|"
    r"(?:^|[-_])toc(?:[-_.]|$)",
    re.IGNORECASE,
)
_MANGA_IMAGE_RE = re.compile(r"\bmanga\b", re.IGNORECASE)

# Synopsis/label extraction from TOC page text.
_SYNOPSIS_LABEL_RE = re.compile(r"(?im)^\s*(?:synopsis|summary|description)\s*:\s*")
_ALT_LABEL_RE = re.compile(
    r"(?im)^\s*(?:full\s+name|raw\s+name|japanese\s+name|original\s+name|"
    r"translated\s+name|alternative\s+names?|alt(?:ernative)?\s+titles?)\s*:\s*(.+)$"
)

# Page slugs that are never novels.
_META_SLUGS = {
    "contact",
    "notice-to-all-reader",
    "image",
    "image-2",
    "touhou-image",
}

# Site promo / nav lines inside chapter bodies.
_NAV_RE = re.compile(
    r"^\s*(?:(?:\[|\()? ?(?:previous|prev|next|table\s+of\s+contents?|toc|index|home|"
    r"new\s+website|effect\s+test|test\s+effect|imouto)(?:\s+chapter)? ?(?:\]|\))?\s*[|\-–—]?\s*)+$",
    re.IGNORECASE,
)
_CREDIT_RE = re.compile(
    r"^\s*(?:translated|edited|proofread|tl|translator|editor|proofreader)\s*(?:by)?\s*:?\s*.{0,80}$",
    re.IGNORECASE,
)


def _norm_path(url: str) -> str:
    return unquote(urlparse(url).path).lower().rstrip("/") + "/"


def _slug_from_path(url: str) -> str:
    return _norm_path(url).rstrip("/").rsplit("/", 1)[-1]


def _clean_title(title: str) -> str:
    return unescape(title or "").strip()


def _is_post_url(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    if host and host != _SITE:
        return False
    return bool(_POST_PATH_RE.search(urlparse(url).path))


def _is_onsite(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return host == "" or host == _SITE


def _page_title(title: str) -> str:
    t = _clean_title(title)
    stripped = _TOC_SUFFIX_RE.sub("", t).strip()
    return stripped or t


def _title_prefix(title: str) -> Optional[str]:
    """Series prefix before a chapter marker, or None for bare/ambiguous titles."""
    t = _clean_title(title)
    m = re.match(
        r"^(.+?)\s+(?:Chapter\s*\d|Ch\.?\s*\d|Vol\.?\s*\d|Volume\s*\d|Prologue\b|Epilogue\b|"
        r"Interlude\b|Side\s+Story\b|Extra\b|Arc\b|Afterword\b)",
        t,
        re.IGNORECASE,
    )
    if not m:
        return None
    prefix = m.group(1).strip()
    # Reject a bogus prefix that is itself a chapter label (e.g. "Chapter 64: ... |").
    if re.match(r"^chapter\b", prefix, re.IGNORECASE):
        return None
    return prefix


def _core_tokens(titles: List[str]) -> Set[str]:
    """Return safe title prefixes for supplement matching.

    Uses observed full prefixes (e.g. 'mile', 'mile novel', 'cathia') and does not
    keep bare generic tokens. This avoids over-matching (e.g. 'average').
    """
    tokens: Set[str] = set()
    for t in titles:
        prefix = _title_prefix(t)
        if not prefix:
            continue
        pl = prefix.lower().strip().strip("’'\"")
        if not pl or pl == "chapter":
            continue
        tokens.add(pl)
    return tokens


def _is_manga_page(slug: str, title: str) -> bool:
    text = f"{slug} {title}"
    return bool(_MANGA_TITLE_RE.search(text))


def _is_illustration_page(slug: str, title: str) -> bool:
    text = f"{slug} {title}"
    return bool(_ILLUSTRATION_RE.search(text))


class ImoutoSiteCrawler(CrawlerTemplate):
    base_url = ["https://imoutosite.wordpress.com/"]
    language = "en"
    has_mtl = False
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._pages_cache: Optional[List[Dict[str, Any]]] = None
        self._posts_cache: Optional[List[Dict[str, Any]]] = None
        self.api = _API
        self.cleaner.bad_tags.update(["script", "style", "noscript", "iframe", "form"])
        self.cleaner.bad_css.update(
            [
                ".sharedaddy",
                ".jp-relatedposts",
                ".wpcnt",
                ".wp-block-buttons",
                ".wp-block-post-navigation-link",
                ".wp-block-comments",
                "#comments",
            ]
        )

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    # -- API helpers ------------------------------------------------------- #

    def _api_get(self, path: str, **params: Any) -> Dict[str, Any]:
        url = self.api + path.lstrip("/")
        if params:
            qs = "&".join(f"{k}={v}" for k, v in params.items() if v is not None)
            url = url + ("&" if "?" in url else "?") + qs
        data = self.scraper.get_json(url)
        if not isinstance(data, dict):
            raise LNException(f"Unexpected API response for {url}")
        return data

    def _fetch_all_pages(self) -> List[Dict[str, Any]]:
        if self._pages_cache is not None:
            return self._pages_cache
        pages: List[Dict[str, Any]] = []
        page = 1
        while True:
            batch = self._api_get(
                "posts",
                type="page",
                number=100,
                page=page,
                fields="ID,URL,slug,title,content,excerpt,parent,type,status",
            )
            items = batch.get("posts") or []
            if not isinstance(items, list):
                raise LNException(f"Bad pages response for {self._home()}")
            pages.extend(items)
            found = int(batch.get("found") or 0)
            logger.info("pages page %s: +%s (total %s/%s)", page, len(items), len(pages), found)
            if not items or (found and len(pages) >= found):
                break
            page += 1
            if page > 10:
                logger.warning("pages pagination cap reached at page %s", page)
                break
        if not pages:
            raise LNException(f"No pages found for {self._home()}")
        self._pages_cache = pages
        return pages

    def _fetch_posts_index(self) -> List[Dict[str, Any]]:
        if self._posts_cache is not None:
            return self._posts_cache
        posts: List[Dict[str, Any]] = []
        page = 1
        while True:
            batch = self._api_get(
                "posts",
                number=100,
                page=page,
                fields="ID,URL,slug,title,date,modified,status,type",
            )
            items = batch.get("posts") or []
            if not isinstance(items, list):
                raise LNException(f"Bad posts response for {self._home()}")
            posts.extend(items)
            found = int(batch.get("found") or 0)
            logger.info("posts page %s: +%s (total %s/%s)", page, len(items), len(posts), found)
            if not items or (found and len(posts) >= found):
                break
            page += 1
            if page > 40:
                logger.warning("posts pagination cap reached at page %s", page)
                break
        if not posts:
            raise LNException(f"No posts found for {self._home()}")
        self._posts_cache = posts
        return posts

    # -- TOC parsing / resolution ------------------------------------------ #

    def _extract_toc_links(self, content_html: str) -> List[str]:
        links: List[str] = []
        for href in re.findall(r'href="([^"]+)"', content_html or ""):
            href = href.strip()
            if href:
                links.append(href.split("#")[0])
        return links

    def _build_post_index(
        self, posts: List[Dict[str, Any]]
    ) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, List[Dict[str, Any]]]]:
        by_path: Dict[str, Dict[str, Any]] = {}
        by_slug: Dict[str, List[Dict[str, Any]]] = {}
        for p in posts:
            url = str(p.get("URL") or "")
            if not url:
                continue
            path = _norm_path(url)
            by_path[path] = p
            slug = str(p.get("slug") or "").lower().strip() or _slug_from_path(url)
            if slug:
                by_slug.setdefault(slug, []).append(p)
        return by_path, by_slug

    def _resolve_onsite_post(
        self,
        href: str,
        by_path: Dict[str, Dict[str, Any]],
        by_slug: Dict[str, List[Dict[str, Any]]],
    ) -> Optional[Dict[str, Any]]:
        path = _norm_path(href)
        post = by_path.get(path)
        if post:
            return post
        slug = _slug_from_path(href)
        if not slug:
            return None
        candidates = by_slug.get(slug, [])
        if len(candidates) == 1:
            return candidates[0]
        # Numeric suffix fallback for stale slugs (e.g. foo -> foo-2 or foo-2 -> foo).
        m = re.match(r"^(.*)-(\d+)$", slug)
        alt_slugs: List[str] = []
        if m:
            alt_slugs.append(m.group(1))
        else:
            alt_slugs.append(f"{slug}-2")
            alt_slugs.append(f"{slug}-3")
        for alt in alt_slugs:
            alt_candidates = by_slug.get(alt, [])
            if len(alt_candidates) == 1:
                logger.warning("Resolved stale slug %s -> %s", slug, alt)
                return alt_candidates[0]
        return None

    def _resolve_toc_chapters(
        self,
        content_html: str,
        by_path: Dict[str, Dict[str, Any]],
        by_slug: Dict[str, List[Dict[str, Any]]],
    ) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
        seen_posts: Set[str] = set()
        chapters: List[Dict[str, Any]] = []
        stats = {"offsite": 0, "unresolved": 0, "resolved": 0, "local_from_offsite": 0}

        for href in self._extract_toc_links(content_html):
            if not _POST_PATH_RE.search(urlparse(href).path):
                continue
            if _is_onsite(href):
                post = self._resolve_onsite_post(href, by_path, by_slug)
                if not post:
                    logger.warning("Unresolved on-site TOC link: %s", href)
                    stats["unresolved"] += 1
                    continue
            else:
                # Off-site link: never follow. Try local slug match only.
                host = urlparse(href).netloc.lower()
                logger.warning("Skipped off-site TOC link (%s): %s", host, href)
                stats["offsite"] += 1
                post = self._resolve_onsite_post(href, by_path, by_slug)
                if not post:
                    continue
                logger.info(
                    "Resolved off-site TOC link to local post by slug: %s -> %s",
                    href,
                    post.get("URL"),
                )
                stats["local_from_offsite"] += 1

            post_key = str(post.get("ID") or post.get("URL") or "")
            if not post_key or post_key in seen_posts:
                continue
            seen_posts.add(post_key)
            chapters.append(post)
            stats["resolved"] += 1

        return chapters, stats

    def _supplement_chapters(
        self,
        chapters: List[Dict[str, Any]],
        posts: List[Dict[str, Any]],
        core_tokens: Set[str],
    ) -> List[Dict[str, Any]]:
        if not core_tokens:
            return chapters
        seen: Set[str] = {str(p.get("ID") or p.get("URL") or "") for p in chapters}
        extras: List[Dict[str, Any]] = []
        for p in posts:
            post_key = str(p.get("ID") or p.get("URL") or "")
            if not post_key or post_key in seen:
                continue
            title = _clean_title(str(p.get("title") or ""))
            tl = title.lower()
            if _MANGA_TITLE_RE.search(tl):
                continue
            if not _CHAPTER_MARKER_RE.search(tl):
                continue
            if not any(tl.startswith(tok) for tok in core_tokens):
                continue
            extras.append(p)
            seen.add(post_key)

        if not extras:
            return chapters

        # Keep TOC order first, then append supplements by date (oldest first).
        extras.sort(key=lambda p: str(p.get("date") or ""))
        logger.info("Supplemented %s chapters by title prefix", len(extras))
        return chapters + extras

    # -- Catalog ----------------------------------------------------------- #

    def _pick_cover(self, content_html: str) -> Optional[str]:
        for tag in re.findall(r"<img\b[^>]*>", content_html or "", re.IGNORECASE):
            m = re.search(r'\bsrc="([^"]+)"', tag, re.IGNORECASE)
            if not m:
                continue
            src = unescape(m.group(1)).strip()
            if not src or src.startswith("data:"):
                continue
            filename = urlparse(src).path.rsplit("/", 1)[-1].lower()
            if _BAD_COVER_RE.search(filename):
                continue
            if _MANGA_IMAGE_RE.search(filename) and re.search(
                r"chapter|page|ch\d", filename, re.IGNORECASE
            ):
                continue
            if "manga" in filename:
                continue
            # Skip tiny images by explicit width query.
            wm = re.search(r"[?&]w=(\d+)", src)
            if wm and int(wm.group(1)) <= 100:
                continue
            # Prefer the original upload URL (drop resize query params).
            clean = src.split("?", 1)[0]
            return self.absolute_url(clean)
        return None

    def _page_novel_row(
        self,
        page: Dict[str, Any],
        by_path: Dict[str, Dict[str, Any]],
        by_slug: Dict[str, List[Dict[str, Any]]],
    ) -> Optional[Dict[str, Any]]:
        slug = str(page.get("slug") or "").strip()
        title = _page_title(str(page.get("title") or ""))
        if not slug or not title:
            return None
        if slug in _META_SLUGS:
            return None
        if _is_illustration_page(slug, title):
            return None
        if _is_manga_page(slug, title):
            return None

        content = str(page.get("content") or "")
        chapters, _stats = self._resolve_toc_chapters(content, by_path, by_slug)
        if not chapters:
            return None

        # Exclude manga posts and detect manga-dominant pages (e.g. Fia).
        manga_count = sum(
            1 for p in chapters if _MANGA_TITLE_RE.search(_clean_title(str(p.get("title") or "")))
        )
        if manga_count > 0 and manga_count >= len(chapters) / 2:
            return None
        novel_chapters = [
            p
            for p in chapters
            if not _MANGA_TITLE_RE.search(_clean_title(str(p.get("title") or "")))
        ]
        if len(novel_chapters) < 5:
            return None

        cover = self._pick_cover(content)
        return {
            "title": title,
            "url": str(page.get("URL") or ""),
            "slug": slug,
            "info": f"{len(novel_chapters)} chapters",
            "cover": cover,
            "_chapter_ids": [str(p.get("ID") or p.get("URL") or "") for p in novel_chapters],
        }

    def _dedupe_candidates(self, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        # Drop a page whose chapter set is mostly contained in a larger page.
        keep: List[Dict[str, Any]] = []
        ordered = sorted(rows, key=lambda r: len(r.get("_chapter_ids") or []), reverse=True)
        accepted_sets: List[Set[str]] = []
        for row in ordered:
            ids = set(row.get("_chapter_ids") or [])
            if not ids:
                continue
            subset = False
            for other in accepted_sets:
                overlap = len(ids & other)
                if overlap >= max(1, int(len(ids) * 0.8)):
                    subset = True
                    break
            if subset:
                logger.info(
                    "Dropping duplicate/subset TOC page: %s (%s chapters)",
                    row.get("url"),
                    len(ids),
                )
                continue
            keep.append(row)
            accepted_sets.append(ids)
        return keep

    def _download_catalog(self) -> List[Dict[str, Any]]:
        pages = self._fetch_all_pages()
        posts = self._fetch_posts_index()
        by_path, by_slug = self._build_post_index(posts)

        rows: List[Dict[str, Any]] = []
        for page in pages:
            row = self._page_novel_row(page, by_path, by_slug)
            if row:
                rows.append(row)

        rows = self._dedupe_candidates(rows)
        rows.sort(key=lambda r: str(r["title"]).lower())

        if len(rows) < 5:
            raise LNException(f"Catalog for {self._home()} implausibly small: {len(rows)} novels")

        # Small JSON records only.
        return [
            {
                "title": str(r["title"]),
                "url": str(r["url"]),
                "info": r.get("info"),
                "cover": r.get("cover"),
            }
            for r in rows
        ]

    def _catalog(self) -> List[SearchResult]:
        return [
            SearchResult(
                title=str(r.get("title") or ""),
                url=str(r.get("url") or ""),
                info=str(r.get("info") or ""),
                cover=r.get("cover"),
            )
            for r in self._download_catalog()
        ]

    # -- Search ------------------------------------------------------------ #

    def search(self, query: str) -> List[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][:50]

    # -- Novel ------------------------------------------------------------- #

    def _get_page(self, url: str) -> Dict[str, Any]:
        slug = _slug_from_path(url)
        if not slug:
            raise LNException(f"Invalid novel URL: {url}")
        # Try slug lookup (works for pages).
        try:
            data = self._api_get(
                f"posts/slug:{slug}",
                type="page",
                fields="ID,URL,slug,title,content,excerpt,parent,type,status",
            )
            if isinstance(data, dict) and data.get("ID"):
                return data
        except LNException:
            logger.debug("Slug lookup failed for page %s, falling back to scan", slug)
        # Fallback: scan pages.
        for page in self._fetch_all_pages():
            if str(page.get("slug") or "") == slug or _norm_path(
                str(page.get("URL") or "")
            ) == _norm_path(url):
                return page
        raise LNException(f"Novel page not found: {url}")

    def _extract_synopsis(self, content_html: str, novel_title: str) -> str:
        soup = self.scraper.make_soup(content_html)
        # Prefer an explicit "Synopsis:" label.
        for el in soup.find_all(["p", "div", "span", "h1", "h2", "h3", "h4", "h5", "h6"]):
            text = el.get_text(" ", strip=True)
            if not _SYNOPSIS_LABEL_RE.match(text):
                continue

            parts: List[str] = []
            # Text after "Synopsis:" in the same element.
            inline = _SYNOPSIS_LABEL_RE.sub("", text).strip()
            if inline:
                parts.append(inline)

            # Continue with following siblings.
            for node in el.tag.find_next_siblings() if el.tag else []:
                name = getattr(node, "name", None)
                if name in ("h1", "h2", "h3", "h4", "h5", "h6", "hr"):
                    break
                if name not in ("p", "div", "ul", "ol"):
                    continue
                t = node.get_text(" ", strip=True)
                if not t:
                    if parts:
                        break
                    continue
                # Stop on TOC/meta/chapter lines.
                if re.match(
                    r"(?i)^(?:table\s+of\s+contents?|toc|project\s+name|author|translator|"
                    r"illustrator|status|genre|tags?|chapters?|volumes?|index|raw)\s*:?",
                    t,
                ):
                    break
                if re.match(r"(?i)^(?:chapter|volume|vol\.?|arc)\s*\d", t):
                    break
                if re.match(r"(?i)^(?:previous|next|table of contents?)$", t):
                    break
                # Stop if we hit the novel title repeated as a heading-like line.
                if parts and novel_title and t.lower() == novel_title.lower():
                    break
                parts.append(t)
                if len(" ".join(parts)) > 2500:
                    break

            synopsis = "\n".join(parts).strip()
            if synopsis:
                return synopsis
        return ""

    def _extract_author(self, content_html: str) -> Optional[str]:
        soup = self.scraper.make_soup(content_html)
        text = soup.get_text("\n", strip=True)
        for m in re.finditer(r"(?im)^\s*Author\s*:\s*(.+)$", text):
            value = m.group(1).strip().strip("-–—: ")
            if not value or value.lower() in {"n/a", "none", "unknown", "null", "-"}:
                continue
            return value
        return None

    def _extract_alt_titles(self, content_html: str) -> List[str]:
        soup = self.scraper.make_soup(content_html)
        text = soup.get_text("\n", strip=True)
        alts: List[str] = []
        for m in _ALT_LABEL_RE.finditer(text):
            value = m.group(1).strip().strip("-–—: ")
            if not value:
                continue
            for part in re.split(r"\s*[|/;]\s*", value):
                part = part.strip()
                if part and len(part) <= 200 and part not in alts:
                    alts.append(part)
        return alts

    def read_novel(self, novel: Novel) -> None:
        page = self._get_page(novel.url)
        content = str(page.get("content") or "")
        title = _page_title(str(page.get("title") or ""))
        if not title:
            raise LNException(f"No title for {novel.url}")
        novel.title = title

        cover = self._pick_cover(content)
        if cover:
            novel.cover_url = cover

        synopsis = self._extract_synopsis(content, novel.title)
        if synopsis:
            novel.synopsis = synopsis

        novel.alternative_titles = self._extract_alt_titles(content)

        author = self._extract_author(content)
        if author:
            novel.author = author

        # Status: no explicit status signals observed on this site; keep unknown.
        novel.status = NovelStatus.unknown.value

        posts = self._fetch_posts_index()
        by_path, by_slug = self._build_post_index(posts)

        chapters_raw, stats = self._resolve_toc_chapters(content, by_path, by_slug)
        # Drop manga posts from novel chapter list.
        chapters_raw = [
            p
            for p in chapters_raw
            if not _MANGA_TITLE_RE.search(_clean_title(str(p.get("title") or "")))
        ]

        core_tokens = _core_tokens([_clean_title(str(p.get("title") or "")) for p in chapters_raw])
        chapters_raw = self._supplement_chapters(chapters_raw, posts, core_tokens)

        # Final dedupe by post ID/URL.
        seen: Set[str] = set()
        deduped: List[Dict[str, Any]] = []
        for p in chapters_raw:
            key = str(p.get("ID") or p.get("URL") or "")
            if not key or key in seen:
                continue
            seen.add(key)
            deduped.append(p)
        chapters_raw = deduped

        # If TOC gave us nothing but the page is a known novel, fail loudly.
        if not chapters_raw:
            raise LNException(
                f"No resolvable chapters for {novel.url} "
                f"(offsite={stats.get('offsite', 0)} unresolved={stats.get('unresolved', 0)})"
            )

        for i, p in enumerate(chapters_raw, 1):
            ch_title = _clean_title(str(p.get("title") or "")) or f"Chapter {i}"
            url = str(p.get("URL") or "")
            if not url:
                continue
            novel.add_chapter(
                id=i,
                url=url,
                title=ch_title,
                volume=1,
                extra={"post_id": p.get("ID")},
            )

        novel.add_volume(id=1, title="Chapters")

        logger.info(
            "Novel %s: %s chapters (resolved=%s offsite=%s unresolved=%s local_from_offsite=%s)",
            novel.title,
            len(novel.chapters),
            stats.get("resolved", 0),
            stats.get("offsite", 0),
            stats.get("unresolved", 0),
            stats.get("local_from_offsite", 0),
        )

    # -- Chapter ----------------------------------------------------------- #

    def _fetch_post_content(self, chapter: Chapter) -> str:
        post_id = (getattr(chapter, "extra", None) or {}).get("post_id")
        try:
            if post_id:
                data = self._api_get(f"posts/{post_id}", fields="ID,URL,title,content,status")
            else:
                slug = _slug_from_path(chapter.url)
                data = self._api_get(
                    f"posts/slug:{slug}",
                    fields="ID,URL,title,content,status",
                )
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            msg = str(exc).lower()
            if status in (401, 403) or " 403" in msg or "password" in msg:
                logger.warning("Locked/password-protected chapter skipped: %s", chapter.url)
                raise LNException(f"Locked chapter: {chapter.url}") from exc
            raise
        if not isinstance(data, dict) or not data.get("ID"):
            raise LNException(f"No chapter content at {chapter.url}")
        content = data.get("content")
        if isinstance(content, dict):
            content = content.get("rendered", "")
        return str(content or "")

    def download_chapter(self, chapter: Chapter) -> None:
        html = self._fetch_post_content(chapter)

        if not html.strip():
            # Could be a password-protected post exposed as empty content.
            logger.warning("Empty chapter body (possibly locked): %s", chapter.url)
            raise LNException(f"Empty chapter body: {chapter.url}")

        # Password-protected WP posts show a form; treat as locked.
        if re.search(
            r"post-password-form|This content is password protected",
            html,
            re.IGNORECASE,
        ):
            logger.warning("Password-protected chapter skipped: %s", chapter.url)
            raise LNException(f"Locked chapter: {chapter.url}")

        soup = self.scraper.make_soup(html)

        # Remove obvious WP junk not covered by cleaner defaults.
        for bad in soup.select(
            "script, style, noscript, iframe, form, .sharedaddy, .jp-relatedposts, "
            ".wpcnt, .wp-block-buttons, .wp-block-post-navigation-link, #comments"
        ):
            bad.decompose()

        # Drop off-site promo images/links (e.g. loliomamoritai new-site promos).
        for tag in list(soup.find_all(["img", "a"])):
            if not tag.parent:
                continue
            src_val = tag.get("src") or tag.get("href") or tag.get("data-src") or ""
            src = (src_val if isinstance(src_val, str) else " ".join(src_val)).lower()
            if "loliomamoritai.website" in src:
                tag.decompose()
                continue
            # Promo marker links (New Website / Effect Test) pointing anywhere.
            if tag.name == "a":
                text = tag.get_text(" ", strip=True)
                if re.match(
                    r"^\[?\s*(?:new\s+website|effect\s+test|test\s+effect)\s*\]?$",
                    text,
                    re.IGNORECASE,
                ):
                    tag.decompose()

        # Drop nav/promo blocks and headings.
        for p in list(
            soup.find_all(
                [
                    "p",
                    "div",
                    "h1",
                    "h2",
                    "h3",
                    "h4",
                    "h5",
                    "h6",
                    "figure",
                    "dd",
                    "dt",
                    "li",
                ]
            )
        ):
            if not p.parent:
                continue
            text = p.get_text(" ", strip=True)
            if not text:
                # Empty wrapper left after promo removal.
                if not p.find(["img", "iframe", "video", "audio", "picture", "svg"]):
                    p.decompose()
                continue
            if len(text) <= 200 and _NAV_RE.match(text):
                p.decompose()
                continue
            # "New Website" / "Effect Test" promo lines.
            if len(text) <= 120 and re.match(
                r"^\[?\s*(?:new\s+website|effect\s+test|test\s+effect)\s*\]?$",
                text,
                re.IGNORECASE,
            ):
                p.decompose()
                continue
            # Credit-only lines at top/bottom.
            if len(text) <= 120 and _CREDIT_RE.match(text):
                p.decompose()
                continue

        body = soup.body or soup
        text = self.cleaner.extract_contents(body)
        chapter.body = text.strip()
