# -*- coding: utf-8 -*-
import logging
import re
from typing import Iterable
from urllib.parse import quote

from lncrawl.core import (
    Chapter,
    Novel,
    NovelStatus,
    SearchResult,
    SoupTemplate,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

API_URL = "https://api.skynovels.net/api"

_STATUS_MAP = {
    "active": NovelStatus.ongoing.value,
    "finished": NovelStatus.completed.value,
}


class SkyNovelsCrawler(SoupTemplate):
    base_url = [
        "https://www.skynovels.net/",
        "https://skynovels.net/",
    ]
    can_search = True

    def search(self, query: str) -> Iterable[SearchResult]:
        data = self.scraper.get_json(f"{API_URL}/novels?q={quote(query)}&page=1&limit=10")
        return [
            SearchResult(
                title=str(item["nvl_title"]).strip(),
                url=self.absolute_url(
                    f"/novelas/{item['id']}/{item['nvl_name']}",
                    page_url=self.base_url[0],
                ),
                info="Author: {} | Chapters: {}".format(
                    item.get("nvl_writer") or "", item.get("nvl_chapters") or ""
                ),
                cover=(
                    f"{API_URL}/get-image/{item['image']}/novels/true"
                    if item.get("image")
                    else None
                ),
            )
            for item in data.get("novels", [])
        ]

    def read_novel(self, novel: Novel) -> None:
        match = re.search(r"/novelas/(\d+)", novel.url)
        if not match:
            raise LNException(f"Cannot determine novel id from {novel.url}")
        novel_id = match.group(1)

        data = self.scraper.get_json(f"{API_URL}/novel-chapters/{novel_id}")
        novels = data.get("novel") if isinstance(data, dict) else None
        if not isinstance(novels, list) or not novels:
            raise LNException(f"No novel data returned for {novel.url}")
        novel_data = novels[0]

        novel.title = str(novel_data["nvl_title"]).strip()
        logger.info("Novel title: %s", novel.title)

        soup = self.scraper.get_soup(novel.url)
        alt = soup.select_one(".nvl-hero__alt-title")
        if alt:
            novel.alternative_titles = [t.strip() for t in alt.get_text().split(",") if t.strip()]
        novel.genres = [
            g.get_text(strip=True) for g in soup.select(".nvl-genre-chip") if g.get_text(strip=True)
        ]
        logger.info("Novel genres: %s", novel.genres)

        # The meta description is cut at "…"; the page holds the full blurb.
        synopsis = soup.select_one(".nvl-synopsis-body")
        if synopsis:
            for md in synopsis.select("markdown"):
                if md.tag is not None:
                    md.tag.unwrap()
            novel.synopsis = self.cleaner.extract_contents(synopsis)

        novel.status = _STATUS_MAP.get(
            (novel_data.get("nvl_status") or "").strip().lower(),
            NovelStatus.unknown.value,
        )
        novel.translators = [
            t.strip() for t in (novel_data.get("nvl_translator") or "").split(",") if t.strip()
        ]

        novel.author = novel_data.get("nvl_writer") or ""
        logger.info("Novel author: %s", novel.author)

        if novel_data.get("image"):
            novel.cover_url = f"{API_URL}/get-image/{novel_data['image']}/novels/true"
        logger.info("Novel cover: %s", novel.cover_url)

        # Titles start with the novel's acronym ("SS - Capítulo 1"); a few have "?" for "í".
        acronym = (novel_data.get("nvl_acronym") or "").strip()
        for item in novel_data.get("chapters") or []:
            title = item.get("chp_index_title") or f"Chapter {item['chp_number']}"
            if acronym and title.startswith(f"{acronym} - "):
                title = title[len(acronym) + 3 :]
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=title.replace("Cap?tulo", "Capítulo"),
                    url=f"{API_URL}/chapters/{item['id']}",
                )
            )

    def download_chapter(self, chapter: Chapter) -> None:
        data = self.scraper.get_json(chapter.url)
        payload = data.get("chapter") if isinstance(data, dict) else None
        if isinstance(payload, list):
            payload = payload[0] if payload else {}
        if not isinstance(payload, dict):
            payload = {}
        content = payload.get("chp_content") or ""
        if "<" not in content:
            # Paragraphs are bare newlines, which the cleaner would join into one line.
            content = "".join(
                f"<p>{line}</p>" for line in re.split(r"\r?\n", content) if line.strip()
            )
        # Pass the <div>, not the whole document: extracting the document wraps
        # every paragraph in stray <html><body> tags.
        body = self.scraper.make_soup(f"<div>{content}</div>").select_one("div")
        chapter.body = self.cleaner.extract_contents(body) if body else ""
