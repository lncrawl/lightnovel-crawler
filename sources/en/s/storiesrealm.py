"""storiesrealm.com (Stories Realm) — Madara translation-group site."""

import re
from typing import Iterable, List
from urllib.parse import urlencode

from lncrawl.core import Novel, PageSoup
from lncrawl.templates.madara import MadaraTLTemplate

_TYPE_LABEL = re.compile(
    r"^((free to read|web ?novels?|light novels?|novels?)(\s+(cn|kr|jp|en))?|cn|kr|jp|en)$",
    re.IGNORECASE,
)
_CARD = ".manga__content_item, .page-item-detail"


class StoriesRealmCrawler(MadaraTLTemplate):
    base_url = ["https://storiesrealm.com/"]
    language = "en"

    @staticmethod
    def _keep(values: Iterable[str]) -> List[str]:
        return [t for t in values if not _TYPE_LABEL.match(t)]

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_tags(soup, novel)
        novel.tags = self._keep(novel.tags)

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_genres(soup, novel)
        novel.genres = self._keep(novel.genres)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(
            ".description-summary .summary__content, .description-summary, .manga-excerpt"
        )
        if not tag:
            novel.synopsis = ""
            return
        for bad in tag.select(".c-content-readmore, .content-readmore, script, style"):
            bad.decompose()
        lines = [
            re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip() for p in tag.find_all("p")
        ]
        if not any(lines):
            lines = [line.strip() for line in tag.get_text("\n").split("\n")]
        novel.synopsis = "\n".join(line for line in lines if line)

    def select_search_item_list(self, query: str) -> Iterable[PageSoup]:
        params = {
            "s": query,
            "post_type": "wp-manga",
            "op": "",
            "author": "",
            "artist": "",
            "release": "",
            "adult": "",
        }
        soup = self.scraper.get_soup(f"{self.scraper.origin}?{urlencode(params)}")
        return soup.select(_CARD)
