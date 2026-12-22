"""lynxtls.wordpress.com: Lynx TLS, a WordPress.com blog of human translations.

Route: WordPress.com public API (wordpress_com). Each novel is a category; its title is the
category name. DMCA takedown placeholders (the post's text replaced by the host's notice) are
skipped. A category whose posts are all takedown placeholders has no readable chapter and is
not listed.
"""

from __future__ import annotations

from html import unescape
import re
from typing import Any

from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)

# Blog buckets that are not novels.
_NON_NOVEL_RE = re.compile(r"^(?:announcement|uncategorized|no-category)$")
# Boilerplate a takedown placeholder carries in place of the chapter text.
_TAKEDOWN_RE = re.compile(r"disabled on \d+\w* \w+ \d{4} as a result of a DMCA takedown notice")


class LynxTLSCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://lynxtls.wordpress.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL_RE
    category_fallback = True
    locked_re = _TAKEDOWN_RE

    def initialize(self) -> None:
        super().initialize()
        self._all: list[dict[str, Any]] | None = None

    def _all_posts(self) -> list[Any]:
        if self._all is None:
            self._all = self._posts()
        return self._all

    def _categories(self) -> list[Any]:
        readable: set[Any] = set()
        for post in self._all_posts():
            if not self._is_locked(post):
                readable.update(c["slug"] for c in (post.get("categories") or {}).values())
        return [c for c in super()._categories() if c["slug"] in readable]

    def _page_for(self, cat: dict[str, Any], pages: dict[str, Any]) -> str:
        return f"{self.home_url}category/{cat['slug']}/"

    def novel_key(self, post: dict[str, Any]) -> str | None:
        for c in (post.get("categories") or {}).values():
            if not self.non_novel_re.match(c["slug"]):
                return unescape(c["name"]).strip()
        return None
