"""Joylada (joylada.com) - Thai original/fanfic reading platform.

Story pages and the JSON table-of-contents endpoint
(``/story/<id>/chapterList``) are server-rendered. The reader at
``/chapter/<id>`` sits behind a Cloudflare challenge; the scraper handles that
escalation on its own. Chapters are either ``novel`` (prose, rendered into
``.novel``) or ``chat`` (message bubbles, rendered into ``.chat-content``).
Paid/locked chapters are skipped.
"""

from html import unescape
import logging
import re
from typing import Any, Iterable, List
from urllib.parse import quote

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

COVER_RE = re.compile(r"https://i\.joylada\.net/[^\s\"'()]*/cover-[^\s\"'()]*")


class JoyLadaCrawler(SoupTemplate):
    base_url = [
        "https://www.joylada.com/",
        "https://joylada.com/",
    ]
    language = "th"
    can_search = True
    chapter_body_selector = ".chat-content, .novel"

    # -- helpers ------------------------------------------------------- #

    @staticmethod
    def _story_id(url: str) -> str:
        match = re.search(r"([0-9a-f]{24})", url or "")
        return match.group(1) if match else ""

    def _chapter_list(self, story_id: str) -> Any:
        home = self.scraper.origin.rstrip("/") + "/"
        data = self.scraper.get_json(
            f"{home}story/{story_id}/chapterList",
            headers={
                "Accept": "application/json",
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        items = (data or {}).get("result") or []
        return sorted(items, key=lambda x: x.get("orderIndex") or 0)

    # -- search -------------------------------------------------------- #

    def select_search_item_list(self, query: str) -> Iterable[PageSoup]:
        home = self.scraper.origin.rstrip("/") + "/"
        soup = self.scraper.get_soup(
            f"{home}search/keyword?keywords={quote(query)}&take=18",
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        return [
            card for card in soup.select(".column.result") if card.select_one("a[href*='/story/']")
        ]

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        link = soup.select_one("a[href*='/story/']")
        if not link:
            raise LNException("Missing search result link")
        title = unescape(link.text)
        image = soup.select_one("img")
        cover = self.absolute_url(image.get("src")) if image and image.get("src") else None
        return SearchResult(
            title=title,
            url=self.absolute_url(link["href"]),
            cover=cover,
        )

    # -- novel info ---------------------------------------------------- #

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one('meta[property="og:title"]')
        if tag and tag.get("content"):
            novel.title = unescape(str(tag["content"])).strip()

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one('meta[property="og:image"]')
        cover_url = str(tag.get("content") or "") if tag else ""
        if not cover_url or "/share-" in cover_url:
            match = COVER_RE.search(str(soup))
            cover_url = match.group(0) if match else ""
        if cover_url:
            novel.cover_url = self.absolute_url(cover_url)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one('meta[property="og:description"]')
        if tag and tag.get("content"):
            novel.synopsis = unescape(str(tag["content"])).strip()

    @staticmethod
    def _author_name(soup: PageSoup) -> str:
        author = soup.select_one('.storytitle a[href*="/profile/"] span:not(.talkborder)')
        return author.text if author else ""

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        author_name = self._author_name(soup)
        if author_name:
            novel.author = author_name

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        author_name = self._author_name(soup)
        tags: List[str] = []
        for meta in soup.select('meta[property="article:tag"]'):
            for name in (str(meta.get("content") or "")).split(","):
                name = unescape(name).strip()
                if name and name != author_name and name not in tags:
                    tags.append(name)
        novel.tags = tags

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        story_id = self._story_id(novel.url)
        if not story_id:
            raise LNException(f"Missing story id in {novel.url}")
        locked = 0
        for item in self._chapter_list(story_id):
            chapter_id = item.get("id")
            if not chapter_id:
                continue
            if item.get("isLocked"):
                locked += 1
                continue
            index = len(novel.chapters) + 1
            novel.chapters.append(
                Chapter(
                    id=index,
                    title=(item.get("title") or "").strip() or f"ตอนที่ {index}",
                    url=self.absolute_url(f"/chapter/{chapter_id}"),
                )
            )
        logger.info(f"Found {len(novel.chapters)} chapters ({locked} locked skipped)")
