"""karitranslations.wordpress.com (Kari Translations, mapped domain
``sousaku.blog``) — human fan translations of Japanese web novels, read
through the public API (``public-api.wordpress.com/rest/v1.1``).

The HTML front end on both hosts answers the scraper with the WordPress.com
browser-check challenge, but the API is open. It has two eras:

- the big novels' chapters are *pages* (``posts/?type=page``, 870 pages):
  flat or nested pages titled "<Novel> – <number>". The dated posts in each
  novel's category are stubs announcing the page ("Enjoy the chapter!" plus
  one link), or bundle posts linking several novels' pages at once, so
  posts are only used to learn which category belongs to which page-title
  prefix (a category is often a short form of the title: ``heros-death``
  is "Beyond the Hero's Death").
- the oldest novels' chapters are the post bodies themselves (full story
  text, no chapter page). A category post that links a chapter page and
  carries only stub-length text is a stub and is skipped; the page is the
  chapter. Tou no Madoushi mixes both: early chapters are posts, the last
  ones are pages.

Each novel's index/ToC page (a non-chapter page, found by slug, by title, or
through the link at the head of its first chapter/post) carries the
alternative titles, synopsis and cover; the site prints no author line, so
none is invented. Chapter bodies are fetched one at a time by slug
(``posts/slug:<slug>`` serves pages too), pages first, HTML as fallback.
The trailing "ToC / support me … Patreon / disabling your adblocker" block
is site boilerplate cut from every body; the chapters themselves are free
and complete (the Patreon line only advertises reading *ahead* of the site
release). Manga pages (image-only) and illustration/raw pages are not
chapters and are left out. Sampled latest chapters of every novel group
are translator-voiced with TN notes; no novel declares MTL in its titles,
tags or texts (the narrow shared disclosure regex is still tested on the
index and on fetched bodies — a hit would set ``novel.is_mtl``).
"""

from decimal import Decimal
from html import unescape
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple
import unicodedata
from urllib.parse import quote, unquote, urlparse

from slugify import slugify

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import html_to_lines

_SITE_UPLOADS_RE = re.compile(r"^https://([^/]+\.wordpress\.com)/wp-content/uploads/(.+)$")
_MTAIL = r"(?!\s+(?:fans?|readers?|lovers?)\b)"
DISCLOSURE_RE = re.compile(
    r"\b(?:is|was|will be)\s+(?:an?\s+)?"
    r"(?:(?!(?:not|no|never|than|unlike|without)\b)[\w-]+\s+){0,2}MTL\b"
    + _MTAIL
    + r"|(?<!\bnot )(?<!\bno )(?<!\bnot an )\bedited[- ]MTL\b",
    re.IGNORECASE,
)


def _squash_html_text(text: Optional[str]) -> str:
    return " ".join(unescape(text or "").split())


def _wp_photon_url(url: str) -> str:
    clean = unescape(url or "").split("?")[0]
    m = _SITE_UPLOADS_RE.match(clean)
    if m is None:
        return url
    return f"https://i0.wp.com/{m.group(1)}/wp-content/uploads/{m.group(2)}?ssl=1"


def _parse_title(title: Optional[str]) -> Tuple[Optional[Decimal], str]:
    text = unicodedata.normalize("NFKC", title or "").strip()
    kind = "main"
    rest = text
    m = re.match(r"(?i)^(prologue|epilogue)\b", text)
    if m:
        kind = m.group(1).lower()
        rest = text[m.end() :]
    m = re.search(r"\d+(?:\.\d+)?", rest)
    if m is None and kind != "main":
        m = re.search(r"\d+(?:\.\d+)?", text)
    return (Decimal(m.group(0)) if m else None), kind


logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_POST_FIELDS = "ID,title,URL,slug,date,categories"
_PAGE_FIELDS = "ID,title,URL,slug,date,parent"
_CONTENT_FIELDS = "ID,title,URL,slug,status,has_password,content"
_MAX_POST_PAGES = 10
_MAX_PAGE_PAGES = 12
_STUB_TEXT_MAX = 3000
# Categories that are not novels: the blog's default buckets and announcements.
_NON_NOVEL_RE = re.compile(
    r"^(?:uncategorized|no-category|announcements?|updates?|news|misc|random)$",
    re.IGNORECASE,
)
# "<Novel> – <suffix>" page/post titles.
_SPLIT_RE = re.compile(r"^(.+?)\s*[–—-]\s*(.+)$")
# Chapter suffixes of a page title: "052", "017.5", "006a" (part a of ch. 6),
# "V1 – C01 Part 1", "Prologue". Illustration/raw/manga/ToC suffixes are not.
_CHAPTER_SUFFIX_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?[a-z]?(?:\b|[\s–—-])?|chapter\b|episode\b|prologue\b"
    r"|epilogue\b|extra\b|v\d+\b)",
    re.IGNORECASE,
)
_NON_CHAPTER_RE = re.compile(
    r"illustrations|\braw\b|\bmanga\b|\btoc\b|table of contents", re.IGNORECASE
)
# Chapter markers in post titles (stubs and body posts alike).
_POST_CHAPTER_RE = re.compile(
    r"\bChapter\s*\d+|\bEpisode\s*\d+|\bPrologue\b|\bC\d+\b"
    r"|–\s*\d+(?:\.\d+)?(?:\s*\(|\s*$|-\d+)",
    re.IGNORECASE,
)
_TOC_SUFFIX_RE = re.compile(r"\s*[–—-]?\s*(?:table of contents|toc)\s*$", re.IGNORECASE)
_SYNOPSIS_RE = re.compile(r"^(?:Synopsis|Synopsys)\s*[:：]\s*(.*)$", re.IGNORECASE)
_SYN_STOP_RE = re.compile(
    r"^(?:illustrations\b|table of contents\b|toc\b|manga\b|translated\s*:"
    r"|untranslated chapters\s*:|raws\b|link to the manga)",
    re.IGNORECASE,
)
_ALT_LABEL_RE = re.compile(r"^(?:alternative|english title)\s*[:：]\s*(.+)$", re.IGNORECASE)
_AUTHOR_RE = re.compile(r"^Author\s*[:：]\s*(.+)$")
_TRANSLATOR_RE = re.compile(r"^Translated by\s*:?\s*(.+)$", re.IGNORECASE)
_STATUS_RE = re.compile(
    r"^Status\s*[:：]\s*(Completed|Ongoing|Hiatus|Cancelled|Dropped)\b", re.IGNORECASE
)
_PUBLISHED_RE = re.compile(r"^【Published in book form\b")
# Trailing site boilerplate of a chapter body (own <p> blocks at the end).
_PROMO_RE = re.compile(
    r"^ToC\b|^<<\s*ToC\s*>>$|enjoy the translations, you can support"
    r"|^Disabling your ad|support me (?:by|with) donations|^Next time,"
    r"|figures available on [Aa]mazon",
    re.IGNORECASE,
)
_COVER_BAD_RE = re.compile(r"blank|avatar|gravatar|blavatar|placeholder", re.IGNORECASE)


def _slug_of(url: str) -> str:
    return unquote(urlparse(url).path.rstrip("/").rsplit("/", 1)[-1])


def _norm(url: str) -> str:
    return (url or "").rstrip("/")


def _split_title(title: str) -> Optional[Tuple[str, str]]:
    m = _SPLIT_RE.match(_squash_html_text(title))
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return None


def _is_chapter_suffix(suffix: str) -> bool:
    return bool(_CHAPTER_SUFFIX_RE.match(suffix)) and not _NON_CHAPTER_RE.search(suffix)


def _is_chapter_page(page: Dict[str, Any]) -> bool:
    parts = _split_title(str(page.get("title") or ""))
    if parts is None:
        return False
    prefix, suffix = parts
    # "Moto Sekai Ichi Manga – 45": the manga adaptation, image chapters.
    if slugify(prefix).endswith("manga"):
        return False
    return _is_chapter_suffix(suffix)


