"""thesylthorian.com — original English web novels by The Sylthorian.

The site runs on Squarespace (not WordPress), so there is no REST API. Each
novel is a page under ``/web-novels-1/<slug>``. That page groups the chapter
links under volume headings, so volumes are read in page order. Chapter text
is in the ``.sqs-html-content`` blocks of ``/latest-chapters/<slug>-N``.

A chapter whose page has no readable text is treated as locked and skipped.
Each skipped chapter is logged. The novel page does not mark locked chapters, so
this can only be seen when the chapter is downloaded.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Iterable
from urllib.parse import unquote, urlparse

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

AUTHOR = "The Sylthorian"
VOLUME_RE = re.compile(r"Volume\s*(\d+)", re.IGNORECASE)
COPYRIGHT_RE = re.compile(r"©\s*Copyright", re.IGNORECASE)
SYNOPSIS_LABEL = "Synopsis:"
TAGS_LABEL = "Tags:"
TAGS_RE = re.compile(r"^Tags:", re.IGNORECASE)
DIMENSIONS_RE = re.compile(r"^(\d+)x(\d+)$")
# Longer side, in px. A cover is never this small; the "es" page shows a
# 389x280 open-book icon instead of a cover.
MIN_COVER_SIDE = 500


def _synopsis_text(soup: Any) -> str:
    """Paragraphs between the "Synopsis:" label and the "Tags:" line."""
    lines: list[str] = []
    inside = False
    for el in soup.find_all(["p", "h3"]):
        if el.name == "h3":
            if inside:
                break  # the first volume heading ends the synopsis
            continue
        text = el.get_text(" ", strip=True)
        if not inside:
            inside = text == SYNOPSIS_LABEL
            continue
        if TAGS_RE.match(text):
            break
        if text:
            lines.append(text)
    return "\n".join(lines)


def _tags(soup: Any) -> list[str]:
    """Comma-separated tags in the paragraph after the "Tags:" label."""
    texts = [el.get_text(" ", strip=True) for el in soup.find_all("p")]
    for i, text in enumerate(texts[:-1]):
        if text == TAGS_LABEL:
            return [t.strip() for t in texts[i + 1].split(",") if t.strip()]
    return []


def _cover_img(soup: Any) -> Any:
    """The book cover: the first large image above the first volume heading."""
    for el in soup.find_all(["img", "h3"]):
        if el.name == "h3":
            if VOLUME_RE.search(el.get_text(" ", strip=True)):
                break
            continue
        m = DIMENSIONS_RE.match(str(el.get("data-image-dimensions") or ""))
        if m and max(int(m.group(1)), int(m.group(2))) >= MIN_COVER_SIDE:
            return el
    return None


class ThesylthorianCrawler(SoupTemplate):
    can_search = True
    base_url = "https://thesylthorian.com/"
    language = "en"

    # -- helpers ------------------------------------------------------- #

    def _slug(self, url: str) -> str:
        return unquote(urlparse(url).path.rstrip("/").split("/")[-1])

    def _series_links(self) -> list[SearchResult]:
        soup = self.scraper.get_soup(f"{self.base_url[0]}web-novels-1")
        results: list[SearchResult] = []
        seen: set[str] = set()
        for a in soup.select('a[href*="/web-novels-1/"]'):
            href = str(a.get("href") or "")
            slug = href.rstrip("/").split("/web-novels-1/")[-1]
            if not slug or "/" in slug or slug in seen:
                continue
            seen.add(slug)
            title = a.get_text(" ", strip=True)
            if not title:
                continue
            results.append(SearchResult(title=title, url=f"{self.base_url[0]}web-novels-1/{slug}"))
        return results

    # -- search / browse ----------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        words = [w.lower() for w in query.split() if w]
        return [r for r in self._series_links() if all(w in r.title.lower() for w in words)]

    # -- novel info ---------------------------------------------------- #

    def get_novel_soup(self, novel: Novel) -> PageSoup:
        slug = self._slug(novel.url)
        soup = self.scraper.get_soup(f"{self.base_url[0]}web-novels-1/{slug}")
        if not soup.select_one("h1, h2"):
            raise LNException(f"No novel page found for slug '{slug}'")
        return soup

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = soup.select_one("h1, h2")
        if title:
            novel.title = title.get_text(" ", strip=True)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        novel.author = AUTHOR

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        novel.synopsis = _synopsis_text(soup)

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        novel.tags = _tags(soup)

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = _cover_img(soup)
        if cover:
            novel.cover_url = image_url(self, cover)

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        # Walk headings and chapter links in document order.
        volume_id = 1
        volumes: dict[int, Volume] = {}
        chapter_links: list[tuple[str, str, int]] = []
        for el in soup.select("h1, h2, h3, h4, a[href]"):
            if el.name != "a":
                heading = el.get_text(" ", strip=True)
                m = VOLUME_RE.search(heading)
                if m:
                    volume_id = int(m.group(1))
                    volumes.setdefault(volume_id, Volume(id=volume_id, title=heading))
                continue
            href = str(el.get("href") or "")
            if "/latest-chapters/" not in href or href.rstrip("/").endswith("latest-chapters"):
                continue
            url = self.absolute_url(href)
            if any(url == u for u, _, _ in chapter_links):
                continue
            chapter_links.append((url, el.get_text(" ", strip=True), volume_id))
            volumes.setdefault(volume_id, Volume(id=volume_id, title=f"Volume {volume_id}"))

        if not chapter_links:
            raise LNException(f"No chapters found on '{self._slug(novel.url)}'")

        for i, (url, text, vol) in enumerate(chapter_links, start=1):
            novel.chapters.append(Chapter(id=i, volume=vol, title=text or f"Chapter {i}", url=url))
        novel.volumes = [volumes[k] for k in sorted(volumes)]

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        blocks: list[Any] = []
        for block in soup.select(".sqs-html-content"):
            text = block.get_text(" ", strip=True)
            if not text or COPYRIGHT_RE.search(text):
                continue
            blocks.append(block)

        if not blocks:
            logger.info("Skipped locked or empty chapter: %s", chapter.url)
            raise LNException(f"Locked or empty chapter: {chapter.url}")

        body = "".join(str(b) for b in blocks)
        root = self.scraper.make_soup(body)
        chapter.body = self.cleaner.extract_contents(root.body or root)
