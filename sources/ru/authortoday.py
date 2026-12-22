import logging
import re
from typing import List
from urllib.parse import quote_plus

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_STATUS_MAP = {
    "в процессе": NovelStatus.ongoing.value,
    "завершено": NovelStatus.completed.value,
    "заморожено": NovelStatus.hiatus.value,
}


class AuthorTodayCrawler(CrawlerTemplate):
    base_url = ["https://author.today/"]
    language = "ru"
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def initialize(self) -> None:
        self.scraper.set_cookie("AdultUser", "true")

    def search(self, query: str) -> List[SearchResult]:
        soup = self.scraper.get_soup(f"{self._home()}search?q={quote_plus(query)}")
        results: List[SearchResult] = []
        for card in soup.select(".bookcard")[:10]:
            a = card.select_one(".bookcard-title a[href^='/work/']")
            if not a:
                continue
            author = card.select_one(".bookcard-authors a")
            results.append(
                SearchResult(
                    title=a.get_text(" ", strip=True),
                    url=self.absolute_url(a["href"]),
                    cover=image_url(self, card.select_one(".book-cover img")),
                    info=author.get_text(" ", strip=True) if author else "",
                )
            )
        return results

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)

        title = soup.select_one(".book-title")
        if title:
            novel.title = title.get_text(" ", strip=True)

        author = soup.select_one(".book-authors")
        if author:
            novel.author = author.get_text(" ", strip=True)

        cover = soup.select_one('meta[property="og:image"]')
        if cover and cover.get("content"):
            novel.cover_url = str(cover["content"] or "")

        synopsis = soup.select_one(".annotation")
        if synopsis:
            novel.synopsis = self.cleaner.extract_contents(synopsis)

        # Genres of this work only: ".nav-two-col" is the site-wide genre menu.
        # The "Роман" link (/work/genre/all/...) is the work type, not a genre.
        genres = [
            a.get_text(strip=True)
            for a in soup.select(".book-genres a[href^='/work/genre/']")
            if a.get_text(strip=True) and "/all/" not in a["href"]
        ]
        if genres:
            novel.genres = genres
        tags = [a.get_text(strip=True) for a in soup.select(".tags a")]
        combined = [t for t in dict.fromkeys(genres + tags) if t]
        if combined:
            novel.tags = combined

        meta = soup.select_one(".book-meta-panel")
        if meta:
            status_label = meta.select_one(".label-primary")
            if status_label:
                novel.status = _STATUS_MAP.get(
                    status_label.get_text(strip=True).lower(),
                    NovelStatus.unknown.value,
                )
            if meta.select_one(".label-adult-only"):
                novel.is_adult = True

        for a in soup.select("ul.table-of-content li a[href]"):
            novel.add_chapter(
                title=a.get_text(" ", strip=True),
                url=self.absolute_url(a["href"], page_url=novel.url),
            )

        if not novel.chapters:
            reader = soup.select_one('a[href^="/reader/"]')
            if reader:
                url = self.absolute_url(reader["href"], page_url=novel.url)
                if not re.search(r"/reader/\d+/\d+", url):
                    page = self.scraper.get_soup(url)
                    canonical = page.select_one('link[rel="canonical"]')
                    if canonical:
                        url = str(canonical["href"])
                if re.search(r"/reader/\d+/\d+", url):
                    novel.add_chapter(id=1, title=novel.title, url=url)

    def download_chapter(self, chapter: Chapter) -> None:
        match = re.search(r"/reader/(\d+)/(\d+)", chapter.url)
        if not match:
            chapter.body = ""
            return
        work_id, chapter_id = match.groups()

        response = self.scraper.get(
            f"{self._home()}reader/{work_id}/chapter?id={chapter_id}",
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        data = response.json().get("data") or {}
        text = data.get("text") or ""
        secret = response.headers.get("Reader-Secret") or ""
        key = secret[::-1] + "@_@" + ""
        text = "".join(chr(ord(c) ^ ord(key[i % len(key)])) for i, c in enumerate(text))
        soup = self.scraper.make_soup(text)
        chapter.body = self.cleaner.extract_contents(soup.body or soup)
