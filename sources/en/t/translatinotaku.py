"""TranslatinOtaku (translatinotaku.net) — human/team translations of Korean and
Chinese webnovels.

A standard WordPress + Madara theme (LiteSpeed), no anti-bot in front, so the
shared ``MadaraTemplate`` handles search, the AJAX chapter list and the
``div.reading-content`` body. Only the metadata Madara buries in
``.post-content_item`` (alternative titles, status, rating) needs an override.

Chapter pages carry the team's own translator credits (e.g. "Otaku_Senpai",
"Translatin_Otaku") and no machine-translation markers, so this is a human
translation source, not MTL.
"""

import logging
import re
from typing import List

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup
from lncrawl.templates.madara import MadaraTemplate

logger = logging.getLogger(__name__)

_STATUSES = {
    "ongoing": NovelStatus.ongoing.value,
    "on going": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "finished": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "dropped": NovelStatus.hiatus.value,
    "cancelled": NovelStatus.hiatus.value,
    "canceled": NovelStatus.hiatus.value,
}

# The site files the source language among the genres ("Chinese", "Korean").
_LANGUAGE_GENRES = {"chinese", "korean", "japanese", "english"}

# Chapter titles start with a short name of the novel: "GLSR Chapter 1 (Part 1)".
_NOVEL_PREFIX = re.compile(r"^[A-Z][A-Z.]*\s+(?=Chapter\b)")


def _has_gravatar(tag: PageSoup) -> bool:
    """True if the block shows a gravatar image."""
    imgs = [tag] if tag.name == "img" else tag.find_all("img")
    for img in imgs:
        src = str(img.get("src") or "")
        if "gravatar.com" in src:
            return True
    return False


class TranslatinOtakuCrawler(MadaraTemplate):
    base_url = ["https://translatinotaku.net/"]
    language = "en"
    can_search = True

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update(
            [
                # Ad slots (ezoic / adsense scripts) and the author box with the Patreon promo.
                ".code-block",
                ".wp-biographia-container-around",
            ]
        )

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        novel.edition = "Web Novel"

    def parse_chapter_item(self, soup: PageSoup, chapter_id: int) -> Chapter:
        chapter = super().parse_chapter_item(soup, chapter_id)
        chapter.title = _NOVEL_PREFIX.sub("", chapter.title or "")
        return chapter

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_genres(soup, novel)
        novel.genres = [g for g in novel.genres if g.lower() not in _LANGUAGE_GENRES]

    @staticmethod
    def _info_items(soup: PageSoup) -> List[PageSoup]:
        items: List[PageSoup] = []
        for item in soup.select(".post-content_item"):
            if item.select_one(".summary-heading") and item.select_one(".summary-content"):
                items.append(item)
        return items

    def parse_alternative_titles(self, soup: PageSoup, novel: Novel) -> None:
        for item in self._info_items(soup):
            heading = item.select_one(".summary-heading")
            content = item.select_one(".summary-content")
            label = heading.get_text(strip=True).lower()
            if "alternative" in label:
                value = content.get_text(" ", strip=True)
                novel.alternative_titles = [
                    name.strip() for name in re.split(r"[,;]", value) if name.strip()
                ]
                return

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        for item in self._info_items(soup):
            heading = item.select_one(".summary-heading")
            content = item.select_one(".summary-content")
            label = heading.get_text(strip=True).lower()
            if label.startswith("status"):
                value = content.get_text(" ", strip=True)
                novel.status = _STATUSES.get(value.lower(), NovelStatus.unknown.value)
                return

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        # The base template targets `.description-summary a`, which on this theme
        # is the trailing Patreon image link rather than the synopsis.
        node = soup.select_one(".description-summary .summary__content") or soup.select_one(
            ".description-summary"
        )
        novel.synopsis = self.cleaner.extract_contents(node) if node else ""

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        # The translator's author box is the last block: drop it and everything after.
        dropping = False
        for child in list(soup.children):
            if not dropping and _has_gravatar(child):
                dropping = True
            if dropping:
                child.decompose()
        super().parse_chapter_body(soup, chapter)
