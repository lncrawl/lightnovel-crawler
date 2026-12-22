import json
import logging
import re
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult
from lncrawl.core.crawler import Crawler
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

API_BASE = "https://api.novelbuddy.me"

MAX_API_PAGES = 10
MAX_HTML_PAGES = 40

_STATUS_MAP = {
    "ongoing": "Ongoing",
    "completed": "Completed",
    "complete": "Completed",
    "hiatus": "Hiatus",
    "on hold": "Hiatus",
    "on-hold": "Hiatus",
}

# "Tags:#a#b" block the author pastes at the end of the summary.
_HASH_TAGS_RE = re.compile(r"Tags:\s*((?:#[^#<\s]+)+)")

# Ads, tracking and script-like nodes that can appear inside chapter HTML.
_JUNK_SELECTOR = "script, style, noscript, iframe, ins, [id^='bg-ssp'], [class*='advert'], [class*='ad-container'], [class*='adsbygoogle']"


def _names(items: Any) -> List[str]:
    """Extract stripped, non-empty ``name`` values from a list of dicts."""
    result: List[str] = []
    for item in items or []:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            if name and name not in result:
                result.append(name)
    return result


class NovelbuddyCrawler(Crawler):
    base_url = [
        "https://novelbuddy.me/",
        "https://novelfull.me/",
        "https://novelbuddy.io/",
        "https://novelbuddy.com/",
    ]
    language = "en"
    has_mtl = True
    can_search = True

    _api_base = API_BASE

    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    @staticmethod
    def __next_data(soup: PageSoup) -> Dict[str, Any]:
        tag = soup.find("script", id="__NEXT_DATA__")
        if not tag:
            return {}
        raw = tag.string or tag.get_text()
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw)
        except ValueError:
            return {}
        if not isinstance(data, dict):
            return {}
        props = data.get("props") or {}
        page_props = props.get("pageProps") if isinstance(props, dict) else {}
        return page_props if isinstance(page_props, dict) else {}

    @staticmethod
    def __status_from(value: Any) -> str:
        return _STATUS_MAP.get(str(value or "").strip().lower(), "Unknown")

    def __api_get(self, path: str) -> Dict[str, Any]:
        data = self.scraper.get_json(f"{self._api_base}{path}")
        if not isinstance(data, dict) or not data.get("success", True):
            raise LNException(f"API returned an error for {path}")
        result = data.get("data")
        return result if isinstance(result, dict) else {}

    def __clean_html(self, html: Optional[str]) -> str:
        if not html or not html.strip():
            return ""
        soup = self.scraper.make_soup(html)
        root = soup.body or soup
        for bad in root.select(_JUNK_SELECTOR):
            bad.decompose()
        return self.cleaner.extract_contents(root)

    def __search_result(self, item: Dict[str, Any]) -> SearchResult:
        info_parts: List[str] = []
        status = self.__status_from(item.get("status"))
        if status != "Unknown":
            info_parts.append(status)
        stats = item.get("stats") or {}
        chapters_count = stats.get("chapters_count") if isinstance(stats, dict) else None
        if chapters_count:
            info_parts.append(f"{chapters_count} chapters")
        latest = ""
        for chapter in item.get("latest_chapters") or []:
            if isinstance(chapter, dict) and chapter.get("name"):
                latest = str(chapter.get("name")).strip()
                break
        if latest:
            info_parts.append(f"Latest: {latest}")

        home = self._home()
        cover = item.get("cover")
        return SearchResult(
            title=str(item.get("name") or "").strip(),
            url=self.absolute_url(str(item.get("url") or ""), home),
            info=" | ".join(info_parts),
            cover=self.absolute_url(str(cover), home) if cover else "",
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        query = (query or "").strip()[:200]
        if not query:
            return []
        try:
            data = self.__api_get(f"/titles/search?q={quote_plus(query)}&limit=50")
            results: List[SearchResult] = []
            items = data.get("items") or []
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict) and item.get("url") and item.get("name"):
                        results.append(self.__search_result(item))
            return results
        except Exception as e:
            logger.warning("API search failed, falling back to HTML: %s", e)

        home = self._home()
        soup = self.scraper.get_soup(f"{home}search?q={quote_plus(query.lower())}")
        page = self.__next_data(soup)
        results = []
        items = page.get("ssrItems") or []
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict) or not item.get("url"):
                    continue
                cover = item.get("cover")
                results.append(
                    SearchResult(
                        title=str(item.get("name") or "").strip(),
                        url=self.absolute_url(str(item.get("url") or ""), home),
                        cover=self.absolute_url(str(cover), home) if cover else "",
                    )
                )
        return results

    def read_novel(self, novel: Novel) -> None:
        home = self._home()
        soup = self.scraper.get_soup(novel.url)
        page = self.__next_data(soup)
        manga = page.get("initialManga") or {}
        if not isinstance(manga, dict):
            manga = {}

        site_config = page.get("siteConfig") or {}
        api_base = site_config.get("apiUrl") if isinstance(site_config, dict) else None
        self._api_base = str(api_base or API_BASE).rstrip("/")

        novel.title = str(manga.get("name") or "").strip()
        logger.info("Novel title: %s", novel.title)

        if manga.get("cover"):
            novel.cover_url = self.absolute_url(str(manga["cover"]), home)
        logger.info("Novel cover: %s", novel.cover_url)

        novel.author = ", ".join(_names(manga.get("authors")))
        logger.info("Novel author: %s", novel.author)

        novel.genres = _names(manga.get("genres"))
        novel.tags = _names(manga.get("tags"))
        logger.info("Novel genres: %s", novel.genres)

        novel.alternative_titles = [
            name for name in _names(manga.get("altNames")) if name.lower() != novel.title.lower()
        ]
        if manga.get("altName") and not novel.alternative_titles:
            alt = str(manga["altName"]).strip()
            if alt and alt.lower() != novel.title.lower():
                novel.alternative_titles = [alt]

        novel.status = self.__status_from(manga.get("status"))
        logger.info("Novel status: %s", novel.status)

        summary = str(manga.get("summary") or "")
        hash_tags = _HASH_TAGS_RE.search(summary)
        if hash_tags:
            found = re.findall(r"#([^#<\s]+)", hash_tags.group(1))
            novel.tags = list(dict.fromkeys(novel.tags + found))
            summary = summary[: hash_tags.start()] + summary[hash_tags.end() :]
        novel.synopsis = self.__clean_html(summary)

        title_id = str(manga.get("id") or "")
        chapters: Optional[List[Any]] = None
        if title_id:
            try:
                data = self.__api_get(f"/titles/{title_id}/chapters")
                raw_chapters = data.get("chapters")
                if isinstance(raw_chapters, list):
                    chapters = raw_chapters
            except Exception as e:
                logger.warning("API chapter list failed, using page data: %s", e)
        if chapters is None:
            raw_chapters = manga.get("chapters") or []
            chapters = raw_chapters if isinstance(raw_chapters, list) else []

        # The API lists newest first; reverse to get reading order.
        for chapter in reversed(chapters):
            if not isinstance(chapter, dict):
                continue
            url = chapter.get("url")
            if not url:
                continue
            index = len(novel.chapters) + 1
            title = str(chapter.get("name") or "").strip() or f"Chapter {index}"
            novel.add_chapter(
                title=title,
                url=self.absolute_url(str(url), home),
                title_id=title_id,
                api_id=chapter.get("id"),
            )

    def download_chapter(self, chapter: Chapter) -> None:
        content = ""
        try:
            soup = self.scraper.get_soup(self.build_chapter_url(chapter))
            page = self.__next_data(soup)
            initial = page.get("initialChapter") or {}
            content = str(initial.get("content") or "") if isinstance(initial, dict) else ""
        except Exception as e:
            logger.warning("Chapter page failed, trying API: %s", e)

        title_id = str(getattr(chapter, "title_id", "") or "")
        api_id = getattr(chapter, "api_id", None)
        if not content.strip() and title_id and api_id:
            try:
                data = self.__api_get(f"/titles/{title_id}/chapters/{api_id}")
                chap = data.get("chapter") or {}
                content = str(chap.get("content") or "") if isinstance(chap, dict) else ""
            except Exception as e:
                logger.warning("API chapter fallback failed: %s", e)

        chapter.body = self.__clean_html(content)

    def build_chapter_url(self, chapter: Chapter) -> str:
        return self.absolute_url(chapter.url)
