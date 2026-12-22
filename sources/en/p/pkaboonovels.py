"""pkaboonovels.wordpress.com (Pkaboo / Peek-Aboo): WordPress.com blog of fan translations.

Route: WordPress.com public API (wordpress_com). Each novel is a category and its
chapters are the posts of that category, oldest first, up to the template's
50 pages x 100 posts cap (the largest novel here, FID, has 1153 posts). The
site's series index pages (wp/v2 ``pages``) carry the full titles of the
acronym-coded categories ("Assistant Teacher at a Girls Magic School (ATG)"
and similar), an optional status suffix ("- On Hiatus", "- FINISHED") and
labelled metadata (Original/Raw Title, Author, Synopsis, cover). Categories
without an index page keep their category name as the title.

Two site quirks: the category query returns no posts for SWPF (99 posts) even
though they carry the category, so an empty category result falls back to a
title search filtered by that category slug; and the "Uncategorized" bucket
(WordPress's default, holding chapter fragments and holiday notices, not
novels) is excluded from the catalog. The WBWY category is listed twice by
the API (same slug), so categories are deduped by slug. Bodies end with a
previous/index/next navigation row (sometimes buttons), which is stripped;
a leading "Chapter N: ..." heading repeated at the top of the body (after
an optional navigation row) is dropped. Chapters before Resplendent 376
are not posted on this site.
"""

from __future__ import annotations

from datetime import datetime, timezone
from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)
from lncrawl.utils.source_tools import html_to_lines

logger = logging.getLogger(__name__)

_HOST = "pkaboonovels.wordpress.com"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_API_V2 = "https://public-api.wordpress.com/wp/v2/sites/"
_FIELDS = "ID,title,URL,content,categories,tags,date"
_NON_NOVEL = re.compile(r"^(?:uncategorized|no-category)$", re.IGNORECASE)
# "<CODE> - Chapter 74", "EP - Chapter 232: Slap on the face": the segment
# before the dash is the novel code (TMAN posts have no code prefix).
_PREFIX = re.compile(
    r"^.{1,60}?\s+[–—-]\s+"
    r"(?=(?:Chapter|Episode|Prologue|Epilogue|Interlude|Extra|Side\s+Story|Final)\b)"
    r"(.*)$",
    re.IGNORECASE,
)
_NAV_WORD = r"(?:previous(?:\s+chapters?)?|prev|index|next|toc|table of contents|home|back)"
_NAV = re.compile(
    rf"^[\s|/·\-]*{_NAV_WORD}(?:[\s|/·\-]+{_NAV_WORD})*[\s|/·\-]*$",
    re.IGNORECASE,
)
_HEAD = re.compile(r"^Chapter\s+\d+(?:\.\d+)?\b.{0,60}$", re.IGNORECASE)
_ORIGINAL = re.compile(r"^(?:Original\s+Title|Raw\s+Title|Raw)\s*:\s*(.+)$", re.IGNORECASE)
_AUTHOR = re.compile(r"^Author\s*:\s*(.+)$", re.IGNORECASE)
_SYN_HEAD = re.compile(r"^Synopsis\s*:?$", re.IGNORECASE)
_TOC_HEAD = re.compile(r"^(?:chapters|contents|table of contents)\b", re.IGNORECASE)
_PAREN_TAIL = re.compile(r"\s*\(([^()]*)\)\s*(?:[–—-]\s*(.*))?$")
_STATUS_SUFFIX = re.compile(r"^\s*[–—-]\s*(.+?)\s*$")
_BAD_IMG = re.compile(r"logo|icon|avatar|gravatar", re.IGNORECASE)
_DATE_PATH = re.compile(r"/\d{4}/\d{2}/\d{2}/")
_SYN_MAX = 4000
_SEARCH_FALLBACK_PAGES = 10


def _clean_title(raw: str) -> tuple[str, str | None, str | None]:
    """Index page title -> (title, parenthesised code, status suffix)."""
    text = " ".join(unescape(raw or "").split())
    m = _PAREN_TAIL.search(text)
    if not m:
        return text, None, None
    title = text[: m.start()].strip()
    status = None
    if m.group(2):
        sm = _STATUS_SUFFIX.match("– " + m.group(2))
        status = sm.group(1) if sm else m.group(2)
    return title, m.group(1).strip(), status


