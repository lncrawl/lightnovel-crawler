import json
import logging
import re
from typing import Any, Dict, List, Tuple
from urllib.parse import urljoin

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
)

logger = logging.getLogger(__name__)

_DATA_MARKER = "window.__DATA__ = "
_TRANSLATION_STATUS = {
    "active": NovelStatus.ongoing.value,
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "frozen": NovelStatus.hiatus.value,
    "hiatus": NovelStatus.hiatus.value,
}


def _toc_data(soup: PageSoup) -> Dict[str, Any]:
    # Chapter lists are rendered by Vue from an inline JSON blob.
    for script in soup.find_all("script"):
        text = script.string or ""
        start = text.find(_DATA_MARKER)
        if start >= 0:
            try:
                data, _ = json.JSONDecoder().raw_decode(text, start + len(_DATA_MARKER))
            except ValueError:
                return {}
            if isinstance(data, dict):
                return data
            return {}
    return {}


class RanobesCrawler(CrawlerTemplate):
    base_url = ["https://ranobes.com/"]
    language = "ru"
    request_rate_limit = 1
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def search(self, query: str) -> List[SearchResult]:
        response = self.scraper.submit_form(
            self._home(),
            data={"do": "search", "subaction": "search", "story": query},
        )
        soup = self.scraper.make_soup(response)
        results: List[SearchResult] = []
        seen = set()
        for a in soup.select("a[href]"):
            href = str(a.get("href") or "")
            if not re.match(r"^https?://ranobes\.com/ranobe/\d+", href) or href in seen:
                continue
            seen.add(href)
            card = a.closest("article") or a.closest(".story_line") or a
            figure = card.select_one(".cover")
            match = re.search(r"url\((.*?)\)", str(figure.get("style") or "")) if figure else None
            cover = self.absolute_url(match.group(1).strip("'\"")) if match else ""
            results.append(
                SearchResult(
                    title=a.get_text(strip=True),
                    url=self.absolute_url(href),
                    cover=cover,
                )
            )
        return results

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)

        title_tag = soup.select_one('meta[property="og:title"]')
        if title_tag:
            novel.title = str(title_tag.get("content") or "").strip()
        if not novel.title:
            h1 = soup.select_one("h1")
            novel.title = h1.get_text(strip=True) if h1 else ""
        logger.info("Novel title: %s", novel.title)

        authors = [a.get_text(strip=True) for a in soup.select('a[href*="/authors/"]')]
        if authors:
            novel.author = ", ".join(authors)
        logger.info("Novel author: %s", novel.author)

        cover = soup.select_one('meta[property="og:image"]')
        if cover:
            novel.cover_url = str(cover.get("content", "") or "")
        logger.info("Novel cover: %s", novel.cover_url)

        synopsis = soup.select_one('meta[property="og:description"]')
        if synopsis:
            novel.synopsis = str(synopsis.get("content", "") or "")
        logger.info("Novel synopsis: %s", novel.synopsis)

        # Translation status ("Перевод: Активен"), else the original one.
        status_link = soup.select_one(
            '.r-fullstory-spec a[href*="/tags/status-trs/"]'
        ) or soup.select_one('.r-fullstory-spec a[href*="/tags/status-end/"]')
        novel.status = NovelStatus.unknown.value
        if status_link:
            key = str(status_link.get("href") or "").rstrip("/").split("/")[-1].lower()
            novel.status = _TRANSLATION_STATUS.get(key, NovelStatus.unknown.value)

        genres = [
            a.get_text(strip=True)
            for a in soup.select("#mc-fs-genre .links a")
            if a.get_text(strip=True)
        ]
        if genres:
            novel.tags = genres

        subtitle = soup.select_one(".title .subtitle")
        if subtitle:
            novel.alternative_titles = [
                t.strip() for t in re.split(r"[•]+", subtitle.get_text(strip=True)) if t.strip()
            ]

        toc_url = None
        for a in soup.select("a[href]"):
            href = urljoin(novel.url, str(a.get("href") or ""))
            if re.match(r"^https?://ranobes\.com/chapters/[^/]+/$", href):
                toc_url = href
                break
        if not toc_url:
            return

        seen = set()
        entries: List[Tuple[str, str]] = []
        page = 1
        pages_count = 1
        while page <= min(pages_count, 300):
            url = toc_url if page == 1 else f"{toc_url}page/{page}/"
            data = _toc_data(self.scraper.get_soup(url))
            pages_count = int(data.get("pages_count") or 1)
            items = data.get("chapters") or []
            if not items:
                break
            added = 0
            for item in items:
                href = urljoin(self._home(), item.get("link") or "")
                if not href or href in seen:
                    continue
                seen.add(href)
                entries.append(((item.get("title") or "").strip(), href))
                added += 1
            if not added:
                break
            page += 1

        for title, href in reversed(entries):
            novel.add_chapter(title=title, url=href)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        title = soup.select_one("h1")
        if title:
            chapter.title = title.get_text(strip=True)
        contents = soup.select_one("article .text") or soup.select_one(".text")
        if not contents:
            chapter.body = ""
            return
        self.cleaner.clean_contents(contents)
        chapter.body = str(contents)
