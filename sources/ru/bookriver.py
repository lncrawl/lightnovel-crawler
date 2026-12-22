"""bookriver.ru - Russian web novel platform (Next.js + JSON GraphQL API).

Metadata comes from the page's ``__NEXT_DATA__`` payload; the chapter list and
chapter bodies are served by the site's GraphQL endpoint. Paid or protected
chapters are skipped from the TOC.
"""

import json
import logging
import re
from typing import Any, Dict, Iterable, List

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

SITE = "https://bookriver.ru"
API = "https://api.bookriver.ru/api/v1"
GRAPHQL = "https://api.bookriver.ru/graphql"

PAGE_SIZE = 100  # largest page the API serves
SEARCH_PAGE_CAP = 1  # one page of 100 hits covers the core's 50-result limit

CHAPTERS_QUERY = (
    "query($id:Int!,$ct:ChapterContentTypeEnum){ chapters(bookId:$id, "
    "contentType:$ct){ id name number free protected } }"
)
CHAPTER_QUERY = "query($id:Int!){ chapter(chapterId:$id){ id free protected content } }"

STATUS = {"complete": NovelStatus.completed.value, "writing": NovelStatus.ongoing.value}
# Empty spacer paragraphs such as <p><span></span><br></p>.
EMPTY_P_RE = re.compile(r"<p>(?:\s|&nbsp;|<br\s*/?>|<span[^>]*>|</span>)*</p>", re.IGNORECASE)


class BookriverCrawler(CrawlerTemplate):
    base_url = [
        "https://bookriver.ru/",
        "https://api.bookriver.ru/",
    ]
    language = "ru"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self.scraper.headers["Origin"] = SITE

    # -- helpers ------------------------------------------------------- #

    def _cover(self, images: Any) -> str:
        if isinstance(images, list):
            for img in images:
                if isinstance(img, dict) and img.get("url"):
                    return self.absolute_url(str(img["url"]))
        return ""

    def _info(self, book: Dict[str, Any]) -> str:
        parts = ["free" if book.get("free") else "paid"]
        status = {"complete": "completed", "writing": "ongoing"}.get(
            book.get("statusComplete") or "", ""
        )
        if status:
            parts.append(status)
        if book.get("symbols"):
            parts.append(f"{book['symbols']} chars")
        return ", ".join(parts)

    def _to_result(self, book: Dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=str(book.get("name") or ""),
            url=f"{SITE}/book/{book['slug']}",
            info=self._info(book),
            cover=self._cover(book.get("coverImages")),
        )

    def _books_page(self, path: str, params: Dict[str, Any]) -> Dict[str, Any]:
        data = self.scraper.get_json(f"{API}{path}", params=params)
        if isinstance(data, dict):
            return data
        return {}

    def _graphql(self, query: str, variables: Dict[str, Any]) -> Dict[str, Any]:
        payload = {"query": query, "variables": variables}
        data = self.scraper.post(GRAPHQL, json=payload).json()
        if data.get("errors"):
            raise LNException(f"bookriver GraphQL error: {data['errors'][0].get('message')}")
        return data.get("data") or {}

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        results: List[SearchResult] = []
        for page in range(1, SEARCH_PAGE_CAP + 1):
            data = self._books_page(
                "/search/books",
                {"keyword": query, "page": page, "perPage": PAGE_SIZE},
            )
            books = data.get("data") or []
            results.extend(self._to_result(b) for b in books)
            if not books or len(results) >= (data.get("total") or 0):
                break
        return results

    # -- novel info ---------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        slug = novel.url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
        soup = self.scraper.get_soup(f"{SITE}/book/{slug}")
        tag = soup.select_one("script#__NEXT_DATA__")
        if not tag:
            raise LNException("bookriver: __NEXT_DATA__ missing on the novel page")
        page = json.loads(tag.get_text())["props"]["pageProps"]["state"]["book"]["bookPage"]

        novel.title = str(page.get("name") or "")
        novel.author = str((page.get("author") or {}).get("name") or "")
        novel.cover_url = self._cover(page.get("coverImages"))
        novel.synopsis = str(page.get("annotation") or "")
        novel.tags = [g["name"] for g in page.get("genres") or [] if g.get("name")]
        novel.tags += [t["name"] for t in page.get("tags") or [] if t.get("name")]
        novel.is_adult = page.get("age") == "18+"
        novel.status = STATUS.get(str(page.get("statusComplete") or ""), NovelStatus.unknown.value)

        book_id = page["id"]
        data = self._graphql(CHAPTERS_QUERY, {"id": book_id, "ct": "text"})
        chapters = data.get("chapters") or []
        chapters.sort(key=lambda c: c.get("number") or 0)

        free = [c for c in chapters if c.get("free") and not c.get("protected")]
        skipped = len(chapters) - len(free)
        logger.info(
            "bookriver: %d free chapters kept, %d paid/locked chapters skipped of %d",
            len(free),
            skipped,
            len(chapters),
        )
        if not free:
            raise LNException(
                f"bookriver: no free chapters in '{novel.title}' "
                f"({len(chapters)} total, all paid or locked)"
            )

        for i, c in enumerate(free, 1):
            novel.add_chapter(
                id=i,
                title=str(c.get("name") or ""),
                url=f"{SITE}/reader/{slug}/{c['id']}",
            )

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        match = re.search(r"/reader/[^/]+/(\d+)/?$", chapter.url or "")
        if not match:
            raise LNException(f"bookriver: cannot read chapter id from {chapter.url}")
        chapter_id = int(match.group(1))
        data = self._graphql(CHAPTER_QUERY, {"id": chapter_id})
        content = str((data.get("chapter") or {}).get("content") or "")
        if not content.strip():
            raise LNException(f"bookriver: empty body for chapter {chapter_id}")
        soup = self.scraper.make_soup(EMPTY_P_RE.sub("", content))
        body = soup.body or soup
        text = self.cleaner.extract_contents(body)
        if not text.strip():
            raise LNException(f"bookriver: no text left after cleaning chapter {chapter_id}")
        chapter.body = text
