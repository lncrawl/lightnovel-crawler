"""Tsundoku Traduções (pt-BR) — WordPress novel/manga theme.

Novel detail pages live at ``/manga/<slug>/`` and carry the metadata plus the
full chapter list in static HTML (``#chapterlist``). Chapters are flat posts
and the readable text sits in ``#readerarea``. Search (``?s=``) is an ordinary
WordPress page (``.listupd .bsx``).
"""

import logging
import re
from typing import Dict, List
from urllib.parse import quote

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
    Volume,
)
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_STATUS_MAP = {
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "concluido": NovelStatus.completed.value,
    "concluído": NovelStatus.completed.value,
    "finalizado": NovelStatus.completed.value,
    "ongoing": NovelStatus.ongoing.value,
    "em andamento": NovelStatus.ongoing.value,
    "ativo": NovelStatus.ongoing.value,
    "ativa": NovelStatus.ongoing.value,
    "hiatus": NovelStatus.hiatus.value,
    "hiato": NovelStatus.hiatus.value,
    "pausado": NovelStatus.hiatus.value,
    "dropped": NovelStatus.cancelled.value,
}

_VOLUME_RE = re.compile(r"\bvol(?:ume)?\.?\s*(\d+)", re.IGNORECASE)
_TITLE_PREFIX_RE = re.compile(r"^\s*chapter\s+", re.IGNORECASE)
_FOOTER_MARKERS = (
    "Agradecimentos",
    "Agradecemos a todos",
    "Outras Informações",
)


class TsundokuCrawler(CrawlerTemplate):
    base_url = ["https://tsundoku.com.br/"]
    language = "pt"
    can_search = True

    @staticmethod
    def _clean_title(text: str) -> str:
        return _TITLE_PREFIX_RE.sub("", text or "").strip()

    def _to_search_result(self, a: PageSoup) -> SearchResult:
        title = str(a.get("title") or "").strip()
        if not title:
            node = a.select_one(".tt")
            title = node.get_text(" ", strip=True) if node else a.get_text(" ", strip=True)
        latest = a.select_one(".epxs")
        return SearchResult(
            title=title,
            url=self.absolute_url(a["href"]),
            cover=image_url(self, a.select_one("img:not([src*='unknown'])")),
            info=latest.get_text(" ", strip=True) if latest else "",
        )

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}?s={quote(query)}")
        return [self._to_search_result(a) for a in soup.select(".listupd .bsx a[href*='/manga/']")]

    # -- novel info ---------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)

        title_tag = soup.select_one("#titledesktop h1.entry-title") or soup.select_one(
            "h1.entry-title"
        )
        novel.title = title_tag.get_text(" ", strip=True) if title_tag else ""
        logger.info("Novel title: %s", novel.title)

        alt_tag = soup.select_one("#titledesktop span.alternative")
        if alt_tag:
            novel.alternative_titles = [
                name.strip()
                for name in re.split(r"[;,]", alt_tag.get_text(" ", strip=True))
                if name.strip()
            ]

        cover = soup.select_one(".thumb img")
        if cover:
            novel.cover_url = self.absolute_url(
                cover.get("data-src") or cover.get("src") or "", page_url=novel.url
            )
        logger.info("Novel cover: %s", novel.cover_url)

        authors: List[str] = []
        translators: List[str] = []
        for item in soup.select(".tsinfo .imptdt"):
            label = ""
            for child in item.contents:
                if isinstance(child, str) and child.strip():
                    label = child.strip().lower()
                    break
            value_tag = item.select_one("i, a, span.author")
            value = value_tag.get_text(" ", strip=True) if value_tag else ""
            if label == "status":
                novel.status = _STATUS_MAP.get(value.lower(), NovelStatus.unknown.value)
            elif label == "type":
                novel.is_manga = value.lower().startswith("manga")
            elif label == "author" and value:
                authors.append(value)
            elif label in ("posted by", "translated by", "tradução", "tradutor") and value:
                translators.append(value)
        if authors:
            novel.author = ", ".join(dict.fromkeys(authors))
        if translators:
            novel.translators = list(dict.fromkeys(translators))
        logger.info("Novel author: %s", novel.author)

        genres = [
            a.get_text(" ", strip=True)
            for a in soup.select(".info-desc .mgen a")
            if a.get_text(strip=True)
        ]
        if genres:
            novel.genres = genres

        synopsis = soup.select_one(".info-desc .entry-content")
        if synopsis:
            novel.synopsis = self.cleaner.extract_contents(synopsis)
        logger.info("Novel synopsis: %d chars", len(novel.synopsis or ""))

        # Chapter list is rendered newest-first; reverse into reading order.
        # Only some titles carry a volume label ("Vol. 02 – Cap. 130"); the
        # unlabelled leading chapters belong to the first volume, so track the
        # current volume while walking in reading order instead of dropping the
        # unlabelled ones to volume 0.
        vol_titles: Dict[int, str] = {1: "Vol. 01"}
        current_vol = 1
        for a in reversed(soup.select("#chapterlist .eph-num a[href]")):
            node = a.select_one(".chapternum")
            title = self._clean_title(
                node.get_text(" ", strip=True) if node else a.get_text(" ", strip=True)
            )
            if not title:
                continue
            match = _VOLUME_RE.search(title)
            if match:
                current_vol = int(match.group(1))
                vol_titles.setdefault(current_vol, f"Vol. {current_vol:02d}")
            novel.add_chapter(
                url=self.absolute_url(a["href"], page_url=novel.url),
                title=title,
                volume=current_vol,
            )
        novel.volumes = [Volume(id=vid, title=title) for vid, title in sorted(vol_titles.items())]
        logger.info("Found %d chapters", len(novel.chapters))

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        body = soup.select_one("#readerarea") or soup.select_one(".entry-content")
        if not body:
            chapter.body = ""
            return
        # Scanlator footer at the end of the text: thanks heading, supporter
        # list, "Outras Informações" with Discord and staff links. It is
        # anchored on the supporter list or "Outras Informações" (never story
        # text); the cut starts at the thanks heading before that anchor,
        # within a few blocks of it, so an earlier note mentioning
        # "Agradecimentos" is kept.
        blocks = body.find_all(recursive=False)
        anchor = None
        for i, block in enumerate(blocks):
            text = block.get_text(" ", strip=True)
            if (
                "listaApoiadores" in str(block.get("class") or "")
                or block.select_one(".listaApoiadores")
                or (len(text) <= 300 and "Outras Informações" in text)
            ):
                anchor = i
                break
        if anchor is not None:
            start = anchor
            for i in range(anchor - 1, max(anchor - 6, -1), -1):
                text = blocks[i].get_text(" ", strip=True)
                if len(text) <= 300 and any(m in text for m in _FOOTER_MARKERS):
                    start = i
            for block in blocks[start:]:
                block.decompose()
        chapter.body = self.cleaner.extract_contents(body)
