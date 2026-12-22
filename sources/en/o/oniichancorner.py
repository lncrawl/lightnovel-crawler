"""oniichancorner.wordpress.com (Oniichan's Corner) — a WordPress.com blog
read through the public API (``WordPressComBlogTemplate``). Each novel is a
category of dated posts, listed at its category URL; the Uncategorized,
Updates and Volume 3 buckets are not novels.

One novel is split across the blog's posts and its *pages*: its first
volumes are headed pages (``Chapter 0001 – …``) and the rest are category
posts, with range index pages (``Chapter 501-600``) linking the posts. The
novel's own index page links those chapter pages, which is how the merge is
discovered: a novel whose index page links headed chapter pages gets every
such page merged into its chapter list in number order.

Each novel has an index page (matched by title/slug tokens, then by the
chapter links it carries) supplying synopsis and author where the site has
them. The big split novel's index page declares all its chapters machine
translated: that novel is flagged ``has_mtl`` and kept out of search and
browse, while staying readable by direct URL. The other novels are the
site's earlier hand translations, with no such declaration.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

from slugify import slugify

from lncrawl.core.models import Chapter, Novel, Volume
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)
from lncrawl.utils.source_tools import html_to_lines

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_MAX_SCAN_PAGES = 10
_NON_NOVEL_RE = re.compile(r"^(?:uncategorized|updates|volume-3|no-category)$")
# An index page's own declaration that its chapters are machine translation.
_MTL_RE = re.compile(r"\bmachine[- ]translated\b|\bMTL\b", re.IGNORECASE)
# Headed chapter pages ("Chapter 0001 – Another Daughter", "Chapter 0046: …",
# "Chapter 0199 (No Title)") as opposed to range index pages ("Chapter 501-600").
_CH_PAGE_RE = re.compile(r"^Chapter\s+0*(\d+)(?:\s*[–—·:]\s*|\s+-\s+|\s+\()\s*\S", re.IGNORECASE)
_RANGE_RE = re.compile(r"\b\d+-\d+\b")
_CH_NUM_RE = re.compile(r"\b(?:Chapter|Ch\.?)\s*0*(\d+)\b", re.IGNORECASE)
_CH_MARKER_RE = re.compile(r"\bChapter\s*\d+", re.IGNORECASE)
_NON_CHAPTER_RE = re.compile(r"^(?:update|announcement|news)\b", re.IGNORECASE)
_TITLE_PREFIX_RE = re.compile(r"^.+?\s+((?:Chapter|Ch\.?)\s*\d.*)$", re.IGNORECASE)
_VERSION_RE = re.compile(r"\s+v\d+(?:\.\d+)?\s*$", re.IGNORECASE)
_AKA_RE = re.compile(r"^(.+?)\s+a\.k\.a\.\s+(.+)$", re.IGNORECASE)
_AUTHOR_RE = re.compile(r"^Author\b\s*[–—:\-]\s*(.+)$", re.IGNORECASE)
_NAV_WORDS = {
    "previous",
    "next",
    "prev",
    "toc",
    "table",
    "of",
    "contents",
    "chapter",
    "home",
    "index",
    "main",
    "list",
}
_CJK_RE = re.compile(r"[⺀-䶿一-鿿豈-﫿＀-￯　-〿]")


def _slug_of(url: str) -> str:
    return unquote(urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]).lower()


def _tokens(*values: str) -> set[str]:
    out: set[str] = set()
    for value in values:
        out.update(re.findall(r"[a-z0-9]+", slugify(value or "")))
    return out


def _norm_title(text: str) -> str:
    words = re.findall(r"[a-z0-9]+", slugify(text or ""))
    if words and words[0] == "the":
        words = words[1:]
    return " ".join(words)


def _is_nav_only(text: str) -> bool:
    if len(text) > 120:
        return False
    toks = re.findall(r"[a-z]+", text.lower())
    return bool(toks) and all(t in _NAV_WORDS for t in toks)


def _clean_post_title(title: str) -> str:
    text = " ".join(unescape(title or "").split())
    text = _VERSION_RE.sub("", text)
    m = _TITLE_PREFIX_RE.match(text)
    if m:
        return m.group(1).strip()
    return text


def _links_of(content: str) -> set[str]:
    return {href.split("?")[0].rstrip("/") for href in re.findall(r'href="([^"]+)"', content)}


def _chapter_number(title: str) -> int | None:
    m = _CH_NUM_RE.search(title or "")
    return int(m.group(1)) if m else None


class OniichanCornerCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://oniichancorner.wordpress.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL_RE
    category_fallback = True
    adult_re = re.compile(r"lolicon|loli|lolita|r-?18|\bero\b", re.IGNORECASE)

    _cats_raw_cache: list[dict[str, Any]] | None
    _pages_cache: list[dict[str, Any]] | None
    _page_content_cache: dict[str, dict[str, Any]]
    _index_cache: dict[str, dict[str, Any] | None]
    _mtl_slugs_cache: set[str] | None

    def initialize(self) -> None:
        super().initialize()
        self._cats_raw_cache = None
        self._pages_cache = None
        self._page_content_cache = {}
        self._index_cache = {}
        self._mtl_slugs_cache = None

    # -- categories --------------------------------------------------------- #

    def _all_categories(self) -> list[dict[str, Any]]:
        """Novel categories (posts attached, non-novel buckets dropped)."""
        if self._cats_raw_cache is not None:
            return self._cats_raw_cache
        host = urlparse(self.home_url).netloc
        data = self.get_json(f"{_API}{host}/categories?number=100") or {}
        cats = [
            c
            for c in (data.get("categories") or [])
            if isinstance(c, dict)
            and c.get("post_count", 0) > 0
            and not self.non_novel_re.match(str(c.get("slug") or ""))
        ]
        self._cats_raw_cache = cats
        return cats

    def _categories(self) -> list[dict[str, Any]]:
        mtl = self._mtl_category_slugs()
        return [c for c in self._all_categories() if c.get("slug") not in mtl]

    def _menu_pages(self) -> dict[str, str]:
        """No menu pages are used: novels are listed at their category URLs."""
        return {}

    def _mtl_category_slugs(self) -> set[str]:
        """Categories whose index page declares the chapters machine translated."""
        if self._mtl_slugs_cache is not None:
            return self._mtl_slugs_cache
        out: set[str] = set()
        for cat in self._all_categories():
            top = self._top_candidate(cat)
            if top is None:
                continue
            content = str(top.get("content") or "")
            if content and _MTL_RE.search(
                " ".join(html_to_lines(content, block_tags=r"p|h\d|li|div|figure|figcaption"))
            ):
                out.add(str(cat.get("slug") or ""))
        self._mtl_slugs_cache = out
        return out

    # -- pages -------------------------------------------------------------- #

    def _pages_scan(self) -> list[dict[str, Any]]:
        """Every page's title record (no bodies), oldest first."""
        if self._pages_cache is not None:
            return self._pages_cache
        host = urlparse(self.home_url).netloc
        out: list[dict[str, Any]] = []
        handle: str | None = None
        seen: set[str] = set()
        for _ in range(_MAX_SCAN_PAGES):
            url = (
                f"{_API}{host}/posts/?type=page&number=100&fields=ID,title,URL,slug,date&order=ASC"
            )
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url) or {}
            batch = [p for p in (data.get("posts") or []) if isinstance(p, dict)]
            out += batch
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch or handle in seen:
                break
            seen.add(handle)
        self._pages_cache = out
        return out

    def _page_content(self, slug: str) -> dict[str, Any]:
        """One page (or post) with its content, by slug; cached per instance."""
        if slug in self._page_content_cache:
            return self._page_content_cache[slug]
        host = urlparse(self.home_url).netloc
        try:
            data = self.get_json(
                f"{_API}{host}/posts/slug:{quote(slug, safe='')}"
                "?fields=ID,title,URL,slug,date,content,categories,tags"
            )
        except Exception as e:  # noqa: BLE001 -- a missing slug means no content to read
            logger.info("No post/page for slug %s: %s", slug, e)
            data = None
        item = data if isinstance(data, dict) else {}
        self._page_content_cache[slug] = item
        return item

    def _candidates(self, cat: dict[str, Any]) -> list[tuple[int, str, dict[str, Any]]]:
        """Non-chapter pages sharing title tokens with the category, best first."""
        cat_tokens = _tokens(
            str(cat.get("slug") or ""),
            str(cat.get("name") or ""),
            str(cat.get("description") or ""),
        )
        scored: list[tuple[int, str, dict[str, Any]]] = []
        for page in self._pages_scan():
            title = unescape(str(page.get("title") or ""))
            if _CH_PAGE_RE.match(title) or _RANGE_RE.search(title):
                continue
            score = len(cat_tokens & _tokens(str(page.get("slug") or ""), title))
            if score:
                scored.append((score, str(page.get("date") or ""), page))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return scored

    def _top_candidate(self, cat: dict[str, Any]) -> dict[str, Any] | None:
        candidates = self._candidates(cat)
        if not candidates:
            return None
        return self._page_content(str(candidates[0][2].get("slug") or ""))

    def _resolve_index(self, cat: dict[str, Any], vote_urls: set[str]) -> dict[str, Any] | None:
        """The novel's index page: the candidate linking the most of its chapters."""
        slug = str(cat.get("slug") or "")
        if slug in self._index_cache:
            return self._index_cache[slug]
        chapter_page_urls = {
            str(p.get("URL") or "").rstrip("/")
            for p in self._pages_scan()
            if _CH_PAGE_RE.match(unescape(str(p.get("title") or "")))
        }
        best: dict[str, Any] | None = None
        best_key: tuple[int, int, int, str] | None = None
        for score, date, page in self._candidates(cat)[:3]:
            item = self._page_content(str(page.get("slug") or ""))
            content = str(item.get("content") or "")
            links = _links_of(content)
            key = (
                len(links & vote_urls),
                len(links & chapter_page_urls),
                score,
                date,
            )
            if best_key is None or key > best_key:
                best_key = key
                best = {
                    "page": item if item.get("title") else page,
                    "content": content,
                    "links": links,
                    "chapter_page_urls": chapter_page_urls,
                }
        self._index_cache[slug] = best
        return best

    def _index_links_headed_pages(self, cat: dict[str, Any], chapter_page_urls: set[str]) -> bool:
        """Whether a top candidate page for the category links headed pages."""
        for _score, _date, page in self._candidates(cat)[:3]:
            item = self._page_content(str(page.get("slug") or ""))
            if _links_of(str(item.get("content") or "")) & chapter_page_urls:
                return True
        return False

    # -- novel -------------------------------------------------------------- #

    def novel_key(self, post: dict[str, Any]) -> str | None:
        """The novel category name of a post, or None outside every novel."""
        for term in (post.get("categories") or {}).values():
            if not isinstance(term, dict):
                continue
            if not self.non_novel_re.match(str(term.get("slug") or "")):
                return unescape(str(term.get("name") or "")).strip()
        return None

    def _resolve_novel_url(self) -> dict[str, Any] | None:
        """Rewrite a novel URL (category, index page or chapter) to its category."""
        slug = _slug_of(self.novel_url or "")
        if not slug:
            return None
        cats = self._all_categories()
        bare = re.sub(r"^the-", "", slug)
        for cat in cats:
            keys = {
                str(cat.get("slug") or "").lower(),
                slugify(str(cat.get("name") or "")),
                slugify(str(cat.get("description") or "")),
            }
            if slug in keys or bare in keys:
                chosen = cat
                self.novel_url = f"{self.home_url}category/{chosen['slug']}/"
                return chosen
        # A pasted chapter URL: its post's own categories name the novel.
        item = self._page_content(slug)
        cat_slugs = {str(c.get("slug") or "") for c in cats}
        for term in (item.get("categories") or {}).values():
            if isinstance(term, dict) and str(term.get("slug") or "") in cat_slugs:
                for cat in cats:
                    if str(cat.get("slug") or "") == str(term.get("slug") or ""):
                        self.novel_url = f"{self.home_url}category/{cat['slug']}/"
                        return cat
        # An index page URL: the page sharing the most tokens with a category.
        page_tokens = _tokens(slug)
        best: tuple[int, dict[str, Any]] | None = None
        for cat in cats:
            cat_tokens = _tokens(str(cat.get("slug") or ""), str(cat.get("name") or ""))
            overlap = len(page_tokens & cat_tokens)
            if overlap and (best is None or overlap > best[0]):
                best = (overlap, cat)
        if best is not None:
            self.novel_url = f"{self.home_url}category/{best[1]['slug']}/"
            return best[1]
        # A headed chapter page URL: the novel whose index links headed pages.
        pages = self._pages_scan()
        if any(
            str(p.get("slug") or "") == slug
            and _CH_PAGE_RE.match(unescape(str(p.get("title") or "")))
            for p in pages
        ):
            chapter_page_urls = {
                str(p.get("URL") or "").rstrip("/")
                for p in pages
                if _CH_PAGE_RE.match(unescape(str(p.get("title") or "")))
            }
            matches = [
                cat for cat in cats if self._index_links_headed_pages(cat, chapter_page_urls)
            ]
            if len(matches) == 1:
                self.novel_url = f"{self.home_url}category/{matches[0]['slug']}/"
                return matches[0]
        return None

    def _read_novel(self, novel: Novel) -> None:
        cat = self._resolve_novel_url()
        super()._read_novel(novel)
        if cat is None:
            wanted = slugify(self.novel_title or "")
            cat = next(
                (c for c in self._all_categories() if slugify(str(c.get("name") or "")) == wanted),
                None,
            )
        kept = []
        for ch in self.chapters:
            if _NON_CHAPTER_RE.match(ch.title or "") and not _CH_MARKER_RE.search(ch.title or ""):
                logger.info("Skipped non-chapter post %s", ch.url)
                continue
            ch.title = _clean_post_title(ch.title or "")
            kept.append(ch)
        self.chapters = kept
        if cat is not None:
            vote_urls = {c.url.rstrip("/") for c in self.chapters}
            index = self._resolve_index(cat, vote_urls)
            if index is not None:
                self._apply_index(index, cat)
                chapter_urls = index.get("chapter_page_urls") or set()
                if set(index.get("links") or set()) & set(chapter_urls):
                    self._merge_chapter_pages(chapter_urls)
        if all(_chapter_number(ch.title or "") is not None for ch in self.chapters):
            self.chapters.sort(key=lambda ch: _chapter_number(ch.title or "") or 0)
        for i, ch in enumerate(self.chapters, 1):
            ch.id = i
        self.volumes = [Volume(id=1)]

    def _apply_index(self, index: dict[str, Any], cat: dict[str, Any]) -> None:
        content = str(index.get("content") or "")
        lines = html_to_lines(content, block_tags=r"p|h\d|li|div|figure|figcaption")
        if _MTL_RE.search(" ".join(lines)):
            self._n.has_mtl = True
        page = index.get("page") or {}
        page_title = " ".join(unescape(str(page.get("title") or "")).split())
        cat_name = " ".join(unescape(str(cat.get("name") or "")).split())
        alternatives: list[str] = []
        aka: tuple[str, str] | None = None
        for line in lines[:3]:
            m = _AKA_RE.match(line)
            if m:
                aka = (m.group(1).strip(), m.group(2).strip())
                break
        if aka:
            self.novel_title = aka[1]
            alternatives.append(aka[0])
        elif page_title and len(cat_name.split()) <= 2:
            self.novel_title = page_title
        if (
            self.novel_title
            and _norm_title(self.novel_title) != _norm_title(cat_name)
            and cat_name not in alternatives
        ):
            alternatives.append(cat_name)
        if alternatives:
            self.alternative_titles = alternatives
        for line in lines:
            m = _AUTHOR_RE.match(line)
            if not m:
                continue
            parts = [part.strip() for part in re.split(r"\s*[–—-]\s*", m.group(1)) if part.strip()]
            latin = [
                part
                for part in parts
                if re.search(r"[A-Za-z]{2}", part) and not _CJK_RE.search(part)
            ]
            author = latin[-1] if latin else (parts[0] if parts else "")
            author = re.sub(r"\s*\(.*\)\s*$", "", author).strip()
            if author and len(author) <= 80:
                self.novel_author = author
            break
        prose: list[str] = []
        for line in lines:
            if _CH_PAGE_RE.match(line) or re.match(r"^Chapter\s+\d+", line, re.IGNORECASE):
                if prose:
                    break
                continue
            if (
                not line
                or line == page_title
                or _AKA_RE.match(line)
                or _AUTHOR_RE.match(line)
                or re.match(r"^Title\s*[:：]", line)
                or re.match(r"^Volume\s+\d+\s*$", line, re.IGNORECASE)
                or _MTL_RE.search(line)
            ):
                continue
            prose.append(line)
        if len(prose) >= 2:
            self.novel_synopsis = "\n".join(prose)

    def _merge_chapter_pages(self, chapter_page_urls: set[str]) -> None:
        """Merge headed chapter pages into the post chapters, in number order."""
        existing = {c.url.rstrip("/") for c in self.chapters}
        items: list[tuple[int | None, int, Chapter]] = []
        for order, ch in enumerate(self.chapters):
            items.append((_chapter_number(ch.title or ""), order, ch))
        added = 0
        for scan_order, page in enumerate(self._pages_scan()):
            url = str(page.get("URL") or "")
            title = unescape(str(page.get("title") or "")).strip()
            m = _CH_PAGE_RE.match(title)
            if not m or url.rstrip("/") in existing:
                continue
            if chapter_page_urls and url.rstrip("/") not in chapter_page_urls:
                continue
            items.append(
                (
                    int(m.group(1)),
                    100000 + scan_order,
                    Chapter(
                        id=0,
                        url=url,
                        title=" ".join(title.split()),
                        volume=1,
                    ),
                )
            )
            added += 1
        if not added:
            return
        items.sort(key=lambda item: (item[0] is None, item[0] or 0, item[1]))
        self.chapters = [ch for _num, _order, ch in items]
        logger.info("Merged %d chapter page(s) into the chapter list", added)

    # -- chapter ------------------------------------------------------------ #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = ""
        if chapter.url in getattr(self, "_bodies", {}):
            html = super()._download_chapter_body(chapter)
        else:
            item = self._page_content(_slug_of(chapter.url))
            content = str(item.get("content") or "")
            if content:
                soup = self.make_soup(content)
                html = self.cleaner.extract_contents(soup.body or soup)
            else:
                html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        if not soup.body:
            return html
        for p in list(soup.body.find_all("p")):
            text = " ".join(p.get_text(" ", strip=True).split())
            if text and _is_nav_only(text):
                p.extract()
        return "".join(str(c) for c in soup.body.contents)
