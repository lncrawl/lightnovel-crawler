import re

from lncrawl.core import Novel, NovelStatus, PageSoup, SearchResult
from lncrawl.templates.wordpress import WordpressMangaTemplate
from lncrawl.utils.source_tools import image_url


class MangaReadCrawler(WordpressMangaTemplate):
    base_url = ["https://www.mangaread.org/"]
    can_search = True

    def initialize(self) -> None:
        self.cleaner.bad_tags.update(["h3"])

    def parse_search_item(self, soup: PageSoup) -> SearchResult:
        result = super().parse_search_item(soup)
        result.cover = image_url(self, soup.select_one(".tab-thumb img"))
        return result

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        cover = soup.select_one(".summary_image img")
        if not cover:
            return
        src = cover.get("data-src") or cover.get("src")
        novel.cover_url = self.absolute_url(str(src)) if src else ""

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        novel.author = " ".join(
            [a.get_text(strip=True) for a in soup.select('.author-content a[href*="m-author"]')]
        )

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        novel.tags = [
            a.get_text(" ", strip=True)
            for a in soup.select(".genres-content a")
            if a.get_text(" ", strip=True)
        ]

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        synopsis_tag = soup.select_one("div.summary__content") or soup.select_one(
            ".description-summary"
        )
        if not synopsis_tag:
            novel.synopsis = ""
            return
        # "A brief description of the manhua X:" is a heading the site adds
        # to every synopsis.
        for p in synopsis_tag.select("p"):
            if p.get_text(strip=True).startswith("A brief description of the"):
                p.decompose()
        novel.synopsis = self.cleaner.extract_contents(synopsis_tag)

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        for item in soup.select(".post-content_item"):
            heading = item.select_one(".summary-heading")
            content = item.select_one(".summary-content")
            if not (heading and content):
                continue
            label = heading.get_text(strip=True)
            text = content.get_text(" ", strip=True)
            if label == "Alternative":
                novel.alternative_titles = [
                    name.strip() for name in re.split(r"[,;]", text) if name.strip()
                ]
            elif label == "Status":
                status = text.lower()
                if "ongoing" in status:
                    novel.status = NovelStatus.ongoing.value
                elif "completed" in status:
                    novel.status = NovelStatus.completed.value
                elif "hiatus" in status:
                    novel.status = NovelStatus.hiatus.value
