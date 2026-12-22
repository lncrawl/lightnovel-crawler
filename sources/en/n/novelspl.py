"""novels.pl — novel and audiobook site (Polish interface, English-language web novels).

No JSON API: everything is server-rendered HTML.
- search:   /?search=<query>
- novel:    /novel/<slug>, chapter table paginated with ?p=N (50 rows per page)
- chapter:  /novel/<slug>/<id>/<chapter-slug>.html, body in article.chapter-prose
"""

import logging
import re
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_SITE = "https://www.novels.pl/"
_NOVEL_HREF = re.compile(r"/novel/[^/?#]+$")
_BOILERPLATE_PREFIX = "This chapter is updated by"


def _labelled_block(soup: PageSoup, label: str) -> Optional[PageSoup]:
    """Return the container holding a '<h4><strong>Label:</strong></h4>' row."""
    strong = soup.find("strong", string=re.compile(r"^\s*" + re.escape(label) + r":"))
    if not strong:
        return None
    h4 = strong.closest("h4")
    return h4.parent if h4 and h4.parent else None


def _dedupe(values: List[str]) -> List[str]:
    out: List[str] = []
    for value in values:
        value = value.strip()
        if value and value not in out:
            out.append(value)
    return out


def _html_to_text(markup: str) -> str:
    """Plain text from an HTML fragment, keeping <br> line breaks."""
    return PageSoup.create(markup, parser="html.parser").get_text("\n", strip=True)


def _info_scope(soup: PageSoup) -> PageSoup:
    """The novel info panel, or the whole page if the panel is missing."""
    panel = soup.select_one("div.panel-body")
    return panel if panel else soup


