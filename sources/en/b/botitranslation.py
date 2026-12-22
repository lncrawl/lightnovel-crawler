"""BOTI Translation (botitranslation.com): human English translations of web novels.

- Site front end is a Vite SPA behind Cloudflare. Its JS bundle names
  api.mystorywave.com as the production API base, so that host is the site's
  own backend. Requests send the site's `lang` and `site-domain` headers.
- Search: content/books/search (keyWord, pageNumber, pageSize); first page only.
- Novel: content/books/<id> (id taken from the /book/<id>-<slug> URL).
- Chapters: content/chapters/page (bookId, pageNumber, pageSize). Chapters whose
  paywallStatus is not "free" are skipped and counted in the log.
- Bodies: content/chapters/<id>, the `content` field (HTML paragraphs).
"""

from html import escape
import logging
import re
from typing import Any, Dict, List
from urllib.parse import urlencode

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_SITE = "https://botitranslation.com"
_API = "https://api.mystorywave.com/story-wave-backend/api/v1"
_TRANSLATOR = "BOTI Translation"
_SEARCH_SIZE = 50
_PAGE_SIZE = 100
_TAG_LINE = re.compile(r"^\s*\[([^\]\n]+)\]")
_BOOK_ID = re.compile(r"/book/(\d+)")
_EMPTY_PARA = re.compile(r"<p>(?:\s|<br\s*/?>)*</p>", re.IGNORECASE)


class BotiTranslationCrawler(CrawlerTemplate):
    base_url = ["https://botitranslation.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self.scraper.headers["lang"] = "en_US"
        self.scraper.headers["site-domain"] = "botitranslation.com"

    def _api(self, path: str) -> Any:
        data = self.scraper.get_json(f"{_API}/{path}")
        if not isinstance(data, dict) or data.get("code") != 0 or data.get("data") is None:
            msg = data.get("message") if isinstance(data, dict) else data
            raise LNException(f"API error on {path}: {msg}")
        return data["data"]

    def _result(self, n: Dict[str, Any]) -> SearchResult:
        book_id = n["id"]
        info = f"{n.get('genreName') or 'Novel'}, {n.get('publishedChapters') or 0} chapters"
        return SearchResult(
            title=(n.get("title") or "").strip(),
            url=f"{_SITE}/book/{book_id}",
            info=info,
            cover=(
                self.absolute_url(str(n["coverImgUrl"]), page_url=_SITE + "/")
                if n.get("coverImgUrl")
                else ""
            ),
        )

    def search(self, query: str) -> List[SearchResult]:
        data = self._api(
            "content/books/search?"
            + urlencode({"keyWord": query, "pageNumber": 1, "pageSize": _SEARCH_SIZE})
        )
        return [
            self._result(n)
            for n in data.get("list") or []
            if n.get("type") == "translation" and n.get("title")
        ]

    def read_novel(self, novel: Novel) -> None:
        match = _BOOK_ID.search(novel.url)
        if not match:
            raise LNException(f"Not a novel URL: {novel.url}")
        book_id = int(match.group(1))

        book = self._api(f"content/books/{book_id}")
        novel.title = (book.get("title") or "").strip()
        if book.get("coverImgUrl"):
            novel.cover_url = self.absolute_url(str(book["coverImgUrl"]), page_url=novel.url)
        tags = [book["genreName"]] if book.get("genreName") else []
        synopsis = (book.get("synopsis") or "").strip()
        tag_line = _TAG_LINE.match(synopsis)
        if tag_line:
            tags += [t.strip() for t in tag_line.group(1).split("+") if t.strip()]
            synopsis = synopsis[tag_line.end() :].strip()
        if synopsis:
            novel.synopsis = "".join(
                f"<p>{escape(line.strip())}</p>" for line in synopsis.splitlines() if line.strip()
            )
        novel.tags = list(dict.fromkeys(tags))
        pseudonym = (book.get("authorPseudonym") or "").strip()
        if pseudonym and pseudonym != _TRANSLATOR:
            novel.author = pseudonym
        novel.translators = [_TRANSLATOR]
        novel.status = NovelStatus.unknown.value

        locked = 0
        seen = set()
        page, total_pages = 1, 1
        while page <= total_pages:
            data = self._api(
                f"content/chapters/page?sortDirection=ASC&bookId={book_id}"
                f"&pageNumber={page}&pageSize={_PAGE_SIZE}"
            )
            total_pages = data.get("totalPages") or 0
            for c in data.get("list") or []:
                if c.get("status") != "published" or c["id"] in seen:
                    continue
                if c.get("paywallStatus") != "free":
                    locked += 1
                    continue
                seen.add(c["id"])
                novel.add_chapter(
                    id=len(novel.chapters) + 1,
                    url=f"{_API}/content/chapters/{c['id']}",
                    title=(c.get("title") or "").strip(),
                )
            page += 1
        if locked:
            logger.info("%s: skipped %d locked chapter(s)", book_id, locked)

    def download_chapter(self, chapter: Chapter) -> None:
        chapter_id = chapter.url.rsplit("/", 1)[-1]
        data = self._api(f"content/chapters/{chapter_id}")
        if data.get("paywallStatus") != "free":
            raise LNException(f"Chapter is locked: {chapter.url}")
        body = _EMPTY_PARA.sub("", str(data.get("content") or "")).strip()
        if not body:
            raise LNException(f"Chapter body missing: {chapter.url}")
        chapter.body = body
