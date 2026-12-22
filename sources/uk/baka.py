"""baka.in.ua - Ukrainian fan translations and original prose (Rails SSR).

Everything needed is server-rendered:

* ``GET /search?search%5B%5D=<q>``                  search (``#fictions-section``)
* ``GET /fictions/<slug>``                           metadata + volume list
* ``GET /fictions/<slug>/chapter_section?section=<key>&offset=<n>&limit=all``
* ``GET /chapters/<slug>-rozdil-<n>-<part>``        reader body (``#user-content``)
"""

import json
import logging
import re
from typing import Any, Dict, Iterable, List, Tuple
from urllib.parse import urlencode, urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_STATUS_MAP = {
    "видається": NovelStatus.ongoing.value,
    "завершено": NovelStatus.completed.value,
    "заморожено": NovelStatus.hiatus.value,
    "призупинено": NovelStatus.hiatus.value,
    "скасовано": NovelStatus.hiatus.value,
}

_SKIP_PATHS = ("/fictions/genres/", "/fictions/alphabetical", "/fictions/calendar")


class BakaCrawler(SoupTemplate):
    base_url = ["https://baka.in.ua/"]
    language = "uk"
    can_search = True

    # -- helpers ------------------------------------------------------- #

    @staticmethod
    def _slug(url: str) -> str:
        return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]

    @staticmethod
    def _book_jsonld(soup: PageSoup) -> Dict[str, Any]:
        for script in soup.select('script[type="application/ld+json"]'):
            try:
                data = json.loads(script.string or "")
            except (ValueError, TypeError):
                continue
            if isinstance(data, dict) and data.get("@type") == "Book":
                return data
        return {}

    def _cards(self, container: PageSoup) -> List[SearchResult]:
        results: List[SearchResult] = []
        seen = set()
        for a in container.select('a[href^="/fictions/"]'):
            href = a.get("href") or ""
            if any(skip in href for skip in _SKIP_PATHS):
                continue
            title = a.get_text(" ", strip=True)
            key = href.rstrip("/")
            if not title or key in seen:
                continue
            seen.add(key)
            card = a.closest(".group") or a
            cover = image_url(self, card.select_one("img"))
            results.append(
                SearchResult(
                    title=title,
                    url=self.absolute_url(href),
                    cover=cover,
                )
            )
        return results

    # -- search -------------------------------------------------------- #

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        soup = self.scraper.get_soup(
            f"{self.scraper.origin}search?{urlencode({'search[]': query})}"
        )
        frame = soup.select_one("#fictions-section") or soup
        return self._cards(frame)[:10]

    # -- novel info ---------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        novel.language = novel.language or self.language
        slug = self._slug(novel.url)
        if not slug:
            raise LNException(f"Cannot determine fiction slug from {novel.url!r}")

        soup = self.scraper.get_soup(f"{self.scraper.origin}fictions/{slug}")
        book = self._book_jsonld(soup)

        novel.title = (str(book.get("name") or "")).strip()

        image = book.get("image")
        if isinstance(image, list):
            image = image[0] if image else None
        if image:
            novel.cover_url = self.absolute_url(str(image))

        author = book.get("author") or {}
        if isinstance(author, dict) and author.get("name"):
            novel.author = str(author["name"]).strip()
        else:
            link = soup.select_one('p.author a[rel="author"]') or soup.select_one("p.author a")
            if link:
                novel.author = link.get_text(" ", strip=True)

        translator = soup.select_one('p.author a[href^="/scanlators/"]')
        if translator:
            name = translator.get_text(" ", strip=True)
            if name:
                novel.translators = [name]

        heading = soup.select_one("#fiction-title")
        if heading:
            alt = heading.next_sibling
            while alt and alt.name != "p":
                alt = alt.next_sibling
            if alt:
                novel.alternative_titles = [
                    part.strip()
                    for part in re.split(r"[·|]", alt.get_text(" ", strip=True))
                    if part.strip()
                ]

        genres = [
            span.get_text(" ", strip=True)
            for span in soup.select('a[href^="/fictions/genres/"] span')
            if span.get_text(strip=True)
        ]
        novel.genres = list(dict.fromkeys(genres))
        novel.tags = list(novel.genres)

        description = soup.select_one("#fiction-description")
        if description:
            novel.synopsis = self.cleaner.extract_contents(description)

        self._read_stats(soup, novel)
        self._read_chapter_list(soup, slug, novel)

    def _read_stats(self, soup: PageSoup, novel: Novel) -> None:
        section = soup.select_one('section[aria-labelledby="fiction-title"]') or soup
        for span in section.select("span"):
            if span.closest("a"):
                continue
            text = span.get_text(" ", strip=True).lower()
            if text in _STATUS_MAP:
                novel.status = _STATUS_MAP[text]
                break

    def _read_chapter_list(self, soup: PageSoup, slug: str, novel: Novel) -> None:
        sections: List[Tuple[Tuple[int, ...], str, str]] = []
        for accent in soup.select("div.accordion"):
            key = str(accent.get("data-section-key") or "")
            if not key:
                continue
            header = accent.select_one(".accordion-header h3")
            title = header.get_text(" ", strip=True) if header else ""
            numbers = tuple(int(n) for n in re.findall(r"\d+", key))
            sections.append((numbers, key, title))

        sections.sort(key=lambda item: item[0])

        if not sections:
            # No volume accordions: single flat chapter list.
            sections = [((), "", "Volume 1")]

        # "v-*" accordions are the volumes; "r-*" accordions are a second view
        # of the same chapters grouped by number range.
        sections.sort(key=lambda item: not item[1].startswith("v-"))
        covered = set()
        groups: List[Tuple[int, str, List[Tuple[str, str, int]]]] = []
        for _numbers, key, title in sections:
            if not key:
                chapters = self._inline_chapters(soup)
            else:
                chapters = self._section_chapters(slug, key)
            kept: List[Tuple[str, str, int]] = []
            for url, chapter_title in chapters:
                match = re.search(r"rozdil-(\d+)", url)
                number = int(match.group(1)) if match else None
                if number is not None:
                    if number in covered:
                        continue
                    covered.add(number)
                kept.append((url, chapter_title, number or 0))
            if kept:
                groups.append((kept[0][2], title, kept))

        groups.sort(key=lambda group: group[0])
        for index, (_first, title, chapters) in enumerate(groups, start=1):
            volume = Volume(id=index, title=title or f"Volume {index}")
            novel.volumes.append(volume)
            for url, chapter_title, _number in chapters:
                novel.add_chapter(
                    title=chapter_title,
                    url=url,
                    volume=index,
                )
        logger.info("Found %d chapters for %s", len(novel.chapters), novel.title)

    def _parse_rows(self, container: PageSoup) -> List[Tuple[str, str]]:
        rows: List[Tuple[str, str]] = []
        for li in container.select("li"):
            link = li.select_one('a[href^="/chapters/"]')
            if not link:
                continue
            spans = link.find_all("span")
            title = spans[-1].get_text(" ", strip=True) if spans else link.get_text(" ", strip=True)
            rows.append((self.absolute_url(link.get("href") or ""), title or "Chapter"))
        return rows

    def _inline_chapters(self, soup: PageSoup) -> List[Tuple[str, str]]:
        rows: List[Tuple[str, str]] = []
        seen = set()
        for link in soup.select('a[href^="/chapters/"]'):
            href = link.get("href") or ""
            if href in seen:
                continue
            seen.add(href)
            spans = link.find_all("span")
            title = spans[-1].get_text(" ", strip=True) if spans else link.get_text(" ", strip=True)
            rows.append((self.absolute_url(href), title or "Chapter"))
        return rows

    def _section_chapters(self, slug: str, key: str) -> List[Tuple[str, str]]:
        url = (
            f"{self.scraper.origin}fictions/{slug}/chapter_section"
            f"?{urlencode({'order': 'asc', 'section': key, 'offset': 0, 'limit': 'all'})}"
        )
        try:
            soup = self.scraper.get_soup(url)
        except Exception as e:
            logger.warning("Failed to load chapter section %s: %s", key, e)
            return []
        return self._parse_rows(soup)

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("#user-content") or soup.select_one("article .prose")
        if not body:
            chapter.body = ""
            return
        chapter.body = self.cleaner.extract_contents(body)
