"""Doby Novels (dobynovels.com) — WordPress MangaStream translation site."""

import logging
import re
from typing import Iterable, List, Optional

from lncrawl.core import Chapter, Novel, PageSoup, Volume
from lncrawl.templates.mangastream import MangaStreamTLTemplate

logger = logging.getLogger(__name__)

_MARKER_CLASSES = {"tseplsfrst", "tseplslst"}
_LOCK_SELECTOR = ".coin-price-pill, img[alt=Locked], .fa-lock"
_NUM_RE = re.compile(r"\d+")
_BARE_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")
_SYNOPSIS_STOP_RE = re.compile(
    r"^(reading guide|content tags|one-line summary|theme)\s*:", re.IGNORECASE
)
_CONTENT_TAGS_RE = re.compile(r"^content tags\s*:\s*", re.IGNORECASE)
_BODY_JUNK_CSS = [".code-block", ".kln", ".bottomnav", ".naveps", ".navimedia"]


def _chapter_number(li: PageSoup) -> Optional[int]:
    for el in (li.select_one(".epl-num"), li.select_one(".epl-title")):
        match = _NUM_RE.search(el.get_text(" ", strip=True)) if el else None
        if match:
            return int(match.group())
    return None


class DobyNovelsCrawler(MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url = ["https://dobynovels.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update(_BODY_JUNK_CSS)

    def parse_chapter_item(self, soup: PageSoup, chapter_id: int) -> Chapter:
        chapter = super().parse_chapter_item(soup, chapter_id)
        title = (chapter.title or "").strip()
        if _BARE_NUMBER_RE.fullmatch(title):
            chapter.title = f"Chapter {title}"
        return chapter

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        tag = soup.select_one(".entry-content")
        if not tag:
            novel.synopsis = ""
            return
        cut = False
        for el in list(tag.find_all(recursive=False)):
            if not cut and _SYNOPSIS_STOP_RE.match(el.get_text(" ", strip=True)):
                cut = True
            if cut:
                el.decompose()
        novel.synopsis = self.cleaner.extract_contents(tag)

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_tags(soup, novel)
        tags = list(novel.tags)
        tags.extend(self._content_tags(soup))
        novel.tags = list(dict.fromkeys(tags))

    @staticmethod
    def _content_tags(soup: PageSoup) -> List[str]:
        tag = soup.select_one(".entry-content")
        if not tag:
            return []
        out: List[str] = []
        for el in tag.find_all(recursive=False):
            text = el.get_text(" ", strip=True)
            if _CONTENT_TAGS_RE.match(text):
                for part in _CONTENT_TAGS_RE.sub("", text).split("|"):
                    part = part.strip(" .;")
                    if part:
                        out.append(part)
                return out
        return out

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
