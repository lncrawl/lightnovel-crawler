"""NOVEL DAYS (noveldays.com) — Kodansha's Japanese web-novel platform."""

import logging
from typing import Dict

from lncrawl.core import Chapter, Novel, PageSoup, SoupTemplate

logger = logging.getLogger(__name__)

_STATUSES = {
    "連載中": "Ongoing",
    "連載": "Ongoing",
    "完結": "Completed",
    "完結済": "Completed",
    "休載": "Hiatus",
    "休載中": "Hiatus",
    "中断": "Hiatus",
}


class NovelDaysCrawler(SoupTemplate):
    base_url = [
        "https://novel.daysneo.com/",
        "https://noveldays.com/",
    ]
    language = "ja"

    novel_title_selector = "div.dspFbx.cover.top h2, h1"
    novel_cover_selector = "div.dspFbx.cover.top div.img img[src], meta[property='og:image']"
    novel_author_selector = "div.dspFbx.cover.top div.author a"
    novel_synopsis_selector = "div.detail.ml20 div.text"
    novel_tags_selector = "ul.tag li a"

    chapter_list_selector = "ol > li > a[href*='/works/episode/']"
    chapter_title_selector = "span"
    chapter_body_selector = "div.episode div.inner"

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        title = soup.select_one("div.dspFbx.cover.top h2") or soup.select_one("h1")
        novel.title = title.text if title else ""

    @staticmethod
    def _info_map(soup: PageSoup) -> Dict[str, str]:
        info: Dict[str, str] = {}
        for dl in soup.select("dl.dl03"):
            dt = dl.find("dt")
            dd = dl.find("dd")
            if dt and dd:
                info.setdefault(dt.get_text(strip=True), dd.get_text(" ", strip=True))
        return info

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        authors = []
        seen = set()
        for anchor in soup.select(self.novel_author_selector):
            name = anchor.get_text(" ", strip=True)
            href = anchor.get("href")
            if name and href not in seen:
                seen.add(href)
                authors.append(name)
        novel.author = ", ".join(authors)

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        novel.tags = [
            t for t in (a.text.strip() for a in soup.select(self.novel_tags_selector)) if t
        ]

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        genre = soup.select_one("p.genre")
        if genre:
            novel.genres = [genre.get_text(strip=True).strip("[]")]

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        novel.edition = "Web Novel"
        info = self._info_map(soup)
        novel.status = _STATUSES.get(info.get("執筆状況", "").strip(), "Unknown")

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        volume = novel.add_volume(title="Volume 1")
        self.parse_chapter_list(soup, novel, volume)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        for node in soup.select("rt, rp"):
            node.decompose()
        for node in soup.select("rb"):
            if node.tag is not None:
                node.tag.unwrap()
        chapter.body = self.cleaner.extract_contents(soup)
