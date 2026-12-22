"""beereads.space (Bee Reads Translations) - WordPress (Kadence), REST API.

Each novel is a WP category; chapters are its posts (``content.rendered``).
The novel page is ``/<slug>-toc/`` when it exists, else ``/<slug>/``: it
gives the cover (og:image), the author / status / tags grid when present,
and the synopsis: the block between the first two rule lines, only when it is
short (a blurb; longer blocks are story excerpts and are left empty).
Taxonomy categories (genre and status buckets) are excluded from the catalog.
"""

import logging
import re
from typing import Any, Dict, List

from lncrawl.core import Novel, NovelStatus, PageSoup
from lncrawl.templates.wpcategory import WpCategoryTemplate

_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "cancelled": NovelStatus.cancelled,
}
_RULE = re.compile(r"^[_\-—=\s]{5,}$")
_STOP = re.compile(
    r"^(Translator.s Note|Raw Source|Link to Original|Please support|Reading guide|Chapter\s*\d)",
    re.IGNORECASE,
)
_CHAPTER_TITLE = re.compile(r"(Chapter\s*\d+(?:\.\d+)?\b.*)$", re.IGNORECASE)
_SYNOPSIS_LABEL = re.compile(r"^Synopsis\s*\d*\s*:?$", re.IGNORECASE)
# A blurb is a few short paragraphs; anything longer is a chapter excerpt.
_MAX_SYNOPSIS_PARAS = 8
_MAX_SYNOPSIS_CHARS = 1200
logger = logging.getLogger(__name__)


class BeeReadsCrawler(WpCategoryTemplate):
    base_url = ["https://beereads.space/"]
    language = "en"
    has_mtl = False
    is_adult = False

    # Category slugs that are buckets, not novels (checked live; post counts in brackets):
    excluded_categories = WpCategoryTemplate.excluded_categories | {
        "esports",  # genre bucket, ESPORTS
        "abo",  # genre bucket, ABO (Alpha/Beta/Omega)
        "bl-yaoi",  # genre bucket, BL/YAOI [113]: shared listing, not one novel
        "bxg",  # genre bucket, BxG [18]
        "yuri",  # genre bucket, Yuri [3]
        "romance",  # genre bucket, ROMANCE [0]
        "reverse-harem",  # genre bucket, REVERSE HAREM [0]
        "transmigration",  # genre bucket, TRANSMIGRATION [0]
        "complete",  # status bucket, Complete [35]: groups finished novels
        "new-releases",  # status bucket, New Releases [5]
        "novel-library",  # site index, Novel Library [135]: groups all novels
        "website-forms",  # site page, Website Forms [2]: not a novel
        "uncategorized",  # WordPress default [2]
    }

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def read_novel(self, novel: Novel) -> None:
        super().read_novel(novel)
        for ch in novel.chapters:
            m = _CHAPTER_TITLE.search(ch.title or "")
            if m:
                num = re.search(r"\d+(?:\.\d+)?", m.group(1) or "")
                ch.title = f"Chapter {num.group(0)}" if num else m.group(1).strip()

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        novel.status = NovelStatus.unknown.value
        slug = str(novel.url).rstrip("/").split("/")[-1]
        page: PageSoup = PageSoup()
        errors: List[Any] = []
        for path in (f"{slug}-toc/", f"{slug}/"):
            try:
                # make_soup, not get_soup: get_soup would set last_soup and let core's
                # meta-description fallback read this page into the synopsis.
                page = self.scraper.make_soup(self.scraper.get(f"{self.home_url}{path}"))
                break
            except Exception as e:
                errors.append(f"{path}: {type(e).__name__}: {e}")
        if not page:
            logger.warning(
                "No ToC page for %s (%s): author/status/tags left empty.",
                slug,
                "; ".join(errors),
            )
            return

        og = page.find("meta", property="og:image")
        if og and og.get("content"):
            novel.cover_url = str(og.get("content") or "")

        entry = page.select_one(".entry-content")
        if not entry:
            return

        grid = entry.select_one(".novel-info-grid")
        if grid:
            for label in grid.select(".novel-label"):
                key = label.get_text(strip=True).lower()
                if key == "tags":
                    tags = [a.get_text(strip=True) for a in grid.select("a[href*='/tag/']")]
                    novel.tags = list(dict.fromkeys(t for t in tags if t))
                    continue
                value_tag = label.tag.find_next_sibling("span") if label.tag is not None else None
                text = value_tag.get_text(strip=True) if value_tag is not None else ""
                if key == "author" and text:
                    novel.author = text
                elif key == "status":
                    novel.status = _STATUS.get(text.lower(), NovelStatus.unknown).value

        if not novel.cover_url:
            img = entry.select_one("img[src*='uploads']")
            if img and img.get("src"):
                novel.cover_url = self.absolute_url(str(img["src"]))

        els = entry.find_all(recursive=False)
        rules = [i for i, el in enumerate(els) if _RULE.match(el.get_text(" ", strip=True))]
        if len(rules) < 2:
            return
        lines: List[Any] = []
        for el in els[rules[0] + 1 : rules[1]]:
            text = el.get_text(" ", strip=True)
            if el.name == "details" or _STOP.match(text):
                break
            if text and not _SYNOPSIS_LABEL.match(text):
                lines.append(text)
        if (
            lines
            and len(lines) <= _MAX_SYNOPSIS_PARAS
            and sum(map(len, lines)) <= _MAX_SYNOPSIS_CHARS
        ):
            novel.synopsis = "\n".join(lines)
