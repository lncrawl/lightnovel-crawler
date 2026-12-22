"""hiohbye.wordpress.com: personal fan-translation blog on WordPress.com.

Route: WordPress.com public API (wordpress_com). Each novel is a category with at least
``_MIN_POSTS`` posts. "Short Stories" (a collection) and WordPress's buckets are not
novels. Browse lists those categories; a novel is read at its ``category/<slug>/`` URL.
The categories carry no description, so there is no synopsis to extract.
"""

from __future__ import annotations

from html import unescape
import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

from lncrawl.core.models import Chapter
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)
from lncrawl.utils.source_tools import drop_matching

_NON_NOVEL = re.compile(r"^(?:uncategorized|no-category|short-stories)$")
_MIN_POSTS = 5


class HioHbyeCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://hiohbye.wordpress.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL

    def _download_chapter_body(self, chapter: Chapter) -> str:
        # The navigation line closing each chapter body.
        return drop_matching(
            super()._download_chapter_body(chapter),
            r"^\s*Previous Chapter \| Table of Contents \| Next Chapter\s*$",
        )

    def _categories(self) -> list[Any]:
        return [c for c in super()._categories() if c.get("post_count", 0) >= _MIN_POSTS]

    def _page_for(self, cat: dict[str, Any], pages: Any) -> str:
        """Every novel category is listed at its category URL, which is what chapters are read by."""
        return f"{self.home_url}category/{cat['slug']}/"

    def novel_key(self, post: dict[str, Any]) -> str | None:
        for c in (post.get("categories") or {}).values():
            if not self.non_novel_re.match(c.get("slug", "")):
                return unescape(c["name"]).strip()
        return None

    def _novel_term(self) -> str | None:
        """The API's category filter misses some category names, so a novel is searched by its slug words;
        read_novel keeps only the posts whose category name matches."""
        segs = [s for s in urlparse(self.novel_url).path.split("/") if s]
        if len(segs) >= 2 and segs[0] == "category":
            return f"search={quote(unquote(segs[-1]).replace('-', ' '), safe='')}"
        return None
