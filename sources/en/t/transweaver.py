"""Translation Weaver (transweaver.com) — WordPress MangaStream translation site."""

import re

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.templates.mangastream import MangaStreamTLTemplate

_KEYWORD_RE = re.compile(r"\b(chapter|side|epilogue)\b.*$", re.IGNORECASE | re.DOTALL)
_TRAILING_NUM_RE = re.compile(r"(\d+)\s*$")
_SIDE_RE = re.compile(r"^side(?:\s+story|\s+stories|\s+chapter)?\b\s*[-–—:]?\s*\d", re.IGNORECASE)


class TransweaverCrawler(MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url = ["https://transweaver.com/"]
    language = "en"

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

    def parse_chapter_item(self, soup: PageSoup, chapter_id: int) -> Chapter:
        chapter = super().parse_chapter_item(soup, chapter_id)
        title = (chapter.title or "").replace("🔒", "").strip()
        match = _KEYWORD_RE.search(title)
        if match and match.start() > 0:
            title = match.group(0)
        elif not match:
            trailing = _TRAILING_NUM_RE.search(title)
            if trailing and (title == trailing.group(1) or len(title) > len(trailing.group(1)) + 1):
                title = f"Chapter {trailing.group(1)}"
        if title:
            title = title[:1].upper() + title[1:]
        chapter.title = title
        if _SIDE_RE.match(title):
            chapter.update(kind="side")
        return chapter
