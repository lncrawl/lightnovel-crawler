import json
import logging
import re
from typing import Iterable, List
from urllib.parse import quote_plus

from bs4 import Tag

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import drop_blocks

logger = logging.getLogger(__name__)

_PAGE_COUNTER_RE = re.compile(r"\d+ / \d+")
_SCROLL_IMG_RE = re.compile(r"scroll-up-down")

_STATUSES = {
    "連載中": "Ongoing",
    "完結": "Completed",
    "完結済み": "Completed",
    "休載中": "Hiatus",
}


class AlphapolisCrawler(SoupTemplate):
    base_url = "https://www.alphapolis.co.jp/"
    language = "ja"
    can_search = True

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        soup = self.scraper.get_soup(self.absolute_url(novel.url))

        tag = soup.select_one("#app-cover-data")
        if not tag:
            raise LNException("Missing app cover data")
        data = json.loads(tag.string or "{}")
        content = data["content"]
        novel.title = content["title"].strip()

        author = (content.get("user") or {}).get("name")
        if author:
            novel.author = author.strip()

        if content.get("coverImageUrl"):
            novel.cover_url = self.absolute_url(content["coverImageUrl"])

        synopsis = soup.select_one(".p-content-info__abstract")
        if synopsis:
            novel.synopsis = self.cleaner.extract_contents(synopsis)

        genres: List[str] = []
        status = "Unknown"
        for badge in soup.select(".p-sidebar-content-info__summary .c-attribute-tag"):
            text = badge.get_text(" ", strip=True)
            classes = str(badge.get("class") or "").split()
            if "c-attribute-tag--novel" in classes:
                genres.append(text)
            elif text in _STATUSES:
                status = _STATUSES[text]
        novel.genres = list(dict.fromkeys(genres))
        novel.tags = list(novel.genres)
        novel.status = status

        for group in data.get("chapterEpisodes", []):
            for episode in group.get("episodes", []):
                if not episode.get("isPublic", True):
                    continue
                novel.add_chapter(
                    title=(episode.get("mainTitle") or "").strip(),
                    url=self.absolute_url(episode["url"]),
                )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        body = soup.select_one("#novelBody") or soup.select_one(".js-novel-body")
        if not body:
            body = soup.select_one(".p-novel-episode__body")
            if not body:
                chapter.body = ""
                return
            for junk in body.select(
                ".c-scroll-up-down, .p-novel-episode__page-count, .p-novel-episode__episode-title"
            ):
                junk.decompose()
        extracted = self.cleaner.extract_contents(body)
        title = " ".join((chapter.title or "").split())

        def drop(text: str, tag: Tag) -> bool:
            if _PAGE_COUNTER_RE.fullmatch(text) or (title and text == title):
                return True
            if text:
                return False
            imgs = [tag] if tag.name == "img" else tag.find_all("img")
            return any(
                _SCROLL_IMG_RE.search(str(img.get("src") or img.get("data-src") or ""))
                for img in imgs
            )

        chapter.body = drop_blocks(extracted, drop)

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(
            "https://www.alphapolis.co.jp/search?query=" + quote_plus(query)
        )
        results: List[SearchResult] = []
        for card in soup.select("div.section.novels.content-block")[:10]:
            anchor = card.select_one("h2.title a")
            if not anchor:
                continue
            author = card.select_one(".author a")
            results.append(
                SearchResult(
                    title=anchor.get_text(" ", strip=True),
                    url=self.absolute_url(anchor.get("href")),
                    info=author.get_text(" ", strip=True) if author else "",
                )
            )
        return results
