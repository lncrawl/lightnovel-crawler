"""stattuce.blogspot.com (Stattuce) — English translations of Chinese web
novels, Blogger.

One label = one novel. Labels are bilingual ("(<Chinese title>) <English
title> (ENG)", with one label's closing parenthesis truncated on the site)
or English only; the catalog title is the English part and the original is
kept as an alternative title. Catalog, chapter order and titles come from
``BloggerLabelTemplate``; a novel's "/p/<slug>" contents page gives the cover,
author, translator and synopsis, and the site's Ongoing / Completed / Dropped
Novels pages give the status. Translator footnotes ("[1] ...") and translator
notes are content and stay in place; only the Prev / TOC / Next navigation
line closing each post is stripped. Chapters are free posts.
"""

from __future__ import annotations

import logging
import re
from typing import TypedDict

from bs4 import Tag

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

_CJK_RE = re.compile(r"[㐀-鿿豈-﫿]")
_ENG_SUFFIX_RE = re.compile(r"\s*\(ENG\)?\s*$", re.IGNORECASE)
# A nav-only block closing a post ("Prev", "Prev TOC Next", "Prev | Table of Contents").
_NAV_ONLY_RE = re.compile(
    r"(?:prev(?:ious)?|next|toc|table\s+of\s+contents|contents|home|main)"
    r"(?:\s*(?:[\|\-–—·>]|\s+)\s*"
    r"(?:prev(?:ious)?|next|toc|table\s+of\s+contents|contents|home|main))*",
    re.IGNORECASE,
)
# A leading bare chapter-number header ("006", "Chapter 6").
_LEAD_NUMBER_RE = re.compile(r"(?:chapter\s*\d+(?:[.:]\s*)?|\d{1,4})", re.IGNORECASE)
_PROLOGUE_RE = re.compile(r"^prologue\b", re.IGNORECASE)
_CHAPTER_NUM_RE = re.compile(r"\b(?:chapter|chap|ch)\.?\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
# What may follow a novel-title prefix in a post title: a chapter marker.
_CHAPTER_MARK_RE = re.compile(
    r"^(?:chapter|chap|ch)\.?\s*\d"
    r"|^(?:prologue|epilogue|extra|side\s+story|part|episode|bonus)\b",
    re.IGNORECASE,
)
_FIELD_RE = re.compile(r"^(title|author|translator|summary)\s*:\s*(.*)$", re.IGNORECASE)
_SUMMARY_STOP_RE = re.compile(
    r"^if links to the chapters are broken|^ch\d+\b|^prologue$", re.IGNORECASE
)
_STATUS_PAGE_OF = {
    "ongoing novels": NovelStatus.ongoing.value,
    "completed novels": NovelStatus.completed.value,
    "dropped novels": NovelStatus.cancelled.value,
}
_NO_VALUE = {"unknown", "n/a", "na", "none", "-"}


class _ContentsFields(TypedDict):
    title: str
    author: str
    translator: str
    summary_lines: list[str]


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip(" -–—:|")


def _key(text: str) -> str:
    """Comparable novel name: lowercase words, no parenthetical parts."""
    text = re.sub(r"\([^()]*\)?\s*$", "", text or "")
    return " ".join(re.findall(r"\w+", text.lower()))


def _split_titles(text: str) -> tuple[str, str | None]:
    """(English title, original title) from a bilingual title string.

    Handles "(<original>) <English> (ENG)" (including the site's truncated
    "(ENG"), "<original> (<English>)", "<English> (<original>)" and plain
    English titles. A trailing "(ENG)" language tag is never a title.
    """
    title = _clean(text)
    if not title:
        return "", None
    lead = re.match(r"^\(([^()]*)\)\s*(.*)$", title)
    if lead:
        inside, rest = lead.group(1).strip(), _clean(lead.group(2))
        rest = _clean(_ENG_SUFFIX_RE.sub("", rest))
        # "(<original>) (<English>)" — rest still carries its parentheses.
        wrapped = re.match(r"^\(([^()]*)\)?$", rest)
        if wrapped:
            rest = _clean(wrapped.group(1))
        if _CJK_RE.search(inside) and re.search(r"[A-Za-z]", rest):
            return rest, inside
        if re.search(r"[A-Za-z]", inside) and _CJK_RE.search(rest):
            return inside, rest
        return rest or inside, inside if rest else None
    tail = re.match(r"^(.*?)\s*\(([^()]*)\)\s*$", title) or re.match(r"^(.*?)\s*\(([^()]*)$", title)
    if tail:
        before, inside = _clean(tail.group(1)), tail.group(2).strip()
        if inside.upper() == "ENG":
            return before, None
        if _CJK_RE.search(before) and re.search(r"[A-Za-z]", inside):
            return inside, before
        if _CJK_RE.search(inside):
            return _clean(_ENG_SUFFIX_RE.sub("", before)), inside
        # A trailing "(Vol 2)"/"(2000)" is part of the title, not an
        # alternative title: only a CJK-bearing parenthetical is one.
        return _clean(_ENG_SUFFIX_RE.sub("", title)), None
    return _clean(_ENG_SUFFIX_RE.sub("", title)), None


def _join_lines(lines: list[str]) -> str:
    """Join hard-wrapped lines: a line starting lowercase, or following a
    single-character fragment split mid-word, continues the previous line."""
    out: list[str] = []
    for line in lines:
        if not re.search(r"\w", line):
            continue
        if not out:
            out.append(line)
        elif len(out[-1]) == 1:
            out[-1] += line
        elif line[:1].islower():
            out[-1] += " " + line
        else:
            out.append(line)
    return "\n".join(out)


class StattuceCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://stattuce.blogspot.com/"]
    language = "en"
    # Novel pages are titled "<Title> Contents" in the pages feed.
    # A chapter marker must not be followed by a letter: "CH6" and
    # "Chapter 6" cut, "Chasing"/"Christmas" do not. The template's
    # trailing \b cannot express that ("CH6" has no boundary after "ch").
    post_title_chapter_re = re.compile(
        r"\s*(?:[-–—:|~]\s*)?\b(?:chapter|chap|ch|episode|ep|part|prologue"
        r"|epilogue|extra|side story|bonus|book|bab|vol(?:ume)?)\.?(?![A-Za-z])\s*\d*.*$",
        re.IGNORECASE,
    )
    page_title_cut_re = re.compile(
        r"\s*[-–—|:~]+\s*(?:table of contents|toc|index|chapter list|chapters)\s*$"
        r"|\s+~\s+.*$|\s+contents\s*$",
        re.IGNORECASE,
    )

    def label_title(self, label: str) -> str:
        """The template title (novel page or post-title prefix) reduced to its
        English part: a bilingual label yields its English title, while a
        post-title prefix such as "Mom, Happy Birthday" (a label whose English
        part is only "Mom") is kept as the site's posts name the novel."""
        title = re.sub(r"\s+Contents\s*$", "", super().label_title(label), flags=re.IGNORECASE)
        english, _original = _split_titles(title)
        return english or _split_titles(label)[0] or title or label

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        self._strip_chapter_prefixes(novel, label)
        self._fill_from_contents_page(novel, label)
        self._fill_status(novel, label)

    def _strip_chapter_prefixes(self, novel: Novel, label: str) -> None:
        """Post titles are "<Novel title> CH<n>": drop the novel-name prefix
        (and mark a post the site calls a prologue as one)."""
        names = {
            novel.title,
            self.label_title(label),
            _split_titles(label)[0],
            label,
        }
        prefixes = sorted((n for n in names if n), key=len, reverse=True)
        for chapter in novel.chapters:
            title = chapter.title
            for name in prefixes:
                m = re.match(rf"^\s*{re.escape(name)}\s*", title, re.IGNORECASE)
                if not m:
                    continue
                rest = title[m.end() :].lstrip(" -–—:|")
                # Only a chapter marker may follow the prefix: a shorter
                # candidate that is merely the first words of the real
                # (longer) title must not eat into it.
                if rest and _CHAPTER_MARK_RE.match(rest):
                    title = rest
                    break
            chapter.title = title
            if _PROLOGUE_RE.match(title):
                chapter.update(kind="prologue")
        self._sort_by_chapter_number(novel)

    def _sort_by_chapter_number(self, novel: Novel) -> None:
        """Posts uploaded out of order (same-day batches) keep publish order
        in the feed; when every numbered title carries a unique chapter
        number, the number is the reading order. Chapters already marked
        prologue carry no number: they are exempt and pinned first."""
        prologues = [ch for ch in novel.chapters if getattr(ch, "kind", None) == "prologue"]
        numbered = [ch for ch in novel.chapters if getattr(ch, "kind", None) != "prologue"]
        if not numbered:
            return
        nums = [_CHAPTER_NUM_RE.search(ch.title) for ch in numbered]
        if not all(nums):
            return
        values = [float(m.group(1)) for m in nums if m]
        if len(set(values)) != len(values):
            return
        sorted_numbered = [ch for ch, _n in sorted(zip(numbered, values), key=lambda p: p[1])]
        novel.chapters = [*prologues, *sorted_numbered]
        for n, chapter in enumerate(novel.chapters, 1):
            chapter.id = n

    def _contents_slug(self, novel: Novel, label: str) -> str | None:
        """The novel's contents page slug: the page the label's posts link
        to, else the pages-feed page titled with the novel's English title."""
        slug = self.novel_page_slug(label)
        if slug:
            return slug
        wanted = {
            _key(novel.title),
            _key(self.label_title(label)),
            _key(_split_titles(label)[0]),
        }
        for page_slug, page_title in self.pages().items():
            if self.excluded_page_re.search(page_slug.removesuffix(".html")):
                continue
            clean = re.sub(r"\s+Contents\s*$", "", page_title or "", flags=re.IGNORECASE)
            if _key(clean) in wanted:
                return page_slug
        return None

    def _fill_from_contents_page(self, novel: Novel, label: str) -> None:
        """Cover, author, translator, synopsis and original title from the
        "Title: / Author: / Translator: / Summary:" block of the novel's
        contents page, when the novel has one."""
        originals: list[str] = []
        _english, label_original = _split_titles(label)
        if label_original:
            originals.append(label_original)
            novel.alternative_titles = [label_original]
        slug = self._contents_slug(novel, label)
        if not slug:
            alt = [t for t in dict.fromkeys(originals) if t != novel.title]
            if alt:
                novel.alternative_titles = alt
            return
        body = self.raw_soup(f"{self.home_url}p/{slug}").select_one(self.body_selector)
        if body is None:
            return
        img = next(
            (
                self.image_url(i)
                for i in body.select("img")
                if "placeholder" not in str(i.get("src") or "").lower()
                and "noimage" not in str(i.get("src") or "").lower()
            ),
            None,
        )
        if img:
            novel.cover_url = img
        fields = self._contents_fields(body)
        if fields.get("title"):
            english, original = _split_titles(fields["title"])
            if english and sum(ch.isalnum() for ch in english) >= 2:
                novel.title = english
            if original:
                originals.append(original)
        alt = [t for t in dict.fromkeys(originals) if t and t != novel.title]
        if alt:
            novel.alternative_titles = alt
        author = _clean(fields.get("author", "")).strip(" :|")
        if author and len(author) <= 120 and author.lower() not in _NO_VALUE:
            novel.author = author
        translator = _clean(fields.get("translator", "")).strip(" :|")
        if translator and len(translator) <= 80 and translator.lower() not in _NO_VALUE:
            novel.translators = [translator]
        summary = _join_lines(fields.get("summary_lines", []))
        if len(summary) > 20:
            novel.synopsis = summary

    @staticmethod
    def _contents_fields(body: Tag) -> _ContentsFields:
        """The labelled fields of a contents page, allowing a field's value to
        sit on the following line(s) ("Title:\\n<Title>\\n(<original>)")."""
        fields: dict[str, list[str]] = {}
        current = ""
        # Whitespace-only cleaning: _clean would strip the field colons.
        lines = [
            re.sub(r"\s+", " ", x).strip()
            for x in body.get_text("\n", strip=True).split("\n")
            if x.strip()
        ]
        for line in lines:
            if _SUMMARY_STOP_RE.match(line):
                break
            m = _FIELD_RE.match(line)
            if m:
                current = (m.group(1) or "").lower()
                fields[current] = [m.group(2).strip()] if m.group(2).strip() else []
            elif current:
                fields[current].append(line)
        return {
            "title": " ".join(fields.get("title", [])),
            "author": " ".join(fields.get("author", [])),
            "translator": " ".join(fields.get("translator", [])),
            "summary_lines": fields.get("summary", []),
        }

    def _fill_status(self, novel: Novel, label: str) -> None:
        """Status from the site's Ongoing / Completed / Dropped Novels index
        pages, which list each novel by its English title."""
        novel.status = NovelStatus.unknown.value
        statuses = self._index_statuses()
        if not statuses:
            return
        slug = self._contents_slug(novel, label)
        keys = [
            _key(novel.title),
            _key(self.label_title(label)),
            _key(_split_titles(label)[0]),
            _key(label),
        ]
        if slug:
            keys.append(f"slug:{slug.removesuffix('.html')}")
        for key in keys:
            if key and key in statuses:
                novel.status = statuses[key]
                return

    def _index_statuses(self) -> dict[str, str]:
        cache: dict[str, str] = self._cache().setdefault("index_status", {})
        if cache:
            return cache
        try:
            data = self.scraper.get_json(
                f"{self.home_url}feeds/pages/default?alt=json&max-results=500"
            )
        except LNException:  # status is best-effort metadata
            logger.warning("Status index pages unavailable; status left unknown")
            return cache
        for entry in (data.get("feed") or {}).get("entry") or []:
            page_title = _clean(entry.get("title", {}).get("$t", "")).lower()
            status = _STATUS_PAGE_OF.get(page_title)
            if status is None:
                continue
            soup = self.raw_make_soup(entry.get("content", {}).get("$t", ""))
            lines = [_clean(x) for x in soup.get_text("\n", strip=True).split("\n") if _clean(x)]
            for i, line in enumerate(lines):
                lowered = line.lower()
                if "novel contents link" not in lowered and ("no contents page" not in lowered):
                    continue
                title = next(
                    (lines[j] for j in range(i - 1, -1, -1) if lines[j]),
                    "",
                )
                key = _key(_split_titles(title)[0])
                if key:
                    cache[key] = status
                # the line after the link label is the contents page URL
                if i + 1 < len(lines) and "/p/" in lines[i + 1]:
                    slug = lines[i + 1].rsplit("/p/", 1)[-1].removesuffix(".html")
                    cache[f"slug:{slug}"] = status
        if len(cache) < 3:
            logger.warning(
                "Status index pages list only %d novel(s); keeping the "
                "partial status map instead of discarding it",
                len(cache),
            )
        return cache

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter: {chapter.url}")
        for el in body.find_all(["p", "div", "li", "span", "a", "h2", "h3"]):
            text = _clean(el.get_text(" ", strip=True))
            if text and _NAV_ONLY_RE.fullmatch(text):
                el.decompose()
        self._strip_lead_number(body)
        chapter.body = self.cleaner.extract_contents(body)
        return

    @staticmethod
    def _strip_lead_number(body: Tag) -> None:
        """Drop a leading bare chapter-number header ("006"); a titled
        heading ("Chapter 24: Reaching a Cooperation") is content and stays."""
        for el in body.find_all(["p", "div", "h1", "h2", "h3"]):
            text = _clean(el.get_text(" ", strip=True))
            if not text:
                continue
            if _LEAD_NUMBER_RE.fullmatch(text):
                el.decompose()
            break
