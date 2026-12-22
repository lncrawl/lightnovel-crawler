"""ninetysevenkoi.wordpress.com: Ninety Seven Koi, a WordPress.com blog of human translations.

Route: WordPress.com public API (wordpress_com). Each series is a category, and most category
names are emoji. A series' title is the title of the site page that links most of the
category's posts (its menu page, e.g. '/law/' -> 'First-Class Lawyer'). A category whose
posts all sit inside another category is an arc of that series (e.g. 'Ant Nest' in the law
series) and is not listed. A category with no such page is not listed.
"""

from __future__ import annotations

from collections import Counter
from html import unescape
import re
from typing import Any
from urllib.parse import urljoin, urlparse

from lncrawl.core import PageSoup
from lncrawl.core.models import Chapter, Novel, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)
from lncrawl.utils.source_tools import drop_blocks, drop_matching

# WordPress's default buckets, and a bucket of posts with no series.
_NON_NOVEL_RE = re.compile(r"^(?:uncategorized|no-category)$")
# A series page is linked from the home menu; dated links are posts, not series pages.
_DATED_RE = re.compile(r"/\d{4}/\d{2}/")
# A page links at least this share of a category's posts to be that category's series page.
_LINK_SHARE = 0.5
# The series blurb ends at its tag line ("# Fantasy, ...") or its stats lines.
_BLURB_STOP_RE = re.compile(r"^(?:#|Total chapters\b|Status\b|Raws\b|PW\b)")
# Chapter lines the site adds ("Read from ninetysevenkoi.wordpress", "Please do not repost..."),
# credit-only lines ("Edited by ...") and the site footer ("Overview", "<title> - Chapter N/M",
# "(Find PW on overview page)").
_DROP_RE = re.compile(
    r"^(?:(?:read|translated|posted|published) (?:from|on|at) \S*ninetysevenkoi"
    r"|please do not repost\b|(?:t/n[.:]?\s*)?(?:translated|edited|proofread) by\b"
    r"|overview$|\(?find pw\b|\S.*?\s[–—-]\s+chapter\s+\d+\s*/\s*\d+$)",
    re.IGNORECASE,
)
_DROP_MAX = 120
# Ko-fi/Patreon/Discord blocks: support and donation thank-yous, event accounting.
_PROMO_RE = re.compile(r"ko-?fi|\bkofi\b|patreon\.com|discord\.gg", re.IGNORECASE)
# A promo button image left alone by the cleaner once its link is gone.
_PROMO_IMG_RE = re.compile(r"ko-?fi\.com|patreon\.com|discord", re.IGNORECASE)
# A chat-excerpt line, e.g. "JQ: ...": the excerpt above a series blurb is not the blurb.
_SPEAKER_RE = re.compile(r"^[A-Z][A-Za-z]{0,3}: ")


def _path(url: str) -> str:
    return urlparse(url).path.rstrip("/").lower()


def _strip_lines(body: str) -> str:
    """A chapter body without the site's watermark, footer, credit-only and promo blocks."""
    body = drop_matching(body, _DROP_RE, max_length=_DROP_MAX)
    body = drop_matching(body, _PROMO_RE)
    # Image-only blocks: a promo button whose link the cleaner removed loses its text.
    return drop_blocks(body, lambda text, tag: not text and bool(_PROMO_IMG_RE.search(str(tag))))


def _blurb(soup: PageSoup) -> list[str]:
    """The paragraphs after the series page's "<code> » <title> by <author>" line, up to its tag line."""
    body = soup.select_one(".entry-content")
    if not body:
        return []
    lines: list[str] = []
    for p in body.find_all("p")[1:]:
        text = p.get_text(" ", strip=True)
        if _BLURB_STOP_RE.match(text):
            break
        if text:
            lines.append(text)
    return lines


def _synopsis(paras: list[str], chapter1: str) -> str:
    """The blurb: the prose after the last chat-excerpt line, without decoration lines (fewer than
    3 letters) or lines that are chapter 1 text. Empty when nothing is left."""
    last = max((i for i, p in enumerate(paras) if _SPEAKER_RE.match(p)), default=-1)
    keep = [
        p
        for p in paras[last + 1 :]
        if sum(ch.isalpha() for ch in p) >= 3 and not (len(p) >= 20 and p in chapter1)
    ]
    return "\n".join(keep)


class NinetySevenKoiCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://ninetysevenkoi.wordpress.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL_RE
    category_fallback = True
    version = 2
    # Filled on first use: the site API's posts and the category -> series title map.
    _all: list[dict[str, Any]] | None = None
    _series: dict[str, str] | None = None
    # series title -> (series page URL, its blurb)
    _info: dict[str, tuple[str | None, str]]

    def initialize(self) -> None:
        super().initialize()
        self._all = None
        self._series = None
        # series title -> (series page URL, its blurb)
        self._info = {}

    def _menu_pages(self) -> dict[str, Any]:
        """Home links that are series pages; relative links count too (the template reads absolute ones only)."""
        pages: dict[str, Any] = {}
        base = self.home_url.rstrip("/")
        for a in self.get_soup(self.home_url).select("a[href]"):
            href = urljoin(self.home_url, str(a["href"])).split("?")[0].split("#")[0].rstrip("/")
            if href.startswith(base + "/") and "/category/" not in href and "/tag/" not in href:
                pages.setdefault(href.rsplit("/", 1)[-1], href + "/")
        return pages

    def _all_posts(self) -> list[dict[str, Any]]:
        if self._all is None:
            self._all = self._posts()
        return self._all

    def _series_map(self) -> dict[str, str]:
        """Category slug -> series title, for each category that is a series."""
        if self._series is None:
            self._series = self._build_series()
        return self._series

    def _build_series(self) -> dict[str, str]:
        members: dict[str, Any] = {}
        names: dict[str, Any] = {}
        first: dict[
            str, Any
        ] = {}  # category slug -> text of its first chapter (posts are oldest first)
        for post in self._all_posts():
            for c in (post.get("categories") or {}).values():
                if not self.non_novel_re.match(c["slug"]):
                    members.setdefault(c["slug"], set()).add(_path(post["URL"]))
                    names[c["slug"]] = c["name"]
                    if c["slug"] not in first:
                        first[c["slug"]] = " ".join(
                            self.make_soup(post.get("content") or "").get_text(" ").split()
                        )
        # An arc category: all its posts are in another category (equal sets keep the first slug).
        series = {
            s
            for s, m in members.items()
            if not any(o != s and (m < members[o] or (m == members[o] and o < s)) for o in members)
        }
        pages: dict[
            str, Any
        ] = {}  # page url -> (title, paths of the posts it links, blurb paragraphs)
        for url in set(self._menu_pages().values()):
            if _DATED_RE.search(url):
                continue
            try:
                soup = self.get_soup(url)
            except Exception:  # noqa: BLE001, S112 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                # A menu link the site does not serve is not a series page.
                continue
            og = soup.select_one("meta[property='og:title']")
            title = unescape(str(og["content"])).strip() if og and og.get("content") else ""
            links = {_path(urljoin(url, str(a.get("href") or ""))) for a in soup.select("a[href]")}
            pages[url] = (title, links, _blurb(soup))
        out: dict[str, Any] = {}
        for s in series:
            url, (title, links, paras) = max(
                pages.items(),
                key=lambda kv: len(kv[1][1] & members[s]),
                default=(None, ("", set(), [])),
            )
            if title and len(links & members[s]) >= _LINK_SHARE * len(members[s]):
                out[s] = title
                self._info[title] = (url, _synopsis(paras, first.get(s, "")))
        return out

    def _download_chapter_body(self, chapter: Chapter) -> str:
        return _strip_lines(super()._download_chapter_body(chapter))

    def _categories(self) -> list[Any]:
        series = self._series_map()
        return [c for c in super()._categories() if c["slug"] in series]

    def _page_for(self, cat: dict[str, Any], pages: dict[str, Any]) -> str:
        return f"{self.home_url}category/{cat['slug']}/"

    def _catalog(self) -> list[Any]:
        if getattr(self, "_catalog_cache", None) is None:
            series = self._series_map()
            self._catalog_cache = [
                SearchResult(
                    title=series[c["slug"]],
                    url=self._page_for(c, {}),
                    info=self.catalog_info or "",
                )
                for c in self._categories()
            ]
        return self._catalog_cache

    def novel_key(self, post: dict[str, Any]) -> str | None:
        series = self._series_map()
        for c in (post.get("categories") or {}).values():
            if c["slug"] in series:
                return series[c["slug"]]
        return None

    def _read_novel(self, novel: Novel) -> None:
        """The template matches a URL slug to the novel name, but an emoji category's slug is empty,
        so the category's posts are read directly: every post whose series is this novel's."""
        posts = self._posts()
        titles = [t for t in (self.novel_key(p) for p in posts) if t]
        if not titles:
            raise LNException(f"No posts for {self.novel_url}")
        self.novel_title = Counter(titles).most_common(1)[0][0]
        url, self.novel_synopsis = self._info.get(self.novel_title, ("", ""))
        if url and not self.novel_synopsis:
            # With no blurb, format_novel takes the og:description of the last page read: make it this novel's page.
            self.get_soup(url)
        self._bodies = {}
        seen = set()
        for post in posts:
            url = post["URL"]
            if url in seen or self.novel_key(post) != self.novel_title:
                continue
            seen.add(url)
            if self._is_locked(post):
                continue
            self._bodies[url] = (post.get("content") or "").strip()
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=url,
                    title=unescape(post.get("title") or "").strip(),
                    volume=1,
                )
            )
        if not self.chapters:
            raise LNException(f"No unlocked chapters for {self.novel_url}")
        self.volumes = [Volume(id=1)]
