import logging
import re
import time
from typing import Dict, Iterable, List, Set

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

# Genre pages 8 and 10 are empty on the site right now; empty pages are fine.
_CATALOG_PAGES = (
    ["/"] + [f"/class/{n}_1.html" for n in (1, 2, 3, 4, 5, 6, 7, 8, 10)] + ["/full.html"]
)
_NOVEL_HREF = re.compile(r"^(https?://[^/]+)?/ddk\d+/?$")
_BOILERPLATE = re.compile(r"各位书友要是觉得.*$", re.DOTALL)
# site banner and link lines at the end of bodies, and an inline "雅文吧" mark in some
_LINE_WATERMARK = re.compile(r"^1秒记住顶点小说|^\(https?://[^)\s]+\)$")
_INLINE_WATERMARK = re.compile(r"﹏﹎＞[\s>]*﹎雅文吧")
_CATALOG_TTL = 24 * 60 * 60
_CATALOG: List[Dict[str, str]] = []
_CATALOG_AT = 0.0


class DingdiannCrawler(SoupTemplate):
    base_url = [
        "https://www.diandingnnn.cc/",
        "https://dingdlann.cc/",
        "https://dingdiann.com/",
    ]
    language = "zh"
    has_mtl = False
    can_search = True
    request_rate_limit = 1

    def _download_catalog(self) -> List[Dict[str, str]]:
        novels: Dict[str, Dict[str, str]] = {}
        base = self.scraper.origin.rstrip("/")
        for path in _CATALOG_PAGES:
            resp = self.scraper.get(base + path)
            if resp.status_code != 200 or "Just a moment" in resp.text[:2048]:
                raise LNException(f"Catalog page {path} returned HTTP {resp.status_code}")
            soup = self.scraper.make_soup(resp, "gbk")
            for a in soup.select("a[href]"):
                href = str(a["href"])
                if not _NOVEL_HREF.match(href):
                    continue
                title = a.text
                url = self.absolute_url(href)
                if not title or url in novels:
                    continue
                li = a.closest("li")
                cat = li.select_one("span.s1") if li else None
                novels[url] = {
                    "title": title,
                    "url": url,
                    "info": cat.text.strip("[]") if cat else "",
                }
        if not novels:
            raise LNException("Catalog is empty")
        return list(novels.values())

    def _catalog(self) -> List[Dict[str, str]]:
        global _CATALOG, _CATALOG_AT
        now = time.time()
        if _CATALOG and now - _CATALOG_AT < _CATALOG_TTL:
            return _CATALOG
        novels = self._download_catalog()
        _CATALOG = novels
        _CATALOG_AT = now
        return novels

    def search(self, query: str) -> Iterable[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        results: List[SearchResult] = []
        for rec in self._catalog():
            if all(t in rec["title"].lower() for t in terms):
                results.append(SearchResult(title=rec["title"], url=rec["url"], info=rec["info"]))
            if len(results) >= 20:
                break
        return results

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        return self.scraper.get_soup(novel.url, encoding="gbk")

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        h1 = soup.select_one("#info h1")
        novel.title = h1.text if h1 else ""
        if not novel.title:
            meta = soup.select_one("meta[property='og:novel:book_name']")
            novel.title = str(meta.get("content") or "").strip() if meta else ""
        logger.info("Novel title: %s", novel.title)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        author = soup.select_one("meta[property='og:novel:author']")
        if author and author.get("content"):
            novel.author = str(author["content"]).strip()

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = soup.select_one("meta[property='og:image']")
        if cover and cover.get("content"):
            novel.cover_url = self.absolute_url(str(cover["content"]))

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        category = soup.select_one("meta[property='og:novel:category']")
        if category and category.get("content"):
            novel.tags = [str(category["content"]).strip()]

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        state_meta = soup.select_one("meta[property='og:novel:status']")
        state = str(state_meta["content"]) if state_meta and state_meta.get("content") else ""
        if "完" in state:
            novel.status = NovelStatus.completed.value
        elif "连载" in state:
            novel.status = NovelStatus.ongoing.value

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        intro = soup.select_one("#intro")
        if intro:
            text = intro.get_text("\n", strip=True)
            novel.synopsis = _BOILERPLATE.sub("", text).strip()

    @staticmethod
    def _chapter_links(soup: PageSoup) -> List[PageSoup]:
        # The 正文卷 block (oldest first) holds the full list; the 最新章节
        # block above it repeats only the newest entries.
        listing = soup.select_one(".listmain dl") or soup
        links: List[PageSoup] = []
        in_body = False
        for node in listing.find_all(["dt", "dd"]):
            if node.name == "dt":
                in_body = "正文卷" in node.text
                continue
            if in_body:
                a = node.select_one("a[href]")
                if a:
                    links.append(a)
        if not links:
            links.extend(listing.select("dd a[href]"))
        return links

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        novel.add_volume(id=1, title="正文")
        seen: Set[str] = set()
        for a in self._chapter_links(soup):
            url = self.absolute_url(str(a["href"]))
            if not url or url in seen:
                continue
            seen.add(url)
            chapter_id = len(novel.chapters) + 1
            novel.add_chapter(
                id=chapter_id,
                url=url,
                title=a.text or f"Chapter {chapter_id}",
                volume=1,
            )
        if not novel.chapters:
            logger.warning("No chapters found for %s", novel.url)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter), encoding="gbk")
        body = soup.select_one("#content")
        if not body:
            chapter.body = ""
            return
        body.decompose("script, style")
        for br in body.find_all("br"):
            br.replace_with("\n")
        text = body.get_text("", strip=False)
        lines = [line.strip().replace("　", "").strip() for line in text.split("\n")]
        lines = [_INLINE_WATERMARK.sub("", line).strip() for line in lines]
        paragraphs = [line for line in lines if line and not _LINE_WATERMARK.match(line)]
        chapter.body = "".join(f"<p>{p}</p>" for p in paragraphs)
