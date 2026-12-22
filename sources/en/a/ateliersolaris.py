"""ateliersolaris.com (Atelier Solaris) — Madara translation-group site."""

import logging
import re
from typing import Dict, Iterable, List, Tuple
from urllib.parse import urlencode

from lncrawl.core import Novel, PageSoup
from lncrawl.templates.madara import MadaraTLTemplate

logger = logging.getLogger(__name__)

_VOL_NUMBER_RE = re.compile(r"(\d+(?:\.\d+)?)")


class AtelierSolarisCrawler(MadaraTLTemplate):
    base_url = ["https://ateliersolaris.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update(['img[src*="kofi"]', 'a[href*="ko-fi.com"]'])

    def parse_madara_chapters(self, soup: PageSoup, novel: Novel) -> None:
        lst = self.fetch_chapter_list_soup(soup)
        rows = lst.select("li.wp-manga-chapter")
        marks_free = any("free-chap" in li.get("class") for li in rows)
        grouped: Dict[str, List[PageSoup]] = {}
        seen = set()
        locked = 0
        for li in rows:
            a = li.select_one("a[href]")
            if not a:
                continue
            if self.is_locked_row(li, marks_free):
                locked += 1
                continue
            url = self.absolute_url(a.get("href"))
            if url in seen:
                continue
            seen.add(url)
            parent = li.closest("li.parent")
            vol = ""
            if parent:
                head = parent.find("a", recursive=False)
                vol = head.get_text(" ", strip=True) if head else ""
            grouped.setdefault(vol, []).append(a)

        def volume_order(pair: Tuple[int, str]) -> Tuple[int, float, int]:
            index, vol = pair
            match = _VOL_NUMBER_RE.search(vol)
            if match:
                return (0, float(match.group(1)), index)
            return (1, 0.0, index)

        pairs = list(enumerate(grouped))
        ordered_volumes = [vol for _, vol in sorted(pairs, key=volume_order)]
        for vol_id, vol in enumerate(ordered_volumes, start=1):
            anchors = grouped[vol]
            entries = [(vol, a) for a in anchors]
            if self.list_is_newest_first(entries):
                anchors.reverse()
            novel.add_volume(id=vol_id, title=vol)
            for a in anchors:
                url = self.absolute_url(a.get("href"))
                for span in a.select("span, i"):
                    span.extract()
                novel.add_chapter(
                    id=len(novel.chapters) + 1,
                    title=a.get_text(" ", strip=True),
                    url=url,
                    volume=vol_id,
                )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)

    def select_search_item_list(self, query: str) -> Iterable[PageSoup]:
        params = {"s": query, "post_type": "wp-manga"}
        soup = self.scraper.get_soup(f"{self.scraper.origin}?{urlencode(params)}")
        for tag in soup.select(".search-wrap .page-item-detail"):
            a = tag.select_one(".post-title h3 a, .post-title a")
            if a and a.get("href") and "/novel/" in a.get("href"):
                yield tag
