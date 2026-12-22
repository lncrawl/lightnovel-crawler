# -*- coding: utf-8 -*-
import logging
import re
from typing import Iterable
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)


class AllNovelFullCrawler(SoupTemplate):
    base_url = [
        "https://allnovelfull.com/",
        "https://allnovelfull.net/",
        "https://novgo.net/",
    ]
    language = "en"
    can_search = True

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}search?keyword={quote_plus(query)}")
        results: list[SearchResult] = []
        seen = set()
        for a in soup.select("a[href]"):
            href = str(a.get("href") or "")
            if not re.match(r"^/[a-z0-9\-]+\.html$", href):
                continue
            url = self.absolute_url(href)
            title = a.get_text(" ", strip=True)
            if not title or url in seen:
                continue
            seen.add(url)
            card = a.closest(".li")
            cover = image_url(self, card.select_one(".pic img")) if card else None
            results.append(SearchResult(title=title, url=url, info="", cover=cover))
        return results[:20]

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = soup.select_one(".m-desc .tit") or soup.select_one("h1")
        if title:
            novel.title = title.text.strip()

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = soup.select_one(".m-imgtxt .pic img") or soup.select_one(".m-imgtxt img")
        if cover:
            novel.cover_url = self.absolute_url(
                str(cover.get("src") or cover.get("data-src") or "")
            )

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        author = soup.select_one(".m-info a[href*='/author/']")
        if author:
            novel.author = author.text.strip()

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        synopsis = soup.select_one(".m-desc .txt")
        if synopsis:
            novel.synopsis = self.cleaner.extract_contents(synopsis)

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        genres = [
            a.text.strip()
            for a in soup.select(".m-imgtxt .txt a[href*='/genre/']")
            if a.text.strip()
        ]
        novel.genres = genres
        novel.is_adult = "Adult" in genres

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        status = soup.select_one(".m-imgtxt .txt span[title='Status']")
        if status and status.parent:
            value = status.parent.get_text(" ", strip=True).lower()
            if "completed" in value:
                novel.status = NovelStatus.completed.value
            elif "hiatus" in value:
                novel.status = NovelStatus.hiatus.value
            elif "ongoing" in value:
                novel.status = NovelStatus.ongoing.value

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        last_page = 1
        for a in soup.select('a[href*="page="]'):
            match = re.search(r"page=(\d+)", str(a.get("href") or ""))
            if match:
                last_page = max(last_page, int(match.group(1)))

        found: dict[str, str] = {}
        for page in range(1, last_page + 1):
            page_soup = (
                soup if page == 1 else self.scraper.get_soup(novel.url, params={"page": page})
            )
            for a in page_soup.select('a.con[href*="/chapter-"]'):
                url = self.absolute_url(str(a.get("href") or ""))
                if url in found:
                    continue
                raw_title = str(a.get("title") or a.get_text(" ", strip=True) or "")
                chapter_title = " ".join(str(raw_title).replace("\u200b", "").split())
                found[url] = re.sub(r"^Chapter\s*[–-]\s*(\d)", r"Chapter \1", chapter_title)

        def order(item: tuple[str, str]) -> float:
            match = re.match(r"Chapter (\d+(?:\.\d+)?)", item[1])
            return float(match.group(1)) if match else float("inf")

        for url, chapter_title in sorted(found.items(), key=order):
            chapter_title = re.sub(
                r"^(Chapter \d+(?:\.\d+)?(?: \(END\))?) - ", r"\1: ", chapter_title
            )
            novel.chapters.append(Chapter(id=len(novel.chapters) + 1, title=chapter_title, url=url))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        contents = (
            soup.select_one(".fwn-reader-txt")
            or soup.select_one(".m-read")
            or soup.select_one("main")
        )
        chapter.body = self.cleaner.extract_contents(contents)
