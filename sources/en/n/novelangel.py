"""novelangel.com - English translations of Chinese, Japanese and Korean novels.

The site is a React front end on www.novelangel.com over a JSON API on
api.novelangel.com/api/v1.

- Catalog: /books?page=N&limit=M (paginated; ``pagination.totalPages``).
- Novel: /books/<slug> returns the record and its chapter list (``chapterNo``,
  ``title``, ``isLocked``). Chapters with ``isLocked`` set are paywalled (coin
  unlock) and are skipped and counted in the log.
- Bodies: /books/<slug>/chapters/<chapterNo> returns the HTML in
  ``data.chapter.content``.
"""

import html
import logging
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_SITE = "https://www.novelangel.com"
_API = "https://api.novelangel.com/api/v1"
_PAGE_SIZE = 50
_MAX_PAGES = 50  # 50 x 50 books
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}


def _unwrap(payload: Any) -> Dict[str, Any]:
    """API responses nest the record under ``data``; accept both shapes."""
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        return payload["data"]
    return payload if isinstance(payload, dict) else {}


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _tags(value: Any) -> List[str]:
    if isinstance(value, list):
        return [str(t).strip() for t in value if str(t).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _paragraphs(text: str) -> str:
    lines = [line.strip() for line in (text or "").splitlines()]
    return "".join(f"<p>{html.escape(line)}</p>" for line in lines if line)


class NovelAngelCrawler(CrawlerTemplate):
    base_url = [_SITE + "/", "https://api.novelangel.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog_cache: Optional[List[Dict[str, Any]]] = None
        # The API checks Origin; Referer is supplied by the scraper navigation chain.
        self.scraper.headers["Origin"] = _SITE

    # -- helpers ------------------------------------------------------- #

    def _api(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        return self.scraper.get_json(f"{_API}{path}", params=params)

    def _catalog(self) -> List[Dict[str, Any]]:
        if self._catalog_cache is not None:
            return self._catalog_cache

        books: Dict[str, Dict[str, Any]] = {}
        for page in range(1, _MAX_PAGES + 1):
            resp = self._api("/books", params={"page": page, "limit": _PAGE_SIZE}) or {}
            items = resp.get("data") if isinstance(resp, dict) else None
            items = [b for b in items or [] if isinstance(b, dict) and b.get("slug")]
            new = [b for b in items if b["slug"] not in books]
            for b in new:
                books[b["slug"]] = b
            total_pages = _as_int((resp.get("pagination") or {}).get("totalPages"))
            if not new or page >= total_pages:
                break

        if not books:
            raise LNException("novelangel: catalog is empty")
        self._catalog_cache = list(books.values())
        return self._catalog_cache

    def _slug_of(self, url: str) -> str:
        parts = [p for p in urlparse(url).path.split("/") if p]
        if "book" in parts:
            idx = parts.index("book")
            if idx + 1 < len(parts):
                return parts[idx + 1]
        raise LNException(f"Not a novel URL: {url}")

    def _novel_url(self, slug: str) -> str:
        return f"{_SITE}/book/{slug}"

    def _result(self, b: Dict[str, Any]) -> SearchResult:
        info_parts: List[str] = []
        if b.get("status"):
            info_parts.append(str(b["status"]).capitalize())
        info_parts.extend(_tags(b.get("tags"))[:4])
        return SearchResult(
            title=(b.get("title") or "").strip(),
            url=self._novel_url(str(b["slug"])),
            info=", ".join(info_parts),
            cover=b.get("bookImage") or None,
        )

    def search(self, query: str) -> List[SearchResult]:
        terms = [t for t in (query or "").lower().split() if t]
        if not terms:
            return []
        return [
            self._result(b)
            for b in self._catalog()
            if all(t in str(b.get("title") or "").lower() for t in terms)
        ][:50]

    def read_novel(self, novel: Novel) -> None:
        slug = self._slug_of(novel.url)
        book = _unwrap(self._api(f"/books/{slug}"))
        if not book.get("title"):
            raise LNException(f"Novel not found: {novel.url}")

        novel.title = str(book["title"]).strip()
        novel.author = (book.get("author") or "").strip()
        novel.cover_url = book.get("bookImage") or ""
        novel.synopsis = _paragraphs(book.get("description") or "")
        novel.tags = _tags(book.get("tags"))
        novel.status = _STATUS.get(str(book.get("status") or "").lower(), NovelStatus.unknown.value)

        chapters = [c for c in book.get("chapters") or [] if isinstance(c, dict)]
        chapters.sort(key=lambda c: _as_int(c.get("chapterNo")))

        locked = 0
        seen = set()
        for c in chapters:
            no = _as_int(c.get("chapterNo"))
            if no <= 0 or no in seen:
                continue
            seen.add(no)
            if c.get("isLocked") is True:
                locked += 1
                continue
            novel.add_chapter(
                url=f"{_SITE}/book/{slug}/chapter/{no}",
                title=(c.get("title") or "").strip(),
            )
        if locked:
            logger.info("%s: skipped %d locked (coin) chapter(s)", novel.url, locked)

    def download_chapter(self, chapter: Chapter) -> None:
        url = chapter.url or ""
        parts = [p for p in urlparse(url).path.split("/") if p]
        if "chapter" not in parts or parts.index("chapter") < 2:
            raise LNException(f"Bad chapter URL: {url}")
        slug = parts[parts.index("chapter") - 1]
        no = parts[parts.index("chapter") + 1]

        data = self._api(f"/books/{slug}/chapters/{no}") or {}
        chap = (data.get("data") or {}).get("chapter") or {}
        content = chap.get("content") or ""
        if chap.get("isLocked") is True or not content.strip():
            raise LNException(f"Chapter is locked: {url}")
        chapter.body = self.cleaner.extract_contents(self.scraper.make_soup(content).body)