def _status_of(text: str | None) -> NovelStatus | None:
    if not text:
        return None
    t = text.lower()
    if "complet" in t or "finish" in t:
        return NovelStatus.completed
    if "hiatus" in t:
        return NovelStatus.hiatus
    if "drop" in t or "cancel" in t:
        return NovelStatus.cancelled
    if "ongoing" in t or "in progress" in t:
        return NovelStatus.ongoing
    return None


def _path(url: str) -> str:
    return urlparse(url).path.rstrip("/")


_UPLOAD = re.compile(
    r"^https://([^/]+)/(wp-content/uploads/.+)\.((?:jpe?g|png|webp))$", re.IGNORECASE
)


def _cover_url(src: str) -> str | None:
    """Index page image -> cover URL, via the WordPress.com image CDN.

    Direct wp-content URLs on this host answer 403 to the crawler's scraper;
    the same file through i0.wp.com serves fine.
    """
    clean = (src or "").split("?")[0]
    if _BAD_IMG.search(clean):
        return None
    m = _UPLOAD.match(clean)
    if m:
        return f"https://i0.wp.com/{m.group(1)}/{m.group(2)}.{m.group(3).lower()}?ssl=1"
    if re.search(r"\.(?:jpe?g|png|webp)$", clean, re.IGNORECASE):
        return clean
    return None


def slugify_code(code: str) -> str:
    """Category slug for an index page's parenthesised code ("SSC (BL)" -> "ssc-bl")."""
    return re.sub(r"[^a-z0-9]+", "-", code.lower()).strip("-")


def _paren_tail(text: str) -> str | None:
    """Parenthesised tail of a name ("SSC (BL)" -> "BL"), if any."""
    m = _PAREN_TAIL.search(text or "")
    return m.group(1).strip() if m else None


def _code_matches(code: str, name: str, slug: str = "") -> bool:
    """True if an index-page code identifies a category by name or slug.

    The code may be the whole category name ("EP"), the parenthesised tail
    of it ("SSC (BL)" -> "BL"), or the category slug / its tail
    ("ssc-bl" -> "bl"; the slugified name is tried the same way when only
    the name is known).
    """
    code_l = code.strip().lower()
    if not code_l:
        return False
    if name.strip().lower() == code_l:
        return True
    tail = _paren_tail(name)
    if tail and tail.lower() == code_l:
        return True
    code_slug = slugify_code(code)
    if not code_slug:
        return False
    for cand in (slug, slugify_code(name)):
        cand_slug = cand.strip().lower()
        if cand_slug and (cand_slug == code_slug or cand_slug.rsplit("-", 1)[-1] == code_slug):
            return True
    return False


def _post_datetime(post: dict[str, Any]) -> datetime:
    """Post date as an aware datetime; unparseable dates sort first."""
    raw = (post.get("date") or "").strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


class PkabooNovelsCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://pkaboonovels.wordpress.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL

    # -- catalog ----------------------------------------------------------- #

    def _categories(self) -> list[dict[str, Any]]:
        """Categories, deduped by slug (WBWY is listed twice by the API)."""
        seen: set[str] = set()
        out = []
        for c in super()._categories():
            slug = c.get("slug", "")
            if slug not in seen:
                seen.add(slug)
                out.append(c)
        return out

    def _menu_pages(self) -> dict[str, str]:
        """Novels are listed at their category URLs."""
        return {}

    def _page_for(self, cat: dict[str, Any], pages: dict[str, str]) -> str:
        return f"{self.home_url}category/{cat['slug']}/"

    def _pages_titles(self) -> list[dict[str, Any]]:
        """Series index pages (slug + title) from the wp/v2 API, best effort."""
        cached: list[dict[str, Any]] | None = getattr(self, "_pages_titles_cache", None)
        if cached is None:
            try:
                data = self.get_json(f"{_API_V2}{_HOST}/pages?per_page=100&_fields=slug,title,link")
                cached = data if isinstance(data, list) else []
            except Exception as e:  # noqa: BLE001 -- catalog falls back to category names
                logger.info("Index pages unavailable: %s", e)
                cached = []
            self._pages_titles_cache = cached
        return cached

    def _pages_full(self) -> list[dict[str, Any]]:
        """Series index pages with body content, for metadata matching."""
        cached: list[dict[str, Any]] | None = getattr(self, "_pages_full_cache", None)
        if cached is None:
            try:
                data = self.get_json(
                    f"{_API_V2}{_HOST}/pages?per_page=100&_fields=slug,title,link,content"
                )
                cached = data if isinstance(data, list) else []
            except Exception as e:  # noqa: BLE001 -- metadata falls back to category fields
                logger.info("Index pages unavailable: %s", e)
                cached = []
            self._pages_full_cache = cached
        return cached

    def _catalog(self) -> list[SearchResult]:
        results = super()._catalog()
        # The template caches these SearchResult objects and never rebuilds
        # them, so claimed titles must not be re-derived on a later call
        # (prefer tokens would come from the already-rewritten titles).
        # _catalog_codes is only set after a successful claiming pass, so a
        # failed first pass still retries here.
        if getattr(self, "_catalog_codes", None) is not None:
            return results
        codes: dict[str, str] = {}
        # Index pages grouped by their "(<code>)" tail. Claiming a page
        # pops it from its group, so one page never titles two entries.
        by_code: dict[str, list[str]] = {}
        for page in self._pages_titles():
            title, code, _ = _clean_title((page.get("title") or {}).get("rendered", ""))
            if title and code:
                by_code.setdefault(code.lower(), []).append(title)
        # Per entry: result, exact candidates (category name / full slug),
        # tail candidates (parenthesised tail / slug tail), prefer tokens.
        entries: list[tuple[SearchResult, tuple[str, str], tuple[str, str], list[str]]] = []
        for r in results:
            slug = r.url.rstrip("/").split("/")[-1]
            codes[r.url] = slug
            tail = _paren_tail(r.title) or ""
            slug_tail = slug.rsplit("-", 1)[-1] if "-" in slug else ""
            base = _clean_title(r.title)[0]
            prefer: list[str] = []
            for tok in re.findall(r"[A-Za-z0-9]+", base) + slug.split("-"):
                tok_l = tok.lower()
                if tok_l and tok_l not in prefer:
                    prefer.append(tok_l)
            entries.append((r, (r.title, slug), (tail, slug_tail), prefer))

        def _claim(r: SearchResult, cands: tuple[str, ...], prefer: list[str]) -> bool:
            for cand in cands:
                if not cand:
                    continue
                bucket = by_code.get(cand.lower())
                if not bucket:
                    continue
                # Several pages may share one code; prefer the page whose
                # title mentions this category, regardless of page order.
                idx = 0
                for tok in prefer:
                    pat = re.compile(rf"\b{re.escape(tok)}\b", re.IGNORECASE)
                    hit = next((i for i, t in enumerate(bucket) if pat.search(t)), None)
                    if hit is not None:
                        idx = hit
                        break
                r.title = bucket.pop(idx)
                return True
            return False

        # Exact matches claim their pages before any tail match, globally.
        claimed: set[int] = set()
        for r, exact, _tail_cands, prefer in entries:
            if _claim(r, exact, prefer):
                claimed.add(id(r))
        for r, _exact, tail_cands, prefer in entries:
            if id(r) not in claimed:
                _claim(r, tail_cands, prefer)
        self._catalog_codes = codes
        return results

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        # _catalog() populates the slug map, so read it only after the call;
        # a term also matches any part of a hyphenated slug ("ssc"/"bl" in
        # "ssc-bl"), which keeps search-by-code working after a retitle.
        results = self._catalog()
        codes = getattr(self, "_catalog_codes", {})
        out: list[SearchResult] = []
        for r in results:
            slug = codes.get(r.url, "").lower()
            if all(t in r.title.lower() or t == slug or t in slug.split("-") for t in terms):
                out.append(r)
        return out[:50]

    # -- posts ------------------------------------------------------------- #

    def _posts(self) -> list[dict[str, Any]]:
        cached: list[dict[str, Any]] | None = getattr(self, "_post_cache", None)
        if cached is not None:
            return cached
        posts = super()._posts()
        if not posts:
            posts = self._posts_by_search()
        self._post_cache = posts
        return posts

    def _posts_by_search(self) -> list[dict[str, Any]]:
        """Fallback for a category whose API query returns no posts (SWPF).

        Searches the category slug and keeps only posts actually carrying
        that category, oldest first.
        """
        term = self._novel_term()
        if not term or not term.startswith("category="):
            return []
        slug = unquote(term.split("=", 1)[1])
        host = urlparse(self.home_url).netloc or _HOST
        posts: list[dict[str, Any]] = []
        handle: str | None = None
        seen: set[str] = set()
        for _ in range(_SEARCH_FALLBACK_PAGES):
            url = (
                f"{_API}{host}/posts/?search={quote(slug, safe='')}&number=100"
                f"&fields={_FIELDS}&order=ASC"
            )
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url)
            batch = data.get("posts") or []
            posts += [
                p
                for p in batch
                if slug in {c.get("slug") for c in (p.get("categories") or {}).values()}
            ]
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch or handle in seen:
                break
            seen.add(handle)
        # Search ignores order=ASC and answers newest first; sort explicitly
        # by the parsed date (offsets vary between posts).
        posts.sort(key=_post_datetime)
        return posts

    def novel_key(self, post: dict[str, Any]) -> str | None:
        for c in (post.get("categories") or {}).values():
            if not _NON_NOVEL.match(c.get("slug", "")):
                return unescape(c.get("name") or "").strip() or None
        return None

    # -- novel info -------------------------------------------------------- #

    def _category_slug_for_code(self, code: str) -> str | None:
        """Category slug for an index-page code, via the category list.

        A code may be a whole category name or only its parenthesised tail
        ("BL" for the "SSC (BL)" category, slug "ssc-bl"), so slugifying
        the code alone is not enough.
        """
        try:
            cats = self._categories()
        except Exception as e:  # noqa: BLE001 -- caller falls back to the slugified code
            logger.info("Categories unavailable for code %s: %s", code, e)
            return None
        code_l = code.strip().lower()
        code_slug = slugify_code(code)
        # Ordered tiers, exact first, applied globally so list order never
        # lets a tail match beat an exact one: exact name, full slug (the
        # slug or the slugified name), parenthesised tail of the name,
        # then slug tail (again slug or slugified name). The caller falls
        # back to slugify_code(code) when no tier matches.
        ranked: list[tuple[str, tuple[bool, bool, bool, bool]]] = []
        for cat in cats:
            name = cat.get("name") or ""
            cat_slug = cat.get("slug") or ""
            slug_l = cat_slug.lower()
            name_slug = slugify_code(name)
            ranked.append(
                (
                    cat_slug,
                    (
                        bool(code_l) and name.strip().lower() == code_l,
                        bool(code_slug) and (slug_l == code_slug or name_slug == code_slug),
                        bool(code_l) and (_paren_tail(name) or "").lower() == code_l,
                        bool(code_slug)
                        and (
                            slug_l.rsplit("-", 1)[-1] == code_slug
                            or name_slug.rsplit("-", 1)[-1] == code_slug
                        ),
                    ),
                )
            )
        for tier in range(4):
            for cat_slug, tiers in ranked:
                if cat_slug and tiers[tier]:
                    return cat_slug
        return None

    def _resolve_index_url(self) -> bool:
        """A series index page URL (``.../<slug>/``) -> its category URL."""
        if self._novel_term():
            return False
        slug = unquote(self.novel_url.rstrip("/").split("/")[-1]).lower()
        for page in self._pages_titles():
            if (page.get("slug") or "").lower() != slug:
                continue
            _, code, _ = _clean_title((page.get("title") or {}).get("rendered", ""))
            if code:
                cat_slug = self._category_slug_for_code(code) or slugify_code(code)
                self.novel_url = f"{self.home_url}category/{cat_slug}/"
                return True
        return False

    def _read_novel(self, novel: Novel) -> None:
        self._resolve_index_url()
        super()._read_novel(novel)
        for ch in self.chapters:
            title = " ".join(ch.title.split())
            m = _PREFIX.match(title)
            ch.title = m.group(1).strip() if m else title
        self._read_index_page()

    def _match_page(self) -> dict[str, Any] | None:
        """The index page for this novel: most overlapping chapter links,
        else the page whose title carries "(<category name>)"."""
        pages = self._pages_full()
        if not pages:
            return None
        mine = {_path(c.url) for c in self.chapters}
        best: dict[str, Any] | None = None
        best_votes = 0
        tied = False
        for page in pages:
            content = (page.get("content") or {}).get("rendered", "")
            links = {
                _path(h) for h in re.findall(r'href="([^"]+)"', content) if _DATE_PATH.search(h)
            }
            votes = len(links & mine)
            if votes > best_votes:
                best, best_votes, tied = page, votes, False
            elif votes == best_votes and votes > 0:
                tied = True
        if best is not None and best_votes >= 2 and not tied:
            return best
        for page in pages:
            _, code, _ = _clean_title((page.get("title") or {}).get("rendered", ""))
            # The template title is the category name here (before override);
            # a code may be only its parenthesised tail ("SSC (BL)" -> "BL").
            if code and _code_matches(code, self._cat_name or ""):
                return page
        return None

    def _read_index_page(self) -> None:
        self._cat_name = self.novel_title
        page = self._match_page()
        if page is None:
            logger.info("No index page found for %s", self.novel_title)
            return
        raw_title = (page.get("title") or {}).get("rendered", "")
        title, code, suffix_status = _clean_title(raw_title)
        if title and title.lower() != self.novel_title.lower():
            if code and code.lower() != self.novel_title.lower():
                self.alternative_titles = [self.novel_title]
            self.novel_title = title
        status = _status_of(suffix_status)
        if status is not None:
            self.status = status
        content = (page.get("content") or {}).get("rendered", "")
        lines = html_to_lines(content, block_tags=r"p|h\d|li|div|figure|figcaption")
        for ln in lines:
            m = _ORIGINAL.match(ln)
            if m:
                orig = m.group(1).strip()
                if orig and orig.lower() != self.novel_title.lower():
                    self.alternative_titles = [
                        *self.alternative_titles,
                        orig,
                    ]
                break
        for ln in lines:
            m = _AUTHOR.match(ln)
            if m:
                self.novel_author = m.group(1).strip()
                break
        syn: list[str] = []
        in_syn = False
        for ln in lines:
            if _SYN_HEAD.match(ln):
                in_syn = True
                continue
            if in_syn and _TOC_HEAD.match(ln):
                break
            if in_syn:
                syn.append(ln)
        text = "\n\n".join(syn).strip()
        if text:
            self.novel_synopsis = text[:_SYN_MAX]
        for src in re.findall(r'<img[^>]+src="([^"]+)"', content):
            clean = _cover_url(src)
            if clean:
                self.novel_cover = clean
                break

    # -- chapter body ------------------------------------------------------ #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        if not soup.body:
            return html
        els = [
            el for el in soup.body.find_all(["p", "div", "li", "h1", "h2", "h3", "h4"]) if el.parent
        ]
        seen_content = False
        for el in els:
            if not el.parent:
                continue
            text = " ".join(el.get_text(" ", strip=True).split())
            if text and len(text) <= 350 and _NAV.match(text):
                el.decompose()
                continue
            # A leading "Chapter N: ..." heading is dropped, also when a
            # navigation row precedes it (Resplendent 376); only the first
            # non-navigation element is eligible.
            if not seen_content:
                seen_content = True
                if len(text) <= 90 and _HEAD.match(text):
                    el.decompose()
                    continue
        return "".join(str(c) for c in soup.body.contents)
