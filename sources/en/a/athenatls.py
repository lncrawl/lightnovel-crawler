"""Athena Translations (athenatls.com) - WordPress (novelhub theme).

The WP REST post and novel endpoints are not usable: chapter posts are
protected and their content is empty in the API. Instead:

- catalog and metadata: ``wp-json/novelhub/v1/books`` (one record per novel);
- novel page ``/novel/<slug>/``: table of contents (``a.i2-ch`` inside
  ``details.nv-vol``), cover and synopsis;
- chapter page: prose in ``div.i2-read__prose``.

Locked chapters (``"locked": true`` in ``window.__chapterList``) are skipped
and counted in the log.
"""

import json
import logging
import re
from typing import Any, Dict, List, Optional, Set

from lncrawl.core import Chapter, CrawlerTemplate, Novel, PageSoup, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)
_CHLIST_RE = re.compile(r"window\.__chapterList\s*=\s*(\[.*?\]);", re.DOTALL)


class AthenaTLSCrawler(CrawlerTemplate):
    base_url = ["https://athenatls.com/"]
    language = "en"
    has_mtl = False
    can_search = True
    request_rate_limit = 1

    @property
    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def initialize(self) -> None:
        self.cleaner.bad_css.add(".i2-ad__k")
        self._books: Optional[List[Dict[str, Any]]] = None

    def _catalog(self) -> List[Dict[str, Any]]:
        if self._books is None:
            data = self.scraper.get_json(f"{self._home}wp-json/novelhub/v1/books")
            self._books = data if isinstance(data, list) else []
        return self._books

    def _result(self, b: Dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=(b.get("t") or "").strip(),
            url=self.absolute_url(str(b.get("u") or ""), page_url=self._home),
            info=f"{b.get('n', 0)} chapters · {b.get('au', '')}".strip(" ·"),
        )

    def search(self, query: str) -> List[SearchResult]:
        q = query.lower()
        hits = [
            b
            for b in self._catalog()
            if q in " ".join(str(b.get(k) or "") for k in ("t", "j", "r", "au", "tr")).lower()
        ]
        return [self._result(b) for b in hits][:50]

    def read_novel(self, novel: Novel) -> None:
        slug = novel.url.rstrip("/").split("/")[-1]
        book = next(
            (b for b in self._catalog() if (b.get("u") or "").rstrip("/").endswith("/" + slug)),
            {},
        )
        soup = self.scraper.get_soup(novel.url)

        title = (book.get("t") or "").strip()
        if not title:
            h1 = soup.select_one("h1")
            title = h1.get_text(" ", strip=True) if h1 else ""
        novel.title = title
        novel.author = (book.get("au") or "").strip()
        novel.translators = [book["tr"].strip()] if book.get("tr") else []
        novel.tags = [g.strip() for g in (book.get("g") or "").split(",") if g.strip()]
        novel.alternative_titles = [str(x) for x in (book.get("j"), book.get("r")) if x]

        img = soup.select_one(".nv-plate__cv img") or soup.select_one('meta[property="og:image"]')
        if img:
            novel.cover_url = self.absolute_url(
                str(img.get("src") or img.get("content") or ""),
                page_url=novel.url,
            )
        lead = soup.select_one(".i2-under__lead")
        novel.synopsis = lead.get_text(" ", strip=True) if lead else ""

        locked_numbers = self._locked_numbers(soup)
        locked = 0
        seen = set()
        for vol in soup.select("details.nv-vol"):
            head = vol.select_one("summary")
            vol_id = len(novel.volumes) + 1
            novel.add_volume(
                id=vol_id,
                title=head.get_text(" ", strip=True)[:60] if head else "",
            )
            for a in vol.select("a.i2-ch"):
                url = self.absolute_url(str(a.get("href") or ""), page_url=novel.url)
                if not url or url in seen:
                    continue
                seen.add(url)
                number = a.get("data-number", "")
                if number in locked_numbers:
                    locked += 1
                    continue
                title = (a.select_one(".i2-ch__t") or a).get_text(" ", strip=True)
                novel.add_chapter(
                    id=len(novel.chapters) + 1,
                    volume=vol_id,
                    title=title,
                    url=url,
                )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)

    def _locked_numbers(self, soup: PageSoup) -> Set[str]:
        text = str(soup)
        m = _CHLIST_RE.search(text)
        if not m:
            return set()
        try:
            items = json.loads(m.group(1))
        except ValueError:
            return set()
        return {str(i.get("number")) for i in items if isinstance(i, dict) and i.get("locked")}

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        prose = soup.select_one("div.i2-read__prose")
        if not prose:
            raise LNException(f"No chapter prose: {chapter.url}")
        chapter.body = self.cleaner.extract_contents(prose)
