"""AkkNovel (akknovel.com): Astro site of translated novels, same layout as nobadnovel.com.

- Catalog: /series/page/N (16 per page). No working search: ?q= returns the unfiltered list.
- Novel: /series/<slug> is server rendered; chapters in #chapters .chapter-item.
- Chapter: body in #content-box, paragraphs p.para.
- Per-novel locks were measured on 15 novels x 5 chapters: no lock marker in lists or
  bodies, all sampled bodies full. Locked rows (if any) are skipped and counted.
"""

import logging
from typing import List

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_SITE = "https://www.akknovel.com"
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}


class AkkNovelCrawler(CrawlerTemplate):
    base_url = [
        "https://www.akknovel.com/",
        "https://akknovel.com/",
    ]
    language = "en"
    can_search = False
    request_rate_limit = 1

    def search(self, query: str) -> List[SearchResult]:
        """No usable site search (?q= is ignored); returns nothing."""
        return []

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        h1 = soup.select_one("h1")
        novel.title = h1.get_text(strip=True) if h1 else ""
        author = soup.select_one('a[href*="?author="]')
        if author:
            novel.author = author.get_text(" ", strip=True)
        cover = soup.select_one('img[src*="cdn.akknovel.com"]')
        if cover:
            novel.cover_url = image_url(self, cover)
        intro = soup.select_one("#intro")
        if intro:
            novel.synopsis = self.cleaner.extract_contents(intro)
        badge = h1.next_sibling if h1 else PageSoup()
        while badge and badge.name != "div":
            badge = badge.next_sibling
        if badge:
            novel.status = _STATUS.get(
                badge.get_text(strip=True).lower(), NovelStatus.unknown.value
            )

        locked = 0
        for item in soup.select("#chapters .chapter-item"):
            if item.select_one("svg, [class~=lock], [class*=locked]"):
                locked += 1
                continue
            a = item.select_one("a[href]")
            if not a:
                continue
            novel.add_chapter(
                id=len(novel.chapters) + 1,
                url=self.absolute_url(a["href"]),
                title=a.get_text(" ", strip=True),
            )
        if locked:
            logger.info("%s: skipped %d locked chapter(s)", novel.url, locked)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        box = soup.select_one("#content-box")
        paras = box.select("p.para") if box else []
        chapter.body = "".join(str(p) for p in paras)
