import logging
import re
from typing import Iterable, List, Set

from lncrawl.core import Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

BOOK_ID_RE = re.compile(r"/book/(\d+)")


class UukanshuCcCrawler(SoupTemplate):
    base_url = ["https://uukanshu.cc/"]
    language = "zh"
    has_mtl = False
    can_search = True
    request_rate_limit = 1
    chapter_body_selector = "div.readcotent"

    def _book_url(self, book_id: str) -> str:
        return f"{self.scraper.origin.rstrip('/')}/book/{book_id}/"

    def _parse_listing(self, soup: PageSoup, page_url: str = "") -> List[SearchResult]:
        results: List[SearchResult] = []
        for item in soup.select(".bookinfo"):
            a = item.select_one(".bookname a[href]")
            if not a:
                continue
            url = self.absolute_url(a["href"], page_url=page_url or None)
            if not BOOK_ID_RE.search(url):
                continue
            title = a.get_text("", strip=True)
            if not title:
                continue
            author = item.select_one(".author")
            words = [
                x.get_text(" ", strip=True) for x in item.select(".author") if "字數" in x.text
            ]
            info_parts: List[str] = []
            if author:
                info_parts.append(author.get_text(" ", strip=True))
            info_parts.extend(words)
            results.append(
                SearchResult(
                    title=title,
                    url=url,
                    info=" | ".join(info_parts),
                )
            )
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        base = self.scraper.origin.rstrip("/")
        try:
            response = self.scraper.post(
                f"{base}/search",
                data={"searchkey": query, "searchtype": "all"},
            )
            soup = self.scraper.make_soup(response)
            page_url = str(getattr(response, "url", "") or f"{base}/search")
        except Exception as e:
            logger.warning("Search failed: %s", e)
            return []

        # A single exact hit comes back as the book page itself.
        title_tag = soup.select_one("h1.booktitle")
        if title_tag:
            book_id = None
            for a in soup.select("a[href]"):
                match = BOOK_ID_RE.search(str(a.get("href") or ""))
                if match:
                    book_id = match.group(1)
                    break
            if book_id:
                return [
                    SearchResult(
                        title=title_tag.get_text("", strip=True),
                        url=self._book_url(book_id),
                    )
                ]
            return []

        return self._parse_listing(soup, page_url)[:20]

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        return self.scraper.get_soup(novel.url)

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = soup.select_one("h1.booktitle")
        if not title:
            raise LNException(f"Novel title not found: {novel.url}")
        novel.title = title.get_text("", strip=True)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        authors = [
            a.get_text(" ", strip=True)
            for a in soup.select(".booktag a[href*='authorarticle']")
            if a.text and a.text != "佚名"
        ]
        novel.author = ", ".join(dict.fromkeys(authors))

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        intro = soup.select_one(".bookintro")
        if intro:
            cover = intro.select_one("img.thumbnail")
            if cover and cover.get("src") and "nocover" not in str(cover["src"]):
                novel.cover_url = self.absolute_url(cover["src"])

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        intro = soup.select_one(".bookintro")
        if not intro:
            return
        for img in intro.select("img"):
            img.decompose()
        lines = [line.strip() for line in intro.get_text("\n").splitlines()]
        novel.synopsis = "\n".join(line for line in lines if line)

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        tags = [
            s.text
            for s in soup.select(".booktag span.blue")
            if s.text and not s.text.endswith("字")
        ]
        novel.tags = list(dict.fromkeys(tags))

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        status_text = " ".join(s.text for s in soup.select(".booktag span.red"))
        if "全本" in status_text or "完本" in status_text or "完結" in status_text:
            novel.status = NovelStatus.completed.value
        elif "連載" in status_text:
            novel.status = NovelStatus.ongoing.value

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        if not BOOK_ID_RE.search(novel.url):
            raise LNException(f"Not a novel URL: {novel.url}")
        seen: Set[str] = set()
        chapter_no = 0
        for a in soup.select("dl.chapterlist dd a[href]"):
            url = self.absolute_url(str(a["href"]))
            if url in seen or not BOOK_ID_RE.search(url):
                continue
            seen.add(url)
            chapter_no += 1
            novel.add_chapter(
                id=chapter_no,
                title=a.get_text(" ", strip=True),
                url=url,
            )
        logger.info("Found %d chapters", len(novel.chapters))
