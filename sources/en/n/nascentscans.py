"""Nascent Scans (nascentscans.com) — WordPress MangaStream translation site."""

import logging
import re
from typing import Iterable, Optional

from lncrawl.core import Novel, PageSoup, Volume
from lncrawl.templates.mangastream import MangaStreamTLTemplate

logger = logging.getLogger(__name__)

_MARKER_CLASSES = {"tseplsfrst", "tseplslst"}
_LOCK_SELECTOR = ".coin-price-pill, img[alt=Locked], .fa-lock"
_SCHEDULE_RE = re.compile(r"^\d+\s+(free\s+)?unlocks?\s+every\b", re.IGNORECASE)
_SEPARATOR_RE = re.compile(r"^[*\-_=~\s]+$")
_TAGS_LINE_RE = re.compile(r"^content tags\s*:", re.IGNORECASE)
_NUM_RE = re.compile(r"\d+")


def _chapter_number(li: PageSoup) -> Optional[int]:
    for el in (li.select_one(".epl-num"), li.select_one(".epl-title")):
        match = _NUM_RE.search(el.get_text(" ", strip=True)) if el else None
        if match:
            return int(match.group())
    return None


class NascentScansCrawler(MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url = ["https://nascentscans.com/"]
    language = "en"

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(".entry-content")
        if tag:
            cut = False
            for child in list(tag.children):
                text = " ".join(child.get_text(" ", strip=True).split())
                if cut or _TAGS_LINE_RE.match(text):
                    cut = True
                    child.decompose()
                elif _SCHEDULE_RE.match(text) or _SEPARATOR_RE.match(text):
                    child.decompose()
        super().parse_summary(soup, novel)

    def select_chapter_tags(
        self, tag: PageSoup, novel: Novel, volume: Optional[Volume] = None
    ) -> Iterable[PageSoup]:
        rows = [li for li in tag.select(".eplister li") if li.select_one("a[href]")]
        markers = [li for li in rows if _MARKER_CLASSES & set(li.get("class", "").split())]
        body = [li for li in rows if not _MARKER_CLASSES & set(li.get("class", "").split())]
        if not body:
            return
        newest_first = True
        if markers:
            first_link = markers[0].select_one("a[href]")
            last_link = body[-1].select_one("a[href]")
            if first_link and last_link:
                newest_first = last_link.get("href") == first_link.get("href")
        ordered = list(reversed(body)) if newest_first else list(body)
        nums = [_chapter_number(li) for li in ordered]
        if nums and all(n is not None for n in nums):
            paired = [(n, li) for n, li in zip(nums, ordered) if n is not None]
            ordered = [li for _, li in sorted(paired, key=lambda p: p[0])]

        seen = set()
        locked = 0
        for li in ordered:
            link = li.select_one("a[href]")
            if not link:
                continue
            url = self.absolute_url(link.get("href"))
            if url in seen:
                continue
            seen.add(url)
            if li.select_one(_LOCK_SELECTOR):
                locked += 1
                continue
            yield link
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self.novel_url)
