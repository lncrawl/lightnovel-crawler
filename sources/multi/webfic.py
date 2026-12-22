import json
import logging
import re
from typing import Any, Dict, List

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.utils.source_tools import require

logger = logging.getLogger(__name__)
_BASE = "https://www.webfic.com"


class Webfic(CrawlerTemplate):
    """
    This site has multilingual novels, though just about all of them are paywalled unfortunately.

    The whole site obfuscates classes via Angular or some type of minifier
    so the only constant HTML comes from display text & HTML IDs
    But luckily all necessary data is stored in a consistent JSON that's always in the same script tag
    """

    base_url = ["https://www.webfic.com/"]
    has_manga = False
    has_mtl = False
    can_search = True

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)

        metadata_json = require(
            soup.select_one("script#__NEXT_DATA__"), "novel metadata", novel.url
        )
        metadata = json.loads(metadata_json.text)

        book = metadata["props"]["pageProps"]["bookInfo"]
        novel.title = book["bookName"]
        novel.cover_url = book.get("cover") or ""
        if "tags" in book:
            novel.tags = book["tags"]
        novel.synopsis = book["introduction"]
        # "author" is empty on most books; the pen name is in "pseudonym"
        novel.author = book["author"] or book.get("pseudonym") or ""
        novel.status = {
            "COMPLETE": NovelStatus.completed.value,
            "ONGOING": NovelStatus.ongoing.value,
        }.get(book.get("writeStatus"), NovelStatus.unknown.value)
        # available_langs = metadata['props']['pageProps']['languages']
        # true_chapter_count = metadata['props']['pageProps']['bookInfo']['chapterCount']

        logger.info("book metadata %s", metadata)

        match = re.match(r"https://www.webfic.com(/?.*)/book_info/(\d+)/.*", novel.url)
        if not match:
            raise ValueError(f"Invalid novel URL: {novel.url}")
        lang, book_id = match.groups()
        novel.language = "en"
        if lang:
            logger.info("Novel is not english, instead is: %s", lang)
            novel.language = lang[1:]

        cinfo_template = f"{_BASE}{lang}/catalog/{book_id}/"
        found_premium = False
        chapters: List[Dict[str, str]] = []
        cinfo_idx = 1

        while not found_premium:
            cinfo_link = f"{cinfo_template}{cinfo_idx}"
            cinfo_soup = self.scraper.get_soup(cinfo_link)
            cinfo_meta = require(
                cinfo_soup.select_one("script#__NEXT_DATA__"),
                "chapter list metadata",
                cinfo_link,
            )
            cinfo_info = json.loads(cinfo_meta.text)
            cinfo_pages = cinfo_info["props"]["pageProps"]["totalPage"]
            cinfo_idx += 1
            # in theory if all chapters are free it should reach here and break out
            if cinfo_idx > cinfo_pages:
                break

            for chap in cinfo_info["props"]["pageProps"]["chapterList"]:
                # ignore premium chapters as they're "app-walled"
                if not chap["unlock"]:
                    found_premium = True
                    break
                # chapter link template https://www.webfic.com/book/<bookid>/<chapid>
                chapters.append(
                    {
                        "url": f"{_BASE}{lang}/book/{book_id}/{chap['id']}",
                        "title": chap["chapterName"],
                    }
                )

        for chapter in chapters:
            novel.add_chapter(
                url=chapter["url"],
                title=chapter["title"],
            )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))

        chapter_metadata = require(
            soup.select_one("script#__NEXT_DATA__"), "chapter data", chapter.url
        )
        chapter_data = json.loads(chapter_metadata.text)
        logger.info("chapeter %s", chapter_data)

        text_lines = chapter_data["props"]["pageProps"]["chapterInfo"]["content"].split("\n")

        # copied straight outta self.cleaner.extract_contents because we lack a TAG...
        # otherwise the output looks very mushed together cause it ignores all the newlines otherwise
        text = "".join(f"<p>{t.strip()}</p>" for t in text_lines if t.strip())
        chapter.body = self.cleaner.remove_bad_texts(text)

    def search(self, query: str) -> List[SearchResult]:
        query_simple_encoded = query.replace(" ", "+")
        soup = self.scraper.get_soup(f"{_BASE}/search?searchValue={query_simple_encoded}")
        results: List[SearchResult] = []

        metadata_json = require(soup.select_one("script#__NEXT_DATA__"), "search metadata")
        metadata = json.loads(metadata_json.text)
        logger.info("search results metadata: %s", metadata)

        data = metadata["props"]["pageProps"]
        novels = data["total"]
        pages = data["pages"]

        # 0 novels -> nothing found
        if not novels:
            return []

        for page_idx in range(pages):
            page = 1 + page_idx
            soup_page = self.scraper.get_soup(
                f"{_BASE}/search/{page}?searchValue={query_simple_encoded}"
            )
            m_page_json = require(soup_page.select_one("script#__NEXT_DATA__"), "search metadata")
            m_page = json.loads(m_page_json.text)
            data_page = m_page["props"]["pageProps"]

            for novel in data_page["bookList"]:
                novel_id = novel["bookId"]
                novel_title = novel["bookName"]
                novel_uri_name = novel["replacedBookName"]
                novel_info = {
                    "Ratings": novel["ratings"],
                    "Chapters": novel["chapterCount"],
                    "Status": novel["writeStatus"],
                    "Premium": self.premium_idx_to_text(novel["free"]),
                    "Audience": novel["targetAudience"],
                }
                results.append(
                    SearchResult(
                        title=novel_title,
                        url=f"{_BASE}/book_info/{novel_id}/all/{novel_uri_name}",
                        info=" | ".join(f"{key}: {value}" for key, value in novel_info.items()),
                        cover=self.absolute_url(novel.get("cover")),
                    )
                )
        return results

    @staticmethod
    def premium_idx_to_text(idx: Any) -> str:
        if idx == 2:
            return "Partial Paywall"
        return "Unknown"
