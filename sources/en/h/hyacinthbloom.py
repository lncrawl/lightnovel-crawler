"""hyacinthbloom.com (Hyacinth in Bloom) — English translations of Korean web novels, many 18+.

WordPress site on the MangaStream theme (``MangaStreamTLTemplate``): novels
at ``/series/<slug>/``, the chapter list in ``.eplister`` (newest first),
metadata in the ``.serl`` info rows and the ``.sertostat`` badge, the synopsis
in ``.sertoinfo``'s ``.entry-content`` and chapter bodies in
``.epcontent.entry-content``.

Paywall is per novel and time-released ("Free chapters released every
Thursday"): locked rows carry an ``<img alt="Locked">`` in ``.epl-title``
and are skipped and counted by the shared base. Some novels (Poisonous Peasant
'Concubine') prefix titles with an abbreviation ("PPC Chapter 0 — …") and
suffix them with ``| <novel title>`` or ``| Hyacinth In Bloom``, both dropped
here. A user-profile author box (``.uwp_widget_author_box``) at the end of some
chapter bodies is removed, as is a Ko-fi solicitation paragraph / button image
where present and the "Translator: …" credit line closing PPC-style bodies (it
repeats on every chapter). Chapter bodies may open with a bare date line,
dropped when it is the first paragraph.
"""

import logging
import re

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.templates.mangastream import MangaStreamTLTemplate

logger = logging.getLogger(__name__)

#: leading site abbreviation before the chapter word ("PPC Chapter 0 …")
_ABBREV_RE = re.compile(r"^[A-Z][A-Z0-9]{1,9}\s+(?=Chapter\b)")
#: trailing "| <suffix>" of PPC-style titles
_SUFFIX_RE = re.compile(r"\s*\|\s*([^|]+)$")
#: a paragraph whose whole text is a date ("Jan 19, 2026")
_DATE_ONLY_RE = re.compile(
    r"^(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?"
    r"\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4}$",
    re.IGNORECASE,
)
_SITE_NAME = "Hyacinth In Bloom"
#: a "Translator: <name>" credit paragraph closing a chapter body
_TRANSLATOR_RE = re.compile(r"^translator\s*:", re.IGNORECASE)
#: a paid chapter answers with a short "Premium Content" notice instead of text
_PAYWALL = re.compile(r"premium content", re.IGNORECASE)


class HyacinthBloomCrawler(MangaStreamTLTemplate):
    has_mtl = False
    has_manga = False
    base_url = ["https://hyacinthbloom.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        # Author-profile box appended to the end of chapter bodies, and
        # the Ko-fi button image of the solicitation tail.
        self.cleaner.bad_css.update([".uwp_widget_author_box", 'img[src*="ko-fi"]'])

    def parse_genres(self, soup: PageSoup, novel: Novel) -> None:
        novel.genres = [
            a.get_text(" ", strip=True)
            for a in soup.select(".sertogenre a[href*='/genre/']")
            if a.get_text(" ", strip=True)
        ]

    def parse_tags(self, soup: PageSoup, novel: Novel) -> None:
        novel.tags = [
            a.get_text(" ", strip=True)
            for a in soup.select(".sertags a[href*='/tag/']")
            if a.get_text(" ", strip=True)
        ]

    def parse_chapter_item(self, soup: PageSoup, chapter_id: int) -> Chapter:
        chapter = super().parse_chapter_item(soup, chapter_id)
        title = _ABBREV_RE.sub("", chapter.title or "").strip()
        name = (self._novel_title or "").strip()
        suffixes = {s.lower() for s in (name, _SITE_NAME) if s}
        match = _SUFFIX_RE.search(title)
        if match and match.group(1).strip().lower() in suffixes:
            title = title[: match.start()].strip()
        chapter.title = title
        return chapter

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        # A Ko-fi solicitation paragraph (text match) is not story content,
        # nor is the "Translator: …" credit line after it, repeated on
        # every PPC-style body.
        for p in soup.find_all("p"):
            text = p.get_text(" ", strip=True)
            if "ko-fi" in text.lower() or _TRANSLATOR_RE.match(text):
                p.decompose()
        # A bare date as the very first paragraph is a posting stamp.
        first = soup.find("p")
        if first and _DATE_ONLY_RE.match(first.get_text(" ", strip=True)):
            first.decompose()
        super().parse_chapter_body(soup, chapter)
        # A "Premium Content" notice is a paywall stub, not a chapter body.
        if _PAYWALL.search(chapter.body or ""):
            chapter.body = ""
