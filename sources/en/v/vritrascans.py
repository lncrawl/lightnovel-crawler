"""Vritra Scans (vritrascans.com) - WordPress (vritra-reader theme), REST API.

Each novel is a WP category (``/category/<slug>/``). That category page carries
the novel header: cover, status badge (Completed / Ongoing / Dropped), genre
chips and the synopsis. Chapter titles ("Chapter 231: Dream Breaker") are kept
as published. Bodies come from the REST API and carry no navigation or
Patreon blocks (those live in the theme, outside ``content.rendered``).
"""

import logging
import re
from typing import Any, Dict

from lncrawl.core import Novel, PageSoup
from lncrawl.core.models import NovelStatus
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)

_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
    "dropped": NovelStatus.unknown,
}


class VritraScansCrawler(WpCategoryTemplate):
    base_url = ["https://vritrascans.com/"]
    language = "en"
    has_mtl = False

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        page = self.scraper.get_soup(cat.get("link") or f"{self.home_url}category/{cat['slug']}/")
        header = page.select_one(".novel-header")
        if not header:
            logger.warning("No novel header on %s", cat.get("link"))
            return

        cover = header.select_one(".novel-header__cover img")
        if cover:
            novel.cover_url = self.image_url(cover)

        badge = header.select_one(".novel-meta .badge")
        if badge:
            novel.status = _STATUS.get(badge.text.strip().lower(), NovelStatus.unknown).value

        genres = [g.text.strip() for g in header.select(".genre-chip")]
        if genres:
            novel.tags = genres

        paras = [p.text.strip() for p in header.select(".novel-synopsis p")]
        paras = [p for p in paras if p]
        if paras:
            paras[0] = re.sub(r"^Synopsis:\s*", "", paras[0])
            novel.synopsis = "\n".join(paras)
