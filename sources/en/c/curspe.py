"""Curspe (curspe.com) - WordPress, JormunTL theme, CPT ``webnovel`` and ``chapter``.

- Search: ``/novels/?s=<query>`` (article cards).
- Novel page ``/novels/<slug>/``: ``h1.wn-title``, ``p.wn-alt-title``, ``.wn-synopsis``,
  ``.wn-meta-row`` (Author, Origin, Status), ``a.wn-genre``, cover in ``.wn-cover img``.
- Chapter list ``#wn-chapter-list a.wn-chapter-item``: ``data-locked="1"`` rows are
  paywalled and skipped (counted in the log).
- Body: ``div.chapter-content`` of the chapter page.
"""

from html import unescape
import logging
import re
from typing import Iterable, List, Optional

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_NOVEL_RE = re.compile(r"https://curspe\.com/novels/[^/\"]+/")


class CurspeCrawler(SoupTemplate):
    base_url = ["https://curspe.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    novel_title_selector = "h1.wn-title"
    novel_cover_selector = ".wn-cover img"
    novel_synopsis_selector = ".wn-synopsis"
    chapter_list_selector = "#wn-chapter-list a.wn-chapter-item"
    chapter_title_selector = "h4.wn-chapter-title"
    chapter_body_selector = "div.chapter-content"

    def initialize(self) -> None:
        self.cleaner.bad_css.update(
            {'[class*="ai-viewport"]', '[class*="ai-insert"]', 'a[href*="/jbm/"]'}
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}novels/?s={query}")
        seen = set()
        results: List[SearchResult] = []
        for a in soup.select("article h3 a[href]"):
            url = str(a.get("href") or "")
            if not _NOVEL_RE.fullmatch(url) or url in seen:
                continue
            seen.add(url)
            results.append(SearchResult(title=unescape(a.text), url=url))
        return results[:50]

    def _meta(self, soup: PageSoup, label: str) -> str:
        for row in soup.select(".wn-meta-row"):
            lab = row.select_one(".wn-meta-label")
            if lab and lab.text == label:
                val = row.select_one(".wn-meta-value")
                return val.text if val else ""
        return ""

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = soup.select_one("h1.wn-title")
        if not title:
            raise LNException(f"No novel title on {novel.url}")
        novel.title = title.text

    def parse_alternative_titles(self, soup: PageSoup, novel: Novel) -> None:
        alt = soup.select_one(".wn-alt-title")
        novel.alternative_titles = [alt.text] if alt else []

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        novel.author = self._meta(soup, "Author")

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        novel.tags = [a.text for a in soup.select("a.wn-genre") if a.text]

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        pill = soup.select_one(".wn-status-pill")
        novel.status = pill.text if pill else None

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        syn = soup.select_one(".wn-synopsis")
        if not syn:
            novel.synopsis = ""
            return
        for hidden in syn.select('a[href*="/jbm/"]'):
            hidden.decompose()
        novel.synopsis = syn.get_text(separator="\n", strip=True)

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        img = soup.select_one(".wn-cover img")
        novel.cover_url = image_url(self, img) if img else ""

    def select_chapter_tags(
        self, tag: PageSoup, novel: Novel, volume: Optional[Volume] = None
    ) -> Iterable[PageSoup]:
        locked = 0
        seen = set()
        selected: List[PageSoup] = []
        for item in tag.select(self.chapter_list_selector):
            url = str(item.get("href") or "")
            if item.get("data-locked") == "1":
                locked += 1
                continue
            if not url or url in seen:
                continue
            seen.add(url)
            selected.append(item)
        if not selected and not locked:
            raise LNException(f"No chapter list on {novel.url}")
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)
        return selected

    def parse_chapter_title(self, soup: PageSoup, chapter: Chapter) -> None:
        h = soup.select_one("h4.wn-chapter-title")
        chapter.title = (h.text if h else str(soup.get("data-title") or "")) or (
            f"Chapter {chapter.id}"
        )

    def parse_chapter_url(self, soup: PageSoup, chapter: Chapter) -> None:
        chapter.url = self.absolute_url(str(soup.get("href") or ""))

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            raise LNException(f"No chapter body at {chapter.url}")
        text = self.cleaner.extract_contents(soup)

        # Drop the leading paragraph that repeats the chapter title.
        def key(value: str) -> Optional[str]:
            match = re.match(r"\s*(chapter\s+\d+|prologue|epilogue)", value, re.IGNORECASE)
            return match.group(0) if match else None

        match = re.match(r"<p>(.*?)</p>", text)
        first_key = key(match.group(1)) if match else None
        if (
            match
            and len(match.group(1)) < 150
            and first_key
            and first_key.lower() == (key(chapter.title) or "").lower()
        ):
            text = text[match.end() :]
        chapter.body = text
