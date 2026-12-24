# -*- coding: utf-8 -*-
import logging
from typing import Iterable, Optional

from lncrawl.core import Novel, PageSoup, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.novelfull import NovelFullTemplate

logger = logging.getLogger(__name__)


class NovelFullCrawler(NovelFullTemplate):
    base_url = [
        "https://novelfull.com/",
        "https://novelfull.net/",
    ]

    def select_chapter_tags(
        self,
        tag: PageSoup,
        novel: Novel,
        volume: Optional[Volume] = None,
    ) -> Iterable[PageSoup]:
        if tag.select_one("#list-chapter[data-list-url]"):
            return super().select_chapter_tags(tag, novel, volume)

        # novelfull.com still serves the whole list here, but its page no longer carries the
        # script the template looks for before choosing this route.
        novel_id = tag.select_one("#rating[data-novel-id]").get_attr("data-novel-id")
        if not novel_id:
            raise LNException("No novel_id found")
        options = self.scraper.get_soup(
            f"{self.scraper.origin}ajax-chapter-option?novelId={novel_id}"
        )
        return options.select("select > option[value]")

    def initialize(self) -> None:
        self.cleaner.bad_css.update(
            [
                'div[align="left"]',
                'img[src*="proxy?container=focus"]',
            ]
        )
