"""Noodle Brain Squad (noodlebrainsquad.org) - Korean->English fan translations.

WordPress + a Themesia-style novel theme, fully server-rendered (the Cloudflare
in front issues no JS challenge). A series lives at ``/series/<slug>/`` with all
metadata and the complete chapter list (``div.eplister``) inline; chapter bodies
sit in ``.entry-content``. The ``Author:`` field lists the named human
translators of the group.
"""

import logging
import re
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_STATUSES = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "finished": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "dropped": NovelStatus.hiatus.value,
    "cancelled": NovelStatus.hiatus.value,
}

_EDITIONS = {
    "web novel": "Web Novel",
    "webnovel": "Web Novel",
    "wn": "Web Novel",
    "light novel": "Light Novel",
    "ln": "Light Novel",
    "lightnovel": "Light Novel",
    "raw": "Raw",
    "raw novel": "Raw",
}

# Sponsor thanks and Patreon / rating appeals added by the site, not part of the text.
_PROMO_RE = re.compile(
    r"generously sponsored by|big thanks to our sponsor|swing by our"
    r"|rate and leave a review|rating and reviewing",
    re.IGNORECASE,
)


def _is_promo(text: str) -> bool:
    return len(text) < 300 and bool(_PROMO_RE.search(text))


class NoodleBrainSquadCrawler(SoupTemplate):
    base_url = ["https://noodlebrainsquad.org/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    search_item_list_selector = "article.maindet a.tip[href]"

    novel_title_selector = "h1.entry-title"
    novel_cover_selector = 'meta[property="og:image"]'
    novel_genres_selector = ".genxed a"
    novel_tags_selector = ".bottom.tags a"

    chapter_list_selector = "div.eplister.eplisterfull ul li a[href]"
    chapter_list_reverse = True
    chapter_title_selector = ".epl-title"
    chapter_body_selector = ".entry-content, .epcontent"

    @staticmethod
    def _drop_promo_paragraphs(root: PageSoup) -> None:
        for p in root.find_all("p"):
            if _is_promo(p.get_text(" ", strip=True)):
                p.decompose()

    @staticmethod
    def _rating_value(soup: PageSoup, label: str) -> str:
        for row in soup.select("div.rating"):
            spans = row.find_all("span")
            if spans and spans[0].get_text(strip=True).lower() == label.lower():
                return spans[-1].get_text(" ", strip=True)
        return ""

    def build_search_url(self, query: str) -> str:
        return f"{self.scraper.origin}?s={quote_plus(query)}"

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        article = soup.closest("article")
        return SearchResult(
            title=str(soup.get("title") or soup.get_text(" ", strip=True)),
            url=self.absolute_url(soup.get("href")),
            cover=image_url(self, article.select_one(".mdthumb img")) if article else None,
        )

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        for b in soup.find_all("b"):
            if b.get_text(strip=True).lower() != "author:":
                continue
            parent = b.parent
            if not parent:
                continue
            names = [
                re.sub(
                    r"\s*\(translator\)\s*$",
                    "",
                    a.get_text(" ", strip=True),
                    flags=re.IGNORECASE,
                )
                for a in parent.select('a[href*="/writer/"]')
            ]
            names = [name for name in names if name]
            if names:
                novel.author = ", ".join(names)
                novel.translators = names
            break

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        summary = soup.select_one(".mindesc .entry-content")
        if not summary:
            return
        updates = summary.select_one('a[href*="novelupdates.com"]')
        if updates and updates.get("href"):
            novel.novelupdates_url = str(updates.get("href") or "")
        self._drop_promo_paragraphs(summary)
        novel.synopsis = self.cleaner.extract_contents(summary)

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        status = self._rating_value(soup, "Status:")
        if status:
            novel.status = _STATUSES.get(status.lower(), NovelStatus.unknown.value)

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        novel_type = self._rating_value(soup, "Type:")
        edition = _EDITIONS.get(novel_type.lower())
        if edition:
            novel.edition = edition

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        volume = novel.add_volume(id=1, title="Volume 1")
        self.parse_chapter_list(soup, novel, volume)

    def parse_chapter_title(self, soup: PageSoup, chapter: Chapter) -> None:
        title = soup.select_one(self.chapter_title_selector)
        chapter.title = (title.text if title else "") or f"Chapter {chapter.id}"

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            chapter.body = ""
            return
        self._drop_promo_paragraphs(soup)
        chapter.body = self.cleaner.extract_contents(soup)
