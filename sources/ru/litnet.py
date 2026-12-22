"""Litnet (litnet.com) - largest Russian self-publishing platform.

The Angular frontend is server-rendered, but every piece of data is served by
the site's own public JSON API (``superapi.litnet.com``), which is reachable
without a JS challenge:

* ``GET /v1/search/books?term=<q>&page=<n>``     search
* ``GET /v2/book/<bookId>``                      metadata
* ``GET /v2/chapters/book/<bookId>``             chapter list
* ``GET /v2/chapters/<chapterId>/content``       chapter body (HTML)

Book ids are the ``-b<id>`` suffix of ``/ru/book/<slug>-b<id>``.
"""

import logging
import re
from typing import Any, Dict, List

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_API = "https://superapi.litnet.com"


class LitnetCrawler(CrawlerTemplate):
    base_url = [
        "https://litnet.com/",
        "https://www.litnet.com/",
    ]
    language = "ru"
    has_manga = False
    has_mtl = False
    can_search = True

    # -- helpers ------------------------------------------------------- #

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def _api(self, path: str, **params: Any) -> Any:
        return self.scraper.get_json(f"{_API}{path}", params=params or None)

    @staticmethod
    def _book_id(url: str) -> int:
        match = re.search(r"-b(\d+)(?:[/?#]|$)", url or "")
        if not match:
            match = re.search(r"(\d+)(?:[/?#]|$)", (url or "").rstrip("/"))
        if not match:
            raise LNException(f"Cannot determine book id from {url!r}")
        return int(match.group(1))

    def _search_result(self, item: Dict[str, Any]) -> SearchResult:
        author = (item.get("author") or {}).get("name")
        info = " | ".join(str(x) for x in (author, item.get("isFinished")) if x)
        return SearchResult(
            title=(item.get("title") or "").strip(),
            url=f"{self._home()}ru/book/{item.get('link') or item.get('alias')}",
            cover=self.absolute_url(item.get("image") or ""),
            info=info,
        )

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        data = self._api("/v1/search/books", term=query, page=1) or {}
        return [self._search_result(item) for item in (data.get("results") or [])][:10]

    # -- novel info ---------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        book_id = self._book_id(novel.url)
        data = self._api(f"/v2/book/{book_id}")
        if not data or not data.get("title"):
            raise LNException(f"No metadata for book {book_id}")

        novel.title = (data.get("title") or "").strip()
        novel.cover_url = data.get("image") or ""

        annotation = data.get("annotation") or ""
        if annotation:
            soup = self.scraper.make_soup(annotation)
            novel.synopsis = self.cleaner.extract_contents(soup.body or soup)

        author = data.get("author") or {}
        authors = [author.get("name")] if author.get("name") else []
        co_author = data.get("co_author") or {}
        if co_author.get("name"):
            authors.append(co_author["name"])
        novel.author = ", ".join(str(a) for a in authors if a)

        novel.genres = [
            g.get("name", "").strip() for g in (data.get("genres") or []) if g.get("name")
        ]
        tags: List[str] = [
            t.get("name", "").strip() for t in (data.get("tags") or []) if t.get("name")
        ]
        cycle = data.get("cycle") or {}
        if cycle.get("title"):
            tags.append(f"Серия: {cycle['title']}")
        novel.tags = tags

        flags = data.get("flags") or {}
        novel.status = (
            NovelStatus.completed
            if flags.get("is_finished") or data.get("finished_at")
            else NovelStatus.ongoing
        ).value

        if data.get("publisher"):
            novel.original_publisher = data["publisher"]

        stats = data.get("stats") or {}
        logger.info(
            "Novel: %s | rating=%s likes=%s views=%s",
            novel.title,
            stats.get("rating"),
            stats.get("count_likes"),
            stats.get("count_views"),
        )

        self._read_chapter_list(novel, book_id, data.get("alias") or "")

    def _read_chapter_list(self, novel: Novel, book_id: int, alias: str) -> None:
        chapters = self._api(f"/v2/chapters/book/{book_id}") or []
        chapters.sort(key=lambda c: c.get("priority") or 0)
        reader = f"{self._home()}ru/reader/{alias}"
        for item in chapters:
            chapter_id = item.get("id")
            if not chapter_id:
                continue
            novel.add_chapter(
                title=(item.get("title") or "").strip(),
                url=f"{reader}?chapter={chapter_id}",
                is_free=bool(item.get("is_free")),
            )
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        match = re.search(r"chapter=(\d+)", chapter.url or "")
        if not match:
            chapter.body = ""
            return
        data = self._api(f"/v2/chapters/{match.group(1)}/content") or {}
        html = data.get("content") or ""
        soup = self.scraper.make_soup(html)
        body = soup.body
        if not body:
            chapter.body = html
            return
        # The API wraps the text in <html><body>; keep only the inner markup.
        chapter.body = "".join(str(child) for child in body.contents)
