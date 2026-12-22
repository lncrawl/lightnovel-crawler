# -*- coding: utf-8 -*-
import logging
from urllib.parse import urlencode

from lncrawl.core import Novel, NovelStatus, PageSoup, parse_status
from lncrawl.templates.novelfull import NovelFullTemplate

logger = logging.getLogger(__name__)


class ReadNovelFullCrawler(NovelFullTemplate):
    base_url = "https://readnovelfull.com/"
    can_search = True

    def build_search_url(self, query: str) -> str:
        return f"{self.scraper.origin}novel-list/search?{urlencode({'keyword': query})}"

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        for li in soup.select(".info li"):
            header = li.select_one("h3")
            if not header:
                continue
            label = header.text.strip().lower()
            value = li.get_text(" ", strip=True).split(":", 1)[-1].strip()
            if "alternative" in label:
                novel.alternative_titles = [
                    part.strip() for part in value.split(",") if part.strip()
                ]
            elif "status" in label:
                novel.status = parse_status(value.lower()) or NovelStatus.unknown.value
