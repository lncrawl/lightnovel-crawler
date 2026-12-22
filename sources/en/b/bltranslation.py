"""bltranslation.blogspot.com (BL Translation): English BL web novels, Blogger.

One "Novel: <title>" label per novel. Labels with only an info record and no
chapter post (4 of them) have nothing to crawl and are not listed. The other
labels (Author:, Artist:, Manhua:, Short Story:, announcement, ...) are not novels.
Each novel has one "info" post (title "<Title> by <Author>"), which is the
novel's landing post, not a chapter: it is dropped from the chapter list and
read for metadata. The PDF-release and extra posts are kept as chapters.

Metadata from the info post: author (its "Author: <name>" label), status
("completed" label -> Completed, "dropped" -> Cancelled, otherwise Unknown),
cover (first blogger-hosted image, not a badge), genres (the "Genre" line),
synopsis (text after a "Synopsis:" line, if the post has one). Chapter posts are full text with no
early-access footer (0 locked posts in a 101-post sample).
Human translators; the site has no per-novel page.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import quote

from bs4.element import NavigableString

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)
_MAX_PAGES = 20
_SYNOPSIS_MAX_LEN = 1500
_SYNOPSIS_RE = re.compile(r"synopsis\s*[:：]", re.IGNORECASE)
_SYNOPSIS_END_RE = re.compile(
    r"comments?\s+(from|by)\s+the\s+translator|translator'?s?\s+(comments?|notes?)|disclaimer|dairytea's comment|back cover blurb",
    re.IGNORECASE,
)
# Translator/editor credit line naming ayszhang (a watermark: 224 posts, 12 novels):
# "Translator: ...", "Editors: ...", "<Title> - English Translation by ... is licensed
# under ...". Searched, not anchored: the footer line starts with the novel title.
_CREDIT_RE = re.compile(
    r"\b(?:english\s+)?(?:translat(?:ors?|ions?|ed)|editors?|proofreaders?)\s*(?:[:：]|\bby\b)[^\n]*\bayszhang\b",
    re.IGNORECASE,
)
_CREDIT_MAX_LEN = 400
# Credit line at the head of a body ("Proofreaders: m@o"), checked on the first lines only.
_HEAD_CREDIT_RE = re.compile(r"^(?:proofreaders?|editors?|translators?)\s*[:：]", re.IGNORECASE)
_HEAD_LINES = 3
# Chapter-number navigation at the foot of a body ("Seven", "Nine").
_NUM_WORD_RE = re.compile(
    r"(?:(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)(?:[- ]"
    r"(?:one|two|three|four|five|six|seven|eight|nine))?|zero|one|two|three|four|five|six|seven"
    r"|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen"
    r"|hundred)",
    re.IGNORECASE,
)
# "Genre 類型: modern urban 現代城市, romance 愛情": the label, then the list on the next line.
_GENRE_RE = re.compile(r"^genres?\b[^:：\n]*[:：]\s*(.*)$", re.IGNORECASE)
_NON_LATIN_RE = re.compile(r"\s*[⺀-鿿　-〿＀-￯].*$")
_NOVEL_PREFIX = "Novel:"


def _genres(lines: Any) -> list[Any]:
    """Genre tags from the info post's "Genre" line, without the CJK gloss."""
    for i, ln in enumerate(lines):
        m = _GENRE_RE.match(ln)
        if m:
            value = m.group(1).strip() or (lines[i + 1] if i + 1 < len(lines) else "")
            tags = (_NON_LATIN_RE.sub("", g).strip() for g in value.split(","))
            return [t for t in tags if t]
    return []


class BlTranslationCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://bltranslation.blogspot.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self._info: dict[str, Any] = {}

    def list_labels(self) -> list[Any]:
        """Novel labels: the "Novel: <title>" labels with at least one chapter
        post (not only the info record). Manhua, Author, Short Story and the
        other prefixes are not novels."""
        return [
            t
            for t in super().list_labels()
            if t.startswith(_NOVEL_PREFIX)
            and any(
                "info" not in [c["term"] for c in e.get("category", [])]
                for e in self.label_posts(t)
            )
        ]

    def label_title(self, label: str) -> str:
        return label[len(_NOVEL_PREFIX) :].strip()

    def _info_entry(self, label: str) -> Any:
        """The label's info post (feed entry), or None. One feed walk per label."""
        if label in self._info:
            return self._info[label]
        found = None
        start = 1
        for _ in range(_MAX_PAGES):
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/default/-/{quote(label)}"
                f"?alt=json&max-results=150&start-index={start}"
            )
            batch = (data.get("feed", {}) or {}).get("entry") or []
            for e in batch:
                if found is None and "info" in [c["term"] for c in e.get("category", [])]:
                    found = e
            if not batch:
                break
            start += len(batch)
        self._info[label] = found
        return found

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        label = self.novel_label()
        info = self._info_entry(label)
        info_link = None
        if info:
            info_link = next(x["href"] for x in info["link"] if x.get("rel") == "alternate")
        super().parse_toc(soup, novel)
        before = len(novel.chapters)
        if info_link:
            novel.chapters = [c for c in novel.chapters if c.url != info_link]
        for i, c in enumerate(novel.chapters, 1):
            c.id = i
        logger.info(
            "%s: %d chapters, %d info record skipped",
            label,
            len(novel.chapters),
            before - len(novel.chapters),
        )
        if not novel.chapters:
            raise LNException(f"No posts under label {label}")

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        """Author, status, cover and synopsis from the label's info post."""
        info = self._info_entry(label)
        if not info:
            return
        terms = [c["term"] for c in info.get("category", [])]
        for t in terms:
            if t.startswith("Author: "):
                novel.author = t[len("Author: ") :].strip()
        if "completed" in terms:
            novel.status = NovelStatus.completed.value
        elif "dropped" in terms:
            novel.status = NovelStatus.cancelled.value
        else:
            novel.status = NovelStatus.unknown.value
        url = next(x["href"] for x in info["link"] if x.get("rel") == "alternate")
        soup = self.raw_soup(url)
        body = soup.select_one("div.post-body, div.post-body.entry-content")
        if not body:
            return
        for img in body.select("img"):
            src = img.get("src", "")
            if src and "googleusercontent" in src and "88x31" not in src:
                novel.cover_url = str(src or "")
                break
        text = body.get_text("\n", strip=True)
        novel.tags = _genres(text.split("\n"))
        m = _SYNOPSIS_RE.search(text)
        if m:
            rest = text[m.end() :]
            end = _SYNOPSIS_END_RE.search(rest)
            if end:
                rest = rest[: end.start()]
            novel.synopsis = rest.strip()[:_SYNOPSIS_MAX_LEN]

    def download_chapter(self, chapter: Chapter) -> None:
        """The template's body without the ayszhang credit lines."""
        super().download_chapter(chapter)
        soup = self.raw_make_soup(chapter.body or "")
        credited: dict[Any, Any] = {}  # id(<p>) -> <p> that lost a credit line
        seen = 0  # non-empty lines so far, for the head-credit check
        for s in list(soup.find_all(string=True)):
            lines = str(s).split("\n")
            kept: list[Any] = []
            for ln in lines:
                t = ln.strip()
                if not t:
                    kept.append(ln)
                    continue
                seen += 1
                drop = (len(t) <= _CREDIT_MAX_LEN and _CREDIT_RE.search(t)) or (
                    seen <= _HEAD_LINES and _HEAD_CREDIT_RE.match(t)
                )
                if not drop:
                    kept.append(ln)
            if len(kept) != len(lines):
                p = s.find_parent("p")
                if p is not None:
                    credited[id(p)] = p
                s.replace_with(NavigableString("\n".join(kept)))
        # Navigation numbers after the last real text line.
        for s in reversed([x for x in soup.find_all(string=True) if x.strip()]):
            if not _NUM_WORD_RE.fullmatch(s.strip()):
                break
            p = s.find_parent("p")
            if p is not None:
                credited[id(p)] = p
            s.replace_with(NavigableString(""))
        # Only paragraphs emptied by a removal; other spacer <p>s stay.
        for p in credited.values():
            if not p.get_text(strip=True) and not p.find("img"):
                p.decompose()
        chapter.body = "".join(str(x) for x in (soup.body or soup).contents)
