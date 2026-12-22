from __future__ import annotations

# -*- coding: utf-8 -*-
from collections.abc import Generator
import logging
import re
from typing import Any

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    PageSoup,
    SearchResult,
    Volume,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import drop_matching

logger = logging.getLogger(__name__)

# Labelled lines in the novel header: "Author: ...", "Genre: ...", "Synopsis: ..."
_LABEL_RE = re.compile(
    r"^(Author|Genre|Tags|Original Synopsis|Synopsis|Note)\s*:\s*(.*)$", re.IGNORECASE
)
_REMOVAL_RE = re.compile(
    r"Previous Chapter|Table of Contents|Next Chapter|MYSD Patreon:|Patreon for [^:]{1,40}:"
)


class Wujizun(CrawlerTemplate):
    base_url = "https://wujizun.com/"
    language = "en"
    can_search = True

    def search(self, query: str) -> list[SearchResult]:
        soup = self.scraper.get_soup(self.base_url[0])
        query = query.lower()
        results: list[SearchResult] = []
        for a in soup.select("#primary-menu a[href]"):
            title = a.text.strip()
            href = str(a.get("href") or "")
            if not title or "/about/" in href:
                continue
            if query in title.lower():
                results.append(SearchResult(title=title, url=self.absolute_url(href)))
        return results[:10]

    def read_novel(self, novel: Novel) -> None:
        logger.debug("Visiting %s", novel.url)
        soup = self.scraper.get_soup(novel.url)

        possible_title = soup.select_one('meta[property="og:title"]')
        if not possible_title:
            raise LNException(f"Missing novel title at {novel.url}")
        novel.title = str(possible_title.get("content") or "")
        logger.info("Novel title: %s", novel.title)

        possible_image = soup.select_one('meta[property="og:image"]')
        if possible_image and possible_image.get("content"):
            novel.cover_url = str(possible_image.get("content"))
        logger.info("Novel cover: %s", novel.cover_url)

        # Removes TOC links from bottom of page.
        toc_parts = soup.select_one("div.entry-content")
        if not toc_parts:
            raise LNException(f"Missing chapter list at {novel.url}")
        for notoc in toc_parts.select(
            ".sharedaddy, .ezoic-adpicker-ad, .ezoic-ad-adaptive, .ezoic-ad"
        ):
            notoc.extract()

        self._read_header(novel, toc_parts)

        volume_ids: dict[str, int] = {}
        seen: set[str] = set()
        for volume_title, a in self._chapter_links(toc_parts):
            href = str(a.get("href") or "")
            url = self.absolute_url(href)
            if url in seen:
                continue
            seen.add(url)

            volume_id: int | None = None
            if volume_title:
                if volume_title not in volume_ids:
                    volume_ids[volume_title] = len(volume_ids) + 1
                    novel.volumes.append(Volume(id=volume_ids[volume_title], title=volume_title))
                volume_id = volume_ids[volume_title]
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=url,
                    title=" ".join(a.get_text(" ", strip=True).split()),
                    volume=volume_id,
                )
            )

    def _read_header(self, novel: Novel, content: PageSoup) -> None:
        """Author, genre, tags and synopsis from the lines above the first heading."""
        block = None
        tags: list[str] = []
        synopsis, original, plain = [], [], []
        for el in content.find_all(recursive=False):
            if el.name in ("h2", "h3", "h4", "h5", "h6"):
                break
            if el.name != "p":
                continue
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue

            match = _LABEL_RE.match(text)
            if match:
                label = match.group(1).lower()
                value = match.group(2).strip()
                block = label
                if label == "author" and value:
                    novel.author = value
                elif label in ("genre", "tags") and value:
                    tags += [x.strip() for x in value.split(",") if x.strip()]
                elif label == "synopsis" and value:
                    synopsis.append(value)
                elif label == "original synopsis" and value:
                    original.append(value)
                continue

            if block == "synopsis":
                synopsis.append(text)
            elif block == "original synopsis":
                original.append(text)
            elif block != "note":
                plain.append(text)

        if tags:
            novel.tags = tags
        if synopsis or plain or original:
            novel.synopsis = "\n".join(synopsis or plain or original)

    @staticmethod
    def _chapter_links(content: PageSoup) -> Generator[Any]:
        """Yield (volume title or None, link) for each link under "Chapter List".

        Without a "Chapter List" heading, yields every chapter link in the content.
        """
        in_list = False
        found = False
        volume = None
        for el in content.find_all(True):
            if el.name in ("h2", "h3", "h4", "h5", "h6"):
                text = el.get_text(" ", strip=True)
                if text.lower() == "chapter list":
                    in_list = found = True
                elif in_list and re.match(r"Volume\b", text):
                    volume = text
            elif (
                in_list
                and el.name == "a"
                and "wujizun.com/2" in str(el.get("href") or "")
                and el.closest("p")
            ):
                yield volume, el
        if not found:
            for a in content.select('p a[href*="wujizun.com/2"]'):
                yield None, a

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        body_parts = soup.select_one("div.entry-content")
        if not body_parts:
            chapter.body = ""
            return
        # Drop none TOC links from the bottom of the page.
        for notoc in body_parts.select(
            ".sharedaddy, .ezoic-adpicker-ad, .ezoic-ad-adaptive, .ezoic-ad"
        ):
            notoc.extract()
        body = self.cleaner.extract_contents(body_parts)
        chapter.body = drop_matching(body, _REMOVAL_RE)
