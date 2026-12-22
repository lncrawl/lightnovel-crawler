"""ReadNovel EU (readnovel.eu, formerly wuxiaworld.eu) — English, Next.js site.

Pages carry their data in ``__NEXT_DATA__``, and the same data is served as JSON
under ``/_next/data/<buildId>/<page>.json``, which is what this source calls:

- catalog: ``browse`` (popular order) and ``search/<query>?q=<query>``;
- novel: ``novel/<slug>`` returns metadata plus the first 100 TOC entries, and
  ``?page=N`` returns the next ones (``toc.ranges`` lists the pages);
- chapter: ``chapter/<slug>-<number>`` with the body as ``chapter.paragraphs``.

The build id is read from the home page and refreshed once if a data route
answers 404 (it changes on each deploy).

MTL: each listing item carries ``isMtl``; MTL novels are filtered out of search
on the client side. Novels whose detail says MTL are still read, with ``is_mtl``
set.
"""

import html
import logging
import re
from typing import Any, Dict, List, cast
from urllib.parse import quote, unquote, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult, parse_status
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_HOME = "https://readnovel.eu/"
_COVER = "https://cdn.wuxiaworld.eu/{key}-480.webp"
_BUILD_ID_RE = re.compile(r'"buildId":"([^"]+)"')
# Some free chapters carry the site's VIP badge in the title ("Chapter 878 VIP").
_VIP_BADGE_RE = re.compile(r"\s+VIP$")


class ReadNovelEuCrawler(CrawlerTemplate):
    base_url = [
        "https://readnovel.eu/",
        "https://wuxiaworld.eu/",
    ]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._build_id = ""
        self._mtl_skipped = 0

    # -- transport ----------------------------------------------------- #

    def _fetch_build_id(self) -> str:
        resp = self.scraper.get(_HOME)
        match = _BUILD_ID_RE.search(resp.text)
        if not match:
            raise LNException("Could not find the Next.js build id on the home page")
        return match.group(1)

    def _next_data(self, path: str, query: str = "") -> Dict[str, Any]:
        """JSON behind a page: ``/_next/data/<buildId>/<path>.json?<query>``."""
        refreshed = False
        while True:
            if not self._build_id:
                self._build_id = self._fetch_build_id()
            url = f"{_HOME}_next/data/{self._build_id}/{path}.json"
            if query:
                url += "?" + query
            try:
                resp = self.scraper.get(url)
            except Exception as e:
                # The scraper raises on 4xx, so a stale build id shows up here.
                status = getattr(getattr(e, "response", None), "status_code", None)
                if status == 404 and not refreshed:
                    self._build_id = ""
                    refreshed = True
                    continue
                raise
            return cast(Dict[str, Any], resp.json())

    # -- helpers ------------------------------------------------------- #

    @staticmethod
    def _is_mtl_item(item: Dict[str, Any]) -> bool:
        return item.get("isMtl") is True or str(item.get("slug", "")).endswith("-mtl")

    @staticmethod
    def _novel_url(slug: str) -> str:
        return f"{_HOME}novel/{slug}"

    def _item_to_result(self, item: Dict[str, Any]) -> SearchResult:
        status = parse_status(item.get("status") or "") or "Unknown"
        chapters = item.get("chapterCount") or 0
        info = f"{status}, {chapters} chapters"
        cover = _COVER.format(key=item["coverKey"]) if item.get("coverKey") else None
        return SearchResult(
            title=(item.get("title") or "").strip(),
            url=self._novel_url(item["slug"]),
            info=info,
            cover=cover,
        )

    def _listing_results(self, items: List[Dict[str, Any]]) -> List[SearchResult]:
        results: List[SearchResult] = []
        for item in items:
            if not item.get("slug"):
                continue
            if self._is_mtl_item(item):
                self._mtl_skipped += 1
                continue
            results.append(self._item_to_result(item))
        return results

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> List[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        data = self._next_data("search/" + quote(query, safe=""), "q=" + quote(query, safe=""))
        items = (data.get("pageProps") or {}).get("result", {}).get("items") or []
        before = self._mtl_skipped
        results = self._listing_results(items)[:20]
        logger.info(
            "Search '%s': %d results, %d MTL filtered",
            query,
            len(results),
            self._mtl_skipped - before,
        )
        return results

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        novel.volumes = []
        novel.chapters = []
        slug = unquote(urlparse(novel.url).path.rstrip("/").split("/")[-1])
        data = self._next_data(f"novel/{slug}", f"slug={quote(slug, safe='')}")
        pp = data.get("pageProps") or {}
        book = pp.get("novel")
        if not book:
            raise LNException(f"No novel found for slug '{slug}'")

        novel.title = (book.get("title") or "").strip()
        novel.alternative_titles = [
            t.strip() for t in book.get("altTitles") or [] if t and t.strip()
        ]
        novel.author = (book.get("author") or {}).get("name") or ""
        if book.get("coverKey"):
            novel.cover_url = _COVER.format(key=book["coverKey"])
        novel.synopsis = (book.get("description") or "").strip()
        novel.status = parse_status(book.get("status") or "") or "Unknown"
        novel.is_adult = bool(book.get("isAdult"))

        genres = book.get("genres") or []
        tags = book.get("tags") or []
        names: List[str] = []
        for entry in genres + tags:
            name = (entry.get("name") or "").strip()
            if name and name not in names:
                names.append(name)
        novel.tags = names

        mtl_slugs = {g.get("slug") for g in genres} | {t.get("slug") for t in tags}
        if book.get("isMtl") or "mtl" in mtl_slugs or slug.endswith("-mtl"):
            novel.is_mtl = True
            logger.info("'%s' is MTL-tagged on the site; is_mtl set", novel.title)

        logger.info(
            "Novel: %s by %s (%s)",
            novel.title,
            novel.author,
            novel.status,
        )

        toc = pp.get("toc") or {}
        numbered: Dict[int, Dict[str, Any]] = {}
        pages_read = [(toc.get("range") or {}).get("page", 1)]
        items = list(toc.get("items") or [])
        for rng in toc.get("ranges") or []:
            page = rng.get("page")
            if page is None or page in pages_read:
                continue
            pages_read.append(page)
            page_data = self._next_data(f"novel/{slug}", f"slug={quote(slug, safe='')}&page={page}")
            items.extend(((page_data.get("pageProps") or {}).get("toc") or {}).get("items") or [])

        for item in items:
            number = item.get("number")
            if isinstance(number, int):
                numbered.setdefault(number, item)

        for number in sorted(numbered):
            item = numbered[number]
            raw_title = (item.get("title") or "").strip()
            stripped = _VIP_BADGE_RE.sub("", raw_title)
            if not re.fullmatch(r"Chapter \d+", stripped):
                stripped = raw_title
            title = stripped or f"Chapter {number}"
            novel.add_chapter(
                title=title,
                url=f"{_HOME}chapter/{slug}-{number}",
            )

        if not novel.chapters:
            logger.warning("No chapters found for %s", novel.url)

    def download_chapter(self, chapter: Chapter) -> None:
        slug_number = self.absolute_url(chapter.url).rstrip("/").rsplit("/", 1)[-1]
        data = self._next_data(f"chapter/{slug_number}", f"slug={quote(slug_number, safe='')}")
        ch = ((data.get("pageProps") or {}).get("data") or {}).get("chapter") or {}
        paragraphs = [p.strip() for p in ch.get("paragraphs") or [] if p and p.strip()]
        chapter.body = "".join(f"<p>{html.escape(p, quote=False)}</p>" for p in paragraphs)
