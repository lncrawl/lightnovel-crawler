"""sekaitranslations.com: English translations of Chinese novels, free chapters only.

The site is a React app on a Convex backend (deployment elated-cardinal-622). The
public HTTP query endpoint POST https://elated-cardinal-622.convex.cloud/api/query
serves the catalogue (novels:list, novels:search, novels:getBySlug), the chapter
list with its isLocked flag (chapters:listByNovel) and the chapter body
(chapters:getByNumber).

Locked chapters (paid with Stars) are left out of the table of contents and
logged, never downloaded. getByNumber also returns the body of a locked chapter,
so only chapters listed as free are requested.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Iterable
from urllib.parse import urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

API_URL = "https://elated-cardinal-622.convex.cloud/api/query"
PAGE_SIZE = 100
MAX_PAGES = 30  # about 3000 novels, far above the catalogue (682)

STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


class SekaiTranslationsCrawler(CrawlerTemplate):
    can_search = True
    base_url = ["https://sekaitranslations.com/"]
    language = "en"

    # -- Convex query endpoint ----------------------------------------- #

    def _query(self, path: str, args: dict[str, Any]) -> Any:
        response = self.scraper.post(
            API_URL,
            json={"path": path, "args": args, "format": "json"},
        ).json()
        if not isinstance(response, dict) or response.get("status") != "success":
            raise LNException(f"Convex {path} failed: {str(response)[:200]}")
        return response.get("value")

    # -- helpers -------------------------------------------------------- #

    def _novel_page_url(self, slug: str) -> str:
        return f"{self.base_url[0]}novels/{slug}"

    @staticmethod
    def _num(value: Any) -> str:
        number = float(value)
        return str(int(number)) if number.is_integer() else str(number)

    @staticmethod
    def _clean(text: Any) -> str:
        # Zero-width spaces count as whitespace here; runs collapse to one space.
        return re.sub(r"[\s\u200b]+", " ", str(text or "")).strip()

    def _html(self, html: str) -> str:
        body = self.scraper.make_soup(html or "").body
        return self.cleaner.extract_contents(body) if body else ""

    def _result(self, item: dict[str, Any]) -> SearchResult:
        info = f"{str(item.get('status') or '').title()} · {int(item.get('chapterCount') or 0)} chapters"
        return SearchResult(
            title=self._clean(item.get("title")),
            url=self._novel_page_url(item["slug"]),
            info=info,
            cover=item.get("coverUrl") or None,
        )

    # -- search / browse ----------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        items = self._query("novels:search", {"query": query}) or []
        return [self._result(item) for item in items][:50]

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        self._novel_url = novel.url
        slug = urlparse(self._novel_url).path.rstrip("/").split("/")[-1]
        novel = self._query("novels:getBySlug", {"slug": slug})
        if not novel:
            raise LNException(f"Novel not found: {slug}")
        self._novel_id = novel["_id"]

        self._novel.title = self._clean(novel.get("title"))
        self._novel.cover_url = str(novel.get("coverUrl") or "")
        self._novel.synopsis = self._html(novel.get("synopsis") or "")
        self._novel.status = STATUS.get(novel.get("status"), NovelStatus.unknown)
        if novel.get("authorName"):
            self._novel.author = self._clean(novel["authorName"])
        if novel.get("alternativeName"):
            self._novel.alternative_titles = [self._clean(novel["alternativeName"])]

        tags = list(novel.get("genres") or []) + list(novel.get("tags") or [])
        self._novel.tags = list(dict.fromkeys(self._clean(t) for t in tags if t))

        translator = self._query("users:getById", {"id": novel["translatorId"]}) or {}
        name = self._clean(translator.get("name") or translator.get("username"))
        if name:
            self._novel.translators = [name]

        chapters = self._query("chapters:listByNovel", {"novelId": self._novel_id}) or []
        free = sorted(
            (c for c in chapters if not c.get("isLocked")),
            key=lambda c: c["chapterNumber"],
        )
        locked = len(chapters) - len(free)
        if locked:
            logger.info("%s: skipped %d locked chapters", slug, locked)

        self._novel.chapters = [
            Chapter(
                id=i,
                url=f"{self._novel_page_url(slug)}/chapter/{self._num(c['chapterNumber'])}",
                title=self._title(c),
            )
            for i, c in enumerate(free, 1)
        ]

    def _title(self, chapter: dict[str, Any]) -> str:
        title = self._clean(chapter.get("title"))
        subtitle = self._clean(chapter.get("subtitle"))
        return f"{title}: {subtitle}" if subtitle else title

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        number = float(chapter.url.rsplit("/", 1)[-1])
        doc = self._query(
            "chapters:getByNumber", {"novelId": self._novel_id, "chapterNumber": number}
        )
        if not doc or doc.get("isLocked"):
            # Listed as free but now locked: do not use the body the server returned.
            raise LNException(f"Chapter {number} is locked")
        return self._html(doc.get("content") or "")
