"""稷下書院 (novel543.com) — Traditional Chinese web novels, mostly original work.

- Novel page ``/<id>/``: title, author, cover, synopsis, category, update date.
- Chapter directory ``/<id>/dir``: the complete chapter list on one page
  (``ul.all``, ascending). No volumes, so everything goes into one volume.
- Chapter page ``/<id>/<book>_<n>.html``. Long chapters are split in parts: the
  h1 ends with ``(k/N)`` and part k lives at ``/<id>/<book>_<n>_<k>.html``.
  All parts are fetched and joined (bounded by ``_MAX_PARTS``).
- Status: the ``?end=1`` (ongoing) and ``?end=2`` (completed) listings are the
  only place the site states it.

Search: ``/search/<kw>`` answers with a Cloudflare challenge to plain HTTP
clients. Search runs over the same public listings instead, which means it
only finds novels the listings expose (the site caps each listing at 20 pages).
"""

import logging
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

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

_BASE = "https://www.novel543.com"
_MAX_LIST_PAGES = 40
_MAX_PARTS = 12
_NOVEL_ID = re.compile(r"/(\d{10})/?$")
_PART_MARK = re.compile(r"\((\d+)/(\d+)\)\s*$")
_CHAPTER_NUM = re.compile(r"_(\d+)\.html$")
_VIP_BANNER = re.compile(r"現推出VIP會員免廣告功能")


