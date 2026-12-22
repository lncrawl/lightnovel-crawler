import logging
import re
from typing import Iterable, List, Set

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)


class BiXianGeCrawler(SoupTemplate):
    base_url = "https://www.bixiange.top/"
    language = "zh"
    can_search = True

    def search(self, query: str) -> Iterable[SearchResult]:
        response = self.scraper.submit_form(
            f"{self.scraper.origin.rstrip('/')}/e/search/indexpage.php",
            data={
                "keyboard": query.encode("gb2312", "ignore"),
                "show": "title",
                "classid": "0",
            },
        )
        soup = self.scraper.make_soup(response, encoding="gb18030")
        page_url = str(getattr(response, "url", "") or "")
        results: List[SearchResult] = []
        seen: Set[str] = set()
        for a in soup.select("a[href]"):
            href = str(a.get("href") or "")
            title = a.text
            if not title or href in seen:
                continue
            if not re.match(r"^/[a-z0-9]+/\d+$", href):
                continue
            seen.add(href)
            li = a.closest("li")
            result = SearchResult(
                title=title,
                url=self.absolute_url(href, page_url=page_url or None),
            )
            if li:
                cover_url = image_url(self, li.select_one(".cover img"), page_url=page_url or None)
                if cover_url:
                    result["cover"] = cover_url
            results.append(result)
        return results

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        return self.scraper.get_soup(novel.url, encoding="gb18030")

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        h1 = soup.select_one("h1")
        if not h1:
            raise LNException(f"Missing novel title at {novel.url}")
        novel.title = re.sub(r"[（(].*?[)）]\s*$", "", h1.text).strip()
        logger.info("Novel title: %s", novel.title)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        title_tag = soup.select_one("title")
        title_text = title_tag.text if title_tag else ""
        author = re.search(r"作者[:：]\s*([^_|，,]+)", title_text)
        if author:
            novel.author = author.group(1).strip()
        logger.info("Novel author: %s", novel.author)

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = soup.select_one(".info-left .cover img")
        if cover and cover.get("src"):
            novel.cover_url = self.absolute_url(str(cover.get("src")))

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        synopsis = soup.select_one(".descInfo")
        if synopsis:
            novel.synopsis = self.cleaner.extract_contents(synopsis)

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        categories = [
            a.text
            for a in soup.select(".sNav a")
            if re.match(r"^/[a-z0-9]+/$", str(a.get("href") or ""))
        ]
        if categories:
            novel.tags = categories

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        # chapters are /<section>/<novel id>/<n>.html or
        # /<section>/<novel id>/index/<n>.html; the "在线阅读" button also points
        # to chapter 1. Novel URLs come as /<section>/<id>.html or /<section>/<id>.
        book = re.search(r"/([a-z0-9]+)/(\d+)(?:\.html)?$", novel.url)
        seen: Set[str] = set()
        for a in soup.select("a[href]"):
            href = str(a["href"])
            title = a.text
            if not book or not title or title == "在线阅读" or href in seen:
                continue
            if not re.match(rf"^/{book.group(1)}/{book.group(2)}/(?:index/)?\d+\.html$", href):
                continue
            seen.add(href)
            novel.add_chapter(title=title, url=self.absolute_url(href))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter), encoding="gb18030")
        contents = soup.select_one("#mycontent") or soup.select_one(".content")
        if not contents:
            raise LNException(f"Missing chapter body at {chapter.url}")
        # the site puts empty <p></p> spacers between paragraphs
        for p in contents.select("p"):
            if not p.text:
                p.decompose()
        self.cleaner.clean_contents(contents)
        chapter.body = str(contents)
