import logging
import re
from typing import Iterable, List

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate

logger = logging.getLogger(__name__)

# Site boilerplate appended to every chapter: support pitch and staff credit.
_BOILERPLATE_RE = re.compile(
    r"^(?:Always support our Chicken Lord|This chapter is migrated and/or formatted by)"
)


def _drop_boilerplate(root: PageSoup) -> None:
    for tag in root.find_all("i"):
        if _BOILERPLATE_RE.match(tag.get_text(" ", strip=True)):
            tag.decompose()
    for p in root.select("p"):
        if not p.get_text(strip=True) and not p.find("img"):
            p.decompose()


class ChickenGegeCrawler(SoupTemplate):
    base_url = ["https://www.chickengege.org/"]
    request_rate_limit = 1
    can_search = True

    novel_title_selector = "h1.entry-title"
    novel_cover_selector = "img.novelist-cover-image"
    chapter_list_selector = "ul#novelList a, ul#extraList a, table#novelList a"
    chapter_body_selector = "article div.entry-content"

    def initialize(self) -> None:
        self.cleaner.bad_css.update([".m-a-box", ".m-a-box-container"])

    def search(self, query: str) -> Iterable[SearchResult]:
        query = query.lower()
        origin = self.scraper.origin.rstrip("/")
        data = self.scraper.get_json(f"{origin}/wp-json/wp/v2/novels?per_page=100")
        if not isinstance(data, list):
            return []
        results: List[SearchResult] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            if query in str(item.get("name") or "").lower() and item.get("count", 0) > 0:
                results.append(
                    SearchResult(
                        title=str(item.get("name") or ""),
                        url=str(item.get("link") or ""),
                        info=f"{item.get('count')} chapters",
                    )
                )
        return results[:10]

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        # Genres are exposed as `novelist-genre-<slug>` classes on the article.
        genre_tags = soup.select_one("[class*='novelist-genre-']")
        raw_classes = str(genre_tags.get("class") or "") if genre_tags else ""
        novel.tags = [
            tag.replace("-", " ").title()
            for tag in re.findall(r"\bnovelist-genre-([a-z0-9-]+)", raw_classes)
        ]
        logger.debug("Novel tags: %s", novel.tags)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        self.cleaner.clean_contents(soup)
        _drop_boilerplate(soup)
        chapter.body = str(soup)
