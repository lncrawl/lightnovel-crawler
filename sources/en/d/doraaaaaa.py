"""doraaaaaa.jimdofree.com — English translations hosted on JimdoFree.

One blog category per novel (``/blog/<slug>/``); its first page lists the ten
newest chapter posts (``/<yyyy>/<mm>/<dd>/<slug>/``) and older posts come from
Jimdo's ``/app/blogpage?page=<n>&category=<title>`` endpoint named in the
page's inline script.
"""

import logging
import re
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote, urljoin, urlparse

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_MAX_PAGES = 100  # blogpage pages per novel (ten posts each)
_POST_RE = re.compile(r"^/\d{4}/\d{2}/\d{2}/[^/]+/$")
_CATEGORY_RE = re.compile(r"/app/blogpage\?page=\d+&withinCms=&layout=0&category=([^'\"]+)")
_CHAPTER_HEAD_RE = re.compile(r"^\s*[A-Za-z]{2,}\s+\d+\s*$", re.IGNORECASE)
_LOCKED_RE = re.compile(
    r"this (?:post|chapter) is locked|unlock this chapter"
    r"|available (?:only )?to (?:subscribers|members|premium)",
    re.IGNORECASE,
)
_NO_VALUE = {"", "home", "blog", "contact", "about", "sitemap"}


class DoraaaaaaCrawler(SoupTemplate):
    base_url = ["https://doraaaaaa.jimdofree.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog_cache: Optional[List[Dict[str, str]]] = None

    # -- catalog ------------------------------------------------------- #

    def _download_catalog(self) -> List[Dict[str, str]]:
        soup = self.scraper.get_soup(self.scraper.origin)
        records: List[Dict[str, str]] = []
        seen = set()
        for a in soup.select("a[href]"):
            href = str(a.get("href") or "")
            url = self.absolute_url(href, page_url=self.scraper.origin)
            path = urlparse(url).path
            match = re.match(r"^/blog/([^/]+)/?$", path)
            text = a.get_text(separator=" ", strip=True)
            if not match or not text or text.lower() == "read":
                continue
            slug = match.group(1).lower()
            if slug in seen or slug in _NO_VALUE:
                continue
            seen.add(slug)
            records.append({"title": text, "url": url})
        if len(records) < 5:
            raise LNException(f"Catalog implausibly small: {len(records)} novels in site menu")
        return records

    def _catalog(self) -> List[Dict[str, str]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._download_catalog()
        return self._catalog_cache

    def search(self, query: str) -> Iterable[SearchResult]:
        words = query.lower().split()
        if not words:
            return []
        results = [
            SearchResult(title=rec["title"], url=rec["url"])
            for rec in self._catalog()
            if all(word in rec["title"].lower() for word in words)
        ]
        return results[:50]

    # -- novel --------------------------------------------------------- #

    @staticmethod
    def _slug_from_url(url: str) -> str:
        parts = [p for p in urlparse(url).path.split("/") if p]
        return unquote(parts[-1]) if parts else ""

    @staticmethod
    def _posts(soup: PageSoup, page_url: str) -> List[Tuple[str, str]]:
        """(title, url) of the chapter posts listed on one blog page."""
        found: List[Tuple[str, str]] = []
        for a in soup.select("a[href]"):
            heading = a.find("h2")
            if not heading:
                continue
            full = urljoin(page_url, str(a.get("href") or ""))
            if not _POST_RE.match(urlparse(full).path):
                continue
            title = heading.get_text(separator=" ", strip=True)
            if title:
                found.append((title, full))
        return found

    def _category_param(self, soup: PageSoup) -> Optional[str]:
        for script in soup.select("script"):
            match = _CATEGORY_RE.search(str(script))
            if match:
                return match.group(1)
        return None

    def _home_synopsis(self, slug: str, title: str) -> str:
        soup = self.scraper.get_soup(self.scraper.origin)
        best = ""
        buffer: List[str] = []
        for el in soup.find_all(["p", "h1", "h2", "a"]):
            if el.name in ("h1", "h2"):
                buffer = []
                continue
            if el.name == "a":
                if el.text.lower() != "read":
                    continue
                match = re.search(r"/blog/([^/]+)/?$", str(el.get("href") or ""))
                if not match:
                    continue
                if match.group(1).lower() == slug:
                    block = "\n".join(t for t in buffer if not t.lower().startswith(title.lower()))
                    if len(block) > len(best):
                        best = block
                buffer = []
                continue
            text = " ".join(el.get_text(separator=" ", strip=True).split())
            read_slug = ""
            for a in el.select("a[href]"):
                if a.text.lower() == "read":
                    match = re.search(r"/blog/([^/]+)/?$", str(a.get("href") or ""))
                    if match:
                        read_slug = match.group(1).lower()
            if read_slug:
                if read_slug == slug:
                    block = "\n".join(t for t in buffer if not t.lower().startswith(title.lower()))
                    if len(block) > len(best):
                        best = block
                buffer = []
                continue
            if text:
                buffer.append(text)
        return best

    def read_novel(self, novel: Novel) -> None:
        slug = self._slug_from_url(novel.url)
        soup = self.scraper.get_soup(novel.url)

        heading = soup.select_one("h1")
        novel.title = heading.text if heading else slug.replace("-", " ").strip()
        logger.info("Novel title: %s", novel.title)

        synopsis = self._home_synopsis(slug, novel.title)
        if synopsis:
            novel.synopsis = synopsis

        seen = set()
        posts: List[Tuple[str, str]] = []

        def collect(page_soup: PageSoup, page_url: str) -> int:
            added = 0
            for title, url in self._posts(page_soup, page_url):
                if url in seen:
                    continue
                seen.add(url)
                posts.append((title, url))
                added += 1
            return added

        collect(soup, novel.url)
        category = self._category_param(soup)
        if category:
            for page in range(2, _MAX_PAGES + 1):
                url = (
                    f"{self.scraper.origin}app/blogpage?page={page}"
                    f"&withinCms=&layout=0&category={category}"
                )
                fragment = self.scraper.get_soup(url)
                if collect(fragment, url) == 0:
                    break
            else:
                logger.warning(
                    "Stopped after %d blog pages of %s: later posts not read",
                    _MAX_PAGES,
                    novel.url,
                )

        for title, url in reversed(posts):
            novel.chapters.append(
                Chapter(id=len(novel.chapters) + 1, title=title, url=url, volume=1)
            )
        if not novel.chapters:
            raise LNException(f"No chapter posts at {novel.url}")
        novel.volumes = [Volume(id=1)]

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("div.j-blog-content") or soup.select_one("article.j-blog")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        if _LOCKED_RE.search(body.get_text(separator=" ", strip=True)):
            raise LNException(f"Locked chapter: {chapter.url}")
        paras = [p for p in body.select("p") if p.text]
        if paras and _CHAPTER_HEAD_RE.match(paras[0].get_text(separator=" ", strip=True)):
            paras[0].decompose()
            if len(paras) > 1 and paras[1].text == "***":
                paras[1].decompose()
        chapter.body = self.cleaner.extract_contents(body)
