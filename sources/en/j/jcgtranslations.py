"""jcgtranslations.blogspot.com: Blogger translation blog, built on BloggerLabelTemplate.

Labels are opaque codes (one per novel). A label counts as a novel when its posts
link to a novel page of the site (``/p/<slug>.html``); the page's title is the novel
title. Non-novel pages (Completed, Ongoing Translations, Privacy Policy) are not
linked from chapter posts, so they are not listed.

Translator notes are kept, but the sponsor promo they carry (Ko-fi and Patreon
thanks, early-release-for-a-donation lines) is removed.
"""

from __future__ import annotations

import re
from typing import Any

from bs4 import BeautifulSoup

from lncrawl.core.models import Chapter
from lncrawl.templates.blogger import BloggerLabelTemplate

# A sponsor promo line or clause: Ko-fi, Patreon or a Discord invite.
_PROMO_RE = re.compile(r"ko-?fi|\bkofi\b|patreon\.com|discord\.gg", re.IGNORECASE)
# A sponsor sentence inside a note: also covers the paid-chapter and donation wording.
_SPONSOR_SENTENCE_RE = re.compile(
    r"ko-?fi|\bkofi\b|patreon|discord\.gg|\badvanced (?:bulk )?chapters?\b|\bdonations?\b"
    r"|^\s*(?:thanks|thank you)[.!~]*\s*$|thank (?:you|s) (?:for|so much for) (?:reading|your support)"
    r"|i appreciate the support|^hi (?:guys|everyone)\b",
    re.IGNORECASE,
)
# The note's label ("Note :", "T/N :"), kept in front of the remaining note text.
_NOTE_LABEL_RE = re.compile(r"^((?:t/n|tl note|notes?|tln)\s*:\s*)", re.IGNORECASE)
# The promo part of a note that also says something else: ", thanks to X's support on Ko-Fi".
_PROMO_PART_RE = re.compile(
    r"[,\s]*(?:thanks?(?:\s+to)?|thank you|big thanks to|courtesy of|dedicating this chapter)"
    r"[^,.;!?…]*?(?:ko-?fi|kofi|patreon|discord\.gg)(?:\s*(?:page|donation|support))?[.!?…]?",
    re.IGNORECASE,
)
# The promo stub a cleaned note can start with ("Early chapter release,").
_STUB_RE = re.compile(
    r"^(?:(?:early|extra|bonus|advanced)\s+(?:chapter\s+)?release[s]?)\b\s*(?:[,!.;:]\s*)?",
    re.IGNORECASE,
)
# Leading kaomoji left in front of the first sentence a promo removal exposed.
_DECOR_RE = re.compile(r"^[^A-Za-z\u4e00-\u9fff]*")
# Only a translator note is short; a story paragraph is not.
_SHORT_NOTE = 500


def _clean_note(text: str) -> str:
    """A translator note without its sponsor promo, or "" when nothing else is left."""
    label = ""
    m = _NOTE_LABEL_RE.match(text)
    if m:
        label, text = m.group(1), text[m.end() :]
    kept: list[Any] = []
    for sentence in re.split(r"(?<=[.!?…])\s+", text):
        if not _SPONSOR_SENTENCE_RE.search(sentence):
            kept.append(sentence)
            continue
        rest = _PROMO_PART_RE.sub("", sentence, count=1).strip()
        if rest and not _SPONSOR_SENTENCE_RE.search(rest):
            kept.append(rest)
    out = " ".join(kept).strip()
    out = _STUB_RE.sub("", out, count=1)
    out = _DECOR_RE.sub("", out)
    out = re.sub(r"\s*[,;:]\s*(?=[.!?…]|$)", "", out)
    out = re.sub(r"\s{2,}", " ", out).strip()
    if sum(ch.isalnum() for ch in out) < 3:
        return ""
    if re.search(r"\w$", out) and re.search(r"[.!?…]\s*$", text):
        out += "."
    return label + out


def _strip_sponsor_notes(body: str) -> str:
    """Remove the sponsor promo from the translator notes of a cleaned chapter body."""
    soup = BeautifulSoup(body or "", "html.parser")
    changed = False
    for tag in list(soup.find_all(recursive=False)):
        text = " ".join(tag.get_text(" ").split())
        if not text or len(text) > _SHORT_NOTE or not _PROMO_RE.search(text):
            continue
        note = _clean_note(text)
        changed = True
        if note:
            tag.string = note
        else:
            tag.decompose()
    return str(soup) if changed else body


class JcgTranslationsCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://jcgtranslations.blogspot.com/"]
    language = "en"
    require_novel_page = True

    def initialize(self) -> None:
        super().initialize()
        # Navigation line and separator rule closing each chapter body, with or
        # without markup around the parts ("<strike>Previous Chapter</strike> | TOC | Next Chapter").
        self.cleaner.bad_text_regex.add(
            r"^\s*(?:<[^>]+>\s*)*Previous Chapter\s*(?:<[^>]+>\s*)*\|\s*"
            r"(?:<[^>]+>\s*)*(?:TOC|Table of Contents)\s*\|\s*(?:<[^>]+>\s*)*Next Chapter\s*"
            r"(?:<[^>]+>\s*)*$"
        )
        self.cleaner.bad_text_regex.add(r"^\s*_{5,}\s*$")
        # A bare table-of-contents link line.
        self.cleaner.bad_text_regex.add(r"^\s*(?:TOC|Table of Contents)\s*$")
        # Ko-fi support button paragraph (image only, so matched by its link).
        self.cleaner.bad_css.add('p:has(a[href*="ko-fi.com"])')

    def download_chapter(self, chapter: Chapter) -> None:
        super().download_chapter(chapter)
        chapter.body = _strip_sponsor_notes(chapter.body or "")
