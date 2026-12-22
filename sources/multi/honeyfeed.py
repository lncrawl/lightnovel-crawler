import logging
from typing import Iterable, List
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)


class HoneyfeedCrawler(SoupTemplate):
    base_url = "https://www.honeyfeed.fm/"
    language = "multi"
    can_search = True

    def search(self, query: str) -> Iterable[SearchResult]:
        origin = self.scraper.origin
        soup = self.scraper.get_soup(f"{origin}search/novel_title?k={quote_plus(query)}")
        results: List[SearchResult] = []
        for item in soup.select(".novel-unit-type-h"):
            a = item.select_one('a[href^="/novels/"]')
            if not a:
                continue
            title = item.select_one(".novel-name")
            cover = image_url(
                self,
                item.select_one(".wrap-image-unit-novel:not(.cover-default) img"),
            )
            results.append(
                SearchResult(
                    title=title.get_text(" ", strip=True) if title else a.get_text(" ", strip=True),
                    url=self.absolute_url(a["href"]),
                    cover=cover,
                )
            )
        return results

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        soup = self.scraper.get_soup(novel.url)

        title = soup.select_one('meta[property="og:title"]')
        if title and title.get("content"):
            novel.title = str(title["content"]).strip()

        author = soup.select_one('a[href^="/u/"]')
        if author:
            novel.author = author.get_text(" ", strip=True)

        cover = soup.select_one('meta[property="og:image"]')
        if cover and cover.get("content"):
            novel.cover_url = self.absolute_url(str(cover["content"]))

        synopsis = soup.select_one('meta[property="og:description"]')
        if synopsis and synopsis.get("content"):
            novel.synopsis = str(synopsis["content"]).strip()

        seen = set()
        for a in soup.select(".list-chapter a[href*='/chapters/']"):
            href = self.absolute_url(a["href"])
            if href in seen:
                continue
            seen.add(href)
            title_tag = a.select_one(".text-bold")
            novel.add_chapter(
                title=(
                    title_tag.get_text(" ", strip=True)
                    if title_tag
                    else a.get_text(" ", strip=True)
                ),
                url=href,
            )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one(".chapter-font")
        chapter.body = self.cleaner.extract_contents(body) if body else ""
