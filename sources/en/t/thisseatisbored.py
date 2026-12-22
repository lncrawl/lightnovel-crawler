"""This Seat is Bored (thisseatisbored.com) - WordPress, REST API.

Each novel is a WP category; chapters are its posts (``content.rendered``,
oldest first). Chapter titles carry the novel name as a prefix
("<Title> - Chapter N"), stripped here. The novel page is the WP page at
``/<category-slug>/``: it gives the original title, author, status,
synopsis (the block between the Synopsis and Table of Content headings)
and the cover image shown at its top. Bodies end with a "TOC Next" nav
line, removed; translator notes are kept.
"""

import logging
import re
from typing import Any, Dict, List

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.core.models import NovelStatus
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_PREFIX_RE = re.compile(r"^.*?[–—]\s*(?=(?:Chapter|Extra|Prologue|Epilogue)\b)", re.IGNORECASE)
_LABEL_RE = re.compile(r"^(Title|Author|Status)\s*:\s*(.+)$", re.IGNORECASE)
_TOC_HEAD_RE = re.compile(r"^Table of Contents?\s*:?$", re.IGNORECASE)
_NAV_RE = re.compile(r"^(TOC|Table of Contents)(\s+Next)?$|^Previous\s*\|", re.IGNORECASE)
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "in progress": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "complete": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "cancelled": NovelStatus.cancelled,
    "canceled": NovelStatus.cancelled,
    "dropped": NovelStatus.cancelled,
}


def _clean(text: str) -> str:
    return " ".join(text.replace("\xa0", " ").split())


class ThisSeatIsBoredCrawler(WpCategoryTemplate):
    base_url = ["https://thisseatisbored.com/"]
    language = "en"

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        for ch in novel.chapters:
            ch.title = _PREFIX_RE.sub("", ch.title or "", count=1).strip()

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        slug = str(cat.get("slug") or novel.url.rstrip("/").split("/")[-1])
        try:
            page = self.scraper.get_soup(f"{self.home_url}{slug}/")
        except Exception as e:
            logger.info("Novel page for %s unavailable: %s", slug, e)
            return
        entry = page.select_one(".entry-content")
        if not entry:
            return
        # A redirect to the category archive also has an entry-content;
        # only a page carrying the Title/Author/Status block is the novel page.
        head = entry.get_text(" ", strip=True)[:4000]
        if not re.search(r"\b(Title|Author|Status)\s*:", head.replace("\xa0", " ")):
            return
        img = entry.select_one("img")
        if img and self.image_url(img):
            novel.cover_url = self.image_url(img)

        synopsis: List[str] = []
        in_synopsis = False
        for el in entry.find_all(recursive=False):
            text = _clean(el.get_text(" ", strip=True))
            if not text:
                continue
            if _TOC_HEAD_RE.match(text):
                break
            if text.lower() == "synopsis":
                in_synopsis = True
                continue
            if in_synopsis:
                synopsis.append(text)
                continue
            m = _LABEL_RE.match(text)
            if not m:
                continue
            label, value = m.group(1).lower(), m.group(2).strip()
            if label == "title" and value != novel.title:
                novel.alternative_titles = [value]
            elif label == "author" and value:
                novel.author = value
            elif label == "status":
                novel.status = _STATUS.get(value.lower(), NovelStatus.unknown).value
        if synopsis:
            novel.synopsis = "\n".join(synopsis)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        for p in soup.find_all("p"):
            if _NAV_RE.match(p.get_text(" ", strip=True)):
                p.decompose()
        chapter.body = self.cleaner.extract_contents(soup)
