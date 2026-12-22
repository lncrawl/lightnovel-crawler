"""Ravenarchives (ravenarchives.com) — English translated web novels, custom PHP site.

- Catalog: ``/search`` lists every book in one page (``a.sr-card``); no pagination.
- Novel: ``/book/<slug>``. Title ``.book-info h1``, translator ``.book-info h2``
  ("Translated by"), cover ``img.book-cover-img``, genres ``.genre-pill``,
  status ``#book-status``, synopsis ``#synopsisContent``. A schema.org Book
  block (JSON-LD) carries the same title/cover/genres/description.
- Chapters: all rows in one server-rendered list (``a.chapter-item``) with
  ``data-chapter-number``, ``data-title`` and ``data-locked``.
- Paywall (per novel): rows with ``data-locked="true"`` are coin-locked. They are
  skipped before download and counted in the log. Free rows are read in full.
- Body: ``div.chapter-content``.
"""

import logging
import re
from typing import List, Tuple

from bs4 import Comment
from scraper import PageSoup

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

# A word that mixes Latin and Cyrillic letters carries a stray Cyrillic lookalike.
# Drop the Cyrillic letters from such words. Pure Latin or pure Cyrillic words are kept.
_MIXED_SCRIPT_WORD = re.compile(r"\w*(?:[A-Za-z]\w*[Ѐ-ӿ]|[Ѐ-ӿ]\w*[A-Za-z])\w*")
_CYRILLIC = re.compile(r"[Ѐ-ӿ]")


def _drop_stray_cyrillic(text: str) -> str:
    return _MIXED_SCRIPT_WORD.sub(lambda m: _CYRILLIC.sub("", m.group(0)), text)


# The body opens with a "Chapter N: Title" line that repeats the reader heading.
_TITLE_HEAD_RE = re.compile(r"^(chapter\s+\d+)\s*[:.\-–—]?\s*(.*)$", re.IGNORECASE | re.DOTALL)
_BLOCK_TAGS = {
    "p",
    "div",
    "section",
    "blockquote",
    "li",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
}


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[\W_]+", " ", text).lower().split())


def _drop_title_heading(body: PageSoup, title: str) -> None:
    """Drop the first text block of the body when it is a short "Chapter N: Title"
    line that repeats the chapter title. Only the first block is looked at."""
    want = _norm(title or "")
    if not want or body.tag is None:
        return
    root = body.tag
    first = next(
        (s for s in root.find_all(string=True) if s.strip() and not isinstance(s, Comment)),
        None,
    )
    if first is None:
        return
    block = first.parent
    if block is None:
        return
    while block is not root and block.name not in _BLOCK_TAGS and block.parent is not None:
        block = block.parent
        if block is None:
            return
    if block is root:
        return
    text = " ".join(block.get_text(" ", strip=True).split())
    match = _TITLE_HEAD_RE.match(text)
    if (
        len(text) <= 160
        and match
        and want in {_norm(match.group(1)), _norm(match.group(2)), _norm(text)}
    ):
        block.decompose()


_STATUS = {
    "ongoing": "Ongoing",
    "completed": "Completed",
    "hiatus": "Hiatus",
}


class RavenArchivesCrawler(SoupTemplate):
    base_url = "https://ravenarchives.com/"
    language = "en"
    can_search = True
    request_rate_limit = 1

    # -- listings ------------------------------------------------------ #

    def _cards(self, soup: PageSoup) -> List[SearchResult]:
        results: List[SearchResult] = []
        for card in soup.select("a.sr-card[href^='/book/']"):
            title = card.select_one(".sr-title")
            img = card.select_one("img")
            status = card.select_one(".sr-status")
            results.append(
                SearchResult(
                    title=title.get_text(" ", strip=True) if title else "",
                    url=self.absolute_url(card["href"]),
                    info=status.get_text(" ", strip=True) if status else "",
                    cover=image_url(self, img) if img else None,
                )
            )
        return results

    def search(self, query: str) -> List[SearchResult]:
        # The catalog is one page, so search filters it by title.
        words = [w for w in re.split(r"\s+", query.lower()) if w]
        soup = self.scraper.get_soup(f"{self.scraper.origin}search")
        hits = [r for r in self._cards(soup) if all(w in r.title.lower() for w in words)]
        return hits[:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        novel.volumes = []
        novel.chapters = []
        soup = self.scraper.get_soup(self.absolute_url(novel.url))
        info = soup.select_one(".book-info")
        h1 = info.select_one("h1") if info else None
        if not info or not h1:
            raise LNException(f"Not a Ravenarchives book page: {novel.url}")
        novel.title = h1.get_text(" ", strip=True)

        translator = info.select_one("h2 .author-link")
        if translator:
            novel.translators = [translator.get_text(" ", strip=True)]

        cover = soup.select_one("img.book-cover-img")
        if cover:
            novel.cover_url = image_url(self, cover)

        synopsis = soup.select_one("#synopsisContent")
        if synopsis:
            text = self.cleaner.extract_contents(synopsis)
            novel.synopsis = _drop_stray_cyrillic(text)

        novel.tags = list(
            dict.fromkeys(g.get_text(" ", strip=True) for g in soup.select(".genre-pill"))
        )

        status = soup.select_one("#book-status")
        if status:
            novel.status = _STATUS.get(status.get_text(" ", strip=True).lower(), "Unknown")

        self._read_chapters(soup, novel)

    def _read_chapters(self, soup: PageSoup, novel: Novel) -> None:
        rows: List[Tuple[int, str, str]] = []
        locked = 0
        for a in soup.select("a.chapter-item[href^='/book/chapter/']"):
            if a.get("data-locked") == "true":
                locked += 1
                continue
            try:
                number = int(str(a.get("data-chapter-number", "0") or ""))
            except ValueError:
                number = 0
            title = a.get("data-title") or ""
            title = re.sub(r"^Chapter\s+\d+:\s*", "", str(title)).strip()
            rows.append((number, self.absolute_url(a["href"]), title))
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)
        rows.sort(key=lambda r: r[0])
        seen = set()
        for number, url, title in rows:
            if url in seen:
                continue
            seen.add(url)
            novel.add_chapter(
                url=url,
                title=title or f"Chapter {number}",
            )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        body = soup.select_one("div.chapter-content")
        if not body:
            raise LNException(f"No chapter body at {chapter.url}")
        _drop_title_heading(body, chapter.title or "")
        chapter.body = self.cleaner.extract_contents(body)
