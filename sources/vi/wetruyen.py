"""WeTruyen (wetruyen.com) - Vietnamese web novel reader (TruyenFull family).

Server-rendered HTML, no login. Novel keys look like ``<slug>.<numeric id>``.
The novel page lists 50 chapters per page (``<novel>/trang-N/#chapter-list``).
Chapter text lives in ``div#chapter-c``. ``truyencom.com`` and ``dtruyen.com``
serve the same catalogue.
"""

import logging
import re
from typing import Iterable, List
import unicodedata
from urllib.parse import quote_plus

from bs4 import Comment
from bs4.element import NavigableString

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_NOVEL_URL_RE = re.compile(r"^(https?://[^/]+/[^/?#]+?\.\d+)(?:/|$)")
_TRANG_RE = re.compile(r"/trang-(\d+)/")
# Site-name credit appended to the end of some chapter bodies,
# e.g. "...truyen full, truyenfull, truyenfullvn, truyenfulllive" or "truyenfull,truyenfull.com".
_WATERMARK_RE = re.compile(r"\s*(?:truyen\s?full(?:vn|live|\.com)?[\s,.]*)+\s*$", re.IGNORECASE)
# Intro sentence the site generates in front of some synopses.
_SYNOPSIS_INTRO = "Các bạn đang đọc truyện"


def _clean(text: str) -> str:
    return " ".join(text.split())


class WeTruyenCrawler(SoupTemplate):
    base_url = [
        "https://wetruyen.com/",
        "https://truyencom.com/",
        "https://dtruyen.com/",
    ]
    language = "vi"
    has_mtl = False
    can_search = True

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}tim-kiem/?tukhoa={quote_plus(query)}")
        results: List[SearchResult] = []
        for row in soup.select("div.list-truyen div.row[itemscope]"):
            a = row.select_one("h3 a")
            if not a or not a.get("href"):
                continue
            cover = row.select_one("[data-desk-image]")
            cover_url = (
                self.absolute_url(str(cover.get("data-desk-image")))
                if cover and cover.get("data-desk-image")
                else ""
            )
            results.append(
                SearchResult(
                    title=_clean(a.get_text()),
                    url=self.absolute_url(a["href"]),
                    cover=cover_url,
                )
            )
        return results

    @staticmethod
    def __novel_base(url: str) -> str:
        match = _NOVEL_URL_RE.match(url)
        if not match:
            raise LNException(f"No WeTruyen novel id in url: {url}")
        return match.group(1) + "/"

    @staticmethod
    def __info_value(soup: PageSoup, label: str) -> str:
        """Return the value of the ``div.info`` row whose label matches."""
        for div in soup.select("div.info > div"):
            h3 = div.find("h3")
            if not h3:
                continue
            head = _clean(h3.get_text())
            if head.rstrip(":").strip().lower() != label:
                continue
            value = _clean(div.get_text(" "))
            return value[len(head) :].strip() if value.startswith(head) else value
        return ""

    @staticmethod
    def __page_count(soup: PageSoup) -> int:
        pages = [1]
        for a in soup.select("ul.pagination a[href]"):
            match = _TRANG_RE.search(str(a["href"]))
            if match:
                pages.append(int(match.group(1)))
        return max(pages)

    def __collect_chapters(self, soup: PageSoup, novel: Novel) -> None:
        seen = {c.url for c in novel.chapters}
        for a in soup.select("div#list-chapter ul.list-chapter li a[href]"):
            url = self.absolute_url(a["href"])
            if url in seen:
                continue
            seen.add(url)
            novel.add_chapter(
                volume=1,
                url=url,
                title=_clean(a.get_text()),
            )

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        base = self.__novel_base(novel.url)
        soup = self.scraper.get_soup(base)

        title = soup.select_one('h1.title[itemprop="name"]') or soup.select_one("h1.title")
        if title:
            novel.title = _clean(title.get_text())
        logger.info("Novel title: %s", novel.title)

        authors = [_clean(a.get_text()) for a in soup.select('div.info a[itemprop="author"]')]
        novel.author = ", ".join(dict.fromkeys(x for x in authors if x))
        logger.info("Novel author: %s", novel.author)

        cover = soup.select_one('img[itemprop="image"]')
        if cover:
            src = cover.get("data-mb") or cover.get("data-pc") or cover.get("src")
            if src:
                novel.cover_url = self.absolute_url(src)
        logger.info("Novel cover: %s", novel.cover_url)

        novel.tags = list(
            dict.fromkeys(
                _clean(a.get_text())
                for a in soup.select('div.info a[itemprop="genre"]')
                if _clean(a.get_text())
            )
        )
        logger.info("Novel tags: %s", novel.tags)

        desc = soup.select_one('div.desc-text[itemprop="description"]') or (
            soup.select_one("div.desc-text")
        )
        if desc:
            root = desc.tag
            if root is not None:
                for text in list(root.find_all(string=True)):
                    # Site text mixes decomposed accents and no-break spaces: normalize first.
                    if unicodedata.normalize("NFC", _clean(str(text))).startswith(_SYNOPSIS_INTRO):
                        text.extract()
            novel.synopsis = self.cleaner.extract_contents(desc)

        status_text = self.__info_value(soup, "trạng thái").lower()
        if "full" in status_text or "hoàn" in status_text:
            novel.status = NovelStatus.completed.value
        elif "đang" in status_text:
            novel.status = NovelStatus.ongoing.value
        logger.info("Novel status: %s", novel.status)

        # Volumes: none on this site, chapters form a flat list.
        novel.add_volume(title="Volume 1")
        self.__collect_chapters(soup, novel)
        page_count = self.__page_count(soup)
        logger.info("Chapter list pages: %d", page_count)
        if page_count > 1:
            for page in range(2, page_count + 1):
                page_soup = self.scraper.get_soup(f"{base}trang-{page}/")
                self.__collect_chapters(page_soup, novel)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("div#chapter-c.chapter-c") or soup.select_one("#chapter-c")
        if not body:
            chapter.body = ""
            return
        for bad in body.select("script, ins, div[class*='ads']"):
            bad.decompose()
        root = body.tag
        if root is not None:
            for text in list(root.find_all(string=True)):
                if isinstance(text, Comment) or text.find_parent(["script", "style"]):
                    continue
                cleaned = _WATERMARK_RE.sub("", text)
                if cleaned == text:
                    continue
                if cleaned.strip():
                    text.replace_with(NavigableString(cleaned))
                else:
                    text.extract()
        chapter.body = self.cleaner.extract_contents(body)
