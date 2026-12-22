import logging
import re
from typing import Iterable, List

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_SITE = "https://www.nobadnovel.com"
_SLUG = re.compile(r"/series/([^/?#]+)$")
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}


class NoBadNovelCrawler(Crawler):
    base_url = [
        "https://www.nobadnovel.com/",
        "https://nobadnovel.com/",
    ]
    language = "en"
    request_rate_limit = 1

    def search(self, query: str) -> Iterable[SearchResult]:
        """No usable site search (?q= is ignored); returns nothing."""
        return []

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        h1 = soup.select_one("h1")
        novel.title = h1.get_text(strip=True) if h1 else ""
        author = soup.select_one('a[href*="/series?author="]')
        if author:
            novel.author = author.get_text(" ", strip=True)
        cover = soup.select_one('img[src*="cdn.nobadnovel.com"]')
        if cover:
            novel.cover_url = image_url(self, cover)
        intro = soup.select_one("#intro .content")
        if intro:
            novel.synopsis = self.cleaner.extract_contents(intro)
        next_div = h1.tag.find_next("div") if h1 and h1.tag is not None else None
        badge = PageSoup(next_div)
        if badge:
            novel.status = _STATUS.get(
                badge.get_text(strip=True).lower(), NovelStatus.unknown.value
            )

        locked = 0
        for vol_index, block in enumerate(soup.select("#chapter-list #table > div"), 1):
            heading = block.find("h4")
            vol_title = heading.get_text(" ", strip=True) if heading else ""
            free: List[List[str]] = []
            for li in block.select("li"):
                if li.select_one("svg, [class~=lock], [class*=locked]"):
                    locked += 1
                    continue
                a = li.select_one("a[href]")
                if not a:
                    continue
                free.append(
                    [
                        self.absolute_url(str(a.get("href") or "")),
                        a.get_text(" ", strip=True),
                    ]
                )
            if not free:
                continue
            volume = novel.add_volume(id=vol_index, title=vol_title)
            for url, title_text in free:
                novel.add_chapter(
                    url=url,
                    title=title_text,
                    volume=volume.id,
                )
        if locked:
            logger.info("%s: skipped %d locked chapter(s)", novel.url, locked)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        paras = soup.select("p.para")
        chapter.body = "".join(str(p) for p in paras)

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
