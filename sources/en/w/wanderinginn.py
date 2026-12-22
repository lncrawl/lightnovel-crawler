# -*- coding: utf-8 -*-
from html import unescape
import logging
from typing import Iterable, Optional
from urllib.parse import quote

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult

logger = logging.getLogger(__name__)

# Site-wide post tags that describe the format, not the story.
_NOT_TAGS = {"writing", "web novel", "web serial"}


class WanderingInnCrawler(CrawlerTemplate):
    base_url = "https://wanderinginn.com/"
    language = "en"
    can_search = True

    _writing_category: Optional[int] = None

    def _title(self, rendered: str) -> str:
        # WP returns titles HTML-escaped ("&#8212;").
        return self.cleaner.clean_text(unescape(rendered))

    def _ensure_category(self) -> None:
        if self._writing_category is None:
            cats = self.scraper.get_json(
                f"{self.base_url[0]}wp-json/wp/v2/categories?slug=writing&_fields=id,name"
            )
            self._writing_category = cats[0]["id"] if cats else 349

    def _chapters_url(self, params: str = "") -> str:
        self._ensure_category()
        base = f"{self.base_url[0]}wp-json/wp/v2/posts"
        return f"{base}?categories={self._writing_category}&{params}"

    def search(self, query: str) -> Iterable[SearchResult]:
        posts = self.scraper.get_json(
            self._chapters_url(f"search={quote(query)}&per_page=10&_fields=id,title,link")
        )
        return [
            SearchResult(
                title=self._title(p["title"]["rendered"]),
                url=p["link"],
                info="The Wandering Inn",
            )
            for p in posts
        ]

    def read_novel(self, novel: Novel) -> None:
        novel.edition = "Web Novel"
        self._ensure_category()

        novel.title = "The Wandering Inn"
        novel.author = "pirateaba"

        soup = self.scraper.get_soup(self.base_url[0])
        # The home page image is a "buy the paperback books" banner, not the cover.
        cover = soup.select_one('meta[property="og:image"]')
        if cover and "printWebBanner" not in str(cover.get("content") or ""):
            novel.cover_url = str(cover.get("content") or "")
        desc = soup.select_one('meta[property="og:description"]')
        if desc:
            novel.synopsis = str(desc.get("content", "") or "")

        # The site tags its story posts; drop one-off noise tags.
        try:
            tags = self.scraper.get_json(
                f"{self.base_url[0]}wp-json/wp/v2/tags?per_page=100"
                "&orderby=count&order=desc&_fields=name,count"
            )
            novel.tags = [
                tag["name"]
                for tag in tags
                if tag.get("count", 0) >= 10 and tag["name"].lower() not in _NOT_TAGS
            ]
        except Exception:
            logger.warning("Failed to fetch Wandering Inn tags", exc_info=True)
        logger.info("Novel tags: %s", novel.tags)

        page = 1
        while True:
            response = self.scraper.get(
                self._chapters_url(
                    f"per_page=100&order=asc&orderby=date&page={page}&_fields=id,title,link"
                )
            )
            for post in response.json():
                novel.chapters.append(
                    Chapter(
                        id=len(novel.chapters) + 1,
                        wp_id=post["id"],
                        title=self._title(post["title"]["rendered"]),
                        url=post["link"],
                    )
                )
            total_pages = int(response.headers.get("X-WP-TotalPages", "1") or 1)
            if page >= total_pages:
                break
            page += 1

    def download_chapter(self, chapter: Chapter) -> None:
        post = self.scraper.get_json(
            "{}wp-json/wp/v2/posts/{}?_fields=content".format(
                self.base_url[0], chapter.get("wp_id") or chapter["wp_id"]
            )
        )
        soup = self.scraper.make_soup(post["content"]["rendered"])
        body = soup.select_one("body") or soup
        for a in body.select("a"):
            if a.get_text(strip=True) in ("Next Chapter", "Previous Chapter", "Index"):
                a.decompose()
        # Spacer paragraphs (a lone space or &nbsp;) only add blank lines.
        for p in body.select("p"):
            if not p.get_text(strip=True) and not p.find("img"):
                p.decompose()
        chapter.body = self.cleaner.extract_contents(body)
