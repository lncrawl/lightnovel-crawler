# -*- coding: utf-8 -*-
import logging

from lncrawl.core import Chapter
from lncrawl.exceptions import LNException
from lncrawl.templates.madara import MadaraTemplate

logger = logging.getLogger(__name__)


class WhatsAWhizzerCrawler(MadaraTemplate):
    base_url = ["https://whatsawhizzerwebnovels.com/"]

    novel_title_selector = "h1"
    novel_author_selector = ".author-content a"
    chapter_list_selector = ".wp-manga-chapter a"

    def download_chapter(self, chapter: Chapter) -> None:
        super().download_chapter(chapter)
        if "This chapter is locked!" in (chapter.body or ""):
            raise LNException("This chapter needs a paid membership")
