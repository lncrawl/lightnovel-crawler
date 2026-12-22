from html import escape
import logging
import re
from typing import List

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.utils.source_tools import image_url, require

logger = logging.getLogger(__name__)
search_url = "https://ixdzs8.tw/bsearch?q=%s"


class IxdzsCrawler(CrawlerTemplate):
    base_url = [
        "https://ixdzs8.tw/",
        "https://ixdzs8.com/",  # new
        "https://tw.m.ixdzs.com/",
        "https://www.aixdzs.com",
    ]  # legacy / redirect domains
    can_search = True

    def initialize(self) -> None:
        self.cleaner.bad_css.add("p.abg")  # advertisement

    @staticmethod
    def rectify_url(url: str) -> str:
        """
        This manually 'fixes' URLs and prepares them for usage later on in string templating.
        """
        url = url.removesuffix("/")
        if "https://tw.m.ixdzs.com" in url:
            return url.replace("https://tw.m.ixdzs.com", "https://ixdzs8.tw")
        if "https://www.aixdzs.com" in url:
            return url.replace("https://www.aixdzs.com", "https://ixdzs8.com")
        return url

    def search(self, query: str) -> List[SearchResult]:
        query = query.lower().replace(" ", "+")
        soup = self.scraper.get_soup(search_url % query, verify=False)
        results: List[SearchResult] = []

        for data in soup.select("main > div.panel > ul.u-list > li.burl"):
            a = data.select_one("h3 a")
            if not a:
                continue
            results.append(
                SearchResult(
                    title=a.get_text().strip(),
                    url=self.absolute_url(a["href"]),
                    cover=image_url(self, data.select_one("img")),
                )
            )
        return results

    def read_novel(self, novel: Novel) -> None:
        """Get novel title, author, cover etc"""
        novel.url = self.rectify_url(novel.url)
        logger.debug("Visiting %s", novel.url)
        soup = self.scraper.get_soup(novel.url, verify=False)
        content = require(soup.select_one("div.novel"), "novel info block", novel.url)
        metadata = require(content.select_one("div.n-text"), "novel info block", novel.url)

        possible_title = require(metadata.select_one("h1"), "novel title", novel.url)
        novel.title = possible_title.get_text()
        logger.info("Novel title: %s", novel.title)

        possible_author = metadata.select_one("a.bauthor")
        if possible_author:
            novel.author = possible_author.get_text()
        logger.info("Novel Author: %s", novel.author)

        possible_novel_cover = content.select_one("div.n-img > img")
        if possible_novel_cover:
            novel.cover_url = self.absolute_url(possible_novel_cover["src"])
        logger.info("Novel Cover: %s", novel.cover_url)

        possible_synopsis = soup.select_one("p#intro")
        if possible_synopsis:
            # Paragraphs are separated by full-width indents, not by markup.
            paragraphs = re.split(r"\s*\u3000\u3000\s*", possible_synopsis.get_text())
            novel.synopsis = "".join(
                f"<p>{escape(p.strip(), quote=False)}</p>" for p in paragraphs if p.strip()
            )

        tags = [a.get_text(strip=True) for a in soup.select("div.tags a")]
        nsort = metadata.select_one("a.nsort")
        if nsort:
            tags.append(nsort.get_text(strip=True))
        if tags:
            novel.tags = [t for t in tags if t]

        logger.info("Getting chapters...")

        last_chap_a = soup.select_one("ul.u-chapter > li:nth-child(1) > a")
        if not last_chap_a:
            logger.warning("No chapter list found at %s", novel.url)
            return
        last_chap_url = self.absolute_url(last_chap_a["href"])
        last_chap_id = int(last_chap_url.split("/")[-1][1:].replace(".html", "").strip())
        logger.info("URL: %s, %s", last_chap_url, last_chap_id)

        for chap_id in range(1, last_chap_id + 1):
            novel.add_chapter(
                id=chap_id,
                title=f"Chapter {chap_id}",
                url=f"{novel.url}/p{chap_id}.html",
            )

    def download_chapter(self, chapter: Chapter) -> None:
        logger.info("Downloading %s", chapter.url)
        soup = self.scraper.get_soup(self.absolute_url(chapter.url), verify=False)

        possible_chapter_title = soup.select_one("article.page-content > h3")
        if possible_chapter_title:
            chapter.title = possible_chapter_title.get_text().strip()

        paragraphs = soup.select("article.page-content section p")
        # clean_contents only accepts a single Tag (a ResultSet passes through
        # unchanged), so join the selected paragraphs directly.
        chapter.body = "\n".join(str(p) for p in paragraphs)
