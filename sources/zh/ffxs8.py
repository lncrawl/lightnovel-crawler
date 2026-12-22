import logging
import re
from typing import Iterable, List, Set

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)


class FanFanXiaoShuoCrawler(SoupTemplate):
    base_url = "https://ffxs8.com/"
    language = "zh"
    can_search = True

    def search(self, query: str) -> Iterable[SearchResult]:
        response = self.scraper.submit_form(
            f"{self.scraper.origin.rstrip('/')}/e/search/index.php",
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
            if not re.match(r"^/[a-z0-9]+/\d+\.html$", href):
                continue
            seen.add(href)
            results.append(
                SearchResult(
                    title=title,
                    url=self.absolute_url(href, page_url=page_url or None),
                )
            )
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
        author = re.search(r"作者[:：]?\s*([^_|，,]+)", title_text)
        if author:
            novel.author = author.group(1).strip()
        logger.info("Novel author: %s", novel.author)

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
        seen: Set[str] = set()
        for a in soup.select(".catalog a[href]"):
            href = str(a["href"])
            if not re.search(r"/\d+-\d+-\d+\.html$", href):
                continue
            url = self.absolute_url(href)
            if url in seen:
                continue
            seen.add(url)
            novel.add_chapter(title=a.text, url=url)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter), encoding="gb18030")
        contents = soup.select_one(".content") or soup.select_one("#content")
        if not contents:
            chapter.body = ""
            return
        self.cleaner.clean_contents(contents)
        chapter.body = str(contents)
