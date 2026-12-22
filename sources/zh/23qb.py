import logging
from urllib.parse import quote

from lncrawl.core import Novel, PageSoup, SoupTemplate

logger = logging.getLogger(__name__)

SITE = "https://www.23qb.net"


class Qb23Crawler(SoupTemplate):
    base_url = "https://www.23qb.net/"
    language = "zh"
    can_search = True

    search_item_list_selector = ".module-search-item"
    search_item_title_selector = "h3 a"
    search_item_url_selector = "h3 a"
    search_item_info_selector = ".novel-info-item"
    chapter_body_selector = ".article-content"

    def build_search_url(self, query: str) -> str:
        return f"{SITE}/search.html?searchkey={quote(query)}"

    def parse_search_item_info(self, soup: PageSoup) -> str:
        tag = soup.select_one(".novel-info-item")
        return tag.text[:80] if tag else ""

    @staticmethod
    def _meta(soup: PageSoup, prop: str) -> str:
        tag = soup.select_one(f'meta[property="{prop}"]')
        return str(tag.get("content") or "").strip() if tag else ""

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

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        read_url = self._meta(soup, "og:novel:read_url")
        catalog_url = read_url or f"{novel.url.rstrip('/')}/catalog"
        cat_soup = self.scraper.get_soup(catalog_url)
        for a in cat_soup.select("a.module-row-text[href]"):
            href = str(a.get("href") or "")
            if not href.startswith("/book/"):
                continue
            title = str(a.get("title") or a.text or f"Chapter {len(novel.chapters) + 1}").strip()
            novel.add_chapter(title=title, url=self.absolute_url(href))
