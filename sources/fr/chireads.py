# -*- coding: utf-8 -*-
import logging
import re
from typing import Iterable, List
from urllib.parse import quote_plus

from lncrawl.core import (
    Chapter,
    Novel,
    SearchResult,
    SoupTemplate,
    Volume,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)


class Chireads(SoupTemplate):
    base_url = ["https://chireads.com/"]
    has_manga = False
    has_mtl = False
    can_search = True

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(
            "https://chireads.com/search?x=0&y=0&name=" + quote_plus(query.lower())
        )
        results: List[SearchResult] = []
        content = soup.find("div", {"id": "content"})
        if not content:
            return results
        for novel in content.find_all("li"):
            link = novel.find("a")
            if not link:
                continue
            href = str(link.get("href") or "")
            if not href:
                continue
            results.append(
                SearchResult(
                    title=str(link.get("title") or link.get_text(" ", strip=True)),
                    url=self.absolute_url(href),
                    info="",
                    cover=image_url(self, novel.find("img")),
                )
            )
        return results

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        # Site redesigned: the container is now <main class="conteiner"> using
        # refresh-detail-* classes instead of the old div/inform-* markup.
        content = soup.select_one("main.conteiner") or soup.select_one("div.conteiner")
        if not content:
            raise LNException(f"Missing novel page at {novel.url}")
        metadata = content.select_one(".refresh-detail-hero-copy")
        if not metadata:
            raise LNException(f"Missing novel title block at {novel.url}")

        summary = content.select_one(".refresh-detail-summary-content")
        if summary:
            novel.synopsis = self.cleaner.extract_contents(summary)

        novel.tags = [
            tag.text.strip() for tag in content.select(".refresh-detail-tags a") if tag.text.strip()
        ]

        cover = content.select_one(".refresh-detail-cover img")
        if cover:
            novel.cover_url = self.absolute_url(str(cover.get("src") or ""))

        # The title cell holds the French title followed by alternative titles,
        # separated by " | " (novel 0) or " / " (novel 1).
        title_tag = metadata.select_one(".refresh-detail-title")
        if not title_tag:
            raise LNException(f"Missing novel title at {novel.url}")
        title_parts = re.split(r"\s+[|/]\s+", title_tag.text.strip())
        novel.title = title_parts[0].strip()
        novel.alternative_titles = [x.strip() for x in title_parts[1:] if x.strip()]

        for row in content.select(".refresh-detail-meta > div"):
            dt = row.select_one("dt")
            dd = row.select_one("dd")
            if dt and dd and "Auteur" in dt.text:
                novel.author = dd.text.strip()
                break

        # "Traducteur" (or "Fantrad" for fan translations). The Fantrad cell can
        # also hold "Check : <name>" after a "|", which is the proofreader.
        translators: List[str] = []
        for row in content.select(".refresh-detail-meta > div"):
            dt = row.select_one("dt")
            dd = row.select_one("dd")
            if not (dt and dd):
                continue
            label = dt.text.strip()
            if "Traduc" in label or "Fantrad" in label:
                for part in dd.text.split("|"):
                    part = part.strip()
                    if part.lower().startswith("check"):
                        novel.editors = [part.split(":", 1)[-1].strip()]
                    elif part:
                        translators.append(part)
        if translators:
            novel.translators = translators

        # Chapters are grouped into tome (volume) segments. Each segment is a
        # <button aria-controls="refresh-detail-volume-N"> whose text holds the
        # tome title, followed by a <div class="refresh-detail-segment-panel">
        # with its own <ul class="refresh-detail-chapter-list">.
        seen = set()
        segments = content.select(".refresh-detail-segment-panel")
        if segments:
            groups: List[tuple[int, list]] = []
            for vol_id, segment in enumerate(segments, start=1):
                title = ""
                panel_id = segment.get("id")
                if panel_id:
                    button = content.select_one(f'button[aria-controls="{panel_id}"]')
                    span = button.select_one("span") if button else None
                    if span:
                        title = span.get_text(" ", strip=True)
                novel.volumes.append(Volume(id=vol_id, title=title))
                groups.append((vol_id, segment.select(".refresh-detail-chapter-list a")))
        else:
            novel.volumes.append(Volume(id=1, title=""))
            groups = [(1, content.select(".refresh-detail-chapter-list a"))]

        for vol_id, anchors in groups:
            for chapter in anchors:
                href = str(chapter.get("href") or "")
                if not href:
                    continue
                url = self.absolute_url(href)
                if url in seen:
                    continue
                seen.add(url)
                novel.chapters.append(
                    Chapter(
                        id=len(novel.chapters) + 1,
                        volume=vol_id,
                        url=url,
                        title=str(chapter.get("title") or chapter.text)
                        .replace("\xa0", " ")
                        .strip(),
                    )
                )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        content = soup.find(
            "div",
            {
                "id": "content",
                "class": "font-color-black3 article-font",
            },
        )
        chapter.body = self.cleaner.extract_contents(content) if content else ""
