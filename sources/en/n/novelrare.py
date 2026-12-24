# -*- coding: utf-8 -*-
import logging
import re

from lncrawl.core import Novel, PageSoup, SoupTemplate
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)


class NovelrareCrawler(SoupTemplate):
    base_url = ["https://novelrare.com/"]

    novel_title_selector = "h1.ne-novel-title"
    novel_cover_selector = ".ne-novel-cover img"
    novel_author_selector = '.ne-novel-details a[href*="/author/"]'
    novel_tags_selector = '.ne-tax a[href*="/genre/"]'
    chapter_body_selector = ".ne-reader-chapter-text"

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        # The list is loaded fifty rows at a time while the reader scrolls, but every row is titled
        # and addressed by its number alone, so the newest one is enough to name them all.
        numbers = [
            int(number)
            for a in soup.select('.ne-actions a[href*="/chapter-"]')
            for number in re.findall(r"/chapter-(\d+)/?$", str(a["href"]))
        ]
        if not numbers:
            raise LNException("No chapters found")
        novel_url = novel.url.split("?")[0].rstrip("/")
        for number in range(1, max(numbers) + 1):
            novel.add_chapter(title=f"Chapter {number}", url=f"{novel_url}/chapter-{number}/")
