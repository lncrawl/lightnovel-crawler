"""pengsocietyofdanmei.wordpress.com: WordPress.com blog of a fan-translation team (danmei novels).

Catalog: the home menu and the blog's pages list name the series pages. A series page is a novel
when it links chapter posts on this blog (its "Chapters" list). The title is the page's og:title.
Metadata: the series page gives "Author:" (or "By"), "Translator:", "Status:" and "Summary"/"Synopsis".
Chapters: the posts linked from the series page's "Chapters" list, in the order listed.
Each chapter is read as a post body (wordpress_com template fallback). Chapters hosted off the
blog (Ko-fi, Substack, Google Docs, other sites) are not read. Password-protected chapters
are skipped and counted. Navigation lines at the top and bottom of a chapter are removed.
R18 novels are listed on the site's R18 page: they are marked as adult.
"""

from __future__ import annotations

import logging
import re
from typing import Any, cast
from urllib.parse import quote, urlparse

from bs4 import Tag

from lncrawl.core import PageSoup
from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate
from lncrawl.utils.source_tools import pairwise

logger = logging.getLogger(__name__)

_R18_PAGE = "high-h-r18"
_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_ADULT_MARK = "\U0001f51e"  # the 18+ sign used in R18 novel titles
_SITE_SUFFIX = re.compile(r"\s+[–-]\s+[^–-]*$")
_STATUS = re.compile(
    r"\bStatus\s*:\s*(Ongoing|Completed|Hiatus|Cancelled|Dropped)\b", re.IGNORECASE
)
# 'Dropped' has no NovelStatus of its own: a dropped series is cancelled.
_STATUS_MAP = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "cancelled": NovelStatus.cancelled,
    "dropped": NovelStatus.cancelled,
}
# Header fields run together ('By Name Genre : ... Translators : A, B Status : ... Summary ...'):
# each value ends at the next label.
_LABEL = r"(?:Translators?|Editors?|Uploaders?|Genres?|Schedule|Status|Summary|Synopsis|Author|By|Raw|Tags?|Hit Like|Loading)"
_AUTHOR = re.compile(rf"\bBy\s*:?\s*(.+?)\s+(?={_LABEL}\b|$)")
_AUTHOR_INLINE = re.compile(rf"\bAuthor\s*:\s*(.+?)\s+(?={_LABEL}\b|$)")
# 'Author:' alone on its line: the value is the next block of the page.
_AUTHOR_LINE = re.compile(r"^(?:author|by)\s*:?$", re.IGNORECASE)
_NOT_VALUE = re.compile(
    r"^(?:Hit Like|Loading|Summary|Synopsis|Status|Translators?|Chapters)\b",
    re.IGNORECASE,
)
_TRANSLATOR = re.compile(rf"\bTranslators?\s*:\s*(.+?)\s+(?={_LABEL}\b|$)")
# The synopsis ends where the header's tag block, the chapter list or the comment form starts
# ('★ Content Tags: ...', 'Tags : ...', 'Turn on JavaScript to leave a comment').
_SUMMARY = re.compile(
    r"\b(?:Summary|Synopsis)\b\s*:?\s*(.+?)\s*(?:\bChapters\b|\bAuthor.s Note\b|\bTL Note\b|★|"
    r"(?i:\b(?:Content Tags?|Search Keywords?|One-Sentence Summary|Original title|Protagonists?)\b|Tags?\s*:)"
    r"|Turn on JavaScript|Leave a comment|Leave a Reply|$)"
)
_NOISE = re.compile(r"Hit Like buttons for appreciation:?|Loading…?", re.IGNORECASE)
# A navigation paragraph: arrows and the words Previous / Next / Chapters only.
_NAV = re.compile(
    r"^[\s←→«»<>|]*(previous|prev|next|chapters?|table of contents|contents)?[\s←→«»<>|]*$",
    re.IGNORECASE,
)
_HEADING = ["h1", "h2", "h3", "h4", "h5", "h6"]
_NON_CHAPTER = re.compile(r"/(category|tag|author|page|feed|comments?)/")
# Comment links ('Reply') and donation appeals ('please support me by donating on ko-fi').
_COMMENT_LABEL = re.compile(r"^(reply|leave a reply|comments?|edit)$", re.IGNORECASE)
_SUPPORT = re.compile(
    r"\b(ko-?fi|patreon|buy me a coffee|paypal|donat(?:e|es|ing|ion|ions)|support (?:me|us)|you can support)\b",
    re.IGNORECASE,
)


