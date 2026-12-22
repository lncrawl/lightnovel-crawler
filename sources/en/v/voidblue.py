"""VOID BLUE (voidblue.com) — English translations by the Void Blue and Voyager groups.

Fictioneer theme. The novel list is the home page (``/page/N/``); only the
story cards (``li#story-card-<id>``) are read, not the "latest chapters" links
on the same page. The author line on a story is the translation group, so it
is recorded as translator when the blurb names no author. Locked (Patreon)
and scheduled chapters are skipped by the template. A lock emoji in a chapter
title is only a badge, so it is removed.
"""

import re

from lncrawl.core import Novel, PageSoup
from lncrawl.templates.fictioneer import FictioneerTemplate

_AUTHOR_LINE = re.compile(r"^\s*(?:Original\s+)?Author\s*[:：]", re.IGNORECASE | re.MULTILINE)
_LOCK_BADGE = re.compile(r"\s*🔒\s*")


class VoidBlueCrawler(FictioneerTemplate):
    base_url = ["https://voidblue.com/"]
    language = "en"
    # /page/N/ repeats the same 10 cards: the story list comes from the REST catalog
    rest_story_catalog = True

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_summary(soup, novel)
        summary = self.summary_html or ""
        text = self.scraper.make_soup(summary).get_text("\n", strip=True) if summary else ""
        if novel.author and not _AUTHOR_LINE.search(text):
            novel.translators = [t.strip() for t in novel.author.split(",") if t.strip()]
            novel.author = ""

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        for chapter in novel.chapters:
            chapter.title = _LOCK_BADGE.sub(" ", chapter.title or "").strip()
