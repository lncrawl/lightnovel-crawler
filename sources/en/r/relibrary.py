from html import unescape
import logging
import re
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlencode

from lncrawl.core import (
    Chapter,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
    SoupTemplate,
    Volume,
    parse_status,
)
from lncrawl.utils.source_tools import drop_matching, image_url, require

logger = logging.getLogger(__name__)

_VOLUME_PREFIX_RE = re.compile(r"^\[Vol \d+\]\s*")


class ReLibraryCrawler(SoupTemplate):
    base_url = [
        "https://re-library.com/",
    ]
    can_search = True

    novel_title_selector = ".entry-title"
    novel_cover_selector = ".entry-content table img"
    novel_genres_selector = ".entry-content a[href*='/tag/']"
    chapter_body_selector = ".entry-content"

    def initialize(self) -> None:
        self.cleaner.bad_css.update(
            [
                "tr",
                ".nextPageLink",
                ".prevPageLink",
                ".su-button",
                ".post-views",
                "a[href*='re-library.com']",
            ]
        )
        self.cleaner.bad_tag_text_pairs.update(
            {
                "h2": "References",
            }
        )

    def _search_cover(self, item: Dict[str, Any]) -> Optional[str]:
        page = self.scraper.make_soup(item.get("content", {}).get("rendered") or "")
        tag = page.select_one("table img.rounded")
        if not tag or "no-image" in tag.get("src"):
            return None
        return image_url(self, tag, page_url=item.get("link"))

    def search(self, query: str) -> Iterable[SearchResult]:
        params = {"search": query, "parent": 30, "per_page": 50}
        data = self.scraper.get_json(
            f"{self.scraper.origin}wp-json/wp/v2/pages?{urlencode(params)}"
        )
        results: List[SearchResult] = []
        if not isinstance(data, list):
            return results
        for item in data:
            if not isinstance(item, dict) or not item.get("link"):
                continue
            results.append(
                SearchResult(
                    title=unescape(item["title"]["rendered"]),
                    url=item["link"],
                    cover=self._search_cover(item),
                )
            )
        return results

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        tag = require(soup.select_one(".entry-title") or None, "novel title")
        novel.title = tag.text.strip()

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        authors: List[str] = []
        for row in soup.select(".entry-content table tr"):
            cells = row.find_all("td")
            if len(cells) >= 2 and "Author" in cells[0].get_text():
                tag = cells[1].find("a") or cells[1]
                name = tag.get_text(strip=True)
                if name:
                    authors.append(name)
        novel.author = ", ".join(authors)

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        header = soup.select_one(".entry-content table.rounded")
        row = header.find("tr") if header else None
        cells = row.find_all("td", recursive=False) if row else []
        if len(cells) < 2:
            return

        info = cells[1]
        names = [d.get_text(" ", strip=True) for d in info.find_all("div", recursive=False)[:2]]
        novel.alternative_titles = list(dict.fromkeys(n for n in names if n and n != novel.title))

        fields: Dict[str, str] = {}
        table = info.find("table", recursive=False)
        for tr in table.find_all("tr") if table else []:
            tds = tr.find_all("td")
            if len(tds) >= 2:
                fields[tds[0].get_text(strip=True).lower()] = tds[1].get_text(" ", strip=True)

        translator = fields.get("translator")
        if translator:
            novel.translators = [translator]
        novel.status = (
            parse_status((fields.get("status") or "").lower()) or NovelStatus.unknown.value
        )

    def parse_chapter_item(self, soup: PageSoup, chapter_id: int) -> Chapter:
        return Chapter(
            id=chapter_id,
            title=_VOLUME_PREFIX_RE.sub("", soup.text.strip()),
            url=self.absolute_url(soup.get("href")),
        )

    def parse_chapter_list(
        self, tag: PageSoup, novel: Novel, volume: Optional[Volume] = None
    ) -> None:
        # The index groups chapters in spoiler blocks, one per volume ("Forums" too).
        sections = [
            section
            for section in tag.select(".su-spoiler")
            if section.select_one(".rl-subpages a[href]")
        ]
        grouped = bool(sections)
        if not grouped:
            sections = [tag]

        chap_id = len(novel.chapters)
        locked = 0
        for vol_id, section in enumerate(sections, 1):
            chapters: List[Chapter] = []
            for chapter_tag in section.select(".rl-subpages a[href]"):
                if chapter_tag.select_one(".rl-unlock-text"):
                    locked += 1
                    continue
                chap_id += 1
                chapter = self.parse_chapter_item(chapter_tag, chap_id)
                chapter.volume = vol_id if grouped else None
                chapters.append(chapter)
            if grouped and chapters:
                heading = section.select_one(".su-spoiler-title")
                title = heading.get_text(" ", strip=True) if heading else ""
                novel.volumes.append(Volume(id=vol_id, title=title or f"Volume {vol_id}"))
            novel.chapters.extend(chapters)

        if locked:
            logger.info("Skipped %d locked chapters", locked)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        super().parse_chapter_body(soup, chapter)
        chapter.body = drop_matching(
            chapter.body or "", r"^Views:\s*[\d,.]+[KkMm]?$", max_length=40
        )
