import logging
import re
from typing import Iterable, List, Set

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.utils.source_tools import drop_matching, image_url, require

logger = logging.getLogger(__name__)

# site notices stuck to the end of some bodies
_BAD_TEXTS = [r"記住首發網站域名", r"台灣小說網"]
_BAD_TEXT_RE = re.compile("|".join(_BAD_TEXTS))


class TwkanCrawler(SoupTemplate):
    base_url = "https://twkan.com/"
    language = "zh"
    can_search = True
    chapter_body_selector = "#txtcontent0"

    @staticmethod
    def _book_id(text: str) -> str:
        match = re.search(r"/book/(\d+)", text)
        match = require(match, "book id", text)
        return match.group(1)

    def search(self, query: str) -> Iterable[SearchResult]:
        base = self.scraper.origin.rstrip("/")
        self.scraper.get(f"{base}/")
        response = self.scraper.submit_form(
            f"{base}/search",
            data={"searchkey": query, "searchtype": "all", "submit": "Search"},
        )
        soup = self.scraper.make_soup(response)
        page_url = str(getattr(response, "url", "") or f"{base}/search")

        results: List[SearchResult] = []
        for item in soup.select("#article_list_content > li"):
            link = item.select_one("h3 a")
            if not link:
                continue
            result = SearchResult(
                title=link.text,
                url=self.absolute_url(link["href"], page_url=page_url),
            )
            cover = image_url(self, item.select_one("img[data-src]"), page_url=page_url)
            if cover:
                result["cover"] = cover
            results.append(result)
        if results:
            return results

        # exact match redirects straight to the book page
        link = soup.select_one(".booknav2 h1 a")
        if link:
            return [
                SearchResult(
                    title=link.text,
                    url=self.absolute_url(link["href"], page_url=page_url),
                )
            ]
        return results

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        return self.scraper.get_soup(novel.url)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = re.search(r"articlename:\s*'([^']*)'", str(soup))
        if title:
            novel.title = title.group(1).strip()
        logger.info("Novel title: %s", novel.title)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        author = re.search(r"author:\s*'([^']*)'", str(soup))
        if author:
            novel.author = author.group(1).strip()
        logger.info("Novel author: %s", novel.author)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        synopsis = soup.select_one(".navtxt p")
        if synopsis:
            novel.synopsis = self.cleaner.extract_contents(synopsis)

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        status = soup.select_one("meta[property='og:novel:status']")
        status_text = str(status.get("content") or "") if status else ""
        if "連載" in status_text or "未" in status_text:
            novel.status = NovelStatus.ongoing.value
        elif "全本" in status_text or "完" in status_text:
            novel.status = NovelStatus.completed.value

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        tags: List[str] = []
        raw = str(soup)
        sort_name = re.search(r"sortName:\s*'([^']*)'", raw)
        if sort_name:
            tags.append(sort_name.group(1).strip())
        extra_tags = re.search(r"tags:\s*'([^']*)'", raw)
        if extra_tags:
            tags.extend(tag.strip() for tag in extra_tags.group(1).split(",") if tag.strip())
        if tags:
            novel.tags = tags

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = soup.select_one(".bookimg2 img")
        if cover:
            src = cover.get("data-src") or cover.get("src")
            if src:
                novel.cover_url = self.absolute_url(src)
        logger.info("Novel cover: %s", novel.cover_url)

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        base = self.scraper.origin.rstrip("/")
        book_id = self._book_id(novel.url)
        response = self.scraper.get(
            f"{base}/ajax_novels/chapterlist/{book_id}.html",
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        chapter_soup = self.scraper.make_soup(response)
        seen: Set[str] = set()
        for a in chapter_soup.select("a[href*='/txt/']"):
            url = self.absolute_url(str(a["href"]))
            if not url or url in seen:
                continue
            seen.add(url)
            novel.add_chapter(
                title=a.text or f"Chapter {len(novel.chapters) + 1}",
                url=url,
            )

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        chapter.body = self.cleaner.extract_contents(soup)
        chapter.body = drop_matching(chapter.body, _BAD_TEXT_RE)
