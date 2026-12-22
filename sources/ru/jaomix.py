import json
import logging
from typing import List, Optional, Tuple
from urllib.parse import quote_plus

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
)
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)
ajax_url = "https://jaomix.ru/wp-admin/admin-ajax.php"
MAX_TOC_PAGES = 300
MAX_EMPTY_TOC_PAGES = 3


class JaomixCrawler(CrawlerTemplate):
    base_url = [
        "https://jaomix.ru/",
    ]
    language = "ru"
    request_rate_limit = 1
    can_search = True

    def search(self, query: str) -> List[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}?searchrn={quote_plus(query)}")
        return [
            SearchResult(
                title=str(a["title"]),
                url=self.absolute_url(a["href"]),
                cover=image_url(self, a.select_one("img")),
            )
            for a in soup.select(".img-home a[title][href]")
        ][:10]

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)

        possible_title = soup.select_one(".desc-book h1")
        if possible_title:
            novel.title = possible_title.get_text()

        logger.info("Novel title: %s", novel.title)

        for p in soup.select("#info-book p"):
            text = p.text.strip()
            if "Автор" in text:
                author = text.partition(":")[2].strip()
                if author.startswith("["):
                    # Some pages store the author as a JSON list: ["Name"].
                    try:
                        author = ", ".join(str(x) for x in json.loads(author))
                    except ValueError:
                        pass
                novel.author = author
            elif "Жанр" in text:
                novel.genres = [g.strip() for g in text.partition(":")[2].split(",") if g.strip()]
            elif "Статус" in text:
                status = text.partition(":")[2].strip().lower()
                if "продолж" in status:
                    novel.status = NovelStatus.ongoing.value
                elif "заверш" in status:
                    novel.status = NovelStatus.completed.value
                elif "приостанов" in status:
                    novel.status = NovelStatus.hiatus.value
            elif "Название" in text:
                novel.alternative_titles = [text.partition(":")[2].strip()]

        logger.info("Novel author: %s", novel.author)
        logger.info("Novel genres: %s", novel.genres)

        possible_synopsis = soup.select_one("div#desc-tab")
        if possible_synopsis:
            novel.synopsis = self.cleaner.extract_contents(possible_synopsis)

        logger.info("Novel synopsis: %s", novel.synopsis)

        img_src = soup.select_one("div.img-book img")
        if img_src:
            novel.cover_url = self.absolute_url(img_src["src"])

        for url, title in reversed(self._collect_chapters(soup, novel.url)):
            novel.add_chapter(title=title, url=url)

    def _collect_chapters(self, soup: PageSoup, page_url: str) -> List[Tuple[str, str]]:
        """Return (url, title) pairs of the whole TOC, newest first.

        The novel page only shows the newest block of 50 chapters. The TOC
        select lists one block per option value; each block is fetched with
        admin-ajax.
        """
        pages = [
            str(o["value"]).strip()
            for o in soup.select("select.sel-toc option[value]")
            if str(o["value"]).strip() not in ("", "0")
        ]
        if len(pages) > MAX_TOC_PAGES:
            logger.warning("TOC has %d blocks, reading only %d", len(pages), MAX_TOC_PAGES)
            pages = pages[:MAX_TOC_PAGES]

        # No TOC select (or an empty one): the novel page itself is the list.
        blocks: List[Optional[str]] = [*pages] if pages else [None]
        found: List[Tuple[str, str]] = []
        seen = set()
        empty_streak = 0
        for index, page in enumerate(blocks):
            if page is None:
                page_soup = soup
            else:
                page_soup = self.scraper.post_soup(
                    ajax_url,
                    data={"action": "loadpagenavchapstt", "page": page},
                    headers={"X-Requested-With": "XMLHttpRequest"},
                )
            new = 0
            for url, title in self._chapter_links(page_soup, page_url):
                if url in seen:
                    continue
                seen.add(url)
                found.append((url, title))
                new += 1
            if new:
                empty_streak = 0
                continue
            empty_streak += 1
            if empty_streak >= MAX_EMPTY_TOC_PAGES:
                remaining = len(blocks) - index - 1
                if remaining:
                    logger.warning(
                        "Stopped reading TOC after %d empty blocks, %d blocks left unread",
                        empty_streak,
                        remaining,
                    )
                break
        return found

    def _chapter_links(self, soup: PageSoup, page_url: str) -> List[Tuple[str, str]]:
        return [
            (self.absolute_url(a["href"], page_url=page_url), a.text.strip())
            for a in soup.select(".flex-dow-txt a[href]")
        ]

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        contents = soup.select_one(".entry-content .entry") or soup.select_one(".entry")
        chapter.body = self.cleaner.extract_contents(contents)
