# -*- coding: utf-8 -*-
from typing import Iterable, Optional

from lncrawl.core import Novel, PageSoup, SoupTemplate, Volume


class LNTCrawler(SoupTemplate):
    base_url = ["https://lightnovelstranslations.com/"]

    has_manga = False
    has_mtl = False

    chapter_title_selector = ".novel_title"
    novel_cover_selector = ".novel-image img"
    novel_author_selector = ".entry-content > p"
    volume_list_selector = "section.lnt-volume"
    volume_title_selector = ".lnt-volume-heading"
    chapter_list_selector = ".novel_list_chapter_content li.unlock a"
    chapter_body_selector = ".text_story"

    def build_novel_url(self, novel: Novel) -> str:
        return f"{novel.url.rstrip('/')}/?tab=table_contents"

    def parse_author(self, soup: PageSoup, novel: Novel) -> None:
        authors = []
        for p in soup.select(self.novel_author_selector):
            if "Author" in p.text:
                authors.append(p.text.replace("Author:", "").strip())
        novel.author = ", ".join(authors)

    def select_chapter_tags(
        self, tag: PageSoup, novel: Novel, volume: Optional[Volume] = None
    ) -> Iterable[PageSoup]:
        if volume is not None:
            panel = tag.select_one(".lnt-volume-panel")
            if panel is not None and panel.get("data-loaded") != "1":
                vol_link = tag.select_one("a.lnt-volume-link")
                href = vol_link.get("href") if vol_link else None
                if href:
                    vol_soup = self.scraper.get_soup(self.absolute_url(href))
                    panel_id = panel.get("id")
                    loaded = vol_soup.select_one(f"#{panel_id}") if panel_id else vol_soup
                    if loaded is not None:
                        return loaded.select("li.unlock a")
            if panel is not None:
                return panel.select("li.unlock a")
        return super().select_chapter_tags(tag, novel, volume)
