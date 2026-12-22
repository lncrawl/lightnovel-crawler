"""novelvibes.com (NovelVibes Translations) — WordPress MangaStream site."""

import logging
import re
from typing import Iterable, Optional

from lncrawl.core import Chapter, Novel, PageSoup, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.mangastream import MangaStreamTLTemplate

logger = logging.getLogger(__name__)

_ABBREV_PREFIX_RE = re.compile(r"^[^|]{1,40}\|\s*(?=Chapter\b)", re.IGNORECASE)
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
_NUM_LABEL_RE = re.compile(r"[^\w\s.\-]")
_TTS_CSS = (
    ".techlook-tts-container",
    ".techlook-tts-overlay",
    ".techlook-tts-settings-panel",
)
_PREMIUM_MARKER = "\U0001f4ab"
_PREMIUM_STUB_RE = re.compile(r"Login to buy access to this content", re.IGNORECASE)


class NovelVibesCrawler(MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url = ["https://novelvibes.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update(_TTS_CSS)

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_genres(soup, novel)
        genres = [
            a.get_text(" ", strip=True)
            for a in soup.select(".sertogenre a[href*='/genre/']")
            if a.get_text(" ", strip=True)
        ]
        if genres:
            novel.genres = genres

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_tags(soup, novel)
        tags = [
            a.get_text(" ", strip=True)
            for a in soup.select(".sertags a[href*='/tag/']")
            if a.get_text(" ", strip=True)
        ]
        if tags:
            novel.tags = tags

    def select_chapter_tags(
        self, tag: PageSoup, novel: Novel, volume: Optional[Volume] = None
    ) -> Iterable[PageSoup]:
        premium = 0
        for link in super().select_chapter_tags(tag, novel, volume):
            row = link.closest("li") or link
            num = row.select_one(".epl-num")
            title = row.select_one(".epl-title")
            if (num and _PREMIUM_MARKER in num.get_text(" ", strip=True)) or (
                title and _PREMIUM_MARKER in title.get_text(" ", strip=True)
            ):
                premium += 1
                continue
            yield link
        if premium:
            logger.info("Skipped %d premium chapter(s) of %s", premium, self.novel_url)

    def parse_chapter_item(self, soup: PageSoup, chapter_id: int) -> Chapter:
        chapter = super().parse_chapter_item(soup, chapter_id)
        if chapter.title:
            chapter.title = _ABBREV_PREFIX_RE.sub("", chapter.title).strip()
        if chapter.title and not _NUM_RE.search(chapter.title):
            num_tag = soup.select_one(".epl-num")
            if num_tag:
                label = num_tag.get_text(" ", strip=True)
                if _NUM_RE.search(label):
                    chapter.title = " ".join(_NUM_LABEL_RE.sub("", label).split())
        return chapter

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        text = soup.get_text(" ", strip=True)
        if _PREMIUM_STUB_RE.search(text[:500]) and len(soup.get_text(strip=True)) < 1500:
            raise LNException("Premium chapter: login to buy access")
        super().parse_chapter_body(soup, chapter)
