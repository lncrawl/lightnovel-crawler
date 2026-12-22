import json
import logging
from typing import Any, Dict, List, Optional

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)


class LnoriCrawler(SoupTemplate):
    base_url = ["https://lnori.com/"]
    language = "en"
    can_search = True

    def initialize(self) -> None:
        self._book_cache: Dict[str, PageSoup] = {}
        self.cleaner.bad_css.update(
            {
                ".image_full",
                "nav.toc-view",
                "hr.chapter-separator",
            }
        )

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    @staticmethod
    def _ld_json(soup: PageSoup) -> Dict[str, Any]:
        tag = soup.select_one('script#app-data[type="application/ld+json"]') or soup.select_one(
            'script[type="application/ld+json"]'
        )
        if not tag or not tag.string:
            return {}
        try:
            data = json.loads(tag.string)
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    @staticmethod
    def _author_name(author: Any) -> str:
        if isinstance(author, dict):
            return (author.get("name") or "").strip()
        if isinstance(author, list):
            return ", ".join(
                a.get("name", "").strip() for a in author if isinstance(a, dict) and a.get("name")
            )
        return str(author or "").strip()

    def search(self, query: str) -> List[SearchResult]:
        query = query.strip().lower()
        soup = self.scraper.get_soup(self._home() + "library")
        results: List[SearchResult] = []
        for a in soup.select("article.card a.stretched-link"):
            title = (str(a.get("aria-label") or a.get_text(strip=True) or "")).strip()
            if not title or query not in title.lower():
                continue
            article = a.closest("article")
            cover_img = article.select_one("img") if article else None
            results.append(
                SearchResult(
                    title=title,
                    url=self.absolute_url(a["href"]),
                    cover=image_url(self, cover_img) if cover_img else "",
                )
            )
        return results[:20]

    def _add_chapters(
        self,
        novel: Novel,
        book_url: str,
        data: Dict[str, Any],
        soup: PageSoup,
        volume: Optional[int] = None,
    ) -> None:
        for part in data.get("hasPart") or []:
            fragment = (part.get("url") or "").lstrip("#")
            if not fragment:
                continue
            section = soup.select_one(f'section.chapter[id="{fragment}"]')
            if not section or len(section.get_text(strip=True)) < 200:
                continue
            novel.add_chapter(
                title=(part.get("name") or "").strip(),
                url=f"{book_url}#{fragment}",
                volume=volume,
            )

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        data = self._ld_json(soup)

        novel.title = (data.get("name") or "").strip()
        logger.info("Novel title: %s", novel.title)
        novel.author = self._author_name(data.get("author") or "")
        novel.synopsis = data.get("description") or ""
        # JSON-LD "image" is a 1200x630 social card with the title and tags
        # printed over it; the page shows the plain book cover.
        cover = soup.select_one("figure.cover-wrap img")
        novel.cover_url = image_url(self, cover, novel.url) or "" if cover else ""

        genres = data.get("genre")
        if isinstance(genres, str) and genres:
            novel.tags = [tag.strip() for tag in genres.split(",") if tag.strip()]
            logger.info("Novel tags: %s", novel.tags)
        elif isinstance(genres, list):
            novel.tags = [str(g).strip() for g in genres if str(g).strip()]
            if novel.tags:
                logger.info("Novel tags: %s", novel.tags)

        parts = data.get("hasPart") or []
        if any(str(p.get("url", "")).startswith("http") for p in parts):
            for i, book in enumerate(parts, 1):
                book_url = self.absolute_url(book["url"], novel.url)
                book_soup = self.scraper.get_soup(book_url)
                self._book_cache[book_url] = book_soup
                before = len(novel.chapters)
                book_data = self._ld_json(book_soup)
                self._add_chapters(novel, book_url, book_data, book_soup, volume=i)
                if len(novel.chapters) > before:
                    novel.add_volume(
                        id=i,
                        title=(book.get("name") or "").strip(),
                        cover_url=book_data.get("image") or None,
                    )
        else:
            self._book_cache[novel.url] = soup
            self._add_chapters(novel, novel.url, data, soup)

    def download_chapter(self, chapter: Chapter) -> None:
        base, _, fragment = chapter.url.partition("#")
        soup = self._book_cache.get(base)
        if soup is None:
            soup = self.scraper.get_soup(base)
            self._book_cache[base] = soup
        section = soup.select_one(f'section.chapter[id="{fragment}"]') if fragment else None
        if not section:
            section = soup.select_one("section.body-rw")
        chapter.body = self.cleaner.extract_contents(section)
