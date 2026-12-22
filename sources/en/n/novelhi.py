# -*- coding: utf-8 -*-
import codecs
import logging
import re
from typing import Iterable
from urllib.parse import quote

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.utils.source_tools import require

logger = logging.getLogger(__name__)


class NovelHiCrawler(CrawlerTemplate):
    base_url = [
        "https://www.novelhi.com/",
        "https://novelhi.com/",
    ]
    language = "en"
    can_search = True

    def search(self, query: str) -> Iterable[SearchResult]:
        data = self.scraper.get_json(
            f"{self.base_url[0]}book/searchBookListWithShelfState"
            f"?curr=1&limit=10&keyword={quote(query)}"
        )
        results: list[SearchResult] = []
        for item in (data.get("data") or {}).get("list", []):
            pic = item.get("picUrl")
            results.append(
                SearchResult(
                    title=str(item.get("bookName") or ""),
                    url=self.absolute_url(f"/book/{item['id']}.html", page_url=self.base_url[0]),
                    info="Latest: {}".format(item.get("lastIndexName", "")),
                    cover=self.absolute_url(str(pic), page_url=self.base_url[0]) if pic else None,
                )
            )
        return results

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)

        book_id_tag = require(soup.select_one("input#bookId"), "book id", novel.url)
        book_id = str(book_id_tag["value"])

        title_tag = require(soup.select_one(".book_info h1"), "novel title", novel.url)
        novel.title = title_tag.text.strip()
        logger.info("Novel title: %s", novel.title)

        cover_tag = soup.select_one("a.book_cover img.cover")
        if cover_tag:
            novel.cover_url = self.absolute_url(
                str(cover_tag.get("data-src") or cover_tag.get("src") or "")
            )
        logger.info("Novel cover: %s", novel.cover_url)

        for span in soup.select(".book_info ul.list span.item"):
            text = span.get_text()
            if text.strip().startswith("Author"):
                author = span.find("em")
                if author:
                    novel.author = author.text.strip()
            elif text.strip().startswith("Status"):
                value = span.get_text(" ", strip=True).lower()
                if "completed" in value:
                    novel.status = "Completed"
                elif "hiatus" in value:
                    novel.status = "Hiatus"
                elif "ongoing" in value:
                    novel.status = "Ongoing"
        logger.info("Novel author: %s", novel.author)

        synopsis_tag = soup.select_one(".detail-desc") or soup.select_one(".intro_txt")
        if synopsis_tag:
            novel.synopsis = synopsis_tag.get_text("\n", strip=True)
        logger.info("Novel synopsis: %s", novel.synopsis)

        try:
            genres = self.scraper.get_json(
                f"{self.base_url[0]}book/queryBookGenre?bookId={book_id}"
            )
            novel.tags = [str(item["genreName"]) for item in (genres.get("data") or [])]
        except Exception:
            logger.warning("Failed to parse novel tags", exc_info=True)
        logger.info("Novel tags: %s", novel.tags)

        canonical_tag = soup.select_one("input#canonicalNovelPath")
        novel_path = str(canonical_tag["value"] if canonical_tag else novel.url)
        novel_path = novel_path.rstrip("/")

        data = self.scraper.get_json(
            f"{self.base_url[0]}book/queryIndexList?bookId={book_id}&curr=1&limit=50000"
        )
        for item in reversed((data.get("data") or {}).get("list", [])):
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=str(item.get("indexName") or ""),
                    url=self.absolute_url(f"{novel_path}/{item['indexNum']}"),
                )
            )

    @staticmethod
    def _decode_rot13_text(content: str) -> str:
        return re.sub(
            r"(?<=>)[^<]+(?=<)",
            lambda m: codecs.decode(m.group(0), "rot13"),
            content,
        )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))

        path_tag = soup.select_one("input#chapterContentPath")
        token_tag = soup.select_one("input#chapterContentToken")
        if not path_tag or not token_tag:
            logger.warning("Chapter content is not available: %s", chapter.url)
            chapter.body = ""
            return

        data = self.scraper.get_json(
            self.absolute_url(str(path_tag["value"])) + "?token=" + str(token_tag["value"]),
            headers={"X-Requested-With": "XMLHttpRequest", "Referer": chapter.url},
        )
        payload = data.get("data") or {}
        content = str(payload.get("content") or "")
        if payload.get("fontObfuscation"):
            content = self._decode_rot13_text(content)

        content = re.sub(r"<sent id=[^>]*NOVELHI_SENT_CLOSE>", "", content)

        body = self.scraper.make_soup(content)
        paragraphs = body.select("sent")
        if not paragraphs:
            chapter.body = self.cleaner.extract_contents(body)
            return
        chapter.body = "".join(f"<p>{p.text.strip()}</p>" for p in paragraphs)
