import logging
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urljoin

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_CHALLENGE_MARKERS = ("Just a moment", "cf-browser-verification", "captcha-delivery")


def _normalize(text: str) -> str:
    return (text or "").strip().lower()


CATEGORY_PATHS = [
    "/files/chinese/",
    "/files/world/",
    "/files/old/",
    "/files/youth/",
    "/files/dushi/",
    "/files/yuanchuang/",
    "/files/xunhuan/",
    "/files/sf/",
    "/files/terrorist/",
    "/files/little/",
    "/files/yqxs/",
]
MAX_CATEGORY_PAGES = 10

# Book links look like /book7/huangtang/, /book2/11138/index.html, /101/xjr88/
BOOK_HREF_RE = re.compile(r"^/(?:book\d*|\d{3})/[^/]+/(?:index\.html)?$")
PAGER_HREF_RE = re.compile(r"^\d+-\d+\.html$")
CHAPTER_HREF_RE = re.compile(r"^\d+\.html$")
_CATALOG_TTL = 7 * 24 * 60 * 60
_CATALOG: Optional[List[Dict[str, Any]]] = None
_CATALOG_AT = 0.0


class Kanunu8Crawler(SoupTemplate):
    base_url = [
        "https://www.kanunu8.com",
        "https://kanunu8.com",
    ]
    language = "zh"
    has_mtl = False
    can_search = True
    request_rate_limit = 1

    def _site(self) -> str:
        return self.scraper.origin.rstrip("/")

    @staticmethod
    def _parse_listing_link(text: str) -> Tuple[str, str]:
        # Listing text is "作者: 书名"
        match = re.match(r"^(.*?)[:：]\s*(.+)$", text)
        if match:
            return match.group(1).strip(), match.group(2).strip()
        return "", text

    def _listing_soup(self, url: str) -> PageSoup:
        resp = self.scraper.get(url)
        if any(marker in resp.text[:4096] for marker in _CHALLENGE_MARKERS):
            raise LNException(f"Listing {url} is a bot challenge, catalog not built")
        return self.scraper.make_soup(resp, "gbk")

    def _download_all_novels(self) -> List[Dict[str, Any]]:
        novels: List[Dict[str, Any]] = []
        seen: Set[str] = set()
        site = self._site()
        for cat_path in CATEGORY_PATHS:
            # Keep the trailing slash: pager links are relative ("29-2.html").
            cat_url = site + cat_path
            soup = self._listing_soup(cat_url)
            pager = sorted(
                {
                    str(a["href"])
                    for a in soup.find_all("a", href=True)
                    if PAGER_HREF_RE.match(str(a["href"]))
                },
                key=lambda h: int(re.findall(r"\d+", h)[-1]),
            )
            page_urls = [cat_url] + [
                urljoin(cat_url, href) for href in pager[: MAX_CATEGORY_PAGES - 1]
            ]
            for index, page_url in enumerate(page_urls):
                if index > 0:
                    soup = self._listing_soup(page_url)
                new_items = 0
                for a in soup.find_all("a", href=True):
                    href = str(a["href"])
                    if not BOOK_HREF_RE.match(href):
                        continue
                    url = urljoin(cat_url, href)
                    text = a.text
                    if not text or url in seen:
                        continue
                    seen.add(url)
                    new_items += 1
                    author, title = self._parse_listing_link(text)
                    novels.append({"title": title, "url": url, "author": author})
                if new_items == 0:
                    break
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
        """No server-side search (the box is a client-side Google CSE widget),
        so match the query against the category catalog."""
        terms = [_normalize(t) for t in query.split() if t.strip()]
        if not terms:
            return []
        results: List[SearchResult] = []
        for rec in self._fetch_all_novels():
            haystack = _normalize(f"{rec.get('title', '')} {rec.get('author', '')}")
            if all(term in haystack for term in terms):
                results.append(
                    SearchResult(
                        title=rec["title"],
                        url=rec["url"],
                        info=f"作者: {rec['author']}" if rec.get("author") else "",
                    )
                )
                if len(results) >= 20:
                    break
        return results

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        return self.scraper.get_soup(novel.url, encoding="gbk")

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        # The <title> of some books lists the part titles after the name ("X /X1,X2");
        # the <h1> carries the name alone.
        h1 = soup.select_one("h1")
        if h1 and h1.text:
            title = h1.text
        else:
            title_tag = soup.select_one("title")
            page_title = title_tag.text if title_tag else ""
            title = page_title.split(" - ")[0]
        novel.title = re.split(r"\s+by\s+", title)[0].strip() or "Unknown"

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        text = soup.get_text(" ", strip=True)
        match = re.search(r"作者[:：]\s*(.+?)\s*[^\s:：]{0,10}简介[:：]", text)
        novel.author = match.group(1).strip() if match else "Unknown"

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        text = soup.get_text(" ", strip=True)
        match = re.search(r"简介[:：]\s*(.+?)\s*(?:→|正文\s|查看图书全部分类)", text)
        novel.synopsis = match.group(1).strip() if match else ""

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        novel.status = NovelStatus.unknown.value

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        # Chapters sit under <div class="mulu-title"><h2> part headings (in document
        # order); a book without headings is one "正文" volume.
        seen = set()
        heading = "正文"
        for el in soup.select(".mulu-title h2, a[href]"):
            if el.name == "h2":
                heading = el.text or "正文"
                continue
            href = str(el.get("href") or "")
            if not CHAPTER_HREF_RE.match(href):
                continue
            url = urljoin(novel.url, href)
            title = el.text
            if not title or url in seen:
                continue
            seen.add(url)
            if not novel.volumes or novel.volumes[-1].title != heading:
                novel.add_volume(id=len(novel.volumes) + 1, title=heading)
            novel.add_chapter(url=url, title=title, volume=novel.volumes[-1].id)
        logger.info("kanunu8: %d chapters for %s", len(novel.chapters), novel.title)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter), encoding="gbk")

        body = soup.select_one("div.neirong")
        if not body:
            body = soup.select_one("#Article div.text")
            if body:
                # Drop the top/bottom prev-index-next navigation block.
                body.decompose("center, script, ins, iframe")
                for tag in body.find_all(["p", "div", "span"]):
                    if re.fullmatch(r"(?:上一页|回目录|下一页|\s)+", tag.get_text(" ", strip=True)):
                        tag.decompose()

        if not body:
            logger.warning("kanunu8: no body found at %s", chapter.url)
            chapter.body = ""
            return

        chapter.body = self.cleaner.extract_contents(body)
