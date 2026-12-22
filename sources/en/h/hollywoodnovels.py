"""hollywoodnovels.blogspot.com (Hollywood Novels): English translations of
Chinese web novels and fanfictions, Blogger.

One label = one novel (36 labels; the "test" label is not a novel). Catalog,
titles and chapter order come from the Blogger feeds (``BloggerLabelTemplate``).
Ten novels have a static novel page (``/p/<slug>.html``) carrying a cover and a
synopsis; the remaining novels are titled from their post-title prefix and
carry no site metadata. Post titles sometimes run ahead of their publication
order (Chapter 744 was posted before Chapters 742/743), so when every post
title carries a chapter number the list is ordered by that number.

Premium rows (a 💫/🔐/🔒 marker in the post title) are dropped at listing
time, and a short body opening with a buy-access/coin stub is refused as
locked, so a stub body is never stored. Triage saw no locked posts in the
newest 128 posts of the sample novel.
"""

from __future__ import annotations

import logging
import re
from typing import Any, cast

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

_CHAPTER_NUM_RE = re.compile(r"\bChapter\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
#: stub text served instead of a premium chapter's body (novelvibes pattern:
#: in the first 500 chars of a short body, never in a full chapter)
_STUB_RE = re.compile(
    r"login to buy access|buy access to this (?:chapter|content)"
    r"|unlock (?:this|the) chapter|insufficient coins?|not enough coins?"
    r"|get instant access",
    re.IGNORECASE,
)
_STOP_RE = re.compile(r"^(?:chapters|table of contents|contents)\b", re.IGNORECASE)


class HollywoodNovelsCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://hollywoodnovels.blogspot.com/"]
    language = "en"
    excluded_labels = BloggerLabelTemplate.excluded_labels | {"test"}
    #: 💫/🔐/🔒 in a post title marks a premium (paid) chapter: drop the row
    skip_title_re = re.compile(
        r"^\s*(?:announcement|notice|index|table of contents)\b|\U0001f4ab|\U0001f510|\U0001f512",
        re.IGNORECASE,
    )
    locked_re = re.compile(
        r"Get instant access to all chapters|This chapter is locked"
        r"|login to buy access|buy access to this (?:chapter|content)",
        re.IGNORECASE,
    )

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        # Posts can be published out of sequence (744 before 742/743). When
        # every title carries its chapter number, that number is the order.
        nums = [_CHAPTER_NUM_RE.search(c.title or "") for c in novel.chapters]
        if novel.chapters and all(nums):
            order = sorted(
                range(len(novel.chapters)),
                key=lambda i: float(cast("re.Match[str]", nums[i]).group(1)),
            )
            novel.chapters = [novel.chapters[i] for i in order]
            for n, chapter in enumerate(novel.chapters, 1):
                chapter.id = n

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        """Cover and synopsis from the novel page, when the novel has one."""
        novel.status = NovelStatus.unknown.value  # the site states no status
        slug = self.label_page_slug(label) or self.novel_page_slug(label)
        if not slug:
            return
        soup = self.raw_soup(f"{self.home_url}p/{slug}")
        body = soup.select_one("div.post-body") or soup.select_one(self.body_selector)
        if body is None:
            return
        img = body.find("img")
        if img is not None:
            cover = self.image_url(img)
            if cover:
                novel.cover_url = cover
        lines: list[str] = []
        for raw in body.get_text("\n", strip=True).split("\n"):
            line = raw.strip()
            if not line or line == "Description":
                continue
            if not lines:
                # A leading "Description" glued to the first sentence.
                line = re.sub(r"^Description(?=\S)", "", line).strip()
            if _STOP_RE.match(line):
                break
            lines.append(line)
        if lines:
            novel.synopsis = "\n".join(lines)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        text = body.get_text(" ", strip=True)
        if self.locked_re and self.locked_re.search(text):
            raise LNException(f"Locked chapter: {chapter.url}")
        # Backstop for a premium row the title filter missed: the stub is
        # served instead of the chapter text (short body, stub up front).
        if len(text) < 1500 and _STUB_RE.search(text[:500]):
            raise LNException(f"Locked chapter (premium stub): {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
        return
