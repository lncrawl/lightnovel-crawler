"""ranobemir.com - RanobeМир, a Russian reader of translated light/web novels.

Novel pages (``/novel/{slug}``) are server-rendered by Laravel/Livewire. The
default page only lists the newest and first few chapters, but appending the
``?toc`` query renders the complete chapter list grouped by volume
(``/novel/{slug}/tom-N-glava-M-...``). Metadata lives in the page markup and
in a schema.org JSON-LD block. Search is ``/novel?search=...``.
"""

import logging
import re
from typing import Any, Iterable, List, Optional

from lncrawl.core import (
    Chapter,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
    SoupTemplate,
    Volume,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_STATUSES = {
    "выпускается": NovelStatus.ongoing.value,
    "онгоинг": NovelStatus.ongoing.value,
    "выпущено": NovelStatus.completed.value,
    "завершено": NovelStatus.completed.value,
    "заброшено": NovelStatus.hiatus.value,
    "заморожено": NovelStatus.hiatus.value,
    "приостановлено": NovelStatus.hiatus.value,
}

_CHAPTER_RE = re.compile(r"/novel/[^/]+/tom-(\d+)-glava-(\d+)")
# Link text is "Том N Глава M <title>"; volume and number are already known.
_CHAPTER_LABEL_RE = re.compile(r"^Том \d+ Глава \d+(?:\.\d+)?\s*")


class RanobeMirCrawler(SoupTemplate):
    base_url = "https://ranobemir.com/"
    language = "ru"
    has_mtl = False
    can_search = True

    # -- helpers ------------------------------------------------------- #

    def _label_container(self, soup: PageSoup, label: str) -> Optional[PageSoup]:
        for tag in soup.find_all(["div", "span", "h2", "p"]):
            if tag.get_text(" ", strip=True) == label:
                return tag.parent
        return None

    def _cards(self, soup: PageSoup, page_url: str) -> List[SearchResult]:
        results: List[SearchResult] = []
        seen = set()
        for anchor in soup.select('a[data-card-link-type="poster"][href]'):
            href = anchor.get("href") or ""
            title = (str(anchor.get("title") or "")).strip()
            url = self.absolute_url(href, page_url=page_url)
            if not url or not title or url in seen:
                continue
            seen.add(url)
            cover = image_url(self, anchor.select_one("img"), page_url=page_url)
            results.append(SearchResult(title=title, url=url, cover=cover))
        return results

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        url = f"{self.scraper.origin}novel"
        soup = self.scraper.get_soup(url, params={"search": query})
        return self._cards(soup, url)[:10]

    # -- novel info ---------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        separator = "&" if "?" in novel.url else "?"
        soup = self.scraper.get_soup(f"{novel.url}{separator}toc")

        heading = soup.select_one("h1")
        if not heading:
            raise LNException(f"Cannot parse RanobeМир title at {novel.url!r}")
        novel.title = heading.get_text(" ", strip=True)

        cover = soup.select_one('meta[property="og:image"]')
        if cover and cover.get("content"):
            novel.cover_url = self.absolute_url(str(cover.get("content") or ""))

        # Alternative titles. Long lists are cut with an "ещё" toggle: drop the
        # controls and keep the full text.
        for h2 in soup.select("h2"):
            if h2.get_text(" ", strip=True).startswith("Другие названия"):
                for control in h2.select('button, span[x-show="!expanded"]'):
                    control.decompose()
                text = h2.get_text(" ", strip=True)
                _, _, rest = text.partition(":")
                novel.alternative_titles = [x.strip() for x in rest.split("/") if x.strip()]
                break

        # Genres and tags from the labelled badge rows.
        genres_container = self._label_container(soup, "Жанры:")
        if genres_container:
            novel.genres = [
                a.get_text(" ", strip=True)
                for a in genres_container.select('a[href^="/genre/"]')
                if a.get_text(strip=True)
            ]
        tags_container = self._label_container(soup, "Теги:")
        tags: List[str] = []
        if tags_container:
            tags = [
                a.get_text(" ", strip=True)
                for a in tags_container.select('a[href^="/tag/"]')
                if a.get_text(strip=True)
            ]

        # Status.
        status = NovelStatus.ongoing.value
        status_tag = soup.select_one('a[href^="/novel?status"]')
        if status_tag:
            text = status_tag.get_text(" ", strip=True).lower()
            for key, value in _STATUSES.items():
                if key in text:
                    status = value
                    break
        novel.status = status
        novel.genres = list(dict.fromkeys(novel.genres))
        novel.tags = list(dict.fromkeys(tags + list(novel.genres)))

        # Synopsis: paragraph(s) following the "О романе" heading.
        for h2 in soup.select("h2"):
            if h2.get_text(" ", strip=True).startswith("О романе"):
                content = h2.next_sibling
                while content and content.name != "div":
                    content = content.next_sibling
                if content:
                    novel.synopsis = self.cleaner.extract_contents(content)
                break

        self._read_chapters(soup, novel)

    def _read_chapters(self, soup: PageSoup, novel: Novel) -> None:
        slug = re.search(r"/novel/([^/?#]+)", novel.url)
        slug_prefix = f"/novel/{slug.group(1)}/" if slug else "/novel/"

        anchors: List[Any] = []
        seen = set()
        for anchor in soup.select('a[href*="/tom-"][href*="-glava-"]'):
            href = self.absolute_url(anchor.get("href"), page_url=novel.url)
            title = anchor.get_text(" ", strip=True)
            if not title.startswith("Том ") or slug_prefix not in href:
                continue
            row = anchor.closest("li")
            if row and "Прогноз" in row.get_text(" ", strip=True):
                continue
            if href in seen or not _CHAPTER_RE.search(href):
                continue
            seen.add(href)
            anchors.append((title, href))

        # Server order is newest-first (volume desc, chapter desc): reverse it.
        anchors.reverse()

        novel.volumes = []
        current_volume = None
        for title, url in anchors:
            match = _CHAPTER_RE.search(url)
            if not match:
                continue
            volume_id = int(match.group(1))
            if volume_id != current_volume:
                current_volume = volume_id
                novel.volumes.append(Volume(id=volume_id, title=f"Том {volume_id}"))
            novel.add_chapter(
                title=_CHAPTER_LABEL_RE.sub("", title, count=1),
                url=url,
                volume=volume_id,
            )
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        article = soup.select_one("article.prose")
        if not article:
            chapter.body = ""
            return
        for unwanted in article.select("h1, details, div.not-prose"):
            unwanted.decompose()
        chapter.body = self.cleaner.extract_contents(article)