def _clean_space(s: str) -> str:
    return " ".join((s or "").replace("\xa0", " ").split())


class PengSocietyOfDanmeiCrawler(WordPressComBlogTemplate):
    base_url = ["https://pengsocietyofdanmei.wordpress.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self._catalog_cache: list[SearchResult] | None = None
        self._r18: set[Any] | None = None

    # -- site structure ------------------------------------------------ #

    def _series_links(self) -> list[tuple[str, str]]:
        """(slug, link text) of the home menu's depth-1 links, in menu order."""
        base = self.home_url.rstrip("/")
        out: list[tuple[str, str]] = []
        seen = set()
        for a in self.get_soup(self.home_url).select("a[href]"):
            href = str(a["href"]).split("?")[0].split("#")[0].rstrip("/")
            if not href.startswith(base + "/") or href.count("/") != 3:
                continue
            slug = href.rsplit("/", 1)[-1]
            if slug and slug not in seen:
                seen.add(slug)
                out.append((slug, _clean_space(a.get_text(" ", strip=True))))
        for slug in self._page_slugs():
            if slug not in seen:
                seen.add(slug)
                out.append((slug, ""))
        return out

    def _page_slugs(self) -> list[str]:
        """Depth-1 page slugs from the WordPress.com pages API: the menu omits some series."""
        host = urlparse(self.home_url).netloc
        base = self.home_url.rstrip("/")
        out: list[str] = []
        handle = None
        try:
            for _ in range(20):
                url = f"{_API}{host}/posts/?type=page&number=100&order=ASC&fields=ID,URL,title,date"
                if handle:
                    url += "&page_handle=" + quote(handle, safe="")
                data = self.get_json(url)
                batch = data.get("posts") or []
                for p in batch:
                    href = (p.get("URL") or "").split("?")[0].split("#")[0].rstrip("/")
                    if href.startswith(base + "/") and href.count("/") == 3:
                        out.append(href.rsplit("/", 1)[-1])
                handle = (data.get("meta") or {}).get("next_page")
                if not handle or not batch:
                    break
        except Exception as e:  # the menu still gives the series it links  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            logger.warning("Pages list not read: %s", e)
        return out

    def _r18_slugs(self) -> set[Any]:
        if self._r18 is None:
            base = self.home_url.rstrip("/")
            self._r18 = set()
            try:
                # The list is the page's content: the site menu and sidebar also link depth-1 pages.
                root = self.get_soup(f"{base}/{_R18_PAGE}/").select_one("div.entry-content")
                for a in root.select("a[href]") if root else []:
                    href = str(a["href"]).split("?")[0].split("#")[0].rstrip("/")
                    if href.startswith(base + "/") and href.count("/") == 3:
                        self._r18.add(href.rsplit("/", 1)[-1])
            except Exception as e:  # the adult flag is optional  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.warning("No R18 page: %s", e)
        return self._r18

    def _chapter_links(self, soup: PageSoup) -> list[tuple[str, str]]:
        """(url, label) of the chapter posts a series page lists after its "Chapters" heading."""
        base = self.home_url.rstrip("/")
        head = None
        for el in soup.find_all(_HEADING):
            if _clean_space(el.get_text(" ", strip=True)).lower() == "chapters":
                head = el
                break
        if head is None:
            return []  # no chapter list on this page: a list page, not a series
        anchors = cast(Tag, head.tag).find_all_next("a", href=True)
        out: list[tuple[str, str]] = []
        seen = set()
        for a in anchors:
            href = str(a["href"]).split("?")[0].split("#")[0].rstrip("/")
            if (
                not href.startswith(base + "/")
                or href.count("/") <= 3
                or _NON_CHAPTER.search(href + "/")
            ):
                continue
            label = _clean_space(a.get_text(" ", strip=True))
            if href in seen or _COMMENT_LABEL.match(label):
                continue
            seen.add(href)
            out.append((href + "/", label))
        return out

    def _series_info(self, url: str) -> tuple[Any, ...]:
        soup = self.get_soup(url)
        meta = soup.select_one("meta[property='og:title']")
        title = _clean_space(str(meta["content"])) if meta and meta.get("content") else ""
        title = _SITE_SUFFIX.sub("", title) or _clean_space(
            soup.title.get_text() if soup.title else ""
        )
        return soup, title

    # -- catalog ------------------------------------------------------- #

    def _catalog(self) -> list[SearchResult]:
        if self._catalog_cache is not None:
            return self._catalog_cache
        base = self.home_url.rstrip("/")
        out: list[SearchResult] = []
        for slug, label in self._series_links():
            url = f"{base}/{slug}/"
            try:
                soup, title = self._series_info(url)
            except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.warning("Series page %s not read: %s", url, e)
                continue
            if not self._chapter_links(soup):
                continue  # no chapters on this blog (off-site only, or not a series page)
            out.append(SearchResult(title=title or label or slug, url=url, info=""))
        self._catalog_cache = out
        return out

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][:50]

    # -- novel --------------------------------------------------------- #

    def _read_novel(self, novel: Novel) -> None:
        soup, title = self._series_info(self.novel_url)
        links = self._chapter_links(soup)
        if not links:
            raise LNException(f"No chapters on this blog for {self.novel_url}")
        self.novel_title = title

        root = soup.select_one("div.entry-content") or soup.body or soup
        lines = [
            x
            for x in (_clean_space(s) for s in root.get_text("\n", strip=True).split("\n"))
            if x not in ("", ":")
        ]
        text = " ".join(lines)
        author = ""
        for prev, nxt in pairwise(lines):
            if _AUTHOR_LINE.match(prev) and len(nxt) <= 80 and not _NOT_VALUE.match(nxt):
                author = nxt.lstrip(": ")
                break
        if not author:
            m = _AUTHOR_INLINE.search(text) or _AUTHOR.search(text)
            author = m.group(1).strip() if m else ""
        if 0 < len(author) <= 80:
            self.novel_author = author
        m = _TRANSLATOR.search(text)
        if m:
            self.translators = [t.strip() for t in m.group(1).split(",") if t.strip()]
        m = _STATUS.search(text)
        if m:
            self.status = _STATUS_MAP[m.group(1).lower()]
        m = _SUMMARY.search(text)
        if m:
            summary = _clean_space(_NOISE.sub("", m.group(1)))
            if summary:
                self.novel_synopsis = summary

        slug = urlparse(self.novel_url).path.rstrip("/").split("/")[-1]
        if _ADULT_MARK in title or slug in self._r18_slugs():
            novel.is_adult = True

        for url, label in links:
            self.chapters.append(
                Chapter(
                    id=len(self.chapters) + 1,
                    url=url,
                    title=label or url.rstrip("/").rsplit("/", 1)[-1],
                    volume=1,
                )
            )
        self.volumes = [Volume(id=1)]

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        root = soup.body or soup
        # Navigation paragraphs at the top and bottom of a chapter (Previous / Chapters / Next).
        for p in list(root.find_all("p")):
            t = _clean_space(p.get_text(" ", strip=True))
            if not t:
                continue
            if _NAV.match(t) or (len(t) < 300 and _SUPPORT.search(t)):
                p.decompose()
        return self.cleaner.extract_contents(root)
