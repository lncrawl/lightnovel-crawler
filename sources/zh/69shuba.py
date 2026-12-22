import logging
import re
from typing import List

from lncrawl.core import (
    Chapter,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
    SoupTemplate,
)
from lncrawl.utils.source_tools import require

logger = logging.getLogger(__name__)


class sixnineshu(SoupTemplate):
    base_url = [
        "https://www.69shuba.com/",
        "https://www.69shu.com/",
        "https://www.69xinshu.com/",
        "https://www.69shu.pro/",
        "https://www.69shuba.pro/",
    ]
    request_rate_limit = 20
    can_search = True

    novel_title_selector = "div.booknav2 h1"
    novel_cover_selector = "div.bookimg2 img"
    novel_author_selector = '.booknav2 p a[href*="author"]'
    novel_synopsis_selector = "div.navtxt"
    chapter_body_selector = "div.txtnav"

    def initialize(self) -> None:
        # lxml gives up on these pages once a novel runs past ~4.3k chapters
        self.parser = "html.parser"

    def search(self, query: str) -> List[SearchResult]:
        # The real search.php endpoint is gated by a Cloudflare Turnstile
        # challenge that curl_cffi cannot solve. `/all.html` is the complete
        # novel index (unchallenged) so filter it locally instead.
        soup = self.scraper.get_soup(self.scraper.origin.rstrip("/") + "/all.html", encoding="gbk")

        query = query.lower()
        results: List[SearchResult] = []
        seen = set()
        for a in soup.select("a[href*='/book/']"):
            title = a.text.strip()
            href = a["href"]
            if not title or href in seen:
                continue
            if query not in title.lower():
                continue
            seen.add(href)
            results.append(
                SearchResult(
                    title=title,
                    url=self.absolute_url(href),
                    info=f"Latest: {title}",
                )
            )
            if len(results) >= 10:
                break

        return results

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        return self.scraper.get_soup(self.absolute_url(novel.url), encoding="gbk")

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        possible_title = require(
            soup.select_one(self.novel_title_selector), "novel title", novel.url
        )
        novel.title = possible_title.text.strip()
        logger.info("Novel title: %s", novel.title)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        possible_author = soup.select_one(self.novel_author_selector)
        if possible_author:
            novel.author = possible_author.text.strip()
        logger.info("Novel Author: %s", novel.author)

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        # og:novel:status is "连载" (ongoing) or "全本" (completed)
        state_meta = soup.select_one("meta[property='og:novel:status']")
        state = str(state_meta["content"]) if state_meta and state_meta.get("content") else ""
        if "完" in state or "全本" in state:
            novel.status = NovelStatus.completed.value
        elif "连载" in state:
            novel.status = NovelStatus.ongoing.value

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        # tags are in a script tag and js add them to the page
        match = re.search(r"tags:\s*'([^']+)'", str(soup))
        tags = [tag.strip() for tag in match.group(1).split("|") if tag.strip()] if match else []
        for tag in soup.select('.booknav2 p a[href*="/class/"]'):
            text = tag.text.strip()
            if text:
                tags.append(text)

        # Only one category per novel on this website
        possible_tag = soup.select_one('.booknav2 p a[href*="top"]')
        if possible_tag:
            tags = [possible_tag.text.strip()]
        novel.tags = tags
        logger.info("Novel Tag: %s", novel.tags)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        possible_synopsis = soup.select_one("div.navtxt")
        if not possible_synopsis:
            return
        # "小说关键词" is SEO keyword boilerplate, "本书又名" (also known as) is
        # the alternative titles
        for p in possible_synopsis.select("p"):
            if p.get_text(strip=True).startswith("小说关键词"):
                p.decompose()
        tag = possible_synopsis.tag
        if tag is not None:
            for text in tag.find_all(string=re.compile("本书又名")):
                novel.alternative_titles = re.findall(r"《([^》]+)》", str(text))
                text.extract()
        novel.synopsis = self.cleaner.extract_contents(possible_synopsis)
        logger.info("Novel Synopsis: %s", novel.synopsis)

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        # https://www.69shuba.com/txt/A43616.htm -> https://www.69shuba.com/A43616/
        url = self.absolute_url(novel.url).replace("/txt/", "/").replace(".htm", "/")
        catalog = self.scraper.get_soup(url, encoding="gbk")
        # The catalog lists newest first.
        for li in reversed(catalog.select("div#catalog ul li")):
            a = li.select_one("a")
            if not a:
                logger.debug("Skipping catalog item without a link")
                continue
            novel.add_chapter(
                title=a.text.strip(),
                url=self.absolute_url(a["href"], page_url=url),
            )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter), encoding="gbk")
        body = soup.select_one(self.chapter_body_selector)
        require(body, "chapter body", chapter.url)
        for selector in ("h1", "div.txtinfo", "div#txtright"):
            tag = body.select_one(selector)
            if tag:
                tag.decompose()
        self.parse_chapter_body(body, chapter)
