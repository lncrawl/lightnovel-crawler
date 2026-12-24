import logging
from typing import List

from lncrawl.core import Novel, PageSoup, SoupTemplate

logger = logging.getLogger(__name__)

# The page renders each volume as a list of its own besides this one, which holds every chapter.
ALL_CHAPTERS = '[data-kol-chapter-volume="__kol_all__"]'


class Kolnovel(SoupTemplate):
    has_mtl = False
    has_manga = False
    base_url = ["https://kolnovel.com/"]

    novel_title_selector = "h1.kol-series-dossier__title"
    novel_cover_selector = "[class*=cover] img"
    novel_tags_selector = 'a.kol-ui-link[href*="/genre/"]'
    novel_synopsis_selector = "[data-kol-synopsis-body]"
    chapter_body_selector = "#kol_content"

    def _fetch_list_page(self, novel_url: str, page: int) -> PageSoup:
        return self.scraper.get_soup(f"{novel_url}?chapter_volume=__kol_all__&chapter_page={page}")

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        novel_url = novel.url.split("?")[0]
        first = self._fetch_list_page(novel_url, 1)
        listing = first.select_one(ALL_CHAPTERS)
        last_page = int(listing.get_attr("data-kol-volume-pages") or 1) if listing else 1
        futures = [
            self.taskman.submit_task(self._fetch_list_page, novel_url, page)
            for page in range(2, last_page + 1)
        ]
        pages: List[PageSoup] = [first]
        pages += self.taskman.resolve_futures(futures, desc="TOC", unit="page", fail_fast=True)
        rows = [
            row for page in pages for row in page.select(f"{ALL_CHAPTERS} li.kol-series-chapter")
        ]
        for row in reversed(rows):
            number = row.select_one(".kol-series-chapter__numeral")
            title = row.select_one("[data-kol-chapter-title]")
            link = row.select_one("a.kol-series-chapter__link")
            novel.add_chapter(
                title=f"{number.text.strip()} {title.text.strip()}".strip(),
                url=self.absolute_url(link["href"]),
            )
