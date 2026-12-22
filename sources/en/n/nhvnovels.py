"""NHV Novels (nhvnovels.com) - Blogus theme (WordPress), Chinese web novels, English TL.

Catalog: /novels/ (all novels on one page). Novel page lists every chapter as
``.chapter-item[data-type=free|premium]``. Bodies: ``wp/v2/chapter?slug=``.
Paywall is per novel: premium chapters are skipped and counted; most novels are free.
"""

import logging
import re
from typing import Dict, Iterable, List, Optional
from urllib.parse import quote_plus, urljoin

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)
_LOCKED_RE = re.compile(r"Premium Content|Login to access this content", re.IGNORECASE)


def _status(text: str) -> str:
    t = (text or "").lower()
    if "complete" in t:
        return "Completed"
    if "ongoing" in t:
        return "Ongoing"
    if "hiatus" in t:
        return "Hiatus"
    return "Unknown"


class NHVNovelsCrawler(SoupTemplate):
    base_url = ["https://nhvnovels.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    novel_title_selector = "h1.novel-title"
    novel_cover_selector = ".novel-image img"
    novel_synopsis_selector = ".novel-description"
    novel_translators_selector = "a.badge-author"

    chapter_title_selector = ".chapter-title"
    chapter_body_selector = ".chapter-content"

    def _novel_cards(self, soup: PageSoup) -> List[SearchResult]:
        out: List[SearchResult] = []
        base = self.scraper.origin
        for a in soup.select('a[href*="/novels/"]'):
            url = urljoin(base, str(a.get("href") or ""))
            if not re.fullmatch(re.escape(base.rstrip("/") + "/") + r"novels/[^/?#]+/", url):
                continue
            img = a.find("img", alt=True)
            title = str(img.get("alt") or "").strip() if img else a.get_text(" ", strip=True)
            if not title:
                node = a
                for _ in range(3):
                    node = node.parent
                    if not node:
                        break
                    if len({x.get("href") for x in node.select('a[href*="/novels/"]')}) > 1:
                        break
                    heading = node.select_one("h1, h2, h3, h4, .title")
                    if heading and heading.get_text(strip=True):
                        title = heading.get_text(" ", strip=True)
                        break
            out.append(SearchResult(title=title or url, url=url))
        return out

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}?s={quote_plus(query)}&post_type=novel")
        seen: Dict[str, SearchResult] = {}
        for result in self._novel_cards(soup):
            seen.setdefault(result.url, result)
        return list(seen.values())[:50]

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        desc = soup.select_one(self.novel_synopsis_selector)
        if desc:
            novel.synopsis = "\n".join(
                p.get_text(" ", strip=True) for p in desc.select("p") or [desc]
            )

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(".novel-details .badges > span.badge")
        novel.status = _status(tag.text if tag else "")

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        import json

        btn = soup.select_one("button[data-novel-tags]")
        if btn and btn.get("data-novel-tags"):
            try:
                novel.tags = [
                    str(t).strip()
                    for t in json.loads(str(btn.get("data-novel-tags")))
                    if str(t).strip()
                ]
            except ValueError:
                novel.tags = []

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        volume = novel.add_volume(id=1, title="Volume 1")
        self.parse_chapter_list(soup, novel, volume)

    def select_chapter_tags(
        self,
        tag: PageSoup,
        novel: Novel,
        volume: Optional[Volume] = None,
    ) -> Iterable[PageSoup]:
        locked = 0
        for item in reversed(tag.select(".chapters-container .chapter-item")):
            if item.get("data-type") != "free":
                locked += 1
                continue
            yield item
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)

    def parse_chapter_url(self, soup: PageSoup, chapter: Chapter) -> None:
        url = str(soup.get("data-url") or "")
        link = soup.select_one("a.chapter-title-link")
        url = url or (str(link.get("href")) if link else "")
        chapter.url = self.absolute_url(url)

    def parse_chapter_title(self, soup: PageSoup, chapter: Chapter) -> None:
        title = soup.select_one(self.chapter_title_selector)
        chapter.title = title.text if title else ""

    def download_chapter(self, chapter: Chapter) -> None:
        slug = chapter.url.rstrip("/").split("/")[-1]
        data = self.scraper.get_json(
            f"{self.scraper.origin}wp-json/wp/v2/chapter?slug={quote_plus(slug)}&_fields=content"
        )
        if not data:
            raise LNException(f"Chapter not found: {chapter.url}")
        html = data[0]["content"]["rendered"]
        if len(html) < 600 and _LOCKED_RE.search(html):
            raise LNException(f"Locked chapter: {chapter.url}")
        chapter.body = self.cleaner.extract_contents(self.scraper.make_soup(html).body)
