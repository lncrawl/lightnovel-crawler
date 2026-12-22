"""Readhive (readhive.org) — human-translated novels in English.

Custom Laravel frontend over a WordPress backend. Novel pages are
server-rendered (``/series/<id>/``), chapters at ``/series/<id>/<n>/``.
The newest chapters of a novel are premium (paid in "honeys", marked in
the table of contents with a red honey badge); those rows are skipped
and counted. Chapter text lives in the prose block of the chapter page;
the "Author's Thoughts" box beside it is site furniture and is dropped.
Search uses the site's ``/ajax`` endpoint.
"""

import html
import logging
import re
from typing import Any, List, Tuple
from urllib.parse import urlparse

from scraper import PageSoup

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

# Trailing relative timestamp on a TOC row fallback title
# ("Chapter 87 3 days ago"); anchored so "Trapped in the Cave" survives.
_RELATIVE_TS_RE = re.compile(
    r"\s*(?:·|-)?\s*\b\d+\s+(?:second|minute|hour|day|week|month|year)s?\s+ago\s*$",
    re.IGNORECASE,
)
# Fallback candidates that are a status/count, never a person.
_NOT_AUTHOR_RE = re.compile(
    r"^(?:ongoing|completed|complete|hiatus|on hiatus|unknown|"
    r"\d+\s+chapters?|chapter\s+\d+)$",
    re.IGNORECASE,
)
_DEFAULT_COVER_RE = re.compile(r"no-image|default|placeholder|logo", re.IGNORECASE)


class ReadhiveCrawler(SoupTemplate):
    base_url = ["https://readhive.org/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    # -- listings ------------------------------------------------------ #

    def _ajax(self, data: dict) -> Any:
        return self.scraper.post(f"{self.scraper.origin}ajax", data=data).json()

    def search(self, query: str) -> List[SearchResult]:
        payload = self._ajax({"action": "search", "query": query})
        items = payload.get("data") if isinstance(payload, dict) else None
        results: List[SearchResult] = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            url = item.get("url")
            title = item.get("title")
            if not url or not title:
                continue
            cover = item.get("thumb")
            results.append(
                SearchResult(
                    title=html.unescape(str(title)).strip(),
                    url=self.absolute_url(str(url)),
                    cover=self.absolute_url(str(cover)) if cover else None,
                )
            )
        return results[:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(self.absolute_url(novel.url))
        title_tag = soup.select_one("h1")
        if not title_tag:
            raise LNException(f"Not a Readhive series page: {novel.url}")
        novel.title = title_tag.get_text(" ", strip=True)

        # No /author/ links on the site; the byline is the span under the
        # title heading. Take a linked author first if one ever appears,
        # and never accept a status/count-shaped fallback.
        author_el = None
        if title_tag.parent:
            author_el = title_tag.parent.select_one("a[href*='/author/']")
            if not author_el:
                author_el = title_tag.parent.select_one("span.leading-7")
            if not author_el:
                author_el = title_tag.parent.select_one("span")
        if author_el:
            candidate = author_el.get_text(" ", strip=True)
            if candidate and not _NOT_AUTHOR_RE.match(candidate):
                novel.author = candidate

        cover = None
        for img in soup.select("img"):
            if str(img.get("alt") or "").endswith(" Cover"):
                cover = img
                break
        if cover:
            novel.cover_url = image_url(self, cover)
        if not novel.cover_url:
            og = soup.select_one('meta[property="og:image"]')
            if og and og.get("content"):
                og_url = self.absolute_url(str(og["content"]))
                filename = urlparse(og_url).path.rsplit("/", 1)[-1]
                if not _DEFAULT_COVER_RE.search(filename):
                    novel.cover_url = og_url

        novel.genres = list(
            dict.fromkeys(
                a.get_text(" ", strip=True)
                for a in soup.select("a[href*='/genre/']")
                if a.get_text(" ", strip=True)
            )
        )
        novel.tags = list(
            dict.fromkeys(
                a.get_text(" ", strip=True)
                for a in soup.select("a[href*='/tag/']")
                if a.get_text(" ", strip=True)
            )
        )

        for h2 in soup.find_all("h2"):
            if h2.get_text(" ", strip=True) == "Synopsis":
                div = h2.tag.find_next_sibling("div") if h2.tag else None
                if div is not None:
                    novel.synopsis = self.cleaner.extract_contents(div)
                break

        novel.volumes = []
        novel.chapters = []
        novel.add_volume(id=1, title="")
        self._parse_chapters(soup, novel)

    def _parse_chapters(self, soup: PageSoup, novel: Novel) -> None:
        base = novel.url.rstrip("/") + "/"
        chapter_re = re.compile(rf"^{re.escape(base)}(\d+)$")
        # Scope to the releases tab: the hero "Read" button also links the
        # newest chapter, outside the (premium-marked) table of contents.
        scope: PageSoup = soup
        for div in soup.find_all("div", attrs={"x-show": True}):
            if "releases" in str(div.get("x-show")):
                scope = div
                break
        found: List[Tuple[str, str]] = []
        seen = set()
        locked = 0
        for a in scope.select("a[href]"):
            href = str(a["href"])
            url = self.absolute_url(href)
            if not chapter_re.match(url):
                continue
            if url in seen:
                continue
            seen.add(url)
            if a.select_one("span.bg-red"):
                locked += 1
                continue
            title_tag = a.select_one("span.ml-1")
            if title_tag:
                title = title_tag.get_text(" ", strip=True)
            else:
                title = _RELATIVE_TS_RE.sub("", a.get_text(" ", strip=True)).strip()
            found.append((url, title))
        if not found:
            raise LNException(f"No chapters listed at {novel.url}")
        for url, title in reversed(found):
            novel.add_chapter(title=title, url=url, volume=1)
        if locked:
            logger.info("Skipped %d premium chapter(s) of %s", locked, novel.url)

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        # Premium ("honeys") chapters carry a .mycred-sell-visitor box
        # instead of prose; test the whole page before selecting a body.
        page_text = soup.get_text(" ", strip=True)
        if soup.select_one(".mycred-sell-visitor") or (
            "Premium Content" in page_text and "honeys" in page_text
        ):
            raise LNException(f"Premium chapter (honeys): {chapter.url}")
        body = soup.select_one("div.prose > div.mb-4")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        byline = body.select_one("div.flex.flex-col")
        if byline:
            byline.decompose()
        for p in body.find_all("p"):
            if not p.get_text(strip=True):
                p.decompose()
        for img in body.select("img[src]"):
            src = self.absolute_url(str(img["src"]))
            if img.tag is not None:
                img.tag["src"] = src
        chapter.body = self.cleaner.extract_contents(body)
