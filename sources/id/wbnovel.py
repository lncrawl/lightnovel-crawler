import logging
from typing import Dict, Iterable, List, Optional

from lncrawl.core import (
    Chapter,
    Novel,
    PageSoup,
    SearchResult,
    Volume,
    parse_status,
)
from lncrawl.templates.wordpress import WordpressTemplate
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)


class WBNovelCrawler(WordpressTemplate):
    base_url = "https://wbnovel.com/"
    chapter_body_selector = "div.text-left"
    madara_search_max_results = 20
    novel_cover_selector = ".summary_image img"

    def _content_items(self, soup: PageSoup) -> Dict[str, str]:
        # Summary rows: "Alternative", "Genre(s)", "Tag(s)", "Type", "Status".
        info: Dict[str, str] = {}
        for item in soup.select(".post-content_item"):
            heading = item.select_one(".summary-heading")
            value = item.select_one(".summary-content")
            if heading and value:
                info[heading.get_text(strip=True).lower()] = value.get_text(" ", strip=True)
        return info

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        return SearchResult(
            title=self.parse_search_item_title(soup),
            url=self.parse_search_item_url(soup),
            info=self.parse_search_item_info(soup),
            cover=image_url(self, soup.select_one("img")),
        )

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        author_tags = soup.select(".author-content a")
        if len(author_tags) == 2:
            novel.author = f"{author_tags[0].text} ({author_tags[1].text})"
        else:
            novel.author = ", ".join(a.text.strip() for a in author_tags)

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        info = self._content_items(soup)
        genres: List[str] = []
        tags: List[str] = []
        for key, target in (("genre(s)", genres), ("tag(s)", tags)):
            for tag in info.get(key, "").split(","):
                tag = tag.strip()
                if tag and tag.lower() != "ongoing" and tag not in target:
                    target.append(tag)
        novel.genres = genres
        novel.tags = tags

    def parse_alternative_titles(self, soup: PageSoup, novel: Novel) -> None:
        info = self._content_items(soup)
        alt = info.get("alternative", "")
        if alt.lower() not in ("", "updating"):
            novel.alternative_titles = [x.strip() for x in alt.split(",") if x.strip()]

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        info = self._content_items(soup)
        novel.status = parse_status(info.get("status"))

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        info = self._content_items(soup)
        if "web novel" in info.get("type", "").lower():
            novel.edition = "Web Novel"

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(".summary__content")
        if tag:
            novel.synopsis = self.cleaner.extract_contents(tag)

    def select_chapter_tags(
        self,
        tag: PageSoup,
        novel: Novel,
        volume: Optional[Volume] = None,
    ) -> Iterable[PageSoup]:
        content_area = tag.select_one(".page-content-listing")
        if not content_area:
            return []
        for span in content_area.select("span"):
            span.extract()
        return reversed(content_area.select("ul.main li.wp-manga-chapter a"))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        contents = soup.select_one(self.chapter_body_selector)
        if not contents:
            chapter.body = ""
            return

        for img in contents.find_all("img"):
            if img.has_attr("data-lazy-src"):
                src_url = str(img["data-lazy-src"])
                parent = img.parent
                if not parent:
                    continue
                img.extract()
                parent.append(soup.new_tag("img", src=src_url))

        for h3 in contents.select("h3"):
            h3.extract()

        for codeblock in contents.find_all("div", {"class": "code-block"}):
            codeblock.extract()

        self.parse_chapter_body(contents, chapter)
