"""polterglast.blogspot.com (Polter Glast) — English web and light novel
translations by PolterGlast, on Blogger.

One label = one novel. The catalog, title cascade and chapter feed are shared
in ``BloggerLabelTemplate``; the novel page (``/p/<slug>``) gives the author,
status, type, genres, alternative titles, translator and synopsis. Patreon
advanced chapters are not in the public label feed, so they are never read;
the Patreon footer is cut from free chapter bodies.

The novel page is the page whose title names the label (all its words); a
teaser ("[Teaser]") is a preview and is not read; when one chapter number is
posted in several editions under a label, its newest post is kept.
"""

from __future__ import annotations

import re
from typing import Any
import unicodedata

from bs4 import Tag
from bs4.element import NavigableString

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

# Labels that name a format, a version or a non-novel category.
_NON_NOVEL = re.compile(
    r"^(?:WN|LN|Teaser|Retranslation|Proofread Version|Announcements?)$", re.IGNORECASE
)
# Format tags in titles: "[WN]", "[LN]", "[Re-Translation]".
_FORMAT_TAG = re.compile(r"\[(?:WN|LN|Re-?Translation)\]\s*", re.IGNORECASE)
# Start of the Patreon footer that ends a free chapter body.
_FOOTER = re.compile(r"Thank you for my Patrons|Read Advanced Chapters only", re.IGNORECASE)
# Novel-page lines that end the synopsis.
_SYNOPSIS_END = re.compile(
    r"^(?:CHAPTERS?|Thank you|Try 7|Read Advanced|Become a Patron|<<|-{3,})",
    re.IGNORECASE,
)

_STATUS = (
    ("ongoing", NovelStatus.ongoing.value),
    ("complet", NovelStatus.completed.value),
    ("hiatus", NovelStatus.hiatus.value),
)


def _field(flat: str, name: str, stop: str) -> str | None:
    """Value of a ``Name : value`` field of the flattened novel page."""
    m = re.search(rf"\b{name}\s*[:：]\s*(.+?)\s+(?={stop})", flat, re.IGNORECASE)
    return " ".join(m.group(1).split()) if m else None


class PolterGlastCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://polterglast.blogspot.com/"]
    language = "en"
    require_novel_page = True
    excluded_label_re = _NON_NOVEL
    # Teasers and schedule posts name a chapter without being one.
    skip_title_re = re.compile(
        r"\b(?:teaser|schedule)\b|^\s*(?:announcement|notice|index|table of contents)\b",
        re.IGNORECASE,
    )

    def initialize(self) -> None:
        # Chapter navigation line ("<<Prev << ToC >> Next>>") under every body;
        # the markup of the line (bold, entities) may precede the text.
        self.cleaner.bad_text_regex.add(r"^\s*(?:<[^>]+>\s*)*(?:<|&lt;){2}\s*Prev\b")

    def _clean_page_title(self, title: str | None) -> str:
        return super()._clean_page_title(_FORMAT_TAG.sub("", title or ""))

    def novel_page_slug(
        self, label: str, entries: list[dict[str, Any]] | None = None
    ) -> str | None:
        return self._named_page(label) or super().novel_page_slug(label, entries)

    def _named_page(self, label: str) -> str | None:
        """The static page whose title has every word of the label: the exact
        phrase first, then the page the label's posts link most."""
        want = _tokens(label)
        if not want:
            return None
        posts = " ".join(e.get("content", {}).get("$t", "") for e in self.label_posts(label))
        best, best_key = None, None
        for slug, title in self.pages().items():
            if not slug.endswith(".html") or self.excluded_page_re.search(slug[:-5]):
                continue
            have = _tokens(_FORMAT_TAG.sub("", title))
            if not set(want) <= set(have):
                continue
            key = (" ".join(want) in " ".join(have), posts.count(slug))
            if best_key is None or key > best_key:
                best, best_key = slug, key
        return best

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        for chapter in novel.chapters:
            chapter.title = _chapter_title(chapter.title)
        # One chapter number is posted once per edition: keep the newest post
        # of each (feed order is oldest first).
        newest: dict[str, Any] = {}
        for chapter in novel.chapters:
            newest[_chapter_key(chapter.title) or chapter.url] = chapter
        novel.chapters = [c for c in novel.chapters if newest[_chapter_key(c.title) or c.url] is c]
        for i, chapter in enumerate(novel.chapters, 1):
            chapter.id = i

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        slug = self.novel_page_slug(label)
        if not slug:
            return
        body = self.raw_soup(f"{self.home_url}p/{slug}").select_one("div.post-body")
        if body is None:
            return
        lines = [x.strip() for x in body.get_text("\n", strip=True).split("\n") if x.strip()]
        flat = " ".join(lines)

        author = _field(
            flat,
            "Author",
            r"Illustrator\s*:|Genre\s*:|Status\s*:|Type\s*:|Translator\s*:|SUMMARY\b",
        )
        if author:
            novel.author = unicodedata.normalize("NFKC", author)

        alt = _field(
            flat,
            "Alternative",
            r"Author\s*[:：]|Genre\s*:|Status\s*:|Type\s*:|SUMMARY\b",
        )
        if alt:
            novel.alternative_titles = [x.strip() for x in alt.split("/") if x.strip()]

        status = _field(
            flat,
            "Status",
            r"Type\s*:|Translator\s*:|SUMMARY\b|Genre\s*:|Author\s*[:：]",
        )
        if status:
            text = status.lower()
            novel.status = next((s for key, s in _STATUS if key in text), NovelStatus.unknown.value)

        kind = _field(
            flat,
            "Type",
            r"Translator\s*:|SUMMARY\b|Genre\s*:|Status\s*:|Author\s*[:：]",
        )
        if kind:
            novel.edition = kind

        genre = _field(
            flat,
            "Genre",
            r"Status\s*:|Type\s*:|Translator\s*:|SUMMARY\b|Author\s*[:：]",
        )
        if genre:
            novel.tags = [x.strip() for x in genre.split(",") if x.strip()]

        translator = _field(
            flat,
            "Translator",
            r"SUMMARY\b|Genre\s*:|Status\s*:|Type\s*:|Author\s*[:：]",
        )
        if translator:
            # The field runs on into the download links under it: keep the name.
            name = re.split(r"\s+(?:Light Novel|Web Novel|Click|Download)\b", translator)[0]
            novel.translators = [name.strip()]

        synopsis: list[str] = []
        on = False
        for line in lines:
            if not on:
                on = line.upper() == "SUMMARY"
                continue
            if _SYNOPSIS_END.match(line) or re.fullmatch(r"\d{1,4}", line):
                break
            synopsis.append(line)
        novel.synopsis = "\n".join(synopsis)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        # Cut the Patreon footer: the top-level block holding it and all that follows.
        marker = body.find(string=_FOOTER)
        if marker is not None:
            top: Tag | NavigableString = marker
            while top.parent is not None and top.parent is not body:
                top = top.parent
            for sib in list(top.find_next_siblings()):
                sib.extract()
            top.extract()
        text = body.get_text(" ", strip=True)
        if marker is not None and len(text) < 200:
            raise LNException(f"Patreon-only chapter: {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
        return


def _chapter_title(title: str) -> str:
    """ "[WN] Bocchi Dungeon : Chapter 91" -> "Chapter 91"."""
    title = " ".join(_FORMAT_TAG.sub("", title).split())
    _, sep, rest = title.partition(" : ")
    return rest.strip() if sep and rest.strip() else title


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


_CHAPTER_NO = re.compile(
    r"\b(?:volume\s*(\d+)\s*)?(?:chapter|ch\.?)\s*(\d+(?:\.\d+)?)(?:\s*part\s*(\d+))?",
    re.IGNORECASE,
)


def _chapter_key(title: str) -> str:
    """Identity of a chapter across its editions. Chapter numbers restart in
    each volume ("Volume 2 Chapter 1"), so the volume is part of the key.
    A title with no chapter number has no key (the caller keeps it)."""
    m = _CHAPTER_NO.search(title)
    if not m:
        return ""
    vol, num, part = m.groups()
    key = f"ch {num}" + (f" part {part}" if part else "")
    return f"vol {vol} {key}" if vol else key
