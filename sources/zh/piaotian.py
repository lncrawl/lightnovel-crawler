"""飘天文学 (piaotia.com) - Simplified Chinese web novel library.

Pages are GBK encoded.  Book info lives at ``/bookinfo/<dir>/<id>.html`` (where
``dir = id // 1000``), the chapter index at ``/html/<dir>/<id>/`` and chapter
text at ``/html/<dir>/<id>/<cid>.html``.  Search uses
``/modules/article/search.php`` with GBK-encoded keywords.  ``www.ptwxz.com``
is an alias of this site.
"""

import html
import logging
import re
from typing import Any, List, Tuple
from urllib.parse import quote

from bs4 import Comment, Tag

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

ENCODING = "gbk"
BOOK_HREF_RE = re.compile(r"/bookinfo/\d+/\d+\.html$")


class PiaoTian(CrawlerTemplate):
    # www.ptwxz.com is an alias that serves the same site (links point to piaotia.com).
    base_url = [
        "https://www.piaotia.com",
        "https://www.ptwxz.com",
        "https://www.piaotian.com",
    ]
    language = "zh"
    has_mtl = False
    can_search = True

    def search(self, query: str) -> List[SearchResult]:
        key = quote(query.encode(ENCODING, errors="ignore"))
        soup = self.scraper.get_soup(
            self.absolute_url(
                f"/modules/article/search.php?searchtype=articlename&searchkey={key}"
            ),
            encoding=ENCODING,
        )
        return self._book_results(soup)

    def _book_results(self, soup: PageSoup) -> List[SearchResult]:
        out: List[SearchResult] = []
        seen = set()
        for a in soup.select('a[href*="/bookinfo/"]'):
            href = self.absolute_url(a.get("href", ""))
            title = a.get_text(" ", strip=True)
            if not title or not BOOK_HREF_RE.search(href) or href in seen:
                continue
            seen.add(href)
            out.append(SearchResult(title=title, url=href))
        return out

    @staticmethod
    def _ids(url_or_path: str) -> Tuple[int, int]:
        m = re.search(r"/(?:bookinfo|html)/(\d+)/(\d+)", url_or_path)
        if not m:
            raise LNException(f"Cannot find book id in {url_or_path}")
        aid = int(m.group(2))
        return aid // 1000, aid

    def read_novel(self, novel: Novel) -> None:
        novel.edition = "Web Novel"
        directory, aid = self._ids(novel.url)
        info_url = self.absolute_url(f"/bookinfo/{directory}/{aid}.html")
        soup = self.scraper.get_soup(info_url, encoding=ENCODING)

        title = soup.select_one("h1")
        if title:
            novel.title = title.get_text(" ", strip=True)

        text = soup.get_text(" ").replace("\xa0", " ")
        m = re.search(r"作\s*者\s*[：:]\s*([^\s|]+)", text)
        if m:
            novel.author = m.group(1)
        m = re.search(r"类\s*别\s*[：:]\s*([^\s|]+)", text)
        if m:
            novel.tags = [m.group(1)]
        m = re.search(r"文\s*章\s*状\s*态\s*[：:]\s*([^\s|]+)", text)
        status = m.group(1) if m else ""
        if "连载" in status or "連載" in status:
            novel.status = NovelStatus.ongoing.value
        elif any(k in status for k in ("全本", "完本", "完结", "完結")):
            novel.status = NovelStatus.completed.value
        else:
            novel.status = NovelStatus.unknown.value

        cover = soup.select_one(f'img[src$="/{aid}s.jpg"]')
        if cover and cover.get("src"):
            novel.cover_url = self.absolute_url(cover["src"])
        else:
            novel.cover_url = self.absolute_url(
                f"/files/article/image/{directory}/{aid}/{aid}s.jpg"
            )

        novel.synopsis = self._synopsis(soup)

        # absolute_url() strips the trailing slash; the index URL needs it so
        # that relative chapter links resolve inside /html/<dir>/<id>/.
        toc_url = self.absolute_url(f"/html/{directory}/{aid}") + "/"
        toc = self.scraper.get_soup(toc_url, encoding=ENCODING)
        seen = set()
        for a in toc.select("a[href]"):
            href = a.get("href", "")
            if not re.fullmatch(r"\d+\.html", str(href or "")) or href in seen:
                continue
            seen.add(href)
            novel.add_chapter(
                title=a.get_text(" ", strip=True),
                url=self.absolute_url(href, page_url=toc_url),
            )

    @staticmethod
    def _synopsis(soup: PageSoup) -> str:
        root = soup.tag
        if root is None:
            return ""
        marker = root.find("span", class_="hottext", string=re.compile("内容简介"))
        if not marker:
            return ""
        parts: List[Any] = []
        for node in marker.next_siblings:
            if isinstance(node, Tag):
                if node.name == "br":
                    parts.append("\n")
                    continue
                if node.name in ("table", "div", "script", "center"):
                    break
                parts.append(node.get_text(" "))
            else:
                parts.append(str(node))
        lines = [line.replace("\xa0", " ").strip() for line in "".join(parts).split("\n")]
        return "\n".join(line for line in lines if line)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url), encoding=ENCODING)

        # The chapter text is raw text nodes (with <br> separators) sitting
        # between the top navigation bar and the bottom one. The ad tables and
        # scripts in between are elements of their own and are skipped.
        top = soup.select_one("div.toplink")
        bottom = soup.select_one("div.bottomlink")
        if not top or not bottom:
            chapter.body = ""
            return
        top_tag = top.tag
        bottom_tag = bottom.tag
        if top_tag is None or bottom_tag is None:
            chapter.body = ""
            return

        parts: List[Any] = []
        for node in top_tag.next_siblings:
            if node is bottom_tag:
                break
            if isinstance(node, Comment):
                continue
            if isinstance(node, Tag):
                if node.name == "br":
                    parts.append("\n")
                continue
            parts.append(str(node))

        lines = [line.replace("\xa0", " ").strip() for line in "".join(parts).split("\n")]
        paragraphs = [line for line in lines if line]
        chapter.body = "".join(f"<p>{html.escape(p)}</p>" for p in paragraphs)
