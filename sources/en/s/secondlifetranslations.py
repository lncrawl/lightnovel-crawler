# -*- coding: utf-8 -*-
import html
import logging
import re
from typing import Iterable
from urllib.parse import quote_plus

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
from lncrawl.utils.source_tools import pairwise

logger = logging.getLogger(__name__)

clear = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
crypt = "rhbndjzvqkiexcwsfpogytumalVUQXWSAZKBJNTLEDGIRHCPFOMY"

decrypt_table = dict(zip(clear, crypt))


def decrypt_string(crypted_string: str) -> str:
    return "".join(decrypt_table.get(c, c) for c in list(crypted_string))


class SecondLifeTransCrawler(SoupTemplate):
    base_url = "https://secondlifetranslations.com/"
    can_search = True

    novel_cover_selector = 'meta[property="og:image"]'

    def initialize(self) -> None:
        self.cleaner.bad_css.update([".jmbl-disclaimer", ".wp-block-buttons"])

    def search(self, query: str) -> Iterable[SearchResult]:
        data = self.scraper.get_json(
            f"{self.base_url[0]}wp-json/wp/v2/novel?search={quote_plus(query)}&per_page=10"
        )
        return [
            SearchResult(
                title=str(item["title"]["rendered"]),
                url=str(item["link"]),
                info="",
            )
            for item in data
        ]

    def parse_title(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one('meta[property="og:title"]')
        novel.title = str(tag.get("content") or "").strip() if tag else ""

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        possible_cover = soup.select_one(self.novel_cover_selector)
        if possible_cover and possible_cover.get("content"):
            novel.cover_url = self.absolute_url(str(possible_cover.get("content")))

    def parse_authors(self, soup: PageSoup, novel: Novel) -> None:
        novelcontent = soup.select_one(".novelcontent")
        if not novelcontent:
            return
        for strong in novelcontent.select("strong"):
            if strong.text.strip() != "Author:" or strong.tag is None:
                continue
            sibling = strong.tag.next_sibling
            if sibling is not None:
                novel.author = str(sibling).strip()
                break

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        tags = [a.text.strip() for a in soup.select(".novelgenres a") if a.text.strip()]
        novel.tags = tags
        novel.is_adult = "Adult" in tags

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        summary = soup.select_one("div.novel-entry-content")
        if not summary:
            return
        paragraphs: list[str] = []
        for p in summary.find_all("p"):
            text = p.get_text(" ", strip=True)
            if (
                not text
                or (text.endswith(":") and len(text) < 40)
                or re.match(r"(tags?|translators?)\b", text, re.IGNORECASE)
            ):
                continue
            paragraphs.append(f"<p>{html.escape(text, quote=False)}</p>")
        novel.synopsis = "".join(paragraphs)

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        novelcontent = soup.select_one(".novelcontent")
        lines: list[str] = []
        if novelcontent:
            lines = novelcontent.get_text("\n", strip=True).split("\n")
        fields: dict[str, str] = {}
        for label, value in pairwise(lines):
            if label.endswith(":") and not value.endswith(":"):
                fields.setdefault(label[:-1].lower(), value)

        novel.status = (
            parse_status(fields.get("translation status", "").lower()) or NovelStatus.unknown.value
        )
        raw_title = fields.get("raw title & source", "")
        if raw_title:
            novel.alternative_titles = [raw_title]

    def parse_toc(self, soup: PageSoup, novel: Novel) -> None:
        volumes = soup.select("button.accordion")
        for vol_id, volume in enumerate(volumes, 1):
            novel.volumes.append(Volume(id=vol_id, title=volume.text))
            sibling = volume.next_sibling
            links = sibling.select("div > div > a") if sibling else []
            for a in links:
                novel.chapters.append(
                    Chapter(
                        id=len(novel.chapters) + 1,
                        volume=vol_id,
                        title=a.text.strip(),
                        url=self.absolute_url(str(a.get("href") or "")),
                    )
                )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.build_chapter_url(chapter))
        contents = soup.select_one(".entry-content.clr")
        if not contents:
            chapter.body = ""
            return
        for span in contents.select("span.jmbl"):
            if span.tag is not None:
                span.tag.string = decrypt_string(span.text)
        chapter.body = self.cleaner.extract_contents(contents)
