import logging
from typing import List

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.templates.madara import MadaraTemplate
from lncrawl.utils.source_tools import require

logger = logging.getLogger(__name__)

# Site name the aggregator puts on its own line in chapter bodies
_SITE_LINE = r"^\s*(?:wuxiaworld\.site(?:\.co)?\s*)+$"

_STATUSES = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "dropped": NovelStatus.hiatus.value,
    "canceled": NovelStatus.hiatus.value,
    "cancelled": NovelStatus.hiatus.value,
}


class WuxiaWorldSiteCrawler(MadaraTemplate):
    base_url = ["https://wuxiaworld.site/"]
    can_search = True

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_tag_text_pairs.update({"p": _SITE_LINE})

    def build_search_url(self, query: str) -> str:
        query = query.lower().replace(" ", "+")
        return f"{self.scraper.origin}?s={query}&post_type=wp-manga"

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        a = soup.select_one(".post-title h3 a")
        latest = soup.select_one(".latest-chap .chapter a")
        votes = soup.select_one(".rating .total_votes")
        return SearchResult(
            title=a.text.strip() if a else "",
            url=self.absolute_url(a.get("href")) if a else "",
            info=(f"{latest.text if latest else ''} | Rating: {votes.text if votes else ''}"),
            cover=self.image_url(soup.select_one(".tab-thumb img")),
        )

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = require(soup.select_one(".post-title"), "novel title")
        heading = require(title.select_one("h1, h2, h3"), "novel title")
        parts = [str(x) for x in heading.contents if isinstance(x, str)]
        novel.title = " ".join(parts).strip()

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        authors = soup.select(".author-content a")
        if len(authors) == 2:
            novel.author = f"{authors[0].text} ({authors[1].text})"
        elif len(authors) == 1:
            novel.author = authors[0].text

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        novel.genres = [a.text.strip() for a in soup.select(".genres-content a") if a.text.strip()]

    @staticmethod
    def _info_items(soup: PageSoup) -> List[PageSoup]:
        out: List[PageSoup] = []
        for node in soup.select(".post-content_item"):
            if node.select_one(".summary-heading h5") and node.select_one(".summary-content"):
                out.append(node)
        return out

    def parse_alternative_titles(self, soup: PageSoup, novel: Novel) -> None:
        for node in self._info_items(soup):
            heading = node.select_one(".summary-heading h5")
            content = node.select_one(".summary-content")
            if heading.get_text(strip=True).lower() != "alternative":
                continue
            value = content.get_text(" ", strip=True)
            novel.alternative_titles = [part.strip() for part in value.split(",") if part.strip()]

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        for node in self._info_items(soup):
            heading = node.select_one(".summary-heading h5")
            content = node.select_one(".summary-content")
            if heading.get_text(strip=True).lower() != "status":
                continue
            value = content.get_text(" ", strip=True)
            novel.status = _STATUSES.get(value.lower(), NovelStatus.unknown.value)

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        for node in self._info_items(soup):
            heading = node.select_one(".summary-heading h5")
            content = node.select_one(".summary-content")
            if heading.get_text(strip=True).lower() != "type":
                continue
            value = content.get_text(" ", strip=True)
            for edition in ("Web Novel", "Light Novel"):
                if edition.lower() in value.lower():
                    novel.edition = edition

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(".summary__content")
        if not tag:
            novel.synopsis = ""
            return
        for p in tag.find_all("p"):
            text = p.get_text(strip=True).lower()
            if text.startswith("disclaimer") or "wuxiaworld.site" in text:
                p.decompose()
        novel.synopsis = self.cleaner.extract_contents(tag)

    def download_chapter(self, chapter: Chapter) -> None:
        url = self.build_chapter_url(chapter)
        soup = self.scraper.get_soup(url)
        body = (
            soup.select_one(".text-left")
            or soup.select_one(".cha-words")
            or soup.select_one(".reading-content")
        )
        body = require(body, "chapter body", chapter.url)
        self.parse_chapter_body(body, chapter)
