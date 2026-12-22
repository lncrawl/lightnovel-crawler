import json
import logging
import re
from typing import Any, Dict, Iterable, List
from urllib.parse import quote

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.utils.source_tools import drop_matching

logger = logging.getLogger(__name__)

_STATUSES = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "finished": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "dropped": NovelStatus.hiatus.value,
    "cancelled": NovelStatus.hiatus.value,
}

# Site type labels that appear in the genre list, not genres.
_TYPE_LABELS = {"webnovel", "web novel", "novel"}

# "*** Tags: [a] [b] ***" block the author pastes into the description.
_TAG_BLOCK_RE = re.compile(r"\s*\*{3}\s*Tags:\s*((?:\[[^\]]*\]\s*)+)\*{3}\s*")

# SEO keyword list the site appends to some descriptions.
_KEYWORDS_RE = re.compile(r"\s*Novel Keywords:.*$", re.DOTALL)

# Line the site inserts into some chapter bodies, not part of the text.
_WATERMARK_RE = re.compile(r"read exclusive content at\b", re.IGNORECASE)


def _strip_watermark(body: str) -> str:
    return drop_matching(body, _WATERMARK_RE, max_length=200)


class Novel_Bin(Crawler):
    base_url = [
        "https://novel-bin.com/",
        "https://novelbin.me",
        "https://novel-bin.net",
        "https://novelbin.cc",
    ]
    has_mtl = False
    has_manga = False
    request_rate_limit = 1
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _root(self) -> str:
        return self.scraper.origin.rstrip("/")

    @staticmethod
    def __book_json(soup: PageSoup) -> Dict[str, Any]:
        for tag in soup.find_all("script", type="application/ld+json"):
            raw = tag.string or tag.get_text()
            try:
                data = json.loads(raw or "")
            except (TypeError, ValueError):
                continue
            if isinstance(data, dict) and data.get("@type") == "Book":
                return data
        return {}

    def search(self, query: str) -> Iterable[SearchResult]:
        url = f"{self._root()}/search/api?keyword={quote(query)}"
        data = self.scraper.get_json(url)
        hits = data.get("hits") or [] if isinstance(data, dict) else []
        results: List[SearchResult] = []
        if not isinstance(hits, list):
            return results
        for item in hits:
            if not isinstance(item, dict):
                continue
            title = str(item.get("articlename") or "").strip()
            if not title:
                continue
            results.append(
                SearchResult(
                    title=title,
                    url=self.absolute_url(str(item.get("book_url") or ""), self._home()),
                    info=str(item.get("author") or ""),
                )
            )
        return results

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        book = self.__book_json(soup)

        def meta(name: str) -> str:
            tag = soup.select_one(f'meta[property="{name}"]')
            return str(tag.get("content") or "").strip() if tag else ""

        heading = soup.select_one("h1")
        book_name = book.get("name")
        novel.title = (
            meta("og:novel:novel_name")
            or str(book_name or "")
            or (heading.text.strip() if heading else "")
        )
        logger.info("Novel title: %s", novel.title)

        book_author = book.get("author") or {}
        author_name = str(book_author.get("name") or "") if isinstance(book_author, dict) else ""
        novel.author = meta("og:novel:author") or author_name
        logger.info("Novel author: %s", novel.author)

        novel.cover_url = meta("og:image")
        logger.info("Novel cover: %s", novel.cover_url)

        description = str(book.get("description") or "")
        block = _TAG_BLOCK_RE.search(description)
        if block:
            novel.tags = re.findall(r"\[([^\]]+)\]", block.group(1))
            description = " ".join([description[: block.start()], description[block.end() :]])
        novel.synopsis = _KEYWORDS_RE.sub("", description).strip()
        logger.info("Novel synopsis: %s", novel.synopsis)

        book_genres = book.get("genre")
        genres = (
            [str(g) for g in book_genres if g]
            if isinstance(book_genres, list)
            else [
                a.get_text(strip=True)
                for a in soup.select(".almanac-facet-link")
                if a.get_text(strip=True)
            ]
        )
        novel.genres = [g for g in genres if g.lower() not in _TYPE_LABELS]
        logger.info("Novel genres: %s", novel.genres)
        if any(g.lower() == "adult" for g in novel.genres):
            novel.is_adult = True

        status = meta("og:novel:status")
        for dt in soup.select("dl dt"):
            if status:
                break
            if dt.get_text(strip=True).lower() == "status":
                dd = dt.find_next_sibling("dd")
                status = dd.get_text(strip=True) if dd else ""
        novel.status = _STATUSES.get(status.lower(), NovelStatus.unknown.value)

        slug = novel.url.rstrip("/").rsplit("/", 1)[-1]
        data = self.scraper.get_json(f"{self._root()}/ajax/chapter-list?slug={quote(slug)}")
        chapters = data.get("chapters") or [] if isinstance(data, dict) else []
        if not isinstance(chapters, list):
            chapters = []

        volume = novel.add_volume(id=1, title="Volume 1")
        for item in chapters:
            if not isinstance(item, dict):
                continue
            novel.add_chapter(
                title=str(item.get("title") or "").strip(),
                url=self.absolute_url(str(item.get("url") or ""), self._home()),
                volume=volume.id,
            )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        body = soup.select_one("#chr-content")
        if not body:
            chapter.body = ""
            return
        first = body.find("p")
        if first and first.get_text(strip=True) == chapter.title.strip():
            first.decompose()
        chapter.body = _strip_watermark(self.cleaner.extract_contents(body))

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
