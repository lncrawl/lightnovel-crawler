import logging
import re
from typing import Iterable, List
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate

logger = logging.getLogger(__name__)

_COVER_RE = re.compile(r"url\(['\"]?([^'\")]+)")


class PenanaCrawler(SoupTemplate):
    base_url = "https://www.penana.com/"
    language = "multi"
    can_search = True

    def _cover(self, a) -> str:
        card = a.closest(".storydata")
        box = card.select_one(".newBookCover") if card else None
        match = _COVER_RE.search(box.get("style") if box else "")
        return self.absolute_url(match.group(1)) if match else ""

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}search?q={quote_plus(query)}")
        results: List[SearchResult] = []
        for a in soup.select("a.newBookTitle"):
            href = a.get("href")
            if not href:
                continue
            results.append(
                SearchResult(
                    title=a.get_text(" ", strip=True),
                    url=self.absolute_url(href),
                    cover=self._cover(a),
                )
            )
        return results

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        soup = self.scraper.get_soup(novel.url)

        title = soup.select_one(".booktitlewrap")
        if title:
            novel.title = title.get_text(" ", strip=True)

        author = soup.select_one('a[href^="/user/"]')
        if author:
            novel.author = author.get_text(" ", strip=True)

        cover = soup.select_one('meta[property="og:image"]')
        if cover and cover.get("content"):
            novel.cover_url = self.absolute_url(str(cover["content"]))

        synopsis = soup.select_one(".storyintro")
        if synopsis:
            novel.synopsis = self.cleaner.extract_contents(synopsis)

        novel.tags = [
            a.get_text(" ", strip=True)
            for a in soup.select(".tags_outerwrap .story_tag a")
            if a.get_text(" ", strip=True)
        ]

        for a in soup.select(".toclist a[href]"):
            title_tag = a.select_one(".toc1")
            novel.add_chapter(
                title=(
                    title_tag.get_text(" ", strip=True)
                    if title_tag
                    else a.get_text(" ", strip=True)
                ),
                url=self.absolute_url(a["href"]),
            )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one(".readtext")
        if not body:
            chapter.body = ""
            return
        for bad in body.select(
            'span[aria-hidden="true"], span[style*="display:none"], .chapter_image_wrap'
        ):
            bad.decompose()
        chapter.body = self.cleaner.extract_contents(body)
