"""同人小说网 (trxs.cc). Chinese fan fiction / original web novels, GBK-encoded.

- Listing: /tongren/ and /tongren/index_N.html (20 novels per page), latest first.
- Search: POST /e/search/index.php with a GBK-quoted keyword; results are paged via
  /e/search/result/index.php?page=N&searchid=X. The site rate-limits searches
  (about one per 60 seconds per client) and then answers with a "信息提示" page.
- Novel info page /tongren/<id>.html lists every chapter (no pagination).
- Chapter pages /tongren/<id>/<n>.html; body is in div.read_chapterDetail as <p> tags.
"""

from html import escape
import logging
import re
from typing import Dict, List
from urllib.parse import quote

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
)
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_NOVEL_HREF = re.compile(r"/tongren/(\d+)\.html$")
_CHAPTER_HREF = re.compile(r"/tongren/(\d+)/(\d+)\.html$")
_SUFFIX = re.compile(r"\s*\((?:\d+-\d+|\d+|全本)\)\s*$")
_MAX_SEARCH_PAGES = 5


def _clean_title(raw: str) -> str:
    return _SUFFIX.sub("", raw).strip()


class TrxsCrawler(CrawlerTemplate):
    base_url = ["https://www.trxs.cc/"]
    language = "zh"
    is_adult = False
    can_search = True

    def _parse_listing(self, soup: PageSoup) -> List[SearchResult]:
        results: List[SearchResult] = []
        seen = set()
        for a in soup.select("a[href]"):
            href = str(a.get("href") or "")
            if not _NOVEL_HREF.search(href) or href in seen:
                continue
            text = a.get_text(" ", strip=True)
            if not text:
                continue
            seen.add(href)
            author = ""
            m = re.search(r"作者[:：]\s*([^\s\d]+)", text)
            if m:
                author = m.group(1)
                text = text[: m.start()]
            title = _clean_title(re.sub(r"\d+个评分.*$", "", text))
            if not title:
                continue
            results.append(
                SearchResult(
                    title=title,
                    url=self.absolute_url(href),
                    info=f"作者: {author}" if author else "",
                    cover=image_url(self, a.select_one("img")),
                )
            )
        return results

    def search(self, query: str) -> List[SearchResult]:
        """Keyword search on title. Encodes the query as GBK for the site's form.

        Returns at most a few result pages (about 15 per page). Returns [] when
        the site's per-minute search limit is hit.
        """
        body = "keyboard=" + quote(query.encode("gbk", errors="ignore")) + "&show=title&classid=0"
        soup = self.scraper.post_soup(
            self.absolute_url("/e/search/index.php"),
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            encoding="gbk",
        )
        results: List[SearchResult] = []
        for page in range(_MAX_SEARCH_PAGES):
            if soup.title and "信息提示" in soup.title.get_text():
                logger.warning("trxs search rate-limited (one search per 60 seconds)")
                break
            results.extend(self._parse_listing(soup))
            nxt = soup.find("a", string=lambda s: s is not None and s.strip() == "下一页")
            if not nxt or not nxt.get("href") or page + 1 >= _MAX_SEARCH_PAGES:
                break
            soup = self.scraper.get_soup(self.absolute_url(nxt["href"]), encoding="gbk")
        return results

    def read_novel(self, novel: Novel) -> None:
        """Parse the novel info page and its full chapter list."""
        soup = self.scraper.get_soup(novel.url, encoding="gbk")

        h1 = soup.select_one("div.infos h1")
        full_title = h1.get_text(strip=True) if h1 else ""
        novel.title = _clean_title(full_title) or "Untitled"
        novel.status = (
            NovelStatus.completed if "全本" in full_title else NovelStatus.unknown
        ).value

        author = soup.select_one("div.infos .date a")
        if author:
            novel.author = author.get_text(strip=True)

        img = soup.select_one("div.pic img")
        if img and img.get("src"):
            novel.cover_url = self.absolute_url(img["src"])

        synopsis = soup.select_one("div.infos > p")
        if synopsis:
            novel.synopsis = synopsis.get_text("\n", strip=True)

        novel_id_m = _NOVEL_HREF.search(novel.url or "")
        novel_id = novel_id_m.group(1) if novel_id_m else None

        chapters: Dict[int, str] = {}
        for a in soup.select("a[href]"):
            m = _CHAPTER_HREF.search(str(a.get("href") or ""))
            if not m or (novel_id and m.group(1) != novel_id):
                continue
            num = int(m.group(2))
            if num not in chapters:
                chapters[num] = self.absolute_url(a["href"], page_url=novel.url)

        novel.add_volume(id=1, title="正文")
        for num in sorted(chapters):
            novel.add_chapter(
                title=f"第{num}节",
                url=chapters[num],
                volume=1,
            )
        logger.info("Found %d chapters", len(novel.chapters))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url), encoding="gbk")
        container = soup.select_one("div.read_chapterDetail")
        if not container:
            logger.warning("No chapter content found at %s", chapter.url)
            chapter.body = ""
            return
        raw = [p.get_text() for p in container.select("p")]
        # The first chapter repeats the novel header (title, 作者, 简介 and the synopsis
        # lines) before the body. Body paragraphs start with full-width spaces; the
        # header lines do not, so drop everything before the first indented paragraph.
        # The title and 作者 can share one line ("title 作者：name"), hence the search.
        first = next((j for j, t in enumerate(raw) if t.startswith("　")), 0)
        if any(re.search(r"作者[:：]", t) or t.strip().startswith("简介") for t in raw[:first]):
            raw = raw[first:]
        paragraphs = [t.strip() for t in raw]
        chapter.body = "".join(f"<p>{escape(t)}</p>" for t in paragraphs if t)
