# -*- coding: utf-8 -*-
import logging
import re
from typing import List

from lncrawl.core import Novel, PageSoup, SoupTemplate

logger = logging.getLogger(__name__)


class WuxiaWorldSiteCrawler(SoupTemplate):
    base_url = ["https://wuxiaworld.site/"]

    novel_title_selector = "h1"
    novel_cover_selector = 'meta[property="og:image"]'
    novel_author_selector = 'a[href*="/novels-list?author="]'
    novel_tags_selector = 'a[href*="/novels-list?genre="]'
    novel_synopsis_selector = 'meta[property="og:description"]'
    chapter_body_selector = ".content-rendered"

    def _fetch_list_page(self, novel_url: str, page: int) -> PageSoup:
        return self.scraper.get_soup(f"{novel_url}/chapters?page={page}")

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        novel_url = novel.url.split("?")[0].rstrip("/")
        first = self._fetch_list_page(novel_url, 1)
        last_page = max(
            [1]
            + [
                int(page)
                for a in first.select('a[href*="page="]')
                for page in re.findall(r"page=(\d+)", str(a["href"]))
            ]
        )
        futures = [
            self.taskman.submit_task(self._fetch_list_page, novel_url, page)
            for page in range(2, last_page + 1)
        ]
        pages: List[PageSoup] = [first]
        pages += self.taskman.resolve_futures(futures, desc="TOC", unit="page", fail_fast=True)
        for page_soup in pages:
            for a in page_soup.select('a[href*="/chapter-"]'):
                # The row also prints the chapter's number and date.
                title = a.select_one("span.font-medium")
                novel.add_chapter(
                    title=(title or a).text.strip(),
                    url=self.absolute_url(a["href"]),
                )
