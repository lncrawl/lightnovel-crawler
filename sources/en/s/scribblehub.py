# -*- coding: utf-8 -*-
import re
from typing import Iterable, Optional
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, SoupTemplate, Volume
from lncrawl.utils.source_tools import image_url, require


class ScribbleHubCrawler(SoupTemplate):
    base_url = "https://www.scribblehub.com/"
    has_manga = False
    has_mtl = False
    can_search = True

    novel_title_selector = ".fic_title"
    novel_cover_selector = ".fic_image img"
    novel_author_selector = ".auth_name_fic"
    novel_genres_selector = "a.fic_genre"
    novel_synopsis_selector = ".wi_fic_desc"

    chapter_list_selector = ".toc_ol a.toc_a"
    chapter_body_selector = "#chp_raw"

    def initialize(self) -> None:
        self.cleaner.bad_css.update(
            [
                ".p-avatar-wrap",
                ".sp-head",
                ".spdiv",
                ".chp_stats_feature",
                ".modern-footnotes-footnote",
                ".modern-footnotes-footnote__note",
                ".wi_authornotes",
            ]
        )
        self.cleaner.whitelist_attributes.update(
            [
                "border",
                "class",
            ]
        )
        self.cleaner.whitelist_css_property.update(
            [
                "text-align",
            ]
        )

    def select_search_item_list(self, query: str) -> Iterable[PageSoup]:
        soup = self.scraper.get_soup(
            f"{self.scraper.origin}series-finder/?sf=1&sh={quote_plus(query)}"
        )
        return soup.select(".search_main_box .search_title a[href]")

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        card = soup.closest(".search_main_box")
        cover = image_url(self, card.select_one(".search_img img")) if card else None
        return SearchResult(
            title=soup.text.strip(),
            url=self.absolute_url(soup.get("href")),
            cover=cover,
        )

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        novel.edition = "Web Novel"

    def select_chapter_tags(
        self,
        tag: PageSoup,
        novel: Novel,
        volume: Optional[Volume] = None,
    ) -> Iterable[PageSoup]:
        chapter_count = -1
        chapter_count_tag = tag.select_one("span.cnt_toc")
        if chapter_count_tag.text.isdigit():
            chapter_count = int(chapter_count_tag.text)
        novel.chapter_count = chapter_count

        mypostid_tag = tag.select_one("input#mypostid")
        mypostid = int(require(mypostid_tag.get("value"), "chapter list id", novel.url))
        novel.mypostid = mypostid

        response = self.scraper.submit_form(
            f"{self.scraper.origin}wp-admin/admin-ajax.php",
            {
                "action": "wi_getreleases_pagination",
                "pagenum": -1,
                "mypostid": mypostid,
            },
        )
        soup = self.scraper.make_soup(response)
        return reversed(soup.select(self.chapter_list_selector))

    def download_chapter(self, chapter: Chapter) -> None:
        match = require(re.search(r"/chapter/(\d+)", chapter.url), "chapter id", chapter.url)
        data = self.scraper.get_json(
            f"{self.scraper.origin}wp-json/fictionapp/v1/chapters/{match.group(1)}"
        )
        content = (data.get("data") or {}).get("content") or ""
        soup = self.scraper.make_soup(content)
        tag = soup.find("body") or soup
        chapter.body = self.cleaner.extract_contents(tag)
