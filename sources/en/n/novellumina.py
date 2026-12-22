"""novellumina.com (Novellumina) — Madara translation-group site."""

import logging
import re
from typing import Iterable, Optional, Set

from lncrawl.core import Novel, PageSoup, SearchResult
from lncrawl.templates.madara import MadaraTLTemplate

logger = logging.getLogger(__name__)

_COMIC_GENRES = ("manga", "manhwa", "manhua", "comic", "webtoon")
_COMIC_LABEL = re.compile(r"^(manga|manhwa|manhua|comics?|webtoons?)$", re.IGNORECASE)
_RATING = re.compile(r"^(r-?1[89]|r-?18\+?|18\+|adult|mature|smut)$", re.IGNORECASE)
_PLACEHOLDER_RE = re.compile(r"dflazy|^data:|placeholder|no-?image", re.IGNORECASE)
_SYNOPSIS_LABEL = re.compile(r"^(synopsis|summary|description)\s*:?$", re.IGNORECASE)


class NovelluminaCrawler(MadaraTLTemplate):
    base_url = ["https://novellumina.com/"]
    language = "en"

    _max_genre_pages = 20
    _excluded: Optional[Set[str]] = None

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(
            ".description-summary .summary__content, .description-summary, "
            ".manga-summary, .manga-excerpt"
        )
        if not tag:
            novel.synopsis = ""
            return
        for bad in tag.select(".c-content-readmore, .content-readmore, script, style"):
            bad.decompose()
        for p in tag.find_all("p"):
            text = p.get_text(" ", strip=True)
            if not text or _SYNOPSIS_LABEL.match(text):
                p.decompose()
        novel.synopsis = self.cleaner.extract_contents(tag)

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        if any(_RATING.match(t) for t in (*novel.genres, *novel.tags)):
            novel.is_adult = True
        types = self._field_values(self._content_items(soup), "type")
        if types:
            novel.edition = types[0]
        novel.genres = [
            t for t in novel.genres if not _COMIC_LABEL.match(t) and not _RATING.match(t)
        ]
        novel.tags = [t for t in novel.tags if not _COMIC_LABEL.match(t) and not _RATING.match(t)]

    def _non_novel_urls(self) -> Set[str]:
        if self._excluded is None:
            excluded: Set[str] = set()
            for slug in _COMIC_GENRES:
                seen: Set[str] = set()
                for page in range(1, self._max_genre_pages + 1):
                    path = (
                        f"series-genre/{slug}/"
                        if page == 1
                        else f"series-genre/{slug}/page/{page}/"
                    )
                    try:
                        soup = self.scraper.get_soup(f"{self.scraper.origin}{path}")
                    except Exception as e:
                        logger.debug("Comic genre %s page %d failed: %s", slug, page, e)
                        break
                    cards = self._parse_cards(soup)
                    new_cards = [c for c in cards if c.url not in seen]
                    if not new_cards:
                        break
                    for c in new_cards:
                        seen.add(c.url)
                    excluded.update(c.url.rstrip("/") for c in new_cards)
            self._excluded = excluded
        return self._excluded

    def select_search_item_list(self, query: str) -> Iterable[PageSoup]:
        excluded = self._non_novel_urls()
        for tag in super().select_search_item_list(query):
            a = tag.select_one(".post-title h3 a, .post-title a")
            if (
                not a
                or not a.get("href")
                or self.absolute_url(a.get("href")).rstrip("/") not in excluded
            ):
                yield tag

    def _parse_cards(self, soup: PageSoup):
        out = []
        for card in soup.select(".page-item-detail"):
            a = card.select_one(".post-title h3 a, .post-title h2 a, .post-title a")
            if not a or not a.get("href"):
                continue
            title = a.get_text(" ", strip=True) or str(a.get("title") or "").strip()
            if not title:
                continue
            cover = self.image_url(card.select_one("img"))
            if cover and _PLACEHOLDER_RE.search(cover):
                cover = ""
            out.append(
                SearchResult(
                    title=title,
                    url=self.absolute_url(a.get("href")),
                    cover=cover,
                )
            )
        return out
