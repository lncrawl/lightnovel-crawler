"""The Bukuz (thebukuz.com) - original Malay web novels by local authors.

WordPress site with a MangaStream-style theme: series live at
``/series/<slug>/``, chapters at ``/<series-title-slug>-bab-N/`` and the site
search is ``/?s=<query>``. Chapter text sits in ``.epcontent``. Titles are
original works (not machine or fan translations), so no translator is set.
"""

import logging
import re
from typing import Iterable, List
from urllib.parse import quote

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.utils.source_tools import image_url, require

logger = logging.getLogger(__name__)

_CHAPTER_RE = re.compile(r"-bab-(\d+)/?$")
_VOLUME_RE = re.compile(r"Jil\.?\s*(\d+)", re.IGNORECASE)
# "Jil. 1 Bab 4 <title> October 11, 2026" -> "<title>"
_LABEL_PREFIX_RE = re.compile(r"^(?:Jil\.?\s*\d+\s+)?(?:Bab\s+\d+\s*)?", re.IGNORECASE)
_DATE_SUFFIX_RE = re.compile(
    r"\s+(?:January|February|March|April|May|June|July|August|September|October"
    r"|November|December)\s+\d{1,2},\s+\d{4}$"
)

_STATUS = {
    "aktif": NovelStatus.ongoing.value,
    "tamat": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}


class TheBukuzCrawler(SoupTemplate):
    base_url = "https://thebukuz.com/"
    language = "ms"
    can_search = True

    def _series_links(self, soup: PageSoup) -> List[SearchResult]:
        results: List[SearchResult] = []
        seen = set()
        for a in soup.select('a[href*="/series/"]'):
            href = str(a.get("href") or "")
            if "?" in href or href.rstrip("/").endswith("/series"):
                continue
            url = self.absolute_url(href)
            if url in seen:
                continue
            title = (str(a.get("title") or a.get_text(" ", strip=True) or "")).strip()
            if not title:
                continue
            seen.add(url)
            card = a.closest("li, article")
            cover = image_url(self, card.select_one("img")) if card else ""
            results.append(SearchResult(title=title, url=url, cover=cover))
        return results

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}?s={quote(query)}")
        return self._series_links(soup)[:20]

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        novel.edition = "Web Novel"
        soup = self.scraper.get_soup(novel.url)

        title = soup.select_one("h1.entry-title")
        title = require(title, "novel title", novel.url)
        novel.title = title.get_text(" ", strip=True)

        authors: List[str] = []
        for row in soup.select(".sertoauth .serl"):
            label = row.select_one(".sername")
            value = row.select_one(".serval")
            if not label or not value:
                continue
            if label.get_text(strip=True).lower() == "penulis":
                names = [a.get_text(" ", strip=True) for a in value.select("a")]
                if not names:
                    names = [value.get_text(" ", strip=True)]
                authors = [n for n in names if n]
        novel.author = ", ".join(authors)

        status_tag = soup.select_one(".sertostat span")
        status_text = status_tag.get_text(strip=True).lower() if status_tag else ""
        novel.status = _STATUS.get(status_text, NovelStatus.unknown.value)

        og_image = soup.select_one('meta[property="og:image"]')
        if og_image and og_image.get("content"):
            novel.cover_url = self.absolute_url(str(og_image.get("content") or ""))

        synopsis = soup.select_one(".sersys.entry-content") or soup.select_one(
            '[itemprop="description"]'
        )
        if synopsis:
            novel.synopsis = self.cleaner.extract_contents(synopsis)

        genres = [a.get_text(strip=True) for a in soup.select(".sertogenre a")]
        novel.genres = [g for g in genres if g]

        self._read_chapters(soup, novel)

    def _read_chapters(self, soup: PageSoup, novel: Novel) -> None:
        volumes = {}
        entries = []
        seen = set()
        for a in soup.select(".eplister li a[href], .eplister a[href]"):
            href = a.get("href") or ""
            match = _CHAPTER_RE.search(str(href))
            if not match:
                continue
            url = self.absolute_url(href)
            if url in seen:
                continue
            seen.add(url)
            entries.append((int(match.group(1)), url, a))

        if not entries:
            raise ValueError("No chapter list found on series page")

        entries.sort(key=lambda item: item[0])
        for _number, url, anchor in entries:
            label = anchor.get_text(" ", strip=True)
            title = _DATE_SUFFIX_RE.sub("", label)
            title = _LABEL_PREFIX_RE.sub("", title).strip()
            vol_match = _VOLUME_RE.search(label)
            vol_id = int(vol_match.group(1)) if vol_match else 1
            if vol_id not in volumes:
                volume = Volume(id=vol_id, title=f"Jilid {vol_id}")
                volumes[vol_id] = volume
                novel.volumes.append(volume)
            novel.add_chapter(title=title, url=url, volume=vol_id)
        logger.info("Found %d chapters in %d volume(s)", len(novel.chapters), len(novel.volumes))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one(".epcontent") or soup.select_one(".entry-content")
        chapter.body = self.cleaner.extract_contents(body) if body else ""
