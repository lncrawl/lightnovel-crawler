"""wenku8.net - 轻小说文库, Chinese light-novel library.

Novel pages (/book/<id>.htm), catalog
(/novel/<id//1000>/<id>/index.htm with td.vcss volume rows and td.ccss chapter
rows) and chapter pages (/novel/<d>/<id>/<cid>.htm, body in #content) are
readable anonymously. Search and listings redirect anonymous visitors to the
login page, so search returns nothing.
"""

import logging
import re
from typing import Iterable, List
from urllib.parse import urljoin

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)


class Wenku8Crawler(SoupTemplate):
    base_url = [
        "https://www.wenku8.net/",
        "https://www.wenku8.com/",
    ]
    language = "zh"
    can_search = False

    # -- helpers ------------------------------------------------------- #

    @staticmethod
    def _book_id(url: str) -> str:
        match = re.search(r"/book/(\d+)\.htm", url or "")
        if not match:
            match = re.search(r"/novel/\d+/(\d+)/", url or "")
        return match.group(1) if match else ""

    def _catalog_url(self, book_id: str) -> str:
        home = self.scraper.origin.rstrip("/") + "/"
        return f"{home}novel/{int(book_id) // 1000}/{book_id}/index.htm"

    @staticmethod
    def _info_text(soup: PageSoup) -> str:
        node = soup.select_one("#content")
        return node.text if node else ""

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        """Search is behind a login on this site; anonymous visitors get no results."""
        logger.info("wenku8 search requires a logged-in account; returning no results")
        return []

    # -- novel info ---------------------------------------------------- #

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        content = soup.select_one("#content")
        if not content:
            raise LNException("Novel info block not found")
        first_table = content.select_one("table")
        head = first_table.text if first_table else ""
        match = re.match(r"(.+?)\s*\[", head)
        title = (match.group(1) if match else head).strip()
        if not title:
            title_tag = soup.select_one("title")
            title = title_tag.text.split(" - ")[0] if title_tag else ""
        novel.title = title

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        book_id = self._book_id(novel.url)
        cover = soup.select_one(f"img[src*='/image/'][src*='{book_id}s.jpg']")
        if not cover:
            cover = soup.select_one("img[src*='/image/']")
        if cover and cover.get("src"):
            novel.cover_url = self.absolute_url(cover["src"])

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        text = self._info_text(soup)
        match = re.search(r"小说作者：(.*?)(?=\s+(?:文章状态|最后更新|全文长度)：|$)", text)
        if match and match.group(1).strip():
            novel.author = match.group(1).strip()

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        text = self._info_text(soup)
        match = re.search(r"文章状态：(\S+)", text)
        status = match.group(1) if match else ""
        if "完结" in status:
            novel.status = "Completed"
        elif "连载" in status:
            novel.status = "Ongoing"

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        text = self._info_text(soup)
        tags: List[str] = []
        category = re.search(r"文库分类：(\S+)", text)
        if category:
            tags.append(category.group(1))
        match = re.search(r"作品Tags：(.*?)(?=\s+作品热度|\s+最近章节|$)", text)
        if match:
            tags += [t for t in match.group(1).split() if t]
        novel.tags = list(dict.fromkeys(tags))

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        content = soup.select_one("#content")
        synopsis = ""
        if content and content.tag is not None:
            label = content.tag.find(string=re.compile(r"内容简介"))
            if label is not None:
                parent = label.find_parent("td") or label.parent
                if parent is not None:
                    synopsis = parent.get_text(" ", strip=True).split("内容简介：", 1)[-1]
                    synopsis = re.split(r"\s+阅读\s+小说目录", synopsis, maxsplit=1)[0]
        if not synopsis.strip():
            meta = soup.select_one('meta[property="og:description"], meta[name="description"]')
            if meta and meta.get("content"):
                synopsis = str(meta["content"])
        novel.synopsis = synopsis.strip()

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        book_id = self._book_id(novel.url)
        if not book_id:
            raise LNException(f"Missing novel id in {novel.url}")
        catalog_url = self._catalog_url(book_id)
        catalog = self.scraper.get_soup(catalog_url)

        volume = None
        for cell in catalog.select("td.vcss, td.ccss"):
            if "vcss" in str(cell.get("class") or "").split():
                volume = Volume(id=len(novel.volumes) + 1, title=cell.text)
                novel.volumes.append(volume)
                continue
            link = cell.select_one("a[href]")
            if not link:
                continue
            if volume is None:
                volume = Volume(id=1, title="")
                novel.volumes.append(volume)
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=urljoin(catalog_url, str(link["href"])),
                    title=link.text,
                    volume=volume.id,
                )
            )
        logger.info(f"Found {len(novel.volumes)} volumes, {len(novel.chapters)} chapters")

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("#content")
        if not body:
            chapter.body = ""
            return
        for junk in body.select("ul, #contentdp"):
            junk.decompose()
        chapter.body = self.cleaner.extract_contents(body)
