"""Sabertooth Translations (sabertoothtl.com) — English web novels.

Stock Fictioneer site: stories at ``/story/<slug>/``. The catalog is the WP
REST ``fcn_story`` collection (one request, every published story; the home
page cards miss some). If that REST call is challenged, browse reads the
home-page cards instead. Search reads the search-result cards.
The scraper handles the host's 403 "Checking your browser" challenge.

Chapter rows: 696 of 725 rows are free. The other 29 are premium (coin price
in ``span.premium-badge``, marked ``_future``, not published); they are skipped
and counted, never fetched.

The header name links to the WordPress account (``/author/<slug>/``) and the
blurb has no author line, so no real author is shown: ``novel_author`` stays
empty.
"""

import logging

from lncrawl.core import Novel, PageSoup
from lncrawl.templates.fictioneer import FictioneerTemplate

logger = logging.getLogger(__name__)


class SabertoothTLCrawler(FictioneerTemplate):
    base_url = ["https://sabertoothtl.com/"]
    language = "en"
    rest_story_catalog = True

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        novel.author = ""

    def parse_chapter_groups(self, soup: PageSoup, novel: Novel) -> None:
        premium = len(soup.select("li.chapter-group__list-item .premium-badge"))
        if premium:
            logger.info(
                "Skipped %d premium chapter(s) (not published) of %s",
                premium,
                novel.url,
            )
        super().parse_chapter_groups(soup, novel)
