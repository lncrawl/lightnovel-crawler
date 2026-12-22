import logging
import re
from typing import Iterable, List

from lncrawl.core import Chapter, Novel, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)


class IsotlsCrawler(Crawler):
    base_url = [
        "https://isotls.com/",
        "https://www.isotls.com/",
    ]
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self._home()}novels/")
        query = query.lower()
        results: List[SearchResult] = []
        for a in soup.select("a[href]"):
            href = str(a.get("href") or "").split("?")[0]
            if not re.match(r"^/novel/[0-9a-f]+/?$", href):
                continue
            title = a.get_text(strip=True)
            if title and query in title.lower():
                results.append(
                    SearchResult(
                        title=title,
                        url=self.absolute_url(href),
                        cover=image_url(self, a.select_one("img")),
                    )
                )
        return results[:10]

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)

        possible_cover = soup.select_one("img.novel-cover") or soup.select_one(
            'meta[property="og:image"]'
        )
        if possible_cover:
            novel.cover_url = self.absolute_url(
                str(possible_cover.get("src") or possible_cover.get("content") or "")
            )

        possible_title = soup.select_one('meta[property="og:title"]')
        if not possible_title:
            raise LNException(f"Missing novel title at {novel.url}")
        novel.title = str(possible_title.get("content") or "")

        possible_author = soup.select_one('meta[name="twitter:data1"]')
        if possible_author:
            novel.author = str(possible_author.get("content") or "")

        synopsis = soup.select_one("#synopsis .flow-md") or soup.select_one("#synopsis")
        if synopsis:
            novel.synopsis = self.cleaner.extract_contents(synopsis)

        for a in soup.select("main section:nth-child(3) nav ul li a"):
            title = a.get_text(strip=True)
            prefix = f"{novel.title} - "
            title = title.removeprefix(prefix)
            novel.add_chapter(
                title=title,
                url=self.absolute_url(str(a.get("href") or "")),
            )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        contents = soup.select_one("div.content")
        chapter.body = self.cleaner.extract_contents(contents)

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
