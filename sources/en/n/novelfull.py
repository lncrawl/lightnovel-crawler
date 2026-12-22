# -*- coding: utf-8 -*-
import logging
import re

from lncrawl.core import Novel, PageSoup
from lncrawl.templates.novelfull import NovelFullTemplate

logger = logging.getLogger(__name__)

_STATUSES = {
    "ongoing": "Ongoing",
    "completed": "Completed",
    "complete": "Completed",
    "finished": "Completed",
    "hiatus": "Hiatus",
    "dropped": "Hiatus",
    "cancelled": "Hiatus",
}


class NovelFullCrawler(NovelFullTemplate):
    base_url = [
        "http://novelfull.com/",
        "https://novelfull.com/",
        "https://novelfull.net/",
    ]

    def initialize(self) -> None:
        self.cleaner.bad_css.update(
            [
                'div[align="left"]',
                'img[src*="proxy?container=focus"]',
            ]
        )

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        novel.genres = [
            a.text.strip() for a in soup.select(".info a[href*='/genre/']") if a.text.strip()
        ]

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(".desc-text") or soup.select_one(".desc")
        if not tag:
            novel.synopsis = ""
            return
        for p in tag.find_all("p"):
            text = p.get_text(" ", strip=True)
            match = re.match(r"(Translator|Editor)s?:\s*(.+)$", text)
            if not match:
                continue
            names = [
                name.strip()
                for name in re.sub(r"\([^)]*\)", "", match.group(2)).split(",")
                if name.strip()
            ]
            if match.group(1) == "Translator":
                novel.translators = names
            else:
                novel.editors = names
            p.decompose()
        novel.synopsis = self.cleaner.extract_contents(tag)

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        info = soup.select_one(".info")
        if not info:
            return
        for div in info.select("div"):
            header = div.select_one("h3")
            if not header:
                continue
            value = div.get_text(" ", strip=True).split(":", 1)[-1].strip()
            if "Alternative" in header.text:
                novel.alternative_titles = [
                    part.strip() for part in value.split(",") if part.strip()
                ]
            elif "Status" in header.text:
                novel.status = _STATUSES.get(value.lower(), "Unknown")
