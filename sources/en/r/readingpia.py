"""www.readingpia.me (ReadingPia) — English translations, custom Laravel site.

Novels at ``/series/<slug>`` with the full chapter list on the page, bodies
on ``/<slug>-chapter-<n>`` pages. Listing/search go through the ``/series``
filter form (``?search=&sort=&order_by=&status=``).

Quirks: the synopsis is not in the static HTML — the page's inline script
fills it from a ``fullSynopsis`` template literal, which is read back here.
Chapter pages carry decoy hidden blocks with garbage tokens around the real
body; the body is the (non-hidden) ``<div>`` holding the most paragraphs.
The "By ..." author line reads "테마 키워드" ("theme keyword", a placeholder)
on the sampled novel and is dropped. Listing cards truncate titles with a
trailing "...", which is stripped.
"""

import logging
import re
from typing import List, Optional
from urllib.parse import urlencode, urlparse

from scraper import PageSoup

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate, parse_status
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_WHITESPACE = re.compile(r"\s+")
_AGE_SUFFIX = re.compile(r"\s*\d+\s+(?:years?|months?|weeks?|days?|hours?)\s+ago\s*$")
_SYNOPSIS_RE = re.compile(r"fullSynopsis\s*=\s*`(.*?)`", re.DOTALL)
_HEADING_RE = re.compile(r"^chapter\s*\d+\s*$", re.IGNORECASE)
_END_LINE_RE = re.compile(r"^[-—\s]*the end of the chapter[-—\s]*$", re.IGNORECASE)
_PLACEHOLDER_AUTHOR = "테마 키워드"


def _text(tag: PageSoup) -> str:
    return _WHITESPACE.sub(" ", tag.get_text(" ", strip=True)).strip()


class ReadingPiaCrawler(SoupTemplate):
    base_url = ["https://www.readingpia.me/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    # -- search ---------------------------------------------------------- #

    def _listing_results(self, soup: PageSoup) -> List[SearchResult]:
        results: List[SearchResult] = []
        seen = set()
        for link in soup.select("a[href^='/series/']"):
            href = str(link.get("href") or "")
            if href.count("/") != 2 or href in seen:
                continue
            title = _text(link).removesuffix("...").strip()
            if not title:
                continue
            seen.add(href)
            img = link.find("img")
            results.append(
                SearchResult(
                    title=title,
                    url=self.absolute_url(href),
                    cover=image_url(self, img) if img else None,
                )
            )
        return results

    def _series_url(self, query: str = "", page: int = 1) -> str:
        params = {
            "search": query,
            "sort": "popular",
            "order_by": "desc",
            "status": "all",
        }
        if page > 1:
            params["page"] = str(page)
        return f"{self.scraper.origin}series?{urlencode(params)}"

    def search(self, query: str) -> List[SearchResult]:
        soup = self.scraper.get_soup(self._series_url(query))
        return self._listing_results(soup)[:50]

    # -- novel ------------------------------------------------------------ #

    def _synopsis(self, soup: PageSoup) -> str:
        # The blurb only exists inside the page's inline script, as a
        # `fullSynopsis = `<p>...</p>`` template literal (JS-escaped quotes).
        for script in soup.find_all("script"):
            match = _SYNOPSIS_RE.search(script.get_text())
            if not match:
                continue
            fragment = match.group(1).replace('\\"', '"').replace("\\'", "'")
            root = self.scraper.make_soup(fragment)
            if not root.body:
                return ""
            return self.cleaner.extract_contents(root.body)
        return ""

    def read_novel(self, novel: Novel) -> None:
        novel.volumes = []
        novel.chapters = []
        soup = self.scraper.get_soup(self.absolute_url(novel.url))
        title = soup.select_one("h2.novel-title")
        if not title:
            raise LNException(f"No novel title at {novel.url}")
        novel.title = _text(title)

        cover = soup.select_one(".novel-cover img")
        if cover:
            novel.cover_url = image_url(self, cover)

        info = soup.select_one(".novel-info")
        if info:
            badge = info.select_one("span.badge")
            if badge:
                novel.status = parse_status(_text(badge)) or "Unknown"
            author_tag = info.select_one("span.text-secondary")
            if author_tag:
                author = _text(author_tag).removeprefix("By ").strip()
                if author and author != _PLACEHOLDER_AUTHOR:
                    novel.author = author

        genres: List[str] = []
        tags: List[str] = []
        for block in soup.select(".novel-tags"):
            values = [_text(s) for s in block.select("span.badge-category")]
            values = [v for v in values if v]
            label = _text(block).lower()
            if label.startswith("tag"):
                tags = values
            elif label.startswith("gener"):
                genres = values
        novel.genres = genres
        novel.tags = list(dict.fromkeys(genres + tags))

        novel.synopsis = self._synopsis(soup)

        # The "Read Now"/"Latest Chapter" buttons link the first/last
        # chapter out of order, and the list proper is newest first: collect
        # by chapter number (preferring the list's own "Chapter N" titles
        # over the buttons' labels), then emit oldest first.
        slug = novel.url.rstrip("/").rsplit("/", 1)[-1]
        chapter_re = re.compile(rf"^/{re.escape(slug)}-chapter-(\d+)$")
        by_number = {}
        for link in soup.find_all("a", href=True):
            match = chapter_re.match(urlparse(str(link["href"])).path)
            if not match:
                continue
            number = int(match.group(1))
            title_text = _AGE_SUFFIX.sub("", _text(link)).strip()
            if number in by_number and by_number[number][1].lower().startswith("chapter"):
                continue
            by_number[number] = (self.absolute_url(link["href"]), title_text)
        for number in sorted(by_number):
            url, title_text = by_number[number]
            labelled = re.match(r"^chapter\s+(\d+)\s*$", title_text, re.IGNORECASE)
            if labelled and int(labelled.group(1)) != number:
                title_text = f"Chapter {number}"
            if not title_text.lower().startswith("chapter"):
                title_text = f"Chapter {number}"
            novel.add_chapter(title=title_text, url=url)
        if not novel.chapters:
            raise LNException(f"No chapters found for {novel.url}")

    # -- chapter body ----------------------------------------------------- #

    @staticmethod
    def _select_body(soup: PageSoup) -> Optional[PageSoup]:
        best: Optional[PageSoup] = None
        best_paragraphs = 20
        for div in soup.find_all("div"):
            style = str(div.get("style") or "").replace(" ", "").lower()
            if "display:none" in style or "height:0" in style:
                continue
            paragraphs = len(div.find_all("p"))
            if paragraphs > best_paragraphs and len(div.get_text(strip=True)) > 500:
                best = div
                best_paragraphs = paragraphs
        return best

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        body = self._select_body(soup)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        cleaned = self.cleaner.extract_contents(body)
        # Drop the leading "Chapter N" heading paragraph and the trailing
        # "---The End Of The Chapter---" boilerplate line. Done on the
        # cleaned output: the source nests <p> inside <p>, which the raw
        # tree keeps but the cleaner normalises.
        root = self.scraper.make_soup(cleaned)
        paragraphs = root.find_all("p")
        if paragraphs and _HEADING_RE.match(_text(paragraphs[0])):
            paragraphs[0].extract()
            paragraphs = paragraphs[1:]
        if paragraphs and _END_LINE_RE.match(_text(paragraphs[-1])):
            paragraphs[-1].extract()
        if not root.body:
            chapter.body = cleaned
            return
        chapter.body = "".join(str(child) for child in root.body.children)
