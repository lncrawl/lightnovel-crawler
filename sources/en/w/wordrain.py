"""wordrain69.com (Wordrain) — English translations of Chinese web novels.

Madara theme (``wp-manga``) with a translation-group layer
(``MadaraTLTemplate``), despite the ``/manga/`` path: chapters are prose text,
not images. Novels are at ``/manga/<slug>/``, chapters at
``/manga/<slug>/chapter-N/``. The chapter list comes from
``POST /manga/<slug>/ajax/chapters/``. Search is the stock Madara search
(``?s=&post_type=wp-manga``).

The site sells coins for premium chapters, so rows whose coin span is not free
are skipped and counted in the log. The page labels its credits Translator(s)
(Miao) and Editor(s) (Wordrain); there is no Author field, so author stays
empty. The closing Ko-fi/Discord begging lines are stripped from bodies.
"""

import logging
import re

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.exceptions import LNException
from lncrawl.templates.madara import MadaraTLTemplate

logger = logging.getLogger(__name__)

_BEGGING_RE = re.compile(
    r"reading this on wordrain|buy [^\n]{0,40}coffee|1 ko-fi|ko-fi =|"
    r"discord\.gg|join our discord",
    re.IGNORECASE,
)
# The template merges Genre(s) with the .genres-content list, which also
# carries the Status word, so it leaks into genres on every novel.
_STATUS_WORDS = {
    "completed",
    "complete",
    "ongoing",
    "on going",
    "hiatus",
    "on hold",
    "dropped",
    "canceled",
    "cancelled",
    "end",
    "updating",
}


class WordRain(MadaraTLTemplate):
    base_url = ["https://wordrain69.com/"]
    language = "en"

    def parse_editors(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_editors(soup, novel)
        editors = self._field_values(self._content_items(soup), "editor")
        if editors:
            novel.editors = editors

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        novel.genres = [t for t in novel.genres if t.casefold() not in _STATUS_WORDS]
        novel.tags = [t for t in novel.tags if t.casefold() not in _STATUS_WORDS]

    def is_locked_row(self, li: PageSoup, marks_free: bool) -> bool:
        coin = li.select_one(".coin")
        if coin and "free" not in coin.get("class", "").split():
            return True
        return super().is_locked_row(li, marks_free)

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if not soup:
            raise LNException(f"No chapter body at {chapter.url}")
        for p in soup.find_all("p"):
            if _BEGGING_RE.search(p.get_text(" ", strip=True)):
                p.decompose()
        text = soup.get_text(" ", strip=True)
        if self.locked_body_re.search(text[:500]) and len(text) < 1500:
            raise LNException(f"Locked chapter: {chapter.url}")
        super().parse_chapter_body(soup, chapter)
        if not (chapter.body or "").strip():
            raise LNException(f"Empty chapter body: {chapter.url}")
