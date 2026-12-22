"""system707.com (System 707) — Madara translation-group site."""

import re
from typing import List

from lncrawl.core import Novel, PageSoup
from lncrawl.templates.madara import MadaraTLTemplate

_TYPE_LABEL = re.compile(
    r"^((web ?novels?|light novels?|novels?)(\s+(cn|kr|jp|en))?|cn|kr|jp|en)$",
    re.IGNORECASE,
)
_PROMO_TEXT = r"(?i:ko-?fi|system notification|support us on|review (?:it |this )?(?:on|at) nu\b)"
_PLACEHOLDER_RE = re.compile(r"dflazy|/lazy(-\d+x\d+)?\.(png|jpe?g|webp)|^data:", re.IGNORECASE)


class System707Crawler(MadaraTLTemplate):
    base_url = ["https://system707.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update([".chapter-warning"])
        self.cleaner.bad_tag_text_pairs.update({"p": _PROMO_TEXT})

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        candidates: List[str] = []
        tag = soup.select_one(".summary_image img")
        if tag:
            candidates.append(self.image_url(tag))
        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content"):
            candidates.append(self.absolute_url(og.get("content")))
        for url in candidates:
            if url and not _PLACEHOLDER_RE.search(url):
                novel.cover_url = url
                return
        novel.cover_url = ""

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_tags(soup, novel)
        novel.tags = [t for t in novel.tags if not _TYPE_LABEL.match(t)]
