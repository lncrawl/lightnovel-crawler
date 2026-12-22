"""aikiragroup.wordpress.com: WordPress.com blog of an English translation group.

Route: WordPress.com public API (wordpress_com). Each novel is a category: browse
lists the categories with posts, minus _NON_NOVEL. The
"Sin categoría" (uncategorized) bucket is not a novel. Image-only posts
("Illustrations") are skipped. The credits block and nav line at the end of a
chapter are cut.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote, urlparse

from lncrawl.core.models import Chapter, Novel
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate

_SITE = "aikiragroup.wordpress.com"
# Categories that are not novels.
_NON_NOVEL = re.compile(r"^(announcements?|uncategorized|sin categor[ií]a)$", re.IGNORECASE)
# Posts that are not chapters: image posts with no text.
_NON_CHAPTER = re.compile(r"^(illustrations?|next chapter)$", re.IGNORECASE)
# Chapter body is cut at the first of these (the credits block and the nav line).
_BODY_END = re.compile(r"\bCredits?:|Previous Chap", re.IGNORECASE)


def _cut(html: str) -> str:
    m = _BODY_END.search(html or "")
    return html[: m.start()] if m else (html or "")


class AikiraGroupCrawler(WordPressComBlogTemplate):
    base_url = ["https://aikiragroup.wordpress.com/"]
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
        if _NON_CHAPTER.match((post.get("title") or "").strip()):
            return None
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
        for el in root.find_all("p", recursive=False):
            if not el.get_text(strip=True) and not el.find("img"):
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