class NovelsPlCrawler(SoupTemplate):
    base_url = [
        "https://novels.pl/",
        "https://www.novels.pl/",
    ]
    language = "en"  # Polish UI, but the catalogue and chapter text are English
    has_mtl = False
    can_search = True

    chapter_body_selector = "article.chapter-prose"

    def initialize(self) -> None:
        self.scraper.origin = "https://www.novels.pl/"

    # -- search -------------------------------------------------------- #

    def _novel_links(self, soup: PageSoup, base: str) -> List[SearchResult]:
        results: List[SearchResult] = []
        seen = set()
        novel_anchors = [
            a for a in soup.find_all("a", href=True) if _NOVEL_HREF.search(a.get("href"))
        ]
        covers: Dict[str, str] = {}
        for a in novel_anchors:
            img = a.select_one("img")
            if img and img.get("src"):
                covers.setdefault(
                    self.absolute_url(a.get("href"), page_url=base).split("?")[0],
                    self.absolute_url(img.get("src"), page_url=base),
                )
        for a in novel_anchors:
            title = a.get_text(" ", strip=True)
            if not title:
                continue  # image links carry no text
            url = self.absolute_url(a.get("href"), page_url=base).split("?")[0]
            if url in seen:
                continue
            seen.add(url)
            results.append(SearchResult(title=title, url=url, cover=covers.get(url)))
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{_SITE}?search={quote_plus(query)}")
        return self._novel_links(soup, _SITE)

    # -- novel info ---------------------------------------------------- #

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        og_title = soup.find("meta", attrs={"property": "og:title"})
        title = ""
        if og_title and og_title.get("content"):
            title = og_title.get("content").split(" | ")[0].strip()
        if not title:
            h4 = soup.select_one("h4.panel-title")
            title = h4.get_text(" ", strip=True) if h4 else ""
        if not title:
            raise LNException("Failed to parse novel title")
        novel.title = title

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        og_image = soup.find("meta", attrs={"property": "og:image"})
        if og_image and og_image.get("content"):
            novel.cover_url = self.absolute_url(og_image.get("content"), page_url=novel.url)
            return
        img = soup.select_one("img.lazy-image")
        if img and img.get("src"):
            novel.cover_url = self.absolute_url(img.get("src"), page_url=novel.url)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        # Description: keep the line breaks the site puts between its <br> lines.
        og_desc = soup.find("meta", attrs={"property": "og:description"})
        synopsis = ""
        block = _labelled_block(soup, "Description")
        if block:
            paragraphs = [p.get_text("\n", strip=True) for p in block.select("p")]
            synopsis = "\n\n".join(p for p in paragraphs if p)
        if not synopsis and og_desc:
            synopsis = _html_to_text(og_desc.get("content") or "")
        novel.synopsis = synopsis

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        # Authors: the labelled row; fall back to any author link in the info panel.
        scope = _labelled_block(soup, "Author") or _info_scope(soup)
        authors = [a.get_text(" ", strip=True) for a in scope.select("a[href*='/author/']")]
        novel.author = ", ".join(_dedupe(authors))

    def parse_alternative_titles(self, soup: PageSoup, novel: Novel) -> None:
        # "Associated Names" shows "N/A" when there are none; the link is a placeholder.
        block = _labelled_block(soup, "Associated Names")
        if not block:
            return
        alt = [a.get_text(" ", strip=True) for a in block.select("a[href]")]
        novel.alternative_titles = [
            t for t in _dedupe(alt) if t != novel.title and t.upper() != "N/A"
        ]

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        # Genre and Tags rows share one container; fall back to the info panel.
        block = _labelled_block(soup, "Genre") or _info_scope(soup)
        genres = [a.get_text(" ", strip=True) for a in block.select("a[href*='/gen/']")]
        tags = [a.get_text(" ", strip=True) for a in block.select("a[href*='/tags/']")]
        novel.tags = _dedupe(genres + tags)

    # -- chapter list -------------------------------------------------- #

    def _max_page(self, soup: PageSoup) -> int:
        nums: List[int] = []
        for a in soup.find_all("a", href=True):
            match = re.search(r"[?&]p=(\d+)", a.get("href"))
            if match:
                nums.append(int(match.group(1)))
        return max(nums, default=1)

    def _chapter_rows(self, soup: PageSoup, base: str) -> List[Tuple[Optional[int], str, str]]:
        rows: List[Tuple[Optional[int], str, str]] = []
        for tr in soup.select("table.listing tr[id^='c_']"):
            a = tr.select_one("a[href]")
            if not a:
                continue
            match = re.search(r"c_(\d+)", tr.get("id") or "")
            num = int(match.group(1)) if match else None
            title = a.get_text(" ", strip=True)
            url = self.absolute_url(a.get("href"), page_url=base).split("?")[0]
            rows.append((num, title, url))
        return rows

    def parse_chapter_list(
        self, tag: PageSoup, novel: Novel, volume: Optional[Volume] = None
    ) -> None:
        base = novel.url.split("?")[0]
        rows = self._chapter_rows(tag, base)
        for page in range(2, self._max_page(tag) + 1):
            page_soup = self.scraper.get_soup(f"{base}?p={page}")
            page_rows = self._chapter_rows(page_soup, base)
            if not page_rows:
                break
            rows.extend(page_rows)

        # The table is newest-first; sort oldest-first and drop duplicate URLs.
        unique: Dict[str, Tuple[Optional[int], str]] = {}
        for num, title, url in rows:
            unique.setdefault(url, (num, title))
        ordered = sorted(
            ((num, title, url) for url, (num, title) in unique.items()),
            key=lambda row: (row[0] is None, row[0] or 0),
        )
        for _, title, url in ordered:
            index = len(novel.chapters) + 1
            novel.chapters.append(Chapter(id=index, title=title or f"Chapter {index}", url=url))
        logger.info("Found %d chapters", len(novel.chapters))

    # -- chapter body -------------------------------------------------- #

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            raise LNException("Chapter body container not found")
        # The <h4> repeats the chapter title; the first <p> is a site notice.
        for tag in soup.select("h4"):
            tag.decompose()
        for p in soup.select("p"):
            if p.get_text(" ", strip=True).startswith(_BOILERPLATE_PREFIX):
                p.decompose()
        super().parse_chapter_body(soup, chapter)
