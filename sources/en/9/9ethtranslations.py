"""9ethtranslations.wordpress.com: WordPress.com blog of an English fan-translation group.

Route: WordPress.com public API (wordpress_com). Each novel is a category: browse
lists the categories with posts, minus _NON_NOVEL and minus any category whose
posts all sit in a larger novel's category (a sub-arc listed twice). A post
filed under several novel categories belongs to each; the novel being read
decides which one it is. Bodies: the source's RAW link, the
TL/ED note link and the nav line are dropped; the Ko-fi / Patreon appeal at
the end is cut.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote, urlparse

from lncrawl.core.models import Chapter, Novel
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate

_SITE = "9ethtranslations.wordpress.com"
# Categories that are not novels.
_NON_NOVEL = re.compile(
    r"^(announcements?|uncategorized|not a chapter|one[- ]shot)$", re.IGNORECASE
)
# Chapter body is cut at the first of these (the appeal and the links that follow it).
_BODY_END = re.compile(r"ko-fi\.com|patreon\.com", re.IGNORECASE)
# Paragraphs dropped from a body: the raw-source link, the TL/ED note link, the nav line.
_DROP = re.compile(
    r"^(RAW|rawr)\s*:\s*https?://|^https?://\S+$|^TL and ED note version\b|^(←\s*)?Previous C\s*hapter\b",
    re.IGNORECASE,
)


def _cut(html: str) -> str:
    m = _BODY_END.search(html or "")
    return html[: m.start()] if m else (html or "")


class NineEthTranslationsCrawler(WordPressComBlogTemplate):
    base_url = ["https://9ethtranslations.wordpress.com/"]
    language = "en"

    def _categories(self) -> Any:
        url = f"https://public-api.wordpress.com/rest/v1.1/sites/{_SITE}/categories?number=100"
        return self.get_json(url).get("categories") or []

    @staticmethod
    def _is_novel(cat: dict[str, Any]) -> bool:
        name = (cat.get("name") or "").strip()
        return bool(name) and not _NON_NOVEL.match(name)

    def _url_slug(self) -> str | None:
        """Category slug of the novel URL (category/<slug>/), decoded; None for other URLs."""
        segs = [s for s in urlparse(getattr(self, "novel_url", "") or "").path.split("/") if s]
        return unquote(segs[-1]) if len(segs) >= 2 and segs[-2] == "category" else None

    def novel_key(self, post: dict[str, Any]) -> str | None:
        # The category slug: the base class matches it against the novel URL.
        cats = [c for c in (post.get("categories") or {}).values() if self._is_novel(c)]
        if not cats:
            return None
        want = self._url_slug()
        for c in cats:
            if want and unquote(c["slug"]) == want:
                return unquote(c["slug"])
        return unquote(cats[0]["slug"])

    def _is_locked(self, post: dict[str, Any]) -> bool:
        if super()._is_locked(post):
            return True
        # An image-only chapter has no text: skipped like a locked one.
        return not _cut(self.make_soup(post.get("content") or "").get_text(" ", strip=True)).strip()

    def _download_chapter_body(self, chapter: Chapter) -> str:
        body = super()._download_chapter_body(chapter)
        root = self.make_soup(_cut(body)).body if body else None
        if not root:
            return body
        for el in root.find_all(recursive=False):
            text = " ".join(el.get_text(" ", strip=True).split())
            if _DROP.match(text) or (not text and not el.find("img")):
                el.decompose()
        return "".join(str(el) for el in root.contents)

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        want = self._url_slug()
        for c in self._categories():
            if want and unquote(c["slug"]) == want:
                self.novel_title = c["name"].strip()
                if c.get("description"):
                    self.novel_synopsis = self.make_soup(c["description"]).get_text(" ", strip=True)
                break
