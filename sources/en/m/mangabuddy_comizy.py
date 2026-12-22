import json
import logging
import re
from typing import Any, Dict, List

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
    parse_status,
)

logger = logging.getLogger(__name__)

search_url = "%ssearch?q=%s"


class MangaBuddyComizyCrawler(CrawlerTemplate):
    has_manga = True
    base_url = ["https://comizy.io/"]
    language = "en"
    can_search = True

    @staticmethod
    def __next_data(soup: Any) -> Dict[str, Any]:
        tag = soup.find("script", id="__NEXT_DATA__")
        if not tag or not tag.string:
            return {}
        try:
            data = json.loads(tag.string).get("props", {}).get("pageProps", {})
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def search(self, query: str) -> List[SearchResult]:
        query = query.lower().replace(" ", "+")
        soup = self.scraper.get_soup(search_url % (self._home(), query))
        page = self.__next_data(soup)

        results: List[SearchResult] = []
        for book in page.get("ssrItems") or []:
            cover = book.get("cover")
            results.append(
                SearchResult(
                    title=book["name"].strip(),
                    url=self.absolute_url(book["url"]),
                    cover=self.absolute_url(cover) if cover else None,
                )
            )
        return results

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        page = self.__next_data(soup)
        manga = page.get("initialManga") or {}

        novel.title = manga.get("name", "").strip()
        logger.info("Novel title: %s", novel.title)

        cover = manga.get("cover")
        if cover:
            novel.cover_url = self.absolute_url(cover, novel.url)
        logger.info("Novel cover: %s", novel.cover_url)

        novel.author = ", ".join([a["name"].strip() for a in manga.get("authors") or []])
        logger.info("Novel author: %s", novel.author)

        # The summary ends with store links ("[Original Webtoon](...)",
        # "Official Translations"), which are not part of the blurb.
        summary = manga.get("summary") or ""
        novel.synopsis = re.split(
            r"\n\s*(?:\[Original |\*\*Official Translations)", summary, maxsplit=1
        )[0].strip()

        novel.status = (
            parse_status(str(manga.get("status") or "").strip().lower())
            or NovelStatus.unknown.value
        )
        novel.is_adult = bool(manga.get("isAdult"))

        novel.tags = [g["name"].strip() for g in manga.get("genres") or []]

        novel.alternative_titles = [
            a["name"].strip()
            for a in manga.get("altNames") or []
            if a.get("name") and a["name"].strip() != novel.title
        ]

        chapters = manga.get("chapters") or []
        if manga.get("id"):
            api_url = page.get("siteConfig", {}).get("apiUrl")
            if api_url:
                data = self.scraper.get_json(
                    f"{api_url}/titles/{manga['id']}/chapters?cv={manga.get('cv', '')}"
                )
                chapters = (data.get("data") or {}).get("chapters") or chapters

        for chapter in reversed(chapters):
            novel.add_chapter(
                title=chapter["name"].strip(),
                url=self.absolute_url(chapter["url"], novel.url),
            )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        page = self.__next_data(soup)
        images = (page.get("initialChapter") or {}).get("images") or []

        image_urls = [f'<img src="{img}">' for img in images]

        chapter.body = "<p>" + "</p><p>".join(image_urls) + "</p>"
