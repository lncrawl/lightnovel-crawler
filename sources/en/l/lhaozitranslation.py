"""Lhaozi Translation (lhaozitranslation.com) - English web novels (fantasy, romance, ...).

Stock Fictioneer site (``/story/<slug>/``, catalog ``/stories/``); the scraper
handles the site's hcdn passive JS challenge.

Paywall is per novel. Some novels are fully free, others are members-only from
some chapter on (checked by sampling chapters of 28 novels: 16 of them at
least 80 percent free, others 5 to 30 percent free). The chapter list does not
mark locked chapters, so each body is checked: a chapter whose body reads
"Premium Content ... locked and exclusive to members" raises LNException,
so it is reported as a failed chapter, not saved as text.
Locked chapters therefore show up as failed in the output; they cannot be
known before the body request without one extra request per chapter.

Metadata: the blurb starts with credit lines (``Translated by:``, ``Edited by:``,
``Proofread by:``, or a ``.lt-info`` block with ``Raw Title:`` / ``Author:`` /
``Translator:``). They become translators, editors, alternative titles and the
real author; they are not left in the synopsis. The story-page author link is
the translation account, so it is not used as the author.
"""

import html
import re
from typing import List

from lncrawl.core import Chapter, Novel, NovelStatus, PageSoup
from lncrawl.exceptions import LNException
from lncrawl.templates.fictioneer import _STATUS, FictioneerTemplate

_LOCKED_BODY = re.compile(r"locked\s+and\s+exclusive", re.IGNORECASE)
_CREDIT = re.compile(
    r"^(translated by|translator|edited by|editor|proofread by|proofreader|"
    r"author|raw title|original title)\s*:\s*(.*)$",
    re.IGNORECASE,
)
_COUNTS = re.compile(r"^(total chapters|translated chapters)\s*:", re.IGNORECASE)
_TRANSLATOR_LABELS = {"translated by", "translator"}
_EDITOR_LABELS = {"edited by", "editor", "proofread by", "proofreader"}
_ADULT_TAGS = {"adult", "smut", "18+"}


class LhaoziTranslationCrawler(FictioneerTemplate):
    base_url = ["https://lhaozitranslation.com/"]
    language = "en"

    def parse_summary(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_summary(soup, novel)
        novel.author = ""
        novel.translators = []
        novel.editors = []
        novel.alternative_titles = []
        self._parse_credits(novel)

    def _parse_credits(self, novel: Novel) -> None:
        raw = self.summary_html or ""
        if not raw:
            return
        soup = self.scraper.make_soup(raw)
        sec = soup.select_one("section") or soup
        paragraphs: List[str] = []
        for el in sec.find_all(["p", "div"]):
            if el.find(["p", "div"]):
                continue  # container; its leaf children are handled
            classes = str(el.get("class") or "").split()
            if any(c.startswith("lt-status") for c in classes):
                continue
            text = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
            if not text or _COUNTS.match(text):
                continue
            match = _CREDIT.match(text)
            if not match:
                paragraphs.append(text)
                continue
            label, value = match.group(1).lower(), match.group(2).strip()
            if not value:
                continue
            if label in _TRANSLATOR_LABELS:
                novel.translators.append(value)
            elif label in _EDITOR_LABELS:
                novel.editors.append(value)
            elif label == "author":
                novel.author = value
            else:  # raw / original title
                novel.alternative_titles.append(value)
        novel.translators = list(dict.fromkeys(novel.translators))
        novel.editors = list(dict.fromkeys(novel.editors))
        novel.synopsis = "\n".join(f"<p>{html.escape(p)}</p>" for p in paragraphs)

    def parse_status(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_status(soup, novel)
        raw = self.summary_html or ""
        match = re.search(r'class="lt-status[^"]*"[^>]*>\s*([^<]+?)\s*<', raw)
        if match and (not novel.status or novel.status == NovelStatus.unknown.value):
            novel.status = _STATUS.get(match.group(1).strip().lower(), NovelStatus.unknown.value)

    def parse_extra_metadata(self, soup: PageSoup, novel: Novel) -> None:
        super().parse_extra_metadata(soup, novel)
        # '#freenovels'-style marketing tags are not genres or tags of the story
        novel.tags = [t for t in novel.tags if not t.startswith("#")]
        novel.genres = [g for g in novel.genres if not g.startswith("#")]
        if any(t.lower() in _ADULT_TAGS for t in [*novel.tags, *novel.genres]):
            novel.is_adult = True

    def parse_chapter_body(self, soup: PageSoup, chapter: Chapter) -> None:
        if _LOCKED_BODY.search(soup.get_text(" ", strip=True)[:400]):
            raise LNException(f"Locked (members-only) chapter: {chapter.url}")
        # site credit stamp, inserted inline in the paragraphs (span.lt-wm)
        for mark in soup.select("span.lt-wm"):
            mark.decompose()
        super().parse_chapter_body(soup, chapter)
