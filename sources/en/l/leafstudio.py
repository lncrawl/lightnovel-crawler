import logging
from typing import Iterable, List
from urllib.parse import quote

from lncrawl.core import Chapter, Novel, NovelStatus, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_STATUS_MAP = {
    "active": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "finished": NovelStatus.completed.value,
}


class LiteroticaCrawler(Crawler):
    base_url = ["https://leafstudio.site/"]
    request_rate_limit = 2
    can_search = True

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def search(self, query: str) -> Iterable[SearchResult]:
        soup = self.scraper.get_soup(
            f"{self._home()}novels?search={quote(query)}&type=&language=&status=&sort="
        )
        results: List[SearchResult] = []
        for item in soup.select("a.novel-item"):
            title = item.select_one("p.novel-item-title")
            if not title:
                continue
            results.append(
                SearchResult(
                    title=title.text.strip(),
                    url=self.absolute_url(str(item.get("href") or "")),
                    cover=image_url(self, item.select_one("img")),
                )
            )
        return results

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        title = soup.select_one(".title")
        if not title:
            raise LNException("Novel not found")
        novel.title = title.text.strip()
        novel.author = "LeafStudio"
        desc = soup.select_one(".desc_div")
        if desc:
            for p in desc.select(":scope > p, :scope > strong"):
                if p.get_text(strip=True).lower() == "description":
                    p.decompose()
            novel.synopsis = self.cleaner.extract_contents(desc)
        novel.tags = [item.text for item in soup.select("a.novel_genre")] or []
        cover = soup.select_one("#novel_cover")
        if not cover:
            logger.debug("Cover #novel_cover not found: %s", novel.url)
        novel.cover_url = image_url(self, cover)
        status = soup.select_one("#novel_status")
        novel.status = _STATUS_MAP.get(
            status.text.strip().lower() if status else "", NovelStatus.unknown.value
        )
        for item in reversed(soup.select("a.free_chap")):
            novel.add_chapter(
                title=item.text,
                url=self.absolute_url(str(item.get("href") or "")),
            )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        chapterText = ""
        for item in soup.select("p.chapter_content"):
            chapterText += self.cleaner.extract_contents(item)
        chapter.body = chapterText.replace("Login to buy access to this Chapter.", "")

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
