"""Crumblyn (crumblyn.com) - Fictioneer theme.

Catalog is ``/all-novels/`` (not ``/stories/``). Chapter rows marked
``_premium`` are skipped by the base template and counted in the log.
Leading dashes left in chapter titles (e.g. "– Prologue") are removed.
"""

import re

from lncrawl.core import Novel, PageSoup
from lncrawl.templates.fictioneer import FictioneerTemplate

_LEAD_DASH = re.compile(r"^\s*[–—-]+\s*")


class CrumblynCrawler(FictioneerTemplate):
    base_url = ["https://crumblyn.com/"]
    language = "en"
    has_mtl = False

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        for ch in novel.chapters:
            ch.title = _LEAD_DASH.sub("", ch.title or "").strip() or f"Chapter {ch.id}"
