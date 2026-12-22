"""tuziyiyis.blogspot.com: English translations of Chinese/Korean romance novels, Blogger.

One Blogger label per novel (31 labels, 161 posts, all with chapter posts). The
titles come from the novel's static page (``/p/<slug>.html``) when there is one,
else from the label's post titles. Chapter posts are full text, human-translated
(translator credits and chapter notes on the pages; no machine-translation
markers). Non-novel labels, if any appear, are dropped by the base template's
label filter.

The novel page carries the cover (first image) and a "Description" blurb.
Aggregator footer paragraphs (uploader sponsor links, Discord plug, Prev/TOC/Next
navigation, dash dividers) are site-level boilerplate and are dropped from
every body.
"""

from __future__ import annotations

import logging
import re

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)
_SYNOPSIS_MAX_LEN = 2000
# Site-level footer paragraphs (matched on each paragraph's text).
_FOOTER_RE = re.compile(
    r"sponsor this uploader"
    r"|ko-fi\.com/|paypal\.me/"
    r"|discord\.gg/|join(?:ing)?\s+(?:us\s+in\s+|our\s+)?discord"
    r"|novelupdates\.com/user/"
    r"|\[\s*prev(?:ious)?\b|\[\s*next\s*\]|\bTOC\s*\|"
    r"|^[\s\-–—=*_~]*$",
    re.IGNORECASE,
)


class TuziyiyisCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://tuziyiyis.blogspot.com/"]
    language = "en"

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        """Cover and synopsis from the novel page (``Description`` block)."""
        novel.status = NovelStatus.unknown.value  # the site states no status
        slug = self.novel_page_slug(label)
        if not slug:
            logger.warning("No novel page for label %s; cover and synopsis unavailable", label)
            return
        soup = self.raw_soup(f"{self.home_url}p/{slug}")
        body = soup.select_one("div.post-body")
        if body is None:
            return
        img = body.select_one("img")
        if img:
            novel.cover_url = self.image_url(img)
        lines = [x.strip() for x in body.get_text("\n", strip=True).split("\n")]
        if "Description" in lines:
            lines = lines[lines.index("Description") + 1 :]
        keep = [ln for ln in lines if ln and not _FOOTER_RE.search(ln)]
        novel.synopsis = "\n".join(keep)[:_SYNOPSIS_MAX_LEN].strip() or ""

    def download_chapter(self, chapter: Chapter) -> None:
        """The template's body without the footer paragraphs."""
        super().download_chapter(chapter)
        soup = self.raw_make_soup(chapter.body or "")
        for p in list(soup.find_all("p")):
            if _FOOTER_RE.search(p.get_text(" ", strip=True)):
                p.decompose()
        chapter.body = "".join(str(x) for x in (soup.body or soup).contents)
