"""半夏小說 (xbanxia.cc, banxia.cc redirects here) - free Chinese web novel library.

Static HTML, UTF-8, served through Cloudflare but fine with the scraper.
Novel page /books/<id>.html carries the full chapter list; chapter pages
/books/<id>/<cid>.html hold the body in div#nr1. Search is a POST form.
The site does not mark its content as adult, so is_adult stays False.
"""

import logging
import re
from typing import List

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

# Stray "&" inside CJK words; the stored HTML has it as "&amp;".
_STRAY_AMP = re.compile(r"(?<=[一-鿿])&(?:amp;)?(?=[一-鿿])")


class Xbanxia(CrawlerTemplate):
    base_url = [
        "https://www.xbanxia.cc/",
        "https://xbanxia.cc/",
        "https://www.banxia.cc/",
        "https://banxia.cc/",
        "https://www.xbanxia.com/",
    ]
    language = "zh"
    can_search = True

    @staticmethod
    def _novel_id(url: str) -> str:
        match = re.search(r"/books/(\d+)", url)
        if not match:
            raise LNException(f"No novel id in URL: {url}")
        return match.group(1)

    def _parse_listing(self, soup: PageSoup) -> List[SearchResult]:
        results: List[SearchResult] = []
        for li in soup.select("li.pop-book2"):
            a = li.select_one("a[href*='/books/'] h2.pop-tit")
            link = li.select_one("a[href*='/books/']")
            if not link or not a:
                continue
            author = li.select_one("span.pop-intro")
            title = a.get_text(strip=True)
            if not title:
                continue
            results.append(
                SearchResult(
                    title=title,
                    url=self.absolute_url(link["href"]),
                    info=f"作者：{author.get_text(strip=True)}"
                    if author and author.get_text(strip=True)
                    else "",
                    cover=image_url(self, li.select_one("img[data-original]")),
                )
            )
        return results

    def search(self, query: str) -> List[SearchResult]:
        """Uses the site's own search form (first result page only)."""
        response = self.scraper.submit_form(
            f"{self.scraper.origin.rstrip('/')}/modules/article/search_t.php",
            data={"searchkey": query},
        )
        soup = self.scraper.make_soup(response)
        return self._parse_listing(soup)

    def read_novel(self, novel: Novel) -> None:
        novel_id = self._novel_id(novel.url)
        soup = self.scraper.get_soup(f"{self.scraper.origin.rstrip('/')}/books/{novel_id}.html")

        title = soup.select_one(".book-describe h1")
        if title:
            novel.title = title.get_text(strip=True)
        logger.info("Novel title: %s", novel.title)

        author = soup.select_one(".book-describe p a[href^='/author/']")
        if author:
            novel.author = author.get_text(strip=True)

        cover = soup.select_one(".book-img img")
        if cover:
            src = cover.get("data-original") or cover.get("src") or ""
            if src and "nocover" not in src:
                novel.cover_url = self.absolute_url(src)

        synopsis_parts: List[str] = []
        for p in soup.select(".describe-html p"):
            text = p.get_text("\n", strip=True)
            if text:
                synopsis_parts.append(text)
        if synopsis_parts:
            novel.synopsis = "\n".join(synopsis_parts)

        tags: List[str] = []
        for p in soup.select(".book-describe > p"):
            text = p.get_text(strip=True)
            if text.startswith("類型︰"):
                genre = text.replace("類型︰", "", 1).strip()
                if genre:
                    tags.append(genre)
            elif text.startswith("狀態︰"):
                state = text.replace("狀態︰", "", 1)
                if "未" in state:
                    novel.status = NovelStatus.ongoing.value
                elif "完" in state:
                    novel.status = NovelStatus.completed.value
                elif "連載" in state:
                    novel.status = NovelStatus.ongoing.value
        if tags:
            novel.tags = tags

        seen = set()
        for a in soup.select(".book-list ul li a[href*='/books/']"):
            url = self.absolute_url(a["href"], page_url=novel.url)
            if url in seen:
                continue
            seen.add(url)
            index = len(novel.chapters) + 1
            novel.add_chapter(
                id=index,
                title=str(a.get("title") or a.get_text(strip=True) or f"Chapter {index}"),
                url=url,
            )
        logger.info("Found %d chapters", len(novel.chapters))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        container = soup.select_one("div#nr1")
        if not container:
            logger.warning("No chapter body container at %s", chapter.url)
            chapter.body = ""
            return
        for bad in container.select("script, style, ins, iframe, div[style*='height']"):
            bad.decompose()
        # Site promo line injected into the body ("半夏小說，快樂很多").
        for span in container.select("span"):
            if "半夏小說" in span.get_text():
                span.decompose()
        # Some chapters have a stray "&" inside words ("沖&動", "壓&制").
        chapter.body = _STRAY_AMP.sub("", self.cleaner.extract_contents(container))
