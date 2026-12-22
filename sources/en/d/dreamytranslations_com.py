# -*- coding: utf-8 -*-
from html import unescape
import logging
import re
from typing import Any, Dict

from lncrawl.core import Novel, PageSoup
from lncrawl.core.models import NovelStatus
from lncrawl.templates.wpcategory import WpCategoryTemplate

logger = logging.getLogger(__name__)


# "Author︰" uses the fullwidth colon U+FE30; accept ":" and "︰" and "：".
_META_RE = re.compile(
    r"^(Reading Guide|Main Characters|One-Line Summary|Motto|Tags|Raw Title|Author)\s*[:︰：]",
    re.IGNORECASE,
)
_FIELD_RE = re.compile(r"^(Raw Title|Author|Tags)\s*[:︰：]\s*(.*)$", re.IGNORECASE)


class DreamyTranslationsComCrawler(WpCategoryTemplate):
    base_url = ["https://dreamytranslations.com/"]
    language = "en"
    has_mtl = False

    category_search = True
    skip_locked_posts = True
    body_from_rest = True

    def parse_novel_extras(self, cat: Dict[str, Any], soup: PageSoup, novel: Novel) -> None:
        novel.status = NovelStatus.unknown.value  # the site shows no status
        desc = cat.get("description") or ""
        if not desc:
            return
        page = self.scraper.make_soup(desc)
        lines = [x.strip() for x in page.get_text("\n").split("\n") if x.strip()]

        blurb = []
        for i, line in enumerate(lines):
            if i == 0 and line.strip().lower() == unescape(cat.get("name", "")).strip().lower():
                continue  # the title line
            if _META_RE.match(line):
                break
            if re.fullmatch(r"-{3,}", line) or re.fullmatch(r"\[.*\]", line):
                continue  # separators and the bracketed tag line
            blurb.append(line)
        if blurb:
            novel.synopsis = "\n".join(blurb)

        for line in lines:
            m = _FIELD_RE.match(line)
            if not m:
                continue
            key, value = m.group(1).lower(), m.group(2).strip()
            if not value:
                continue
            if key == "author":
                novel.author = value
            elif key == "tags":
                novel.tags = [t.strip() for t in value.split(",") if t.strip()]
            elif key == "raw title":
                novel.alternative_titles = [value]

        img = page.select_one("img[src*='wp-content/uploads']")
        if img:
            novel.cover_url = self.image_url(img)
