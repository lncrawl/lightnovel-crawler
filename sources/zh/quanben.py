import logging
from typing import Iterable, List, Set
from urllib.parse import quote, urlparse

from lncrawl.core import Novel, PageSoup, SearchResult, SoupTemplate

logger = logging.getLogger(__name__)


class QuanbenCrawler(SoupTemplate):
    base_url = "https://www.quanben.io/"
    language = "zh"
    can_search = True
    chapter_body_selector = ".articlebody"

    @staticmethod
    def _meta(soup: PageSoup, prop: str) -> str:
        tag = soup.select_one(f'meta[property="{prop}"]')
        return str(tag.get("content") or "").strip() if tag else ""

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(
            f"{self.scraper.origin.rstrip('/')}/index.php?c=book&a=search&keywords={quote(query)}"
        )
        results: List[SearchResult] = []
        for item in soup.select(".list2[itemtype='http://schema.org/Book']"):
            a = item.select_one("h3 a")
            if not a:
                continue
            results.append(
                SearchResult(
                    title=a.text,
                    url=self.absolute_url(a["href"]),
                )
            )
        return results

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        return self.scraper.get_soup(novel.url)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        novel.title = self._meta(soup, "og:novel:book_name") or self._meta(soup, "og:title")
        logger.info("Novel title: %s", novel.title)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        novel.author = self._meta(soup, "og:novel:author")

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = self._meta(soup, "og:image")
        if cover:
            novel.cover_url = self.absolute_url(cover)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        novel.synopsis = self._meta(soup, "og:description")

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        category = self._meta(soup, "og:novel:category")
        if category:
            novel.tags = [category]

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        path = urlparse(novel.url).path.strip("/")
        list_url = f"{self.scraper.origin.rstrip('/')}/amp/{path}/list.html"
        list_soup = self.scraper.get_soup(list_url)
        seen: Set[str] = set()
        for a in list_soup.select(f"a[href*='/amp/{path}/']"):
            href = str(a["href"])
            if not href.rstrip("/").endswith(".html"):
                continue
            url = self.absolute_url(href, page_url=list_url)
            if url in seen:
                continue
            seen.add(url)
            novel.add_chapter(
                title=a.text or f"Chapter {len(novel.chapters) + 1}",
                url=url,
            )
