import logging
from typing import Any, Dict, Iterable
from urllib.parse import quote, urlparse

from lncrawl.core import Chapter, Novel, NovelStatus, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.utils.source_tools import require

logger = logging.getLogger(__name__)

API = "https://api.rewayat.club/api"

STATUS_MAP = {
    "مكتملة": NovelStatus.completed.value,
    "مستمرة": NovelStatus.ongoing.value,
    "متوقفة": NovelStatus.hiatus.value,
    "معلّقة": NovelStatus.hiatus.value,
    "معلقة": NovelStatus.hiatus.value,
}


class RewayatClubCrawler(Crawler):
    base_url = "https://rewayat.club/"
    language = "ar"
    can_search = True
    has_manga = False
    has_mtl = False

    @staticmethod
    def _slug(url: str) -> str:
        path = urlparse(url or "").path.strip("/").split("/")
        return path[1] if len(path) >= 2 and path[0] == "novel" else (path[-1] if path else "")

    @staticmethod
    def _search_result(item: Dict[str, Any]) -> SearchResult:
        slug = str(item.get("slug") or "")
        return SearchResult(
            title=str(item.get("arabic") or item.get("english") or slug).strip(),
            url=f"https://rewayat.club/novel/{slug}",
            info=str(item.get("english") or ""),
            cover=str(item.get("poster_url") or ""),
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        data = self.scraper.get_json(f"{API}/novels/?search={quote(query)}")
        items = data.get("results") or [] if isinstance(data, dict) else []
        return [self._search_result(item) for item in items[:20]]

    def read_novel(self, novel: Novel) -> None:
        slug = self._slug(novel.url)
        slug = require(slug, "novel slug", novel.url)
        data = self.scraper.get_json(f"{API}/novels/{slug}/")
        if not isinstance(data, dict):
            return

        novel.title = str(data.get("arabic") or data.get("english") or slug).strip()
        novel.synopsis = str(data.get("about") or "")
        novel.is_rtl = True

        poster = data.get("poster_url")
        if poster:
            novel.cover_url = self.absolute_url(poster)

        english = str(data.get("english") or "").strip()
        if english and english.lower() != novel.title.lower():
            novel.alternative_titles = [english]

        contributors = [
            (c.get("profile") or {}).get("display_name") or c.get("username")
            for c in data.get("contributors") or []
            if isinstance(c, dict)
        ]
        contributors = [str(c) for c in contributors if c]
        if data.get("original"):
            novel.author = ", ".join(contributors)
        else:
            novel.translators = contributors

        genres = data.get("genre") or []
        novel.genres = [
            str(g.get("arabic")) for g in genres if isinstance(g, dict) and g.get("arabic")
        ]
        novel.tags = [
            str(g.get("english")) for g in genres if isinstance(g, dict) and g.get("english")
        ]
        novel.status = STATUS_MAP.get(str(data.get("get_novel_status") or ""))

        page = 1
        while page <= 2000:
            payload = self.scraper.get_json(f"{API}/chapters/{slug}/?ordering=number&page={page}")
            if not isinstance(payload, dict):
                break
            for item in payload.get("results") or []:
                number = item.get("number") if isinstance(item, dict) else None
                if number is None:
                    continue
                title = str(item.get("title") or "").strip() or f"Chapter {number}"
                novel.add_chapter(
                    title=title,
                    url=f"https://rewayat.club/novel/{slug}/{number}",
                )
            if not payload.get("next"):
                break
            page += 1

        logger.info("Found %d chapters", len(novel.chapters))

    def download_chapter(self, chapter: Chapter) -> None:
        slug = self._slug(chapter.url) or self._slug(self.novel_url)
        number = urlparse(chapter.url or "").path.strip("/").split("/")[-1]
        if not (slug and number):
            chapter.body = ""
            return

        data = self.scraper.get_json(f"{API}/chapters/{slug}/{number}/")
        content = (data.get("content") if isinstance(data, dict) else None) or []
        # The body is split into several HTML parts, in reading order.
        chapter.body = "".join(
            "".join(part) if isinstance(part, list) else str(part) for part in content
        )
