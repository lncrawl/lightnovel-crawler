"""duskblossoms.com (Dusk Blossoms) — English translations, Madara with coins.

Novels are at ``/novel/<slug>/``; the chapter list comes from
``POST /novel/<slug>/ajax/chapters/`` (every row of the list, newest first).
Free rows carry ``free-chap``; coin-locked and early-access rows
(``to_be_free premium coin-N``, ``href="#"``) are skipped and counted in the
log, never fetched.

Metadata: Genre(s), Tag(s), Status and sometimes Type. ``R18`` / ``R19`` genres
and the 18+ badge set ``is_adult`` per novel and are not kept as tags. Covers
are lazy-loaded (``data-src``); a novel without a real cover shows an SVG data
URI, which becomes no cover.
"""

import logging
import re

from lncrawl.core import Chapter, Novel, PageSoup
from lncrawl.templates.madara import MadaraTLTemplate
from lncrawl.utils.source_tools import sub_text

logger = logging.getLogger(__name__)

# Rating labels shown as genres; they set is_adult instead of being tags.
_ADULT_LABEL = re.compile(r"^(r-?1[89]|r-?18\+?|18\+|adult|mature|smut)$", re.IGNORECASE)
# Type / rating chips that are not real tags.
_TYPE_LABEL = re.compile(
    r"^(web ?novels?|light novels?|novels?)(\s+(cn|kr|jp|en))?$", re.IGNORECASE
)
_PLACEHOLDER_RE = re.compile(r"^data:|dflazy|placeholder|no-?image|/default", re.IGNORECASE)
# Image shortcodes left in chapter text: [sc name="add_image" image_url="..."][/sc]
_SHORTCODE_RE = re.compile(r"\[sc\s+name=.*?\](?:\s*\[/sc\])?", re.DOTALL)
# Translator boilerplate pasted at the top of every synopsis.
_SUMMARY_BOILERPLATE = re.compile(
    r"<p>~ As long as neither the novel page.*?</p>|<p>~ I’m just not exactly The Flash.*?</p>|<p>\(ﾉ◕ヮ◕\)ﾉ\*:･ﾟ✧</p>",
    re.DOTALL,
)
# Ezoic ad slots and their injected scripts, plus the Madara promo badges.
_AD_CSS = [
    "[data-inserter]",
    "[id^='ezoic-pub-ad']",
    "[class*='ezoic']",
    "[class*='adsbygoogle']",
]


class DuskBlossomsCrawler(MadaraTLTemplate):
    base_url = ["https://duskblossoms.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_css.update(_AD_CSS)

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_summary(soup, novel)
        novel.synopsis = _SUMMARY_BOILERPLATE.sub("", novel.synopsis or "").strip()

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        super().parse_chapter_body(soup, chapter)
        chapter.body = sub_text(chapter.body or "", _SHORTCODE_RE, "")

    def parse_cover(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_cover(soup, novel)
        if novel.cover_url and _PLACEHOLDER_RE.search(novel.cover_url):
            novel.cover_url = ""

    @staticmethod
    def _type_value(soup: PageSoup) -> str:
        for item in soup.select(".post-content_item"):
            head = item.select_one(".summary-heading")
            body = item.select_one(".summary-content")
            if not head or not body:
                continue
            if head.get_text(" ", strip=True).rstrip(":").strip().lower() == "type":
                return body.get_text(" ", strip=True)
        return ""

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        terms = [*novel.genres, *novel.tags]
        if any(_ADULT_LABEL.match(t) for t in terms) or soup.select_one(
            ".manga-title-badges.adult"
        ):
            novel.is_adult = True

        def keep(term: str) -> bool:
            return not _ADULT_LABEL.match(term) and not _TYPE_LABEL.match(term)

        novel.genres = [t for t in novel.genres if keep(t)]
        novel.tags = [t for t in novel.tags if keep(t)]

        kind = self._type_value(soup)
        if kind:
            novel.edition = kind
