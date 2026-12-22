"""Illusia (pt-BR) — WordPress + Fictioneer child theme ("illusia-theme").

Story pages (``/story/<slug>/``) are server-rendered with the metadata, stats
and the full chapter list. Chapters live under ``/story/<slug>/<chapter>/``
with the text inside ``.chapter__content``. Search and the ``/historias/``
archive use the child theme's ``.illusia-card`` markup.
"""

import logging
import re
from typing import List, Optional
from urllib.parse import quote

from lncrawl.core import (
    Chapter,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
    SoupTemplate,
)
from lncrawl.utils.source_tools import image_url, sub_text

logger = logging.getLogger(__name__)

# Trailing back-to-text arrow of a footnote (v1 bodies kept it as text).
_BACKLINK_RE = re.compile(r"\s*↩\s*$")

_STATUS_MAP = {
    "ativa": NovelStatus.ongoing.value,
    "ativo": NovelStatus.ongoing.value,
    "em andamento": NovelStatus.ongoing.value,
    "ongoing": NovelStatus.ongoing.value,
    "concluído": NovelStatus.completed.value,
    "concluido": NovelStatus.completed.value,
    "concluída": NovelStatus.completed.value,
    "concluida": NovelStatus.completed.value,
    "completo": NovelStatus.completed.value,
    "finalizado": NovelStatus.completed.value,
    "completed": NovelStatus.completed.value,
    "pausado": NovelStatus.hiatus.value,
    "pausada": NovelStatus.hiatus.value,
    "hiato": NovelStatus.hiatus.value,
    "hiatus": NovelStatus.hiatus.value,
}


class Illusia(SoupTemplate):
    base_url = "https://illusia.com.br/"
    language = "pt"
    can_search = True

    novel_title_selector = "h1.illusia-single-story__title, h1"
    novel_synopsis_selector = ".illusia-single-story__description"
    novel_genres_selector = ".illusia-single-story__taxonomies a._taxonomy-genre"
    novel_tags_selector = (
        ".story__tags-and-warnings a._taxonomy-post_tag, "
        ".illusia-single-story__taxonomies a._taxonomy-fandom"
    )

    # -- search -------------------------------------------------------- #

    def build_search_url(self, query: str) -> str:
        return f"{self.scraper.origin.rstrip('/')}/?s={quote(query)}&post_type=fcn_story"

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        card = soup.closest(".illusia-card") or soup
        return SearchResult(
            title=soup.get_text(" ", strip=True),
            url=self.absolute_url(soup["href"]),
            cover=image_url(self, card.select_one(".illusia-card__cover img")),
        )

    def select_search_item_list(self, query: str) -> List[PageSoup]:
        soup = self.scraper.get_soup(self.build_search_url(query))
        return soup.select("a.illusia-card__title-link[href*='/story/']")

    # -- novel info ---------------------------------------------------- #

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover_a = soup.select_one(".illusia-single-story__cover a[data-lightbox]")
        cover_img = soup.select_one("img.illusia-single-story__cover-img")
        if cover_a and cover_a.get("href"):
            novel.cover_url = self.absolute_url(cover_a["href"], page_url=novel.url)
        elif cover_img:
            novel.cover_url = self.absolute_url(
                cover_img.get("data-src") or cover_img.get("src") or "",
                page_url=novel.url,
            )
        logger.info("Novel cover: %s", novel.cover_url)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        primary = soup.select_one(".illusia-single-story__credits-primary")
        if not primary:
            return
        authors = [
            a.get_text(" ", strip=True)
            for a in primary.select("a.author")
            if a.get_text(strip=True)
        ]
        if authors:
            novel.author = ", ".join(dict.fromkeys(authors))
        logger.info("Novel author: %s", novel.author)

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        status_tag = soup.select_one(".story__status")
        if status_tag:
            novel.status = _STATUS_MAP.get(
                status_tag.get_text(" ", strip=True).strip().lower(),
                NovelStatus.unknown.value,
            )

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        # Secondary credits look like: "Tradução: <a>…</a> · Revisão: <a>…</a>"
        translators: List[str] = []
        editors: List[str] = []
        secondary = soup.select_one(".illusia-single-story__credits-secondary")
        if secondary:
            label = ""
            for node in secondary.contents:
                if isinstance(node, PageSoup):
                    if node.name == "a":
                        name = node.get_text(" ", strip=True)
                        heading = label.lower()
                        if "tradu" in heading and name:
                            translators.append(name)
                        elif any(k in heading for k in ("revis", "edi")) and name:
                            editors.append(name)
                    else:
                        label = node.get_text()
                else:
                    label = str(node)
        if translators:
            novel.translators = list(dict.fromkeys(translators))
        if editors:
            novel.editors = list(dict.fromkeys(editors))

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        for group in soup.select(".chapter-group"):
            name_tag = group.select_one("button.chapter-group__name, .chapter-group__name")
            volume_title = name_tag.get_text(" ", strip=True) if name_tag else ""
            vol_id: Optional[int] = None
            if volume_title:
                volume = novel.add_volume(title=volume_title)
                vol_id = volume.id
            for a in group.select(".chapter-group__list a.chapter-group__list-item-link[href]"):
                novel.add_chapter(
                    url=self.absolute_url(a["href"], page_url=novel.url),
                    title=a.get_text(" ", strip=True),
                    volume=vol_id,
                )
        logger.info("Found %d chapters", len(novel.chapters))

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        body = soup.select_one(".chapter__content")
        if not body:
            chapter.body = ""
            return
        # Footnote endnotes keep their "back to text" arrow (↩) as a link glyph.
        for backlink in body.select(".illusia-fn-backlinks"):
            backlink.decompose()
        chapter.body = sub_text(self.cleaner.extract_contents(body), _BACKLINK_RE, "")
