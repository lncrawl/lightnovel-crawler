"""eternalune.com (Eternalune Translations) — Madara translation-group site."""

from typing import Iterable

from lncrawl.core import Novel, PageSoup
from lncrawl.templates.madara import MadaraTLTemplate

_STATUS_WORDS = {
    "completed",
    "complete",
    "ongoing",
    "on going",
    "hiatus",
    "on hold",
    "dropped",
    "cancelled",
    "canceled",
    "end",
    "ended",
    "finished",
}


class EternaluneCrawler(MadaraTLTemplate):
    base_url = ["https://eternalune.com/"]
    language = "en"

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_genres(soup, novel)
        novel.genres = [
            g for g in novel.genres if g.strip().strip("[]").strip().lower() not in _STATUS_WORDS
        ]

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        badge = soup.select_one(".manga-title-badges")
        if badge and any(
            c.startswith(("r18", "r19")) or c == "adult" for c in badge.get("class", "").split()
        ):
            novel.is_adult = True

    def select_search_item_list(self, query: str) -> Iterable[PageSoup]:
        for tag in super().select_search_item_list(query):
            a = tag.select_one(".post-title h3 a, .post-title a")
            if a and a.get("href") and "/novel/" in a.get("href"):
                yield tag
