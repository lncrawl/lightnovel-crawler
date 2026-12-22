"""rechapters.com — English web-novel translation platform (Next.js + JSON API).

Unlike a typical Next.js SPA, the reader content is served by a plain JSON API
with no auth for free chapters (``/api/account/chapter/<book>/<chapter>/access``
reports whether a chapter is free, and the site's paid chapters are simply not
returned):

* ``GET /api/search?q=&pageSize=&cursor=``                 search
* ``GET /api/book/<id>/chapters/buckets?languageCode=``    TOC bucket index
* ``GET /api/book/<id>/chapters?bucket=&order=asc``        one bucket of chapters
* ``GET /api/account/chapter/<id>/<chapter>/content``      chapter blocks

Chapter bodies are returned as ordered ``pageBlocks`` and paginated by
``weightPage`` (1-based); ``pageMetas``/``totalBlockCount`` drive the loop.
Book metadata comes from the page's schema.org JSON-LD plus the search record
(status, alternate titles, tags).  Reader URLs look like
``/book/<slug>-<id>/<chapterNanoId>``.
"""

import html
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple, cast
from urllib.parse import quote, urlencode, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_STATUSES = {
    "completed": "Completed",
    "ongoing": "Ongoing",
    "hiatus": "Hiatus",
    "dropped": "Hiatus",
}

_BOOK_ID_RE = re.compile(r"-([a-z0-9]{12})$", re.IGNORECASE)
_STATUS_TEXT_RE = re.compile(r"\bonline free\s*[—–-]\s*([^.]*?)\s*\.", re.IGNORECASE)
_CREDIT_RE = re.compile(
    r"translator\s*[:：]\s*([^|]+?)(?:\s*editor\s*[:：]\s*(.+))?$", re.IGNORECASE
)