def _is_chapter_post(post: Dict[str, Any]) -> bool:
    return bool(_POST_CHAPTER_RE.search(_squash_html_text(str(post.get("title") or ""))))


def _candidate_cats(post: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [
        t
        for t in (post.get("categories") or {}).values()
        if isinstance(t, dict)
        and t.get("slug")
        and not _NON_NOVEL_RE.match(str(t.get("slug") or ""))
    ]


# Split chapters are titled "006a" / "059.5a" (parts a/b of chapter 6 /
# 59.5); spaced as "006 a" / "059.5 a" the shared numbering parser reads
# the chapter number instead of stopping at "059" for "059.5a".
_PART_SUFFIX_RE = re.compile(r"^(\d+(?:\.\d+)?)([a-zA-Z])$", re.IGNORECASE)
# "013 part 2": alone, "part" is read as chapter 2, so it is dropped.
_PART_NUMBER_RE = re.compile(r"^(\d+(?:\.\d+)?)\s+part\s+\d+$", re.IGNORECASE)
# "V1 – C01 Part 1" / "V1 – Prologue": the volume prefix stops "C01" from
# being read ("Part 1" wins instead) and hides a leading prologue.
_VOLUME_PREFIX_RE = re.compile(r"^V\d+\s*[–—-]\s*", re.IGNORECASE)
_CHAPTER_CODE_RE = re.compile(r"\bC(\d+)\b", re.IGNORECASE)


def _suffix_title(suffix: str) -> str:
    title = _VOLUME_PREFIX_RE.sub("", suffix)
    title = _CHAPTER_CODE_RE.sub(r"Chapter \1", title)
    title = _PART_NUMBER_RE.sub(r"\1", title)
    return _PART_SUFFIX_RE.sub(r"\1 \2", title)


def _slug_sort_key(slug: str) -> Tuple[Tuple[int, int, str], ...]:
    """A slug as comparable chunks, digit runs numerically.

    Numbered ties ("01a"…"01h") then order by their letter instead of by
    zero-padding ("018b" before "18a") or the "-" of "013-part-2" before
    the "a" of "013a".
    """
    key: List[Tuple[int, int, str]] = []
    for chunk in re.findall(r"\d+|[a-z]+", slug.lower()):
        key.append((0, int(chunk), "") if chunk.isdigit() else (1, 0, chunk))
    return tuple(key)


def _reading_order_key(
    item: Tuple[str, str, str, str],
) -> Tuple[int, Decimal, str, Tuple[Tuple[int, int, str], ...], str]:
    """Reading order for a (date, slug, url, title) item.

    Page-creation dates are not reading order (bulk imports and later
    uploads reverse them), so numbered chapters sort by their parsed
    number, prologues first; ties go by slug ("01a"…"01h"). Chapters the
    parser cannot number fall back to their date.
    """
    date, slug, _url, title = item
    number, kind = _parse_title(title)
    slug_key = _slug_sort_key(slug)
    if kind == "prologue":
        if number is not None:
            return (0, number, "", slug_key, slug)
        return (0, Decimal(0), date, slug_key, slug)
    if number is not None:
        return (1, number, "", slug_key, slug)
    return (2, Decimal(0), date, slug_key, slug)


def _chapter_kind(title: str) -> Optional[str]:
    if re.match(r"prologue\b", title, re.IGNORECASE):
        return "prologue"
    if re.match(r"epilogue\b", title, re.IGNORECASE):
        return "epilogue"
    return None


class KariTranslationsCrawler(CrawlerTemplate):
    base_url = [
        "https://karitranslations.wordpress.com/",
        "https://sousaku.blog/",
    ]
    language = "en"
    can_search = True
    request_rate_limit = 1

    _posts_cache: Optional[List[Dict[str, Any]]]
    _pages_cache: Optional[List[Dict[str, Any]]]
    _content_cache: Dict[str, Dict[str, Any]]

    def initialize(self) -> None:
        self._posts_cache = None
        self._pages_cache = None
        self._content_cache = {}

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    # -- API ------------------------------------------------------------ #

    def _list(self, query: str, fields: str, max_pages: int) -> List[Dict[str, Any]]:
        host = urlparse(self._home()).netloc
        out: List[Dict[str, Any]] = []
        handle: Optional[str] = None
        seen: Set[str] = set()
        for _ in range(max_pages):
            url = f"{_API}{host}/posts/?{query}&number=100&order=ASC&fields={fields}"
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.scraper.get_json(url) or {}
            batch = [p for p in (data.get("posts") or []) if isinstance(p, dict) and p.get("URL")]
            out += batch
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch or handle in seen:
                break
            seen.add(handle)
        else:
            logger.warning(
                "Stopped after %d list pages of %s: later posts not read",
                max_pages,
                host,
            )
        return out

    def _light_posts(self) -> List[Dict[str, Any]]:
        """Every post's title/categories (no bodies), oldest first."""
        if self._posts_cache is None:
            self._posts_cache = self._list("", _POST_FIELDS, _MAX_POST_PAGES)
        return self._posts_cache

    def _light_pages(self) -> List[Dict[str, Any]]:
        """Every page's title record (no bodies), oldest first."""
        if self._pages_cache is None:
            self._pages_cache = self._list("type=page", _PAGE_FIELDS, _MAX_PAGE_PAGES)
        return self._pages_cache

    def _category_posts(self, category: str) -> List[Dict[str, Any]]:
        """One category's posts with bodies (stubs and body posts)."""
        return self._list(
            f"category={quote(category, safe='')}",
            "ID,title,URL,slug,date,content,categories",
            _MAX_POST_PAGES,
        )

    def _fetch_by_slug(self, slug: str) -> Dict[str, Any]:
        """One post or page with its content, by slug (cached per instance)."""
        if slug in self._content_cache:
            return self._content_cache[slug]
        host = urlparse(self._home()).netloc
        data = (
            self.scraper.get_json(
                f"{_API}{host}/posts/slug:{quote(slug, safe='')}?fields={_CONTENT_FIELDS}"
            )
            or {}
        )
        item = data if isinstance(data, dict) else {}
        self._content_cache[slug] = item
        return item

    # -- grouping -------------------------------------------------------- #

    def _page_prefixes(self) -> Dict[str, Dict[str, Any]]:
        """Prefix slug -> {display, pages} over the chapter pages."""
        out: Dict[str, Dict[str, Any]] = {}
        for page in self._light_pages():
            if not _is_chapter_page(page):
                continue
            parts = _split_title(str(page.get("title") or ""))
            if parts is None:
                continue
            slug = slugify(parts[0])
            group = out.setdefault(slug, {"names": {}, "pages": []})
            group["names"][parts[0]] = group["names"].get(parts[0], 0) + 1
            group["pages"].append(page)
        for group in out.values():
            group["display"] = max(group["names"].items(), key=lambda kv: (kv[1], len(kv[0])))[0]
            del group["names"]
        return out

    def _crosswalk(self) -> Dict[str, str]:
        """Category slug -> page-title prefix slug it belongs to.

        Built from the chapter posts themselves: per category, the most
        common "<prefix> – …" of its chapter-titled posts. (Bundle posts
        filed under a category with another novel's prefix in their title
        lose the vote to that category's own chapters.)
        """
        votes: Dict[str, Dict[str, int]] = {}
        for post in self._light_posts():
            if not _is_chapter_post(post):
                continue
            parts = _split_title(str(post.get("title") or ""))
            if parts is None:
                continue
            pslug = slugify(parts[0])
            for term in _candidate_cats(post):
                cslug = str(term.get("slug") or "")
                per = votes.setdefault(cslug, {})
                per[pslug] = per.get(pslug, 0) + 1
        return {
            cslug: max(per.items(), key=lambda kv: kv[1])[0] for cslug, per in votes.items() if per
        }

    def _category_names(self) -> Dict[str, str]:
        names: Dict[str, str] = {}
        for post in self._light_posts():
            for term in _candidate_cats(post):
                names.setdefault(
                    str(term.get("slug") or ""),
                    _squash_html_text(str(term.get("name") or "")),
                )
        return names

    def _chapter_page_slugs(self) -> Set[str]:
        return {
            str(p.get("slug") or _slug_of(str(p.get("URL") or "")))
            for p in self._light_pages()
            if _is_chapter_page(p)
        }

    # -- catalog --------------------------------------------------------- #

    def _catalog(self) -> List[SearchResult]:
        prefixes = self._page_prefixes()
        crosswalk = self._crosswalk()
        mapped_prefixes = set(crosswalk.values())
        cat_names = self._category_names()
        counts: Dict[str, int] = {}
        for post in self._light_posts():
            if not _is_chapter_post(post):
                continue
            for term in _candidate_cats(post):
                slug = str(term.get("slug") or "")
                counts[slug] = counts.get(slug, 0) + 1
        out: List[SearchResult] = []
        for slug, n_posts in counts.items():
            pslug = crosswalk.get(slug, slug)
            group = prefixes.get(pslug)
            if group is not None:
                title = str(group["display"])
                n = max(len(group["pages"]), n_posts)
            else:
                title = cat_names.get(slug) or slug.replace("-", " ")
                n = n_posts
            out.append(
                SearchResult(
                    title=title,
                    url=f"{self._home()}category/{quote(slug, safe='')}/",
                    info=f"{n} chapters",
                )
            )
        # Page-title novels with no chapter posts of their own (a ToC page
        # only, or stubs filed under a sibling novel's category).
        for pslug, group in prefixes.items():
            if pslug in counts or pslug in mapped_prefixes:
                continue
            out.append(
                SearchResult(
                    title=str(group["display"]),
                    url=f"{self._home()}category/{quote(pslug, safe='')}/",
                    info=f"{len(group['pages'])} chapters",
                )
            )
        out.sort(key=lambda r: r.title.lower())
        return out

    def search(self, query: str) -> List[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][:50]

    # -- novel resolution ------------------------------------------------ #

    def _resolve_target(self, url: str) -> Tuple[str, Optional[str]]:
        """Novel URL -> (canonical slug, category slug or None for page-only)."""
        crosswalk = self._crosswalk()
        reverse = {v: k for k, v in crosswalk.items()}
        categories = self._category_names()
        segs = [s for s in urlparse(url or "").path.split("/") if s]
        if len(segs) >= 2 and segs[-2] in ("category", "tag"):
            slug = unquote(segs[-1])
            return slug, (slug if slug in categories else None)
        slug = _slug_of(url)
        by_slug_pages = {
            (str(p.get("slug") or "") or _slug_of(str(p.get("URL") or ""))): p
            for p in self._light_pages()
        }
        page = by_slug_pages.get(slug)
        if page is not None:
            if _is_chapter_page(page):
                parts = _split_title(str(page.get("title") or ""))
                pslug = slugify(parts[0]) if parts else slug
                canonical = reverse.get(pslug, pslug)
                return canonical, (canonical if canonical in categories else None)
            voted = self._vote_from_links(str(self._fetch_by_slug(slug).get("content") or ""))
            if voted:
                return voted, (voted if voted in categories else None)
            title = _TOC_SUFFIX_RE.sub("", _squash_html_text(str(page.get("title") or "")))
            tslug = slugify(title)
            canonical = reverse.get(tslug, tslug)
            return canonical, (canonical if canonical in categories else None)
        by_slug_posts = {
            (str(p.get("slug") or "") or _slug_of(str(p.get("URL") or ""))): p
            for p in self._light_posts()
        }
        post = by_slug_posts.get(slug)
        if post is not None:
            parts = _split_title(str(post.get("title") or ""))
            pslug = slugify(parts[0]) if parts else ""
            for term in _candidate_cats(post):
                cslug = str(term.get("slug") or "")
                if crosswalk.get(cslug) == pslug or not parts:
                    return cslug, cslug
            cats = _candidate_cats(post)
            if cats:
                cslug = str(cats[0].get("slug") or "")
                return cslug, cslug
            canonical = reverse.get(pslug, pslug)
            return canonical, (canonical if canonical in categories else None)
        canonical = reverse.get(slug, slug)
        return canonical, (canonical if canonical in categories else None)

    def _vote_from_links(self, content: str) -> Optional[str]:
        """Majority novel of the pages/posts an index page links to."""
        crosswalk = self._crosswalk()
        reverse = {v: k for k, v in crosswalk.items()}
        pages_by_slug = {
            (str(p.get("slug") or "") or _slug_of(str(p.get("URL") or ""))): p
            for p in self._light_pages()
        }
        posts_by_slug = {
            (str(p.get("slug") or "") or _slug_of(str(p.get("URL") or ""))): p
            for p in self._light_posts()
        }
        votes: Dict[str, int] = {}
        for href in re.findall(r'href="([^"]+)"', content):
            target_slug = _slug_of(href)
            page = pages_by_slug.get(target_slug)
            if page is not None and _is_chapter_page(page):
                parts = _split_title(str(page.get("title") or ""))
                if parts:
                    pslug = slugify(parts[0])
                    canonical = reverse.get(pslug, pslug)
                    votes[canonical] = votes.get(canonical, 0) + 1
                continue
            post = posts_by_slug.get(target_slug)
            if post is not None and _is_chapter_post(post):
                cats = _candidate_cats(post)
                if cats:
                    canonical = str(cats[0].get("slug") or "")
                else:
                    parts = _split_title(str(post.get("title") or ""))
                    if not parts:
                        continue
                    pslug = slugify(parts[0])
                    canonical = reverse.get(pslug, pslug)
                votes[canonical] = votes.get(canonical, 0) + 1
        if not votes:
            return None
        return max(votes.items(), key=lambda kv: kv[1])[0]

    # -- novel ----------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        canonical, category = self._resolve_target(novel.url)
        crosswalk = self._crosswalk()
        prefixes = self._page_prefixes()
        prefix_slugs = {canonical}
        if category is not None and crosswalk.get(category):
            prefix_slugs.add(crosswalk[category])
        # Display title: the page-title prefix when the novel has chapter
        # pages, else the category name the site itself uses.
        display = None
        for pslug in prefix_slugs:
            group = prefixes.get(pslug)
            if group is not None and group["pages"]:
                display = str(group["display"])
                break
        if display is None:
            display = self._category_names().get(canonical) or canonical.replace("-", " ")
        novel.title = display

        items: List[Tuple[str, str, str, str]] = []  # date, slug, url, title
        chapter_page_slugs = self._chapter_page_slugs()
        for pslug in prefix_slugs:
            group = prefixes.get(pslug)
            if group is None:
                continue
            for page in group["pages"]:
                parts = _split_title(str(page.get("title") or ""))
                title = (
                    _suffix_title(parts[1])
                    if parts
                    else _squash_html_text(str(page.get("title") or ""))
                )
                items.append(
                    (
                        str(page.get("date") or ""),
                        str(page.get("slug") or _slug_of(str(page.get("URL") or ""))),
                        str(page.get("URL") or ""),
                        title,
                    )
                )
        body_texts: List[str] = []
        if category is not None:
            for post in self._category_posts(category):
                if not _is_chapter_post(post):
                    continue
                content = str(post.get("content") or "")
                linked = {_slug_of(h) for h in re.findall(r'href="([^"]+)"', content)}
                text = " ".join(self._title_text(content).split())
                # A stub: it links a chapter page and has no story text of
                # its own beyond the announcement and the boilerplate.
                if linked & chapter_page_slugs and len(text) < _STUB_TEXT_MAX:
                    continue
                body_texts.append(text)
                parts = _split_title(str(post.get("title") or ""))
                title = (
                    _suffix_title(parts[1])
                    if parts
                    else _squash_html_text(str(post.get("title") or ""))
                )
                items.append(
                    (
                        str(post.get("date") or ""),
                        str(post.get("slug") or _slug_of(str(post.get("URL") or ""))),
                        str(post.get("URL") or ""),
                        title,
                    )
                )
        items.sort(key=_reading_order_key)
        seen_urls: Set[str] = set()
        for _date, _slug, url, title in items:
            key = urlparse(url).path.rstrip("/")
            if not url or key in seen_urls:
                continue
            seen_urls.add(key)
            novel.add_chapter(url=url, title=title, volume=1)
        if not novel.chapters:
            raise LNException(f"No chapters for {novel.url}")
        novel.add_volume(id=1)

        index = self._find_index(canonical, category, prefix_slugs, items)
        if index is not None:
            self._apply_index(index, novel)
        if any(DISCLOSURE_RE.search(t) for t in body_texts):
            novel.is_mtl = True

    @staticmethod
    def _title_text(html: str) -> str:
        return re.sub(r"<[^>]+>", " ", html or "")

    def _find_index(
        self,
        canonical: str,
        category: Optional[str],
        prefix_slugs: Set[str],
        items: List[Tuple[str, str, str, str]],
    ) -> Optional[Dict[str, Any]]:
        wanted = set(prefix_slugs) | {canonical}
        if category:
            wanted.add(category)
        pages = self._light_pages()
        for page in pages:
            if str(page.get("slug") or "") in wanted:
                return page
        for page in pages:
            if _is_chapter_page(page):
                continue
            title = _TOC_SUFFIX_RE.sub("", _squash_html_text(str(page.get("title") or "")))
            if slugify(title) in wanted:
                return page
        if not items:
            return None
        first_slug = items[0][1]
        content = str(self._fetch_by_slug(first_slug).get("content") or "")
        pages_by_slug = {
            (str(p.get("slug") or "") or _slug_of(str(p.get("URL") or ""))): p for p in pages
        }
        for href in re.findall(r'href="([^"]+)"', content):
            target = pages_by_slug.get(_slug_of(href))
            if target is not None and not _is_chapter_page(target):
                return target
        return None

    def _apply_index(self, index: Dict[str, Any], novel: Novel) -> None:
        slug = str(index.get("slug") or "") or _slug_of(str(index.get("URL") or ""))
        content = str(self._fetch_by_slug(slug).get("content") or "")
        if not content:
            return
        if DISCLOSURE_RE.search(_squash_html_text(self._title_text(content))):
            novel.is_mtl = True
        lines = html_to_lines(content, block_tags=r"p|h\d|li|div|figure|figcaption|tr")
        for line in lines[:12]:
            m = _AUTHOR_RE.match(line)
            if m and re.search(r"[A-Za-z]{2}", m.group(1)):
                novel.author = m.group(1).strip()
                break
        for line in lines[:12]:
            m = _TRANSLATOR_RE.match(line)
            if m:
                names = [n.strip() for n in re.split(r"\s*,\s*|\s+and\s+", m.group(1)) if n.strip()]
                if names:
                    novel.translators = names
                break
        for line in lines[:15]:
            m = _STATUS_RE.match(line)
            if m:
                novel.status = {
                    "completed": NovelStatus.completed.value,
                    "ongoing": NovelStatus.ongoing.value,
                    "hiatus": NovelStatus.hiatus.value,
                    "cancelled": NovelStatus.cancelled.value,
                    "dropped": NovelStatus.cancelled.value,
                }[m.group(1).lower()]
                break
        alternatives, synopsis = self._head_and_synopsis(lines)
        alts = [
            a for a in dict.fromkeys(alternatives) if a and slugify(a) != slugify(novel.title or "")
        ]
        if alts:
            novel.alternative_titles = alts
        if synopsis:
            novel.synopsis = synopsis
        soup = self.scraper.make_soup(content)
        for img in soup.find_all("img"):
            src = str(img.get("data-orig-file") or img.get("src") or "")
            if "wp-content/uploads/" not in src or _COVER_BAD_RE.search(src):
                continue
            novel.cover_url = _wp_photon_url(self.absolute_url(src, novel.url))
            break

    def _head_and_synopsis(self, lines: List[str]) -> Tuple[List[str], str]:
        """(alternative titles, synopsis) from an index page's head lines."""
        syn_idx = None
        first_syn = ""
        for i, line in enumerate(lines[:8]):
            m = _SYNOPSIS_RE.match(line)
            if m:
                syn_idx = i
                first_syn = m.group(1).strip()
                break
        alternates: List[str] = []
        if syn_idx is not None:
            for line in lines[:syn_idx]:
                if _AUTHOR_RE.match(line) or _TRANSLATOR_RE.match(line):
                    continue
                m = _ALT_LABEL_RE.match(line)
                alternates.append(m.group(1).strip() if m else line)
            rest = lines[syn_idx + 1 :]
            if first_syn:
                rest = [first_syn, *rest]
        else:
            # No Synopsis label: prose follows an "Alternative:" line
            # ("Alternative: <EN title>." then the blurb, or the blurb
            # shares the Alternative line after the title sentence).
            start: Optional[int] = None
            rest = list(lines)
            for i, line in enumerate(lines[:4]):
                m = _ALT_LABEL_RE.match(line)
                if m:
                    value = m.group(1).strip()
                    title_part, _dot, tail = value.partition(". ")
                    if tail and len(tail) > 40:
                        alternates.append(title_part.strip())
                        rest = [tail.strip(), *lines[i + 1 :]]
                    else:
                        alternates.append(value.rstrip("."))
                        rest = list(lines[i + 1 :])
                    start = i
                    break
            if start is None and lines:
                alternates.append(lines[0])
                rest = list(lines[1:])
        blurb: List[str] = []
        for line in rest:
            if _SYN_STOP_RE.match(line) or "©" in line:
                break
            if line.startswith("This translation is protected"):
                break
            if _PUBLISHED_RE.match(line):
                continue
            blurb.append(line)
            if len(blurb) >= 20:
                break
        return alternates, "\n".join(blurb).strip()

    # -- chapter --------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        slug = _slug_of(chapter.url)
        item = self._fetch_by_slug(slug)
        if item.get("has_password"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        content = str(item.get("content") or "")
        if content:
            soup = self.scraper.make_soup(content)
            body = soup.body or soup
            self._clean_body(body)
            chapter.body = self.cleaner.extract_contents(body)
            return
        soup = self.scraper.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Password-protected chapter: {chapter.url}")
        tag = soup.select_one("div.entry-content")
        if not tag:
            raise LNException(f"No chapter body at {chapter.url}")
        self._clean_body(tag)
        chapter.body = self.cleaner.extract_contents(tag)

    def _clean_body(self, body: Any) -> None:
        # Site boilerplate (the "ToC" nav line, the support/Patreon line,
        # the adblocker line, a "Next time, …" preview): own <p> blocks,
        # at the end of the chapter in every sample — drop them wherever
        # they sit, they are never story text on this site.
        for p in list(body.find_all("p")):
            if not p.parent:
                continue
            text = " ".join(p.get_text(" ", strip=True).split())
            if text and _PROMO_RE.search(text):
                p.decompose()
        for p in list(body.find_all("p")):
            if not p.parent or p.find("img"):
                continue
            if not re.search(r"[A-Za-z0-9]", p.get_text(" ", strip=True)):
                p.decompose()
