"""headcanontl.wordpress.com: WordPress.com blog of Headcanon TL (human English).

Route: WordPress.com public API (wordpress_com). One category per novel, named after
the novel. Uncategorized and Updates are news posts, not chapters. Illustration
posts (art pages with no prose) are skipped. Chapter titles read
"<Novel> – Volume N Chapter M: <title>": the volume is taken from it and the
novel name is dropped. Patreon and Ko-fi links are supporter links, not a gate.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, Optional, cast

from lncrawl.core.models import Chapter, Novel, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate

logger = logging.getLogger(__name__)
_SITE = "headcanontl.wordpress.com"
_NOT_NOVELS = frozenset({"uncategorized", "updates"})
_ILLUSTRATION = re.compile(r"\bIllustrations?\s*$", re.IGNORECASE)
# Post titles: "<Short name> – Volume N <rest>"; the rest is "Chapter M: t", "Side Story 1: t", "Afterword", ...
_VOLUME = re.compile(r"\bVolume\s*(\d+)\s*[:–—-]?\s*(.*)$", re.IGNORECASE)
# Nav paragraphs left at the foot of each chapter body ("<< Previous", "Table of Contents", "Next >>").
_NAV_P = re.compile(
    r"<p>\s*(?:(?:&lt;&lt;|<<)\s*Previous|Table of Contents|Next\s*(?:&gt;&gt;|>>))\s*</p>"
)


class HeadcanonTLCrawler(WordPressComBlogTemplate):
    base_url = ["https://headcanontl.wordpress.com/"]
    language = "en"

    def _categories(self) -> list[dict[str, Any]]:
        url = f"https://public-api.wordpress.com/rest/v1.1/sites/{_SITE}/categories/?number=100"
        cats = self.get_json(url).get("categories") or []
        return [c for c in cats if c.get("slug") not in _NOT_NOVELS]

    def novel_key(self, post: dict[str, Any]) -> str | None:
        for c in (post.get("categories") or {}).values():
            if c["slug"] not in _NOT_NOVELS:
                return cast(Optional[str], c["name"])
        return None

    def _read_novel(self, novel: Novel) -> None:
        slug = self.novel_url.rstrip("/").split("/")[-1]
        cat = next((c for c in self._categories() if c["slug"] == slug), None)
        if cat is None:
            raise LNException(f"Not a novel category on {_SITE}: {self.novel_url}")
        self.novel_title = unescape(cat["name"]).strip()
        self.translators = ["Headcanon TL"]
        self.novel_synopsis = re.sub(
            r"<[^>]+>", " ", unescape(cat.get("description") or "")
        ).strip()

        # _posts() reads only this category (the URL is category/<slug>/).
        self._bodies = {}
        seen, locked = set(), 0
        for post in self._posts():
            url = post["URL"]
            title = unescape(post.get("title") or "").strip()
            if url in seen or _ILLUSTRATION.search(title):
                continue
            seen.add(url)
            if self._is_locked(post):
                locked += 1
                continue
            self._bodies[url] = (post.get("content") or "").strip()
            self.chapters.append(Chapter(id=len(self.chapters) + 1, url=url, title=title, volume=1))
        if locked:
            logger.info("Skipped %d locked post(s) of %s", locked, self.novel_url)
        if not self.chapters:
            raise LNException(f"No unlocked chapters for {self.novel_url}")

        volumes = set()
        for ch in self.chapters:
            m = _VOLUME.search(ch.title)
            if m:
                ch.volume = int(m.group(1))
                ch.title = m.group(2).strip() or ch.title
            if ch.volume is not None:
                volumes.add(ch.volume)
        self.volumes = [Volume(id=v) for v in sorted(volumes)]

    def _download_chapter_body(self, chapter: Chapter) -> str:
        return _NAV_P.sub("", super()._download_chapter_body(chapter))