class ReChaptersCrawler(CrawlerTemplate):
    base_url = [
        "https://www.rechapters.com/",
        "https://rechapters.com/",
    ]
    language = "en"
    can_search = True

    def initialize(self) -> None:
        self.cleaner.bad_css.update({"script", "style", "nav", "footer"})

    # -- helpers ------------------------------------------------------- #

    @property
    def _api(self) -> str:
        return f"{self.scraper.origin}api"

    def _search_result(self, item: Dict[str, Any]) -> SearchResult:
        info = " | ".join(
            str(value)
            for value in (
                item.get("author"),
                item.get("writingStatusCode"),
                item.get("chapterCount"),
            )
            if value
        )
        return SearchResult(
            title=(item.get("title") or "").strip(),
            url=f"{self.scraper.origin}book/{item.get('slug', '')}-{item.get('nanoId', '')}",
            info=info,
        )

    def _book_slug_id(self, url: str = "") -> Tuple[str, str]:
        path = urlparse(url or self.novel_url).path
        parts = [part for part in path.split("/") if part]
        token = ""
        if "book" in parts:
            index = parts.index("book")
            if index + 1 < len(parts):
                token = parts[index + 1]
        elif parts:
            token = parts[0]
        match = _BOOK_ID_RE.search(token)
        if match:
            return token[: match.start()], match.group(1)
        return token, token

    def _book_id(self, url: str = "") -> str:
        return self._book_slug_id(url)[1]

    def _enrich_from_search(self, nano_id: str, title: str) -> Optional[Dict[str, Any]]:
        """Look the book up in search to grab status/alt titles/tags/authors."""
        if not title:
            return None
        try:
            data = self.scraper.get_json(
                f"{self._api}/search?{urlencode({'q': title, 'pageSize': 20})}"
            )
        except Exception as e:
            logger.debug("rechapters search metadata failed: %s", e)
            return None
        items = ((data or {}).get("data") or {}).get("items") or []
        for item in items:
            if item.get("nanoId") == nano_id:
                return cast(Dict[str, Any], item)
        return None

    @staticmethod
    def _book_jsonld(soup: Any) -> Dict[str, Any]:
        for script in soup.select('script[type="application/ld+json"]'):
            try:
                data = json.loads(script.string or script.get_text() or "{}")
            except json.JSONDecodeError:
                continue
            if isinstance(data, list):
                data = next(
                    (x for x in data if isinstance(x, dict) and x.get("@type") == "Book"),
                    None,
                )
            if isinstance(data, dict) and data.get("@type") == "Book":
                return data
        return {}

    # -- Crawler API --------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        data = self.scraper.get_json(
            f"{self._api}/search?{urlencode({'q': query, 'pageSize': 20})}"
        )
        items = ((data or {}).get("data") or {}).get("items") or []
        return [self._search_result(item) for item in items[:10]]

    def read_novel(self, novel: Novel) -> None:
        slug, nano_id = self._book_slug_id(novel.url)
        if not nano_id:
            raise LNException(f"Cannot determine book id from {novel.url!r}")

        soup = self.scraper.get_soup(self.absolute_url(novel.url))
        ld = self._book_jsonld(soup)

        novel.title = (ld.get("name") or "").strip()
        if not novel.title:
            og = soup.select_one('meta[property="og:title"]')
            if og and og.get("content"):
                novel.title = re.sub(r"\s*\(Full Novel[^)]*\)", "", str(og["content"])).strip()

        raw_authors = ld.get("author") or []
        if isinstance(raw_authors, dict):
            raw_authors = [raw_authors]
        authors = [a.get("name") for a in raw_authors if isinstance(a, dict) and a.get("name")]
        novel.author = ", ".join(str(a) for a in authors if a)

        novel.synopsis = (ld.get("description") or "").strip()

        image = ld.get("image")
        if image:
            novel.cover_url = self.absolute_url(image, page_url=novel.url)
        if not novel.cover_url:
            og = soup.select_one('meta[property="og:image"]')
            if og and og.get("content"):
                novel.cover_url = self.absolute_url(og["content"], page_url=novel.url)

        publisher = ld.get("publisher")
        if isinstance(publisher, dict) and publisher.get("name"):
            novel.english_publisher = publisher["name"]

        keywords = ld.get("keywords") or ""
        genres = [k.strip() for k in keywords.split(",") if k.strip()]
        novel.genres = genres
        novel.tags = list(genres)

        # schema.org has no status; the search record carries it (and alt titles).
        status: Optional[str] = None
        meta = self._enrich_from_search(nano_id, novel.title)
        if meta:
            code = str(meta.get("writingStatusCode") or "").lower()
            status = _STATUSES.get(code, "Unknown")

            titles = meta.get("titles") or []
            novel.alternative_titles = [
                str(t).strip() for t in titles if str(t).strip() and str(t).strip() != novel.title
            ]

            tags = [str(t).strip() for t in meta.get("tags") or [] if str(t).strip()]
            if tags:
                novel.tags = list(dict.fromkeys(genres + tags))
            if not novel.author:
                novel.author = ", ".join(
                    str(a).strip() for a in meta.get("authors") or [] if str(a).strip()
                )

        novel.status = status or self._status_from_page(soup)
        self._build_chapters(novel, slug, nano_id)

    def _status_from_page(self, soup: Any) -> str:
        meta = soup.select_one('meta[name="description"]')
        text = str(meta.get("content", "") if meta else "")
        match = _STATUS_TEXT_RE.search(text)
        status_text = (str(match.group(1) if match else text or "")).lower()
        if "complete" in status_text:
            return "Completed"
        if "ongoing" in status_text or "releasing" in status_text:
            return "Ongoing"
        if "hiatus" in status_text or "drop" in status_text or "pause" in status_text:
            return "Hiatus"
        return "Unknown"

    def _build_chapters(self, novel: Novel, slug: str, nano_id: str) -> None:
        provider = f"{self._api}/book/{quote(nano_id)}"
        buckets_data = self.scraper.get_json(
            f"{provider}/chapters/buckets?{urlencode({'languageCode': 'en'})}"
        )
        buckets = ((buckets_data or {}).get("data") or {}).get("buckets") or []
        if not buckets:
            raise LNException(f"No chapter buckets for {nano_id!r}")

        novel.volumes = []
        novel.chapters = []
        novel.add_volume(id=1, title="Volume 1")
        for bucket in sorted(buckets, key=lambda b: b.get("index", 0)):
            params = urlencode(
                {
                    "languageCode": "en",
                    "bucket": bucket.get("index", 0),
                    "order": "asc",
                }
            )
            page = self.scraper.get_json(f"{provider}/chapters?{params}") or {}
            items = (page.get("data") or {}).get("items") or []
            for item in items:
                cid = item.get("chapterNanoId")
                if not cid:
                    continue
                novel.add_chapter(
                    title=(item.get("title") or "").strip() or f"Chapter {len(novel.chapters) + 1}",
                    url=f"{self.scraper.origin}book/{slug}-{nano_id}/{cid}",
                    volume=1,
                )

        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

        # Translator/Editor credit lives in the first text block of chapter 1.
        if novel.chapters and not novel.translators:
            try:
                first_block = self._fetch_blocks(novel.chapters[0])
                credit = (
                    first_block[0].get("block", {}).get("content") if first_block else ""
                ) or ""
                match = _CREDIT_RE.search(credit.strip())
                if match:
                    translator = match.group(1).strip()
                    editor = (match.group(2) or "").strip()
                    if translator:
                        novel.translators = [translator]
                    if editor:
                        novel.editors = [editor]
            except Exception as e:
                logger.debug("rechapters credit parse failed: %s", e)

    # -- content ------------------------------------------------------- #

    def _fetch_blocks(self, chapter: Chapter) -> List[Dict[str, Any]]:
        chapter_url = self.absolute_url(chapter.url)
        chapter_id = urlparse(chapter_url).path.rstrip("/").rsplit("/", 1)[-1]
        provider = (
            f"{self._api}/account/chapter/{quote(self._book_id(chapter_url))}/"
            f"{quote(chapter_id)}/content"
        )
        blocks: List[Dict[str, Any]] = []
        page = 1
        while True:
            params = urlencode({"languageCode": "en", "weightPage": page})
            data = self.scraper.get_json(f"{provider}?{params}") or {}
            payload = data.get("data") or {}
            page_blocks = payload.get("pageBlocks") or []
            if not page_blocks:
                break
            blocks.extend(page_blocks)
            total = payload.get("totalBlockCount")
            if total is None or len(blocks) >= total:
                break
            page += 1
            if page > 100:
                break
        return blocks

    def download_chapter(self, chapter: Chapter) -> None:
        blocks = self._fetch_blocks(chapter)
        chapter.body = self._blocks_to_html(blocks)

    @staticmethod
    def _blocks_to_html(blocks: List[Dict[str, Any]]) -> str:
        parts: List[str] = []
        for entry in blocks:
            block = entry.get("block") or {}
            kind = block.get("type")
            content = block.get("content")
            if kind == "image" or block.get("src"):
                src = block.get("src") or content
                if src:
                    parts.append(f'<img src="{html.escape(str(src), quote=True)}" />')
            elif isinstance(content, str) and content.strip():
                if re.search(r"<[a-z][\s>/]", content, re.IGNORECASE):
                    parts.append(content)
                else:
                    parts.append(f"<p>{html.escape(content, quote=False)}</p>")
        return "".join(parts)
