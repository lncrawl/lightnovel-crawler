"""weavingadreaminadream.wordpress.com — fan translations of Chinese web novels.

WordPress.com blog. Each novel is a WordPress category holding its chapter posts, and the
chapter text is the post body (no per-chapter request). Posts in only the "Uncategorized"
bucket are announcements, not chapters. Novel URLs are ``<home>category/<slug>/``.
Metadata (cover, title, author, status, tags, synopsis) is read from the novel's own page,
which is the single link on ``<home>novels/`` whose path or text contains the category name;
one request per novel.
Catalog: WordPress.com categories with posts (search, read live).
"""

from __future__ import annotations

import logging
import re
from typing import Any, cast
from urllib.parse import unquote

from slugify import slugify

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)
from lncrawl.utils.source_tools import drop_blocks

logger = logging.getLogger(__name__)

_AUTHOR_RE = re.compile(r"^Author\s*:\s*(.+)$", re.IGNORECASE)
_STATUS_RE = re.compile(r"^Status in COO\s*:\s*(.+)$", re.IGNORECASE)
_TAGS_RE = re.compile(r"^((content\s+)?tags?|others)\s*:\s*(.+)$", re.IGNORECASE)
_LABEL_RE = re.compile(r"^[A-Za-z][\w /&-]{0,40}:")
_BLURB_HEAD_RE = re.compile(r"^(synopsis|description)\b", re.IGNORECASE)
_SCHEDULE_RE = re.compile(r"^(📅|(public|patreon) release\b)", re.IGNORECASE)
# Site-wide Patreon promo paragraphs ("join my Patreon", "EPUB available on my Patreon"):
# a short block that names Patreon together with a call to action. A story or translator
# note that merely mentions Patreon has no such cue and is kept.
_PATREON_RE = re.compile(r"\bpatreon\b", re.IGNORECASE)
_PROMO_CUE_RE = re.compile(
    r"\b(join|support|subscri|epub|available|early access|wrapped|month|ahead|ko-?fi|tip)\w*|\$\s?\d",
    re.IGNORECASE,
)
_PROMO_MAX_LENGTH = 400


def _is_promo(text: str) -> bool:
    return (
        len(text) <= _PROMO_MAX_LENGTH
        and bool(_PATREON_RE.search(text))
        and bool(_PROMO_CUE_RE.search(text))
    )


def _strip_promo(body: str) -> str:
    return drop_blocks(body, lambda text, tag: _is_promo(text))


class WeavingADreamCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://weavingadreaminadream.wordpress.com/"]
    language = "en"
    category_fallback = True
    version = 2

    def _download_chapter_body(self, chapter: Chapter) -> str:
        return _strip_promo(super()._download_chapter_body(chapter))

    def novel_key(self, post: dict[str, Any]) -> str | None:
        # The post's first category that is a novel (the template's default bucket is skipped) -> str | None -> str | None.
        for slug, term in (post.get("categories") or {}).items():
            if term.get("name") and not self.non_novel_re.match(slug):
                return cast(str, term["name"])
        return None

    def _novel_page(self, slug: str) -> str | None:
        """The one link on /novels/ whose path or text contains the category slug or name.
        No match, or more than one, means no novel page."""
        try:
            links = self.get_soup(f"{self.home_url}novels/").select("a[href]")
        except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            logger.info("No /novels/ page: %s", e)
            return None
        base = self.home_url.rstrip("/")
        keys = {slug, slugify(self.novel_title)} - {""}
        hits = set()
        for a in links:
            href = str(a["href"]).split("?")[0].split("#")[0].rstrip("/")
            if not href.startswith(base + "/") or "/category/" in href or "/tag/" in href:
                continue
            path = slugify(unquote(href.rsplit("/", 1)[-1]))
            text = slugify(a.get_text(" ", strip=True))
            if any(k in path or k in text for k in keys):
                hits.add(href + "/")
        return hits.pop() if len(hits) == 1 else None

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        slug = unquote(self.novel_url.rstrip("/").split("/")[-1])
        page = self._novel_page(slug)
        if not page:
            logger.info("No novel page for %s", self.novel_title)
            return
        try:
            soup = self.get_soup(page)
        except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            logger.info("No novel page for %s: %s", self.novel_title, e)
            return
        content = soup.select_one("div.entry-content")
        if not content:
            return

        # og:image is the cover; the site icon (logo/avatar) is not.
        icons = {str(link["href"]).split("?")[0] for link in soup.select("link[rel~=icon][href]")}
        og = soup.select_one('meta[property="og:image"]')
        if og and og.get("content") and str(og["content"]).split("?")[0] not in icons:
            self.novel_cover = str(og["content"] or "")

        blurb: list[Any] = []
        in_synopsis = False
        first_line = True
        for el in content.find_all(["p", "h2"]):
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text:
                continue
            if el.name == "h2":
                in_synopsis = bool(_BLURB_HEAD_RE.match(text))
                continue
            if _SCHEDULE_RE.match(text):
                in_synopsis = False
            if first_line:
                # The original-script title above the metadata lines.
                first_line = False
                if not _LABEL_RE.match(text):
                    self.alternative_titles = [text]
                    continue
            if m := _AUTHOR_RE.match(text):
                self.novel_author = m.group(1).strip()
            elif m := _STATUS_RE.match(text):
                status = m.group(1).lower()
                if "completed" in status:
                    self.status = NovelStatus.completed
                elif "ongoing" in status:
                    self.status = NovelStatus.ongoing
            elif m := _TAGS_RE.match(text):
                self.novel_tags += [t for t in re.split(r"\s*[,;·]\s*", m.group(3)) if t]
                in_synopsis = False
            elif in_synopsis and " | " not in text:  # " | " lines are genre/warning lists
                blurb.append(text)
        if blurb:
            self.novel_synopsis = "\n".join(blurb)
