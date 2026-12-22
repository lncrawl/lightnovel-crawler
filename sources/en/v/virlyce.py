# -*- coding: utf-8 -*-
from html import escape
import logging
import re
from typing import Iterable, List
from urllib.parse import quote_plus, urlparse

from lncrawl.core import (
    Chapter,
    Novel,
    PageSoup,
    SearchResult,
    SoupTemplate,
    Volume,
)

logger = logging.getLogger(__name__)

BOOK_STATUS_RE = r"\s*\((?:Complete|Completed|Ongoing|Hiatus)\)$"
BOOK_HEADING_RE = r"Book \d+(?:\s*[-–—:]\s*.+?)?(?:" + BOOK_STATUS_RE + ")?"


class Virlyce(SoupTemplate):
    base_url = "https://www.virlyce.com/"
    can_search = True

    novel_title_selector = "h1.entry-title"
    novel_cover_selector = "div.entry-content p img"

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        novel.author = "Virlyce"

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        for p in soup.select("div.entry-content p"):
            text = p.text.strip()
            if text.startswith("Synopsis:"):
                blurb = text[len("Synopsis:") :].strip()
                novel.synopsis = f"<p>{escape(blurb)}</p>"

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        for p in soup.select("div.entry-content p"):
            text = p.text.strip()
            if text.startswith("Categories:"):
                novel.tags = [
                    tag.strip() for tag in text.split(":", 1)[1].split(",") if tag.strip()
                ]
                break

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        volumes: List[Volume] = []
        volume = None
        book_heading = None
        for p in soup.select("div.entry-content p"):
            for el in p.find_all(["strong", "a"]):
                if el.name == "strong":
                    text = el.text.strip()
                    if re.fullmatch(BOOK_HEADING_RE, text):
                        book_heading = re.sub(BOOK_STATUS_RE, "", text)
                        volume = None
                elif "virlyce.com/" in str(el.get("href") or ""):
                    if volume is None and book_heading is not None:
                        volume = Volume(id=len(volumes) + 1, title=book_heading)
                        volumes.append(volume)
                        book_heading = None
                    novel.chapters.append(
                        Chapter(
                            id=len(novel.chapters) + 1,
                            url=self.absolute_url(str(el.get("href") or "")),
                            title=el.text.strip(),
                            volume=volume.id if volume is not None else None,
                        )
                    )
        novel.volumes = volumes

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        body_parts = soup.select_one("div.entry-content")
        if not body_parts:
            chapter.body = ""
            return
        for share in body_parts.select("div.sharedaddy"):
            share.decompose()
        for content in body_parts.select("p"):
            for bad in [
                "|",
                "<a>Previous</a>",
                "<a>Next</a>",
                "<a>Table of Contents</a>",
            ]:
                if bad in content.text:
                    content.extract()
                    break
        chapter.body = self.cleaner.extract_contents(body_parts)

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self.base_url[0]}?s={quote_plus(query)}")
        results: List[SearchResult] = []
        for a in soup.select("h1.entry-title a[href]"):
            url = self.absolute_url(str(a.get("href") or ""))
            if urlparse(url).path.strip("/").count("/") == 0:
                results.append(SearchResult(title=a.text.strip(), url=url, info=""))
        return results[:10]
