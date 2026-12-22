"""RanobeHub (ranobehub.org) — Russian light novel library."""

import logging
import re
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import unquote

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

CHAPTER_PAGE_SIZE = 180
CHAPTER_PAGE_CAP = 100


class RanobeHubCrawler(SoupTemplate):
    base_url = "https://ranobehub.org/"
    language = "ru"
    can_search = True
    request_rate_limit = 1

    @staticmethod
    def _image_url(tag: Any) -> Optional[str]:
        if not tag:
            return None
        for attr in ("data-lazy-src", "data-src", "data-original", "_src", "src"):
            src = str(tag.get(attr) or "")
            if src:
                return src
        return None

    # -- search -------------------------------------------------------- #

    def select_search_item_list(self, query: str) -> Iterable[PageSoup]:
        home = self.scraper.origin.rstrip("/") + "/"
        soup = self.scraper.get_soup(f"{home}search?query={query}&type=ranobe")
        for card in soup.select("div.book-card"):
            if card.select_one('a[href^="/ranobe/"]'):
                yield card

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        a = soup.select_one('a[href^="/ranobe/"]')
        if not a:
            raise LNException("Missing search result link")
        title_tag = soup.select_one("h3")
        title = title_tag.text if title_tag else a.text
        cover_tag = soup.select_one(".book-cover-image")
        cover_url = self._image_url(cover_tag)
        return SearchResult(
            title=title,
            url=self.absolute_url(a["href"]),
            cover=self.absolute_url(cover_url) if cover_url else None,
        )

    # -- novel info ---------------------------------------------------- #

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one("h1")
        if not tag:
            raise LNException("Missing novel title")
        novel.title = tag.text

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one('meta[property="og:image"]')
        if tag and tag.get("content"):
            novel.cover_url = self.absolute_url(str(tag["content"]))
            return
        img = soup.select_one(".book-cover-image")
        if img:
            src = str(img.get("src") or "")
            match = re.search(r"[?&]url=([^&]+)", src)
            if match:
                novel.cover_url = self.absolute_url(unquote(match.group(1)))
            elif src:
                novel.cover_url = self.absolute_url(src)

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        authors: List[str] = []
        for a in soup.select("a[href^='/author/']"):
            text = a.text
            if text and text not in authors:
                authors.append(text)
        novel.author = ", ".join(authors)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(".book-description-copy")
        novel.synopsis = self.cleaner.extract_contents(tag) if tag else ""

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        genres: List[str] = []
        for a in soup.select('a[href^="/tag/"]'):
            text = a.text
            if text and text not in genres:
                genres.append(text)
        novel.genres = genres

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        original = soup.select_one(".book-original-title")
        if original:
            title = original.text
            if title:
                novel.alternative_titles = [title]

        status_tag = soup.select_one(".book-kicker-status")
        if status_tag:
            text = status_tag.text.lower()
            if "процесс" in text:
                novel.status = "Ongoing"
            elif "заверш" in text:
                novel.status = "Completed"
            elif "приостанов" in text:
                novel.status = "Hiatus"

    @staticmethod
    def _volume_titles(soup: PageSoup) -> Dict[int, str]:
        titles: Dict[int, str] = {}
        for item in soup.select(".book-volume-list [data-slot='accordion-item']"):
            trigger = item.select_one("[data-slot='accordion-trigger']")
            if not trigger:
                continue
            label = trigger.select_one("strong")
            if not label:
                continue
            match = re.search(r"\d+", label.text)
            if not match:
                continue
            name = trigger.select_one("small")
            source = name if name else label
            titles[int(match.group())] = source.text
        return titles

    def _chapter_items(self, book_id: int) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        seen = set()
        offset = 0
        home = self.scraper.origin.rstrip("/") + "/"
        for _ in range(CHAPTER_PAGE_CAP):
            data = self.scraper.get_json(
                f"{home}api/books/{book_id}/chapters"
                f"?sort=asc&offset={offset}&limit={CHAPTER_PAGE_SIZE}"
            )
            if not isinstance(data, dict):
                logger.warning(f"Unexpected chapter listing for book {book_id}")
                return items
            added = 0
            for item in data.get("items") or []:
                if not isinstance(item, dict) or item.get("id") is None:
                    continue
                if item["id"] not in seen:
                    seen.add(item["id"])
                    items.append(item)
                    added += 1
            next_offset = data.get("nextOffset")
            if next_offset is None or not added:
                return items
            offset = next_offset
        logger.warning(f"Chapter listing stopped at the page cap for book {book_id}")
        return items

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        match = re.search(r"/ranobe/(\d+)", novel.url)
        if not match:
            raise LNException("Cannot find the book id in the novel URL")
        book_id = int(match.group(1))
        slug_match = re.search(r"/ranobe/([^/?#]+)", novel.url)
        slug = slug_match.group(1) if slug_match else str(book_id)
        titles = self._volume_titles(soup)

        chapters: List[Chapter] = []
        for item in self._chapter_items(book_id):
            title = " ".join(str(item.get("title") or "").split())
            if item.get("number") == 0 or "иллюстрации" in title.lower():
                continue
            volume = item.get("volume")
            chapters.append(
                Chapter(
                    id=len(chapters) + 1,
                    url=self.absolute_url(f"/ranobe/{slug}/chapter/{item['id']}"),
                    title=title,
                    volume=volume if isinstance(volume, int) and volume > 0 else None,
                )
            )

        volume_ids = sorted({c.volume for c in chapters if c.volume})
        for vol_id in volume_ids:
            novel.volumes.append(Volume(id=vol_id, title=titles.get(vol_id) or f"Том {vol_id}"))
        novel.chapters = chapters

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        tag = soup.select_one(".ai-reader-content-frame .reader-content")
        if not tag:
            tag = soup.select_one("article.reader-shell")
        if not tag:
            raise LNException(f"Missing chapter body for {chapter.url}")
        chapter.body = self.cleaner.extract_contents(tag)
