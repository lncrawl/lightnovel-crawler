"""pagemeku.com — PageMeku, a Japanese original read/write web novel site."""

import json
import logging
import re
from typing import Dict, Iterable, List, Optional, Set

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_STATUSES = {
    "連載中": "Ongoing",
    "連載": "Ongoing",
    "完結": "Completed",
    "完結済み": "Completed",
    "休載": "Hiatus",
    "休載中": "Hiatus",
}

_CONTENT_RE = re.compile(r"chapterContent\s*=\s*(\{.*?\})\s*;", re.DOTALL)


class PageMekuCrawler(SoupTemplate):
    base_url = [
        "https://www.pagemeku.com/",
        "https://pagemeku.com/",
    ]
    language = "ja"
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _card(self, card: PageSoup, page_url: str) -> Optional[SearchResult]:
        link = card.select_one('h6 a[href*="/books/"]')
        if not link:
            return None
        info: List[str] = []
        author = card.select_one('a[href*="/users/profile"]')
        if author:
            info.append(author.get_text(" ", strip=True))
        genre = card.select_one('a[href*="/genres/"]')
        if genre:
            info.append(genre.get_text(" ", strip=True))
        status = card.select_one("p.fs-12")
        if status:
            tail = status.get_text(" ", strip=True).split("|")[-1].strip()
            if tail:
                info.append(tail)
        cover = image_url(self, card.select_one("img.book-cover-img-compact"), page_url=page_url)
        return SearchResult(
            title=link.get_text(" ", strip=True),
            url=self.absolute_url(link.get("href"), page_url=page_url),
            info=" | ".join(dict.fromkeys(info)),
            cover=cover if cover and "default_book_cover" not in cover else "",
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        page_url = f"{self._home()}search"
        soup = self.scraper.get_soup(page_url, params={"p": query})
        items: List[SearchResult] = []
        seen: Set[str] = set()
        for card in soup.select("div.d-flex.justify-content-start.p-2"):
            item = self._card(card, page_url)
            if item is None or item.url in seen:
                continue
            seen.add(item.url)
            items.append(item)
        return items

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        novel.edition = "Web Novel"
        page_url = self.absolute_url(novel.url)
        soup = self.scraper.get_soup(page_url)

        heading = soup.select_one("h1")
        if not heading:
            raise LNException(f"Cannot parse PageMeku title at {novel.url!r}")
        novel.title = heading.get_text(" ", strip=True)

        cover = soup.select_one("img.book-cover-img-compact")
        if cover and cover.get("src"):
            novel.cover_url = self.absolute_url(cover.get("src"), page_url=page_url)

        author = soup.select_one('a[href*="/users/profile"]')
        if author:
            novel.author = author.get_text(" ", strip=True)

        synopsis = soup.select_one("div.text-body-secondary.fs-14")
        if synopsis:
            novel.synopsis = self.cleaner.extract_contents(synopsis)

        genres: List[str] = []
        status = "Ongoing"
        for badge in soup.select("span.badge"):
            link = badge.select_one('a[href*="/genres/"]')
            if link:
                genres.append(link.get_text(" ", strip=True))
                continue
            text = badge.get_text(" ", strip=True)
            if text in _STATUSES:
                status = _STATUSES[text]
        novel.genres = list(dict.fromkeys(genres))
        novel.status = status
        novel.tags = list(novel.genres)

        links: Dict[str, PageSoup] = {}
        for anchor in soup.select('a[href*="/chapters/"]'):
            href = anchor.get("href")
            if not href:
                continue
            if href not in links or anchor.get("title"):
                links[href] = anchor

        volume = novel.add_volume(title="Volume 1")
        for href, anchor in links.items():
            title = (anchor.get("title") or anchor.get_text(" ", strip=True)).strip()
            novel.add_chapter(
                title=title or f"Chapter {len(novel.chapters) + 1}",
                url=self.absolute_url(href, page_url=page_url),
                volume=volume.id,
            )
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    def download_chapter(self, chapter: Chapter) -> None:
        response = self.scraper.get(self.absolute_url(chapter.url))
        match = _CONTENT_RE.search(response.text)
        if not match:
            chapter.body = ""
            return
        try:
            payload = json.loads(match.group(1))
        except ValueError:
            logger.debug("Could not parse PageMeku chapter content", exc_info=True)
            chapter.body = ""
            return
        text = "".join(
            op.get("insert", "")
            for op in (payload.get("ops") or [])
            if isinstance(op.get("insert"), str)
        )
        text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        chapter.body = "".join(
            f"<p>{line.strip()}</p>" for line in text.split("\n") if line.strip()
        )
