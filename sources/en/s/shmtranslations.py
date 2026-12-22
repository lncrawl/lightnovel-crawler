"""SHMTranslations (shmtranslations.com) - WordPress (twentytwentythree), REST API.

Each novel is a WP category (``/category/<slug>/``) holding the chapter posts.
The novel page lives at ``/<status>/<slug>/`` with status ``ongoing``,
``completed`` or ``dropped``; it carries alternative titles, synopsis, author,
illustrator, tags and the raw source link. Category slugs do not always match
the novel page slug, so the page is accepted only when its h1 contains the
category name. Chapter bodies end with "Previous | ToC | Next" lines, removed
here. Chapter titles are kept as published.
"""

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from lncrawl.core import Novel, PageSoup
from lncrawl.core.models import NovelStatus
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_STATUS_DIRS = (
    ("ongoing", NovelStatus.ongoing),
    ("completed", NovelStatus.completed),
    ("dropped", NovelStatus.unknown),
)
_FIELD_RE = re.compile(
    r"^(Alternative Titles|Synopsis|Raw|Author|Illustrator|Tags|More Info|"
    r"Anime Trailer|Vol\s*\d+\s*Trailer|Equivalent Chapters|Just a reminder|Please)\b\s*:?\s*(.*)$",
    re.IGNORECASE,
)
_NAV_TEXT = r"^\s*(Previous|Next|ToC|\|)(\s*\|?\s*(Previous|Next|ToC))*\s*\|?\s*$"


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


class ShmTranslationsCrawler(WpCategoryTemplate):
    base_url = ["https://www.shmtranslations.com/"]
    language = "en"
    has_mtl = False

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_text_regex.add(_NAV_TEXT)

    # -- novel page ---------------------------------------------------- #

    def _find_novel_page(self, cat: Dict[str, Any]) -> Optional[Tuple[str, NovelStatus, PageSoup]]:
        want = _norm(cat.get("name", ""))
        if not want:
            return None
        for folder, status in _STATUS_DIRS:
            url = f"{self.home_url}{folder}/{cat['slug']}/"
            try:
                soup = self.scraper.get_soup(url)
            except Exception as e:  # 404 for the other status folders
                logger.debug("No novel page at %s: %s", url, e)
                continue
            h1 = soup.select_one("h1")
            if h1 and want in _norm(h1.text):
                return url, status, soup
        return None

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        found = self._find_novel_page(cat)
        if found is None:
            logger.info("No novel page for category %s", cat.get("slug"))
            return
        _url, status, page = found
        novel.status = status.value

        og = page.select_one("meta[property='og:image']")
        if og and og.get("content"):
            novel.cover_url = str(og.get("content") or "")

        main = page.select_one("main") or page.body
        raw = main.find("a", href=re.compile(r"ncode\.syosetu\.com"))
        novel.original_publisher = "Syosetu" if raw else ""
        lines = [x.strip() for x in main.get_text("\n").split("\n") if x.strip()]

        # Collect "Label: value" blocks; a line starting with a known label
        # opens a block, any other field-like line closes it.
        fields: Dict[str, List[str]] = {}
        current = None
        for line in lines:
            m = _FIELD_RE.match(line)
            if m:
                key = m.group(1).lower().split()[0]
                current = key if key in ("alternative", "synopsis", "author", "tags") else None
                if current and m.group(2):
                    fields.setdefault(current, []).append(m.group(2))
                continue
            if current:
                fields.setdefault(current, []).append(line)

        alt = " ".join(fields.get("alternative", []))
        if alt:
            novel.alternative_titles = [t.strip() for t in alt.split(",") if t.strip()]
        author = " ".join(fields.get("author", [])).strip()
        if author:
            novel.author = author
        tags = " ".join(fields.get("tags", []))
        if tags:
            novel.tags = [t.strip() for t in tags.split(",") if t.strip()]
        synopsis = "\n".join(fields.get("synopsis", []))
        if synopsis:
            novel.synopsis = synopsis
