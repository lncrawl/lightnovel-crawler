import logging
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

GENRES = [
    "玄幻",
    "奇幻",
    "武俠",
    "仙俠",
    "都市",
    "言情",
    "歷史",
    "軍事",
    "游戲",
    "競技",
    "科幻",
    "靈異",
    "全本",
]
MAX_PAGES_PER_GENRE = 50
BOOK_HREF_RE = re.compile(r"^(?:https?://[^/]+)?/Book/(\d+)/?$")
_CHALLENGE_MARKERS = ("Just a moment", "cf-browser-verification", "captcha-delivery")
_CATALOG_TTL = 7 * 24 * 60 * 60
_CATALOG: Optional[List[Dict[str, Any]]] = None
_CATALOG_AT = 0.0


def _normalize(text: str) -> str:
    return (text or "").strip().lower()


class HjwzwCrawler(SoupTemplate):
    base_url = "https://www.hjwzw.com"
    language = "zh"
    has_mtl = False
    can_search = True
    request_rate_limit = 1
    chapter_body_selector = 'div[style*="text-indent"]'

    def _site(self) -> str:
        return self.scraper.origin.rstrip("/")

    def _download_all_novels(self) -> List[Dict[str, Any]]:
        novels: List[Dict[str, Any]] = []
        seen = set()
        for genre in GENRES:
            for page in range(1, MAX_PAGES_PER_GENRE + 1):
                resp = self.scraper.get(f"{self._site()}/Channel/{quote(genre)}/{page}")
                if any(marker in resp.text[:4096] for marker in _CHALLENGE_MARKERS):
                    raise LNException(
                        f"Listing {genre}/{page} is a bot challenge, catalog not built"
                    )
                soup = self.scraper.make_soup(resp)
                books = self._book_links(soup)
                covers = self._covers(soup)
                if not books:
                    # An empty first page or a page without the listing container is a block, not the end
                    if page == 1 or not soup.select_one("#BookMark"):
                        raise LNException(f"Listing {genre}/{page} has no books, catalog not built")
                    break
                new_items = 0
                for book_id, title in books:
                    if book_id in seen:
                        continue
                    seen.add(book_id)
                    new_items += 1
                    novels.append(
                        {
                            "title": title,
                            "url": f"{self._site()}/Book/{book_id}",
                            "cover": covers.get(book_id),
                        }
                    )
                if new_items == 0:
                    break
        if len(novels) < 20:
            raise LNException(f"Genre walk found only {len(novels)} novels, catalog not built")
        return novels

    def _fetch_all_novels(self) -> List[Dict[str, Any]]:
        global _CATALOG, _CATALOG_AT
        now = time.time()
        if _CATALOG is not None and now - _CATALOG_AT < _CATALOG_TTL:
            return _CATALOG
        records = self._download_all_novels()
        _CATALOG = records
        _CATALOG_AT = now
        return records

    def search(self, query: str) -> Iterable[SearchResult]:
        # /Search.aspx answers every query with a 530-byte interstitial page,
        # so search runs over the genre-listing catalog instead.
        terms = [_normalize(t) for t in query.split() if t.strip()]
        if not terms:
            return []
        results: List[SearchResult] = []
        for rec in self._fetch_all_novels():
            title = _normalize(rec.get("title", ""))
            if all(term in title for term in terms):
                result = SearchResult(title=rec["title"], url=rec["url"])
                if rec.get("cover"):
                    result["cover"] = rec["cover"]
                results.append(result)
                if len(results) >= 20:
                    break
        return results

    @staticmethod
    def _book_links(soup: PageSoup) -> List[Tuple[str, str]]:
        """Return (book_id, title) pairs; the title link is often an empty image link."""
        found: Dict[str, str] = {}
        for a in soup.select('a[href^="/Book/"]'):
            match = BOOK_HREF_RE.match(str(a.get("href") or ""))
            if not match:
                continue
            book_id = match.group(1)
            text = a.get_text(" ", strip=True)
            if text:
                found[book_id] = text
            elif book_id not in found:
                title_attr = str(a.get("title") or "").strip()
                if title_attr:
                    found[book_id] = title_attr
        return list(found.items())

    def _covers(self, soup: PageSoup) -> Dict[str, str]:
        """Cover of each book whose listing card shows one; most cards are text only."""
        covers: Dict[str, str] = {}
        for a in soup.select('a[href^="/Book/"]'):
            match = BOOK_HREF_RE.match(str(a.get("href") or ""))
            cover = image_url(self, a.select_one("img"))
            if match and cover:
                covers.setdefault(match.group(1), cover)
        return covers

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        match = re.search(r"/Book(?:/Read)?/(\d+)", novel.url)
        if not match:
            raise LNException(f"Cannot find book id in {novel.url}")
        book_id = match.group(1)
        return self.scraper.get_soup(f"{self._site()}/Book/{book_id}")

    @staticmethod
    def _meta(soup: PageSoup, name: str) -> str:
        tag = soup.select_one(f'meta[property="{name}"]')
        return str(tag.get("content") or "").strip() if tag else ""

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        novel.title = self._meta(soup, "og:novel:book_name") or self._meta(soup, "og:title")

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        novel.author = self._meta(soup, "og:novel:author")

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = self._meta(soup, "og:image")
        if cover:
            novel.cover_url = self.absolute_url(cover)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        novel.synopsis = self._synopsis(soup) or self._meta(soup, "og:description")

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        status = self._meta(soup, "og:novel:status")
        if "連載" in status:
            novel.status = NovelStatus.ongoing.value
        elif "完結" in status or "完本" in status:
            novel.status = NovelStatus.completed.value

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        tags: List[str] = []
        category = self._meta(soup, "og:novel:category")
        if category:
            tags.append(category)
        # The book's own tags; other books' tag links (recommendation lists) share the "標簽:" prefix.
        for a in soup.select('a[title^="小說分類標簽:"]'):
            text = a.get_text(" ", strip=True)
            if text and text not in tags:
                tags.append(text)
        novel.tags = tags

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        novel.edition = "Raw"

    @staticmethod
    def _synopsis(soup: PageSoup) -> str:
        marker = soup.tag.find(string=re.compile("【內容簡介】")) if soup.tag else None
        if not marker:
            return ""
        text = str(marker).split("【內容簡介】", 1)[1]
        return text.strip()

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        match = re.search(r"/Book(?:/Read)?/(\d+)", novel.url)
        if not match:
            raise LNException(f"Cannot find book id in {novel.url}")
        book_id = match.group(1)
        chapter_list = self.scraper.get_soup(f"{self._site()}/Book/Chapter/{book_id}")
        seen = set()
        for a in chapter_list.select('a[href^="/Book/Read/"]'):
            href = str(a.get("href") or "")
            if not re.match(r"^/Book/Read/\d+,\d+$", href) or href in seen:
                continue
            seen.add(href)
            novel.add_chapter(
                title=a.get_text(" ", strip=True),
                url=self.absolute_url(href),
            )

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            chapter.body = ""
            return
        # Remove the book link, the bold site name and scripts.
        soup.decompose("script, b, a[href^='/Book/']")
        # Remove the banner text ("請記住本站域名") and the header line that
        # repeats the chapter title; both are bare text nodes in the container.
        title = (chapter.title or "").strip()
        if soup.tag:
            for node in list(soup.tag.find_all(string=True)):
                text = str(node).strip()
                if "請記住本站域名" in text or (title and text == title):
                    node.extract()
        chapter.body = self.cleaner.extract_contents(soup)
