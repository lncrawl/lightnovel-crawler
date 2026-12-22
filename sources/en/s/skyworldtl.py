"""en.skyworldtl.com — Blogger, English, human translations (translator's notes).

- Catalog: the blog's label list (each novel is a label named after its
  title; "Latest Chapters" is generic).
- Novel index: the site's ``/p/<slug>.html`` page, found through the site's
  library JSON (``/series/api/library``, label title -> ``link``). The page
  gives genres, tags, status, synopsis and cover; it shows no author.
- Chapters: the label feed. Titles read "Chapter N: Name" or "<Novel> Chapter N";
  the novel prefix is removed.
- Body: ``div.post-body``; the "Previous / Index / Next" nav line and the
  "VIP membership ad-free" site notice are removed.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from bs4 import BeautifulSoup

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower().replace("’", "'"))


class SkyworldTLCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://en.skyworldtl.com/"]
    language = "en"
    has_mtl = False
    body_selector = "div.post-body"

    def initialize(self) -> None:
        super().initialize()
        self.cleaner.bad_text_regex.update(
            {
                r"^\s*Previous\s+Index\s+Next\s*$",
                r"VIP membership ad-free",
            }
        )
        self._library: list[dict[str, Any]] | None = None

    # -- catalog ------------------------------------------------------- #

    def _library_entries(self) -> list[dict[str, Any]]:
        if self._library is None:
            try:
                data = self.scraper.get_json(f"{self.home_url}series/api/library")
            except Exception as e:  # the blog labels still work without it  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.warning("skyworld library unavailable: %s", e)
                data = []
            self._library = (
                [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []
            )
        return self._library

    def _library_for(self, label: str) -> dict[str, Any] | None:
        target = _norm(label)
        if not target:
            return None
        for entry in self._library_entries():
            for key in ("title", "title_en"):
                t = _norm(entry.get(key) or "")
                if t and t == target:
                    return entry
        return None

    def label_title(self, label: str) -> str:
        entry = self._library_for(label)
        return (entry.get("title") or label) if entry else label

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        super().download_chapter(chapter)
        html = chapter.body or ""
        # The novel's label appears as a stand-alone line in the body; drop it.
        target = _norm(self.novel_label())
        soup = BeautifulSoup(html, "lxml")
        for node in soup.find_all(["p", "span", "div", "h1", "h2", "h3", "strong", "b"]):
            if target and _norm(node.get_text(" ", strip=True)) == target:
                node.decompose()
        chapter.body = str(soup.body.decode_contents() if soup.body else soup)

    # -- novel --------------------------------------------------------- #

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        title = novel.title
        prefix = re.compile(rf"^{re.escape(title)}\s*[-–:,]?\s*", re.IGNORECASE) if title else None
        if prefix:
            for chapter in novel.chapters:
                stripped = prefix.sub("", chapter.title, count=1).strip()
                if stripped:
                    chapter.title = stripped

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        entry = self._library_for(label)
        link = (entry or {}).get("link") or (entry or {}).get("url")
        if not link:
            return
        soup = self.raw_soup(link)

        og = soup.select_one('meta[property="og:image"]')
        if og and "googleusercontent.com" in (og.get("content") or ""):
            novel.cover_url = re.sub(r"/s\d+/", "/s0/", str(og["content"]), count=1)

        badge = soup.select_one(".nsw-badge-status")
        if badge:
            novel.status = _STATUS.get(
                badge.get_text(strip=True).lower(), NovelStatus.unknown.value
            )

        genres, tags = [], []
        for row in soup.select(".nsw-meta-tags > div"):
            head = row.find("strong")
            values = [s.get_text(" ", strip=True) for s in row.select(".nsw-tag")]
            label_text = head.get_text(strip=True).rstrip(":") if head else ""
            if label_text == "Genres":
                genres = values
            elif label_text == "Tags":
                tags = values
        novel.tags = list(dict.fromkeys(genres + tags))

        box = soup.select_one(".nsw-summary-box")
        if box:
            paras = [x.strip() for x in box.get_text("\n", strip=True).split("\n") if x.strip()]
            if paras and paras[0].rstrip(":").lower() == "synopsis":
                paras = paras[1:]
            novel.synopsis = "".join(f"<p>{p}</p>" for p in paras)
