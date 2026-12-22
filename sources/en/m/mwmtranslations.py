"""mwmtranslations.wordpress.com: MWM Translations, a WordPress.com blog of human translations.

Route: WordPress.com public API (wordpress_com). Each novel is a category; its title is the
category name. Teaser, commentary and meta categories are not novels. Posts that only point
to another site (a manga reader, a few words and a link) and manga posts are skipped. A
category with no readable post is not listed.
"""

from __future__ import annotations

from html import unescape
import re
from typing import Any
from urllib.parse import urlparse

from lncrawl.core.models import Chapter
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)
from lncrawl.utils.source_tools import drop_matching

# Category slugs that are not novels: teasers, live commentary and let's-play posts, meta, the
# "original" bucket, and uncategorized posts (matched on whole words of the slug).
_NON_NOVEL_RE = re.compile(
    r".*(?:^|-)(?:teaser|meta|uncategorized|commentary|lets-play|original)(?:-|$)"
)
# A title that marks a manga post.
_MANGA_RE = re.compile(r"\((?:manga|manhwa)\)", re.IGNORECASE)
# A post with an off-site link and fewer words than this (outside the links) is a pointer.
_POINTER_WORDS = 100
# A navigation paragraph: arrows and nav words only, e.g. "<- Prev Next ->".
_NAV_RE = re.compile(
    r"^(?:[\s<>\-–—←→«»|•·]|prev(?:ious)?|next|back|index|toc|home)+$", re.IGNORECASE
)
# A credit-only line, e.g. "Edited by: ApoPie" (translator notes are kept).
_CREDIT_RE = re.compile(r"^edited by\b", re.IGNORECASE)
_CREDIT_MAX = 120


class MWMTranslationsCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://mwmtranslations.wordpress.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL_RE
    category_fallback = True
    version = 2

    def initialize(self) -> None:
        super().initialize()
        self._all: list[dict[str, Any]] | None = None

    def _all_posts(self) -> list[Any]:
        if self._all is None:
            self._all = self._posts()
        return self._all

    def _is_locked(self, post: dict[str, Any]) -> bool:
        if super()._is_locked(post) or _MANGA_RE.search(unescape(post.get("title") or "")):
            return True
        soup = self.make_soup(post.get("content") or "")
        offsite = any(
            urlparse(str(a.get("href") or "")).netloc
            and not urlparse(str(a.get("href") or "")).netloc.lower().endswith("wordpress.com")
            for a in soup.select("a[href]")
        )
        for a in soup.select("a"):
            a.decompose()
        return offsite and len(soup.get_text(" ", strip=True).split()) < _POINTER_WORDS

    def _download_chapter_body(self, chapter: Chapter) -> str:
        """The chapter body without its navigation paragraphs and credit-only lines."""
        return self._clean(super()._download_chapter_body(chapter))

    def _clean(self, body: str) -> str:
        soup = self.make_soup(body)
        body = "".join(
            str(p) for p in soup.find_all("p") if not _NAV_RE.match(p.get_text(" ", strip=True))
        )
        return drop_matching(body, _CREDIT_RE, max_length=_CREDIT_MAX)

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
