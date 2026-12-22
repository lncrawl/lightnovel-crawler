"""Broken Mondays (brokenmondays.com) — original English web fiction.

Stock Fictioneer site: stories at ``/story/<slug>/``, listing at ``/stories/``,
one chapter group per story. The WordPress account that posts the stories is
``admin``, which is not a real author, so the author field is left empty.
Label-only blurb paragraphs such as "Author’s Note:" are dropped from the
synopsis. Search cards are labelled "Novel" (the template only accepts
"Story"), so this source accepts both labels.
"""

import re

from lncrawl.core import Novel, PageSoup
from lncrawl.templates.fictioneer import FictioneerTemplate

# WordPress accounts that are not authors
_WP_ACCOUNTS = {"admin"}
# a blurb paragraph that is only a short label, e.g. "Author’s Note:"
_LABEL_ONLY = re.compile(r"[^.!?]{1,40}:")


class BrokenMondaysCrawler(FictioneerTemplate):
    base_url = ["https://brokenmondays.com/"]
    language = "en"

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        if (novel.author or "").strip().lower() in _WP_ACCOUNTS:
            novel.author = ""

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_summary(soup, novel)
        if novel.synopsis:
            text_soup = self.scraper.make_soup(novel.synopsis)
            root = text_soup.body or text_soup
            for p in list(root.find_all("p")):
                text = p.get_text(" ", strip=True)
                if text and _LABEL_ONLY.fullmatch(text):
                    p.decompose()
            novel.synopsis = self.cleaner.extract_contents(root)
