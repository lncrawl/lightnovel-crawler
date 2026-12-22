import logging
import re
from typing import Iterable, List, Set, Tuple

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.utils.source_tools import require

logger = logging.getLogger(__name__)


class Zw256Crawler(SoupTemplate):
    base_url = ["https://www.256wx.org/"]
    language = "zh"
    can_search = True
    chapter_body_selector = "div.book_con#nr1"

    @staticmethod
    def _novel_id(url: str) -> str:
        match = re.search(r"/read/(\d+)", url)
        match = require(match, "novel id", url)
        return match.group(1)

    @staticmethod
    def _split_title_author(text: str) -> Tuple[str, str]:
        if "作者：" in text:
            title, _, author = text.partition("作者：")
            return title.strip(), author.strip()
        return text.strip(), ""

    def _parse_listing(self, soup: PageSoup, page_url: str = "") -> List[SearchResult]:
        results: List[SearchResult] = []
        for a in soup.select("h3 a[href*='/read/']"):
            title, author = self._split_title_author(a.get_text(" ", strip=True))
            if not title:
                continue
            results.append(
                SearchResult(
                    title=title,
                    url=self.absolute_url(a["href"], page_url=page_url or None),
                    info=f"作者：{author}" if author else "",
                )
            )
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        """Searches the first result page only (the site's own search form)."""
        response = self.scraper.submit_form(
            f"{self.scraper.origin.rstrip('/')}/e/search/",
            data={
                "keyboard": query,
                "show": "title,writer",
                "tempid": "1",
                "tbname": "article",
            },
        )
        soup = self.scraper.make_soup(response)
        page_url = str(getattr(response, "url", "") or "")
        return self._parse_listing(soup, page_url)

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        url = f"{self.scraper.origin.rstrip('/')}/read/{self._novel_id(novel.url)}/"
        return self.scraper.get_soup(url)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = soup.select_one("h1#nr_title")
        novel.title = title.text if title else ""
        logger.info("Novel title: %s", novel.title)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        author = soup.select_one("h1#nr_title + span")
        if author:
            novel.author = author.text.replace("作者：", "", 1)
        logger.info("Novel author: %s", novel.author)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        parts: List[str] = []
        for p in soup.select("#nr_history p"):
            classes = p.attrs.get("class") or []
            if isinstance(classes, str):
                classes = classes.split()
            if "ztread" in classes or "txtread" in classes:
                continue
            text = p.text
            # The blurb follows "<title>作者：<author>简介：" in the same paragraph.
            if "简介：" in text:
                text = text.split("简介：", 1)[1].strip()
            if text:
                parts.append(text)
        if parts:
            novel.synopsis = "\n".join(parts)

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        tags: List[str] = []
        for a in soup.select("#nr_history p.ztread a[title]"):
            tag_text = str(a.get("title") or "").strip()
            if tag_text and tag_text not in tags:
                tags.append(tag_text)
        if tags:
            novel.tags = tags

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        novel.add_volume(id=1, title="Volume 1")
        seen: Set[str] = set()
        for a in soup.select("ul#nr1 a[href*='/read/']"):
            url = self.absolute_url(a["href"])
            if not url or url in seen:
                continue
            seen.add(url)
            novel.add_chapter(
                volume=1,
                title=f"第{len(novel.chapters) + 1}页",
                url=url,
            )
        logger.info("Found %d reading pages", len(novel.chapters))

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            logger.warning("No reading-page body container at %s", chapter.url)
            chapter.body = ""
            return
        # Drop the in-body page navigation (目录 / 下一页 / 尾页) and any scripts or ads.
        soup.decompose("ul, script, style, ins, iframe")
        chapter.body = self.cleaner.extract_contents(soup)
