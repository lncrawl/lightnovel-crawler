"""Jade Lanterns (jadelanterns.space) — English translations on Fictioneer.

Stock Fictioneer site: stories at ``/story/<slug>/``, catalogue at ``/stories/``
(paginated, 14 stories, 10 with chapters). Chapter rows are ``_publish`` on every
story page; no row carries a lock, password or premium marker, and the sampled
chapter bodies (10 of 10, first and last of six novels) are full text with no
password form. Stories with no published chapters yield no chapters.
"""

import re
from typing import List

from lncrawl.core import Chapter, PageSoup, SearchResult
from lncrawl.templates.fictioneer import FictioneerTemplate

# the translator credit opens every chapter body; the reader already sees it in the novel info
_CREDIT = re.compile(r"<p><i>Translator:[^<]*</i></p>")
# supporter thank-you that opens some chapter bodies ("Thank you, <name>, for your support on Ko-fi!")
_KOFI_THANKS = re.compile(
    r"<p>(?:(?!</p>).)*for your support on Ko-fi(?:(?!</p>).)*</p>", re.DOTALL
)


class JadeLanternsCrawler(FictioneerTemplate):
    base_url = ["https://jadelanterns.space/"]
    language = "en"

    def parse_cards(self, soup: PageSoup) -> List[SearchResult]:
        # the listing renders some stories twice on one page (large and small card);
        # the template only dedupes across pages
        seen = set()
        out: List[SearchResult] = []
        for result in super().parse_cards(soup):
            if result.url not in seen:
                seen.add(result.url)
                out.append(result)
        return out

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        super().parse_chapter_body(soup, chapter)
        html = chapter.body or ""
        html = _CREDIT.sub("", html, count=1)
        chapter.body = _KOFI_THANKS.sub("", html, count=1)
