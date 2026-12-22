import logging
import re
from typing import List

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult

logger = logging.getLogger(__name__)


class PowanjuanCrawler(CrawlerTemplate):
    base_url = [
        "https://powanjuan.cc/",
        "https://www.powanjuan.cc/",
    ]
    language = "zh"
    can_search = True

    def search(self, query: str) -> List[SearchResult]:
        response = self.scraper.submit_form(
            self.absolute_url("/e/search/index.php"),
            data={
                "keyboard": query.encode("gb2312", "ignore"),
                "show": "title",
                "classid": "0",
            },
        )
        soup = self.scraper.make_soup(response, encoding="gb18030")
        results: List[SearchResult] = []
        seen = set()
        for a in soup.select("a[href]"):
            href = a.get("href", "")
            title = a.get_text(strip=True)
            if not title or href in seen:
                continue
            if not re.match(r"^/[a-z0-9]+/\d+$", str(href or "")):
                continue
            seen.add(href)
            results.append(SearchResult(title=title, url=self.absolute_url(href)))
        return results

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url, encoding="gb18030")

        h1 = soup.select_one("h1")
        if h1:
            novel.title = re.sub(r"[（(].*?[)）]\s*$", "", h1.get_text(strip=True)).strip()
        logger.info("Novel title: %s", novel.title)

        author = re.search(
            r"作者[:：]?\s*([^_|，,]+)",
            (soup.title.get_text(strip=True) if soup.title else ""),
        )
        if author:
            novel.author = author.group(1).strip()
        logger.info("Novel author: %s", novel.author)

        synopsis = soup.select_one(".descInfo")
        if synopsis:
            novel.synopsis = self.cleaner.extract_contents(synopsis)

        categories = [
            a.get_text(strip=True)
            for a in soup.select(".sNav a")
            if re.match(r"^/[a-z0-9]+/$", str(a.get("href", "") or ""))
        ]
        if categories:
            novel.tags = categories

        seen = set()
        for a in soup.select("a[href]"):
            href = a["href"]
            if not re.search(r"/view/\d+-\d+-\d+\.html$", str(href)):
                continue
            # The "在线阅读" (read online) button points at chapter 1 and repeats its URL.
            if href in seen or a.get_text(strip=True) == "在线阅读":
                continue
            seen.add(href)
            novel.add_chapter(
                title=a.get_text(strip=True),
                url=self.absolute_url(href, page_url=novel.url),
            )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url), encoding="gb18030")
        contents = soup.select_one("#mycontent") or soup.select_one(".content")
        if not contents:
            chapter.body = ""
            return
        self.cleaner.clean_contents(contents)
        chapter.body = str(contents)
