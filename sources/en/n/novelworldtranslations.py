"""novelworldtranslations.blogspot.com (Novel World Translations): English translations, Blogger.

One novel per label. A label is listed only when none of its posts discloses
machine translation: a chapter's own note such as "(This part is machine
translated.)" drops the whole novel. Mentions of MTL about other works do not
count. Human-translated novels on the same blog are kept. Translator notes stay.
Support links to other sites (Ko-fi, Patreon, Google Docs) are removed from the
text, and watermark and nav lines are dropped. Synopsis and cover come from the
novel's static page.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import quote

from bs4 import BeautifulSoup, Tag
from bs4.element import NavigableString

from lncrawl.core.models import Chapter, Novel, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate, _alt_link

logger = logging.getLogger(__name__)

# A chapter's own disclosure: "(This part is machine translated.)" or a line
# "This chapter is MTL." Site-level; per-novel exclusions are not allowed.
_MTL = re.compile(
    r"\(\s*this (?:part|chapter) is (?:machine[- ]translated|MTL)\s*\.?\s*\)"
    r"|^\s*this (?:part|chapter) is (?:machine[- ]translated|MTL)\b",
    re.IGNORECASE | re.MULTILINE,
)
# Site lines to drop from bodies: support links to other sites, nav, ornaments.
_WATERMARKS = [
    r"ko-?fi\.com/",
    r"Previous/Next Buttons",
    r"Table of Contents\s*\|",
    r"\|\s*Table of Contents",
    r"More Novels\s*\|",
    r"\*\*\*read at https?://",
    r"^\W*https?://\S+\s*\(.*\)\W*$",
    r"^[^A-Za-z0-9]{5,}$",
]
# Watermarks inside a paragraph (the cleaner judges whole paragraphs, so these are cut out).
_INLINE = [
    r"\[?\s*(?:Previous\s*\|\s*)?Table of Contents\s*\|\s*Next\s*\]?",
    r"More Novels\s*\|\s*Table of Contents\s*\|\s*Next",
    r"\*\*\*\s*read at https?://\S+\s*\*\*\*",
    r"\*\*\*[^*]*ko-?fi\.com/[^*]*\*\*\*",
]
# Line that ends the synopsis on a novel page: dashes, or the table-of-contents rule.
_SYNOPSIS_END = re.compile(r"^\s*-+\s*$|table of contents", re.IGNORECASE)


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


# Paragraph breaks in the source: a newline, or a run of no-break spaces.
_BREAK = re.compile(r"\n|(?:\xa0\s*){2,}")
_INLINE_WRAP = ("span", "a", "font", "em", "strong", "i", "b", "u")


def _split_paragraphs(body: Tag, soup: BeautifulSoup) -> None:
    """Turn paragraph breaks in bare text into <br> so the cleaner, which splits
    paragraphs only on <br>, keeps each paragraph apart."""
    for node in list(body.find_all(string=True)):
        if not _BREAK.search(node):
            continue
        parts = _BREAK.split(str(node))
        pieces: list[Any] = []
        for i, part in enumerate(parts):
            if i:
                pieces.append(soup.new_tag("br"))
            pieces.append(NavigableString(part))
        node.replace_with(*pieces)
    # An inline wrapper (span, a, font...) that holds paragraph breaks marks
    # paragraph edges: the cleaner drops the <br> at a plain tag's edges, so two
    # such wrappers would otherwise join into one paragraph.
    for tag in body.find_all(_INLINE_WRAP):
        if tag.parent is None:
            continue
        if tag.find("br") is None:
            continue
        tag.insert_before(soup.new_tag("br"))
        tag.insert_after(soup.new_tag("br"))


class NovelWorldTranslationsCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://novelworldtranslations.blogspot.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        for pattern in _WATERMARKS:
            self.cleaner.bad_text_regex.add(pattern)

    # -- catalog ------------------------------------------------------- #

    def _all_posts(self, label: str) -> list[dict[str, Any]]:
        """Every summary entry of a label, paged until the feed is exhausted."""
        entries: list[dict[str, Any]] = []
        start = 1
        while True:
            feed = (
                self.scraper.get_json(
                    f"{self.home_url}feeds/posts/summary/-/{quote(label, safe='')}"
                    f"?alt=json&max-results=150&start-index={start}"
                ).get("feed")
                or {}
            )
            batch = feed.get("entry") or []
            entries += batch
            start += len(batch)
            total = int((feed.get("openSearch$totalResults") or {}).get("$t", 0) or 0)
            if not batch or start > total:
                return entries

    def _scan_label(self, label: str) -> dict[str, Any] | None:
        """A catalog row for the label, or None when a post discloses MTL or the
        label has no text. Every post is read once: one disclosing post drops the
        whole novel."""
        has_text = False
        for e in self._all_posts(label):
            link = _alt_link(e)
            if not link:
                continue
            body = self.raw_soup(link).select_one(self.body_selector)
            text = body.get_text("\n", strip=True) if body else ""
            hit = _MTL.search(text)
            if hit:
                logger.info(
                    "Label %s not listed: %s discloses MTL (%r)",
                    label,
                    link,
                    hit.group(0)[:60],
                )
                return None
            if text:
                has_text = True
        if not has_text:
            return None
        return {"label": label, "title": self.label_title(label)}

    def _build_catalog(self) -> list[dict[str, Any]]:
        rows = [r for r in (self._scan_label(label) for label in self.list_labels()) if r]
        if not rows:
            raise LNException("No novel without MTL disclosure on the site")
        return rows

    def _rows(self, build: bool = False) -> list[dict[str, Any]]:
        return self._build_catalog()

    def _result(self, row: dict[str, Any]) -> SearchResult:
        return SearchResult(title=row["title"], url=self.label_url(row["label"]))

    def search(self, query: str) -> list[SearchResult]:
        words = query.lower().split()
        return [
            self._result(r)
            for r in self._rows()
            if all(w in f"{r['label']} {r['title']}".lower() for w in words)
        ][:50]

    # -- novel --------------------------------------------------------- #

    def _page_slug(self, title: str) -> str | None:
        """The static page whose title matches the novel title, or None."""
        wanted = _key(title)
        for slug, page_title in self.pages().items():
            if wanted and _key(self._clean_page_title(page_title)) == wanted:
                return slug
        return None

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        slug = self._page_slug(novel.title)
        if not slug:
            logger.warning("No novel page for label %s; synopsis and cover unavailable", label)
            return
        soup = self.raw_soup(f"{self.home_url}p/{slug}")
        body = soup.select_one("div.post-body")
        if body is None:
            logger.warning("No novel body on page %s", slug)
            return
        img = body.select_one("img[src*=googleusercontent]")
        if img:
            novel.cover_url = self.image_url(img)
        lines = [x.strip() for x in body.get_text("\n", strip=True).split("\n")]
        synopsis: list[str] = []
        for line in lines[1:]:  # the first line is the title
            if _SYNOPSIS_END.search(line):
                break
            if line:
                synopsis.append(line)
        if synopsis:
            novel.synopsis = "\n".join(synopsis)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        _split_paragraphs(body, soup)
        text = self.cleaner.extract_contents(body)
        for pattern in _INLINE:
            text = re.sub(pattern, "", text, flags=re.IGNORECASE)
        chapter.body = re.sub(r"<p>\s*</p>", "", text)
        return