class Novel543(CrawlerTemplate):
    base_url = "https://www.novel543.com/"
    language = "zh"
    request_rate_limit = 1
    can_search = True

    # -- helpers ------------------------------------------------------- #

    @staticmethod
    def _novel_id(url: str) -> Optional[str]:
        m = _NOVEL_ID.search(urlparse(url).path)
        return m.group(1) if m else None

    @staticmethod
    def _cards(soup: PageSoup) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for li in soup.select("li.media"):
            a = li.select_one("h3 a[href]")
            if not a:
                continue
            m = _NOVEL_ID.search(str(a["href"]))
            if not m:
                continue
            author = li.select_one("span.author")
            desc = li.select_one("p.desc")
            img = li.select_one("img")
            out.append(
                {
                    "id": m.group(1),
                    "url": f"{_BASE}/{m.group(1)}/",
                    "title": a.get_text(strip=True),
                    "author": author.get_text(strip=True) if author else "",
                    "synopsis": desc.get_text(strip=True) if desc else "",
                    "cover": img.get("src", "") if img else "",
                }
            )
        return out

    # -- listings ------------------------------------------------------ #

    def _catalog(self) -> List[Dict[str, Any]]:
        """Walk the ongoing and completed listings, one page at a time."""
        entries: Dict[str, Dict[str, Any]] = {}
        for end, status in (("1", "ongoing"), ("2", "completed")):
            for page in range(1, _MAX_LIST_PAGES + 1):
                soup = self.scraper.get_soup(f"{_BASE}/bookstack/?end={end}&page={page}")
                cards = self._cards(soup)
                if not cards:
                    # An empty first page or a page without the pager is a block, not the end
                    if page == 1 or not soup.select_one(".pagination-list"):
                        raise LNException(f"Listing end={end} page {page} has no novels")
                    break
                fresh = [c for c in cards if c["id"] not in entries]
                if not fresh:
                    break  # past the last page, the site repeats it
                for c in fresh:
                    c["status"] = status
                    entries[c["id"]] = c
        return list(entries.values())

    # -- contract ------------------------------------------------------ #

    def search(self, query: str) -> List[SearchResult]:
        """Search the public listings by title or author."""
        terms = [t for t in (query or "").lower().split() if t]
        if not terms:
            return []
        results: List[SearchResult] = []
        for e in self._catalog():
            title = e["title"].lower()
            author = e["author"].lower()
            if all(t in title or t in author for t in terms):
                results.append(
                    SearchResult(
                        title=e["title"],
                        url=e["url"],
                        info=" | ".join(x for x in (e["status"], e["author"]) if x),
                        cover=e.get("cover") or "",
                    )
                )
                if len(results) >= 20:
                    break
        return results

    def read_novel(self, novel: Novel) -> None:
        novel_id = self._novel_id(novel.url)
        if not novel_id:
            raise LNException(f"Not a novel543 novel URL: {novel.url}")
        book_url = f"{_BASE}/{novel_id}/"

        soup = self.scraper.get_soup(book_url)

        title = soup.select_one("h1.title")
        if title:
            novel.title = title.get_text(strip=True)

        author = soup.select_one("span.author")
        if author:
            novel.author = author.get_text(strip=True)

        cover = soup.select_one(".cover img")
        if cover and cover.get("src"):
            novel.cover_url = self.absolute_url(cover["src"])

        intro = soup.select_one(".intro")
        if intro:
            lines = [x for x in intro.get_text("\n", strip=True).split("\n") if x]
            if lines:
                novel.synopsis = "\n".join(lines)

        tags: List[str] = []
        for a in soup.select("p.meta a[href^='/bookstack/?cid=']"):
            name = a.get_text(strip=True)
            if name and name not in tags:
                tags.append(name)
        if tags:
            novel.tags = tags

        # Status is only exposed by the status-filtered listings, and only for
        # the novels those (capped) listings reach.
        novel.status = NovelStatus.unknown.value
        try:
            for e in self._catalog():
                if e["id"] == novel_id:
                    novel.status = (
                        NovelStatus.completed if e["status"] == "completed" else NovelStatus.ongoing
                    ).value
                    break
        except LNException as e:
            logger.warning("Status unknown, catalog unavailable: %s", e)

        novel.add_volume(id=1, title="正文")

        dir_soup = self.scraper.get_soup(f"{book_url}dir")
        links = dir_soup.select("ul.all a[href]") or dir_soup.select(".chaplist a[href]")
        seen = set()
        found: List[Tuple[int, str, str]] = []
        for a in links:
            url = self.absolute_url(a["href"], book_url)
            m = _CHAPTER_NUM.search(url)
            if not m or url in seen:
                continue
            seen.add(url)
            found.append((int(m.group(1)), a.get_text(strip=True), url))
        found.sort(key=lambda x: x[0])

        for index, (_, text, url) in enumerate(found, start=1):
            novel.add_chapter(
                id=index,
                volume=1,
                title=text or f"Chapter {index}",
                url=url,
            )
        logger.info("Found %d chapters", len(novel.chapters))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        parts_html = [self._body_html(soup, chapter.url)]

        total = self._part_total(soup)
        if total > _MAX_PARTS:
            raise LNException(f"Chapter has {total} parts, above the cap of {_MAX_PARTS}")
        for k in range(2, total + 1):
            part_url = re.sub(r"\.html$", f"_{k}.html", chapter.url)
            part_soup = self.scraper.get_soup(part_url)
            parts_html.append(self._body_html(part_soup, part_url))

        chapter.body = "\n".join(p for p in parts_html if p)

    # -- chapter parsing ------------------------------------------------ #

    @staticmethod
    def _part_total(soup: PageSoup) -> int:
        h1 = soup.select_one(".chapter-content h1")
        if h1:
            m = _PART_MARK.search(h1.get_text(strip=True))
            if m:
                return max(1, int(m.group(2)))
        return 1

    def _body_html(self, soup: PageSoup, url: str) -> str:
        container = soup.select_one(".chapter-content .content")
        if not container:
            raise LNException(f"No chapter body container at {url}")
        for bad in container.select("script, style, ins, iframe, .adBlock, .gadBlock"):
            bad.decompose()
        # Site notice injected into the body ("溫馨提示: ...").
        for p in container.find_all("p"):
            if p.get_text(strip=True).startswith("溫馨提示"):
                p.decompose()
        # VIP upsell banner ("應廣大讀者的要求, 現推出VIP會員免廣告功能"), a
        # rotating block outside any 溫馨提示 paragraph: a div holding the link.
        for banner in container.select("a[href*='govip']"):
            # Remove the wrapping block with the sentence and link, when it is short.
            parent = banner.parent
            if (
                parent
                and parent.tag is not container.tag
                and _VIP_BANNER.search(parent.get_text(strip=True))
                and len(parent.get_text(strip=True)) <= 300
            ):
                parent.decompose()
            else:
                banner.decompose()
        return self.cleaner.extract_contents(container)
