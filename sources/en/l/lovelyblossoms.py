"""lovelyblossoms.com — Madara translation-group site."""

import re
from typing import Iterable

from lncrawl.core import Novel, PageSoup, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.madara import MadaraTLTemplate

_TYPE_LABEL = re.compile(
    r"^(free to read|web ?novels?|light novels?|novels?)(\s+(cn|kr|jp|en))?$",
    re.IGNORECASE,
)
_PROMO_TEXT = r"(?i:\bko-?fi\b|support (?:me|us) on (?:patreon|ko-?fi)|buy me a coffee)"


def _title_link(card: PageSoup) -> PageSoup:
    for a in card.select(".post-title a[href]"):
        href = a.get("href")
        if href.startswith(("http://", "https://")):
            return a
    return PageSoup()


class LovelyBlossomsCrawler(MadaraTLTemplate):
    base_url = ["https://lovelyblossoms.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update(["a[href*='ko-fi.com']"])
        self.cleaner.bad_tag_text_pairs.update({"p": _PROMO_TEXT})

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_tags(soup, novel)
        novel.tags = [t for t in novel.tags if not _TYPE_LABEL.match(t)]

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(
            ".description-summary .summary__content, .description-summary, "
            ".summary__content, .manga-excerpt"
        )
        if not tag:
            novel.synopsis = ""
            return
        for bad in tag.select(".c-content-readmore, .content-readmore, script, style"):
            bad.decompose()
        novel.synopsis = self.cleaner.extract_contents(tag)

    def select_search_item_list(self, query: str) -> Iterable[PageSoup]:
        for tag in super().select_search_item_list(str(query)):
            if _title_link(tag):
                yield tag

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        a = _title_link(soup)
        if not a:
            raise LNException("search result link")
        parts = []
        latest = soup.select_one(".latest-chap .chapter a")
        if latest:
            parts.append(latest.get_text(" ", strip=True))
        votes = soup.select_one(".rating .total_votes")
        if votes:
            parts.append(f"Rating: {votes.get_text(' ', strip=True)}")
        return SearchResult(
            title=a.get_text(" ", strip=True),
            url=self.absolute_url(a.get("href")),
            info=" | ".join(parts),
            cover=self.image_url(soup.select_one(".tab-thumb img")),
        )
