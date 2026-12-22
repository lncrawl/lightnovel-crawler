from html import unescape
import logging
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import unquote, urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.core.models import parse_status
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_API = "https://chap.heliosarchive.online/wp-json/wp/v2"
_COVER = "https://assets.mvlempyr.app/images/600/{code}.webp"
_TAG_MOD = 1999999997
_TAG_BASE = 7
_MAX_PAGES = 300  # catalog pages, 100 novels each
_MAX_CHAPTER_PAGES = 200  # chapter post pages, 100 posts each
_CATALOG_CACHE: Optional[List[Dict[str, Any]]] = None


def _tag_id(novel_code: int) -> int:
    return pow(_TAG_BASE, int(novel_code), _TAG_MOD)


class MVLEmpyrCrawler(Crawler):
    base_url = [
        "https://www.mvlempyr.io/",
        "https://www.mvlempyr.com/",
        "https://mvlempyr.com/",
    ]
    language = "en"
    request_rate_limit = 1
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    # -- helpers ------------------------------------------------------- #

    def _novel_url(self, slug: str) -> str:
        return f"{self._home()}novel/{slug}"

    def _novel_record(self, rec: Dict[str, Any]) -> SearchResult:
        code = rec.get("novel-code")
        return SearchResult(
            title=unescape(str(rec.get("name") or "")).strip(),
            url=self._novel_url(str(rec["slug"])),
            info=f"{rec.get('total-chapters') or 0} chapters",
            cover=_COVER.format(code=code) if code else "",
        )

    def _fetch_all_novels(self) -> List[Dict[str, Any]]:
        global _CATALOG_CACHE
        if _CATALOG_CACHE is None:
            _CATALOG_CACHE = self._download_all_novels()
        return _CATALOG_CACHE

    def _download_all_novels(self) -> List[Dict[str, Any]]:
        novels: List[Dict[str, Any]] = []
        expected: Optional[int] = None
        fetched = 0
        for page in range(1, _MAX_PAGES + 1):
            resp = self.scraper.get(
                f"{_API}/mvl-novels?per_page=100&page={page}&orderby=id&order=asc"
            )
            if resp.headers.get("cf-mitigated") or "Just a moment" in resp.text[:2048]:
                raise LNException(f"Catalog page {page} is a Cloudflare challenge")
            batch = resp.json()
            if not isinstance(batch, list):
                batch = []
            if expected is None:
                expected = int(resp.headers.get("X-WP-Total") or 0) or None
            fetched += len(batch)
            novels.extend(x for x in batch if isinstance(x, dict) and x.get("slug"))
            total_pages = int(resp.headers.get("X-WP-TotalPages") or 1)
            if not batch or page >= total_pages:
                break
        else:
            raise LNException(f"Catalog exceeds {_MAX_PAGES} pages")

        if expected is not None and fetched != expected:
            raise LNException(f"Catalog incomplete: fetched {fetched} of {expected} novels")
        return novels

    def _fetch_novel_by_slug(self, slug: str) -> Optional[Dict[str, Any]]:
        found = self.scraper.get_json(f"{_API}/mvl-novels?slug={slug}&per_page=1")
        for rec in found if isinstance(found, list) else []:
            if isinstance(rec, dict) and rec.get("slug") == slug:
                return rec
        return None

    def _fetch_chapter_posts(self, novel_code: int) -> List[Dict[str, Any]]:
        posts: List[Dict[str, Any]] = []
        tag = _tag_id(novel_code)
        for page in range(1, _MAX_CHAPTER_PAGES + 1):
            resp = self.scraper.get(
                f"{_API}/posts?tags={tag}&per_page=100&page={page}&_fields=id,link,acf"
            )
            batch = resp.json()
            if not isinstance(batch, list):
                batch = []
            posts.extend(x for x in batch if isinstance(x, dict))
            total_pages = int(resp.headers.get("X-WP-TotalPages") or 1)
            if not batch or page >= total_pages:
                break
        else:
            raise LNException(f"Chapter list exceeds {_MAX_CHAPTER_PAGES} pages")
        return posts

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        results: List[SearchResult] = []
        for rec in self._fetch_all_novels():
            name = unescape(str(rec.get("name") or "")).lower()
            alt = str(rec.get("associated-names") or "").lower()
            if all(t in name or t in alt for t in terms):
                results.append(self._novel_record(rec))
            if len(results) >= 20:
                break
        return results

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        slug = unquote(urlparse(novel.url).path.rstrip("/").split("/")[-1])
        rec = self._fetch_novel_by_slug(slug)
        if rec is None:
            raise LNException(f"No novel found for slug '{slug}'")

        code = int(rec["novel-code"])
        novel.title = unescape(str(rec.get("name") or "")).strip()
        novel.author = unescape(str(rec.get("author-name") or "")).strip() or "Unknown"
        novel.cover_url = _COVER.format(code=code)

        status = str(rec.get("status") or "").strip().lower()
        novel.status = parse_status(status) or NovelStatus.unknown.value

        tags: List[str] = []
        for value in (rec.get("genre") or []) + (rec.get("tags") or []):
            value_text = unescape(str(value)).strip()
            if value_text and value_text not in tags:
                tags.append(value_text)
        novel.tags = tags
        # "Adult" genre and "R-18" tag are the site's own adult markers.
        if any(t.lower() in ("adult", "r-18") for t in tags):
            novel.is_adult = True

        synopsis_html = str(rec.get("synopsis") or rec.get("synopsis-text") or "")
        if synopsis_html:
            soup = self.scraper.make_soup(synopsis_html)
            novel.synopsis = self.cleaner.extract_contents(soup.body or soup)

        posts = self._fetch_chapter_posts(code)
        numbered: Dict[int, Dict[str, Any]] = {}
        for post in posts:
            acf = post.get("acf") or {}
            if not isinstance(acf, dict):
                continue
            try:
                if int(acf.get("novel_code") or 0) != code:
                    continue
                number = int(acf.get("chapter_number") or 0)
            except (TypeError, ValueError):
                continue
            numbered.setdefault(number, post)

        for number in sorted(numbered):
            post = numbered[number]
            acf = post.get("acf") or {}
            if not isinstance(acf, dict):
                acf = {}
            title = unescape(str(acf.get("ch_name") or "")).strip() or f"Chapter {number}"
            novel.add_chapter(
                title=title,
                url=f"{self._home()}chapter/{code}-{number}",
            )

        if not novel.chapters:
            logger.warning("No chapters found for %s", novel.url)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        body = soup.select_one("#chapter-content")
        if not body:
            chapter.body = ""
            return

        for bad in body.select("script, style, ins, iframe, form"):
            bad.decompose()

        chapter.body = self.cleaner.extract_contents(body)

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
