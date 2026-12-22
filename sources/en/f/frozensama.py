"""frozensama.blogspot.com (FrozenSama) — English light-novel translations by
the FrozenSama team, on Blogger.

One label = one novel series. The catalog, title cascade and chapter feed come
from ``BloggerLabelTemplate``. The novel page (``/p/<slug>``) gives the
synopsis, the translator credits and the project status. Chapters are the
label's posts; the site has no Patreon or Ko-fi locks.
"""

from __future__ import annotations

import re

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

# Labels that are not a novel series: announcements, specials, short-story
# collections, and the project-status tags applied on top of a novel label.
_NON_NOVEL = re.compile(
    r"announce|special|short stor|\bSS\b|one-?shot|completed|ongoing|dropped|hiatus|for now",
    re.IGNORECASE,
)
# Credit and section headers that end the synopsis on a novel page.
_CREDITS_END = re.compile(
    r"^(?:translators?|editors?|typesetting|volume\b|illustrations?|chapter\s*\d|"
    r"\[?pdf|\[?epub|short story|this project|we will tl)",
    re.IGNORECASE,
)
# Navigation blocks under a chapter body: a block made only of these words is
# removed whole ("[Previous Chapter] [ Main ] [ Next Chapter ]", the Share bar).
_NAV_BLOCK = re.compile(
    r"^(?:\[?\s*(?:previous chapter|next chapter|main|share)\s*\]?\s*\|?\s*)+$",
    re.IGNORECASE,
)
# Novel-page images that are the blog's own uploads (not a stock placeholder).
_BLOG_IMAGE = re.compile(r"//[^/]*(?:blogspot\.|googleusercontent\.com)", re.IGNORECASE)
_CREDIT_HEAD = re.compile(r"^translators?\s*:?$", re.IGNORECASE)
_CREDIT_STOP = re.compile(
    r"^(?:editors?\s*:?|typesetting|pdf|volume\b|illustrations?)", re.IGNORECASE
)


def _join_lines(lines: list[str]) -> str:
    """Join hard-wrapped lines: a line that starts lowercase continues the last."""
    out: list[str] = []
    for line in lines:
        if out and line[:1].islower():
            out[-1] += " " + line
        else:
            out.append(line)
    return "\n".join(out)


class FrozenSamaCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://frozensama.blogspot.com/"]
    language = "en"
    excluded_label_re = _NON_NOVEL

    def initialize(self) -> None:
        # Navigation bar repeated under every chapter body.
        self.cleaner.bad_text_regex.update(
            {
                r"\[\s*Previous Chapter\s*\]",
                r"^\s*(?:Previous|Next) Chapter\s*$",
            }
        )

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        novel.status = NovelStatus.unknown.value
        slug = self.novel_page_slug(label)
        if not slug:
            return
        body = self.raw_soup(f"{self.home_url}p/{slug}").select_one("div.post-body")
        if body is None:
            return
        img = body.select_one("img")
        if img:
            url = self.image_url(img)
            if _BLOG_IMAGE.search(url or ""):
                novel.cover_url = url
        lines = [x.strip() for x in body.get_text("\n", strip=True).split("\n") if x.strip()]

        if any(re.search(r"this project is dropped", x, re.IGNORECASE) for x in lines):
            novel.status = NovelStatus.cancelled.value

        novel.translators = self._credits(lines)

        # The synopsis runs from the page's title line to the first credit header.
        title = self.label_title(label).lower()
        start = next((i + 1 for i, x in enumerate(lines) if x.lower() == title), None)
        if start is None:
            return
        block: list[str] = []
        for line in lines[start:]:
            if _CREDITS_END.match(line):
                break
            block.append(line)
        novel.synopsis = _join_lines(block)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        for el in body.find_all(["div", "ul", "li", "p", "a", "b", "strong", "span"]):
            text = " ".join(el.get_text(" ", strip=True).split())
            if text and _NAV_BLOCK.match(text):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(body)
        return

    @staticmethod
    def _credits(lines: list[str]) -> list[str]:
        """Names listed under a Translator(s) header, up to the next header."""
        names: list[str] = []
        on = False
        for line in lines:
            if _CREDIT_HEAD.match(line):
                on = True
                continue
            if on:
                if _CREDIT_STOP.match(line) or _CREDITS_END.match(line):
                    break
                if line not in names:
                    names.append(line)
        return names
