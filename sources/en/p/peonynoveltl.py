"""peonynoveltl.blogspot.com (Peony Novel TL) — a solo translator's English
translations of Chinese and Korean BL novels, Blogger, one label per novel.

The label's posts are the chapters. A few older novels also host chapters as
static pages; those page-only storylines are not part of the label feed and
are not read. Status comes from the site's translation index page, which
groups the novels as Ongoing / Completed / Dropped; author and synopsis come
from the novel's page when it carries them (some pages only link the
synopsis on the translator's other blog, which is not read).

Chapter bodies are plain text separated by <br> breaks, with an ad block at
the top and a PREV | NEXT line at the foot.
"""

from __future__ import annotations

import logging
import re
from typing import Any, cast

from bs4 import Tag

from lncrawl.core.models import Chapter, Novel, NovelStatus, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import _CHAPTER_PAGE_RE, BloggerLabelTemplate

logger = logging.getLogger(__name__)

#: genre/type labels that are never novels ("BL Translation", "Mpreg", ...)
_NON_NOVEL_RE = re.compile(r"^(?:bl(?:\s|$)|mpreg$|short story$)", re.IGNORECASE)
#: a text node left over from decomposed nav links ("PREV |", "|", ">")
_NAV_FRAG_RE = re.compile(r"^[\s<>«»|/]*$")
_NAV_LINE_RE = re.compile(r"[^A-Za-z]*(?:prev|previous|next|toc)[^A-Za-z]*", re.IGNORECASE)
_NAV_WORDS = {"prev", "previous", "next", "toc", "synopsis", "chapters", "index"}
#: a "Translated by <site>" credit line inside a chapter body
_CREDIT_RE = re.compile(r"^translated by\s+\S+$", re.IGNORECASE)
#: leading boilerplate of some chapter posts (title / chapter line / pointer
#: to the synopsis page), removed only before the first real paragraph
_LEAD_RES = (
    re.compile(r"^synopsis and character info", re.IGNORECASE),
    re.compile(r"^read here$", re.IGNORECASE),
    re.compile(r"^chapter\s*\d+$", re.IGNORECASE),
)
#: a line that ends the synopsis: the chapter list proper
_CHAPTER_HEAD_RE = re.compile(
    r"^(?:chapter list|list of chapters|table of contents|arc\s+\d|volume\s+\d|\[\s*volume)",
    re.IGNORECASE,
)
#: a chapter-list line with dotted numbering ("Chapter 1.1", "| Chapter 1.2")
_CHAPTER_LINE_RE = re.compile(r"^\|?\s*chapter\b", re.IGNORECASE)
#: "Vol.1" / "Vol 2" in a post title
_VOL_RE = re.compile(r"\bvol\.?\s*(\d+)", re.IGNORECASE)
#: a separator line ending a chapter post's header block
_SEPARATOR_RE = re.compile(r"^[═=\-]{5,}$")
#: header lines of the lead block that precedes a separator
_LEAD_BOILER_RE = re.compile(
    r"^(?:volume\s*\d+|chapter\s*\d+|genre\s*/|gong\s*:|shou\s*:|※|.*\bNSFW\b)"
    r"|.*\bsynopsis and character info\b",
    re.IGNORECASE,
)
#: the index page's status section headings
_STATUS_HEAD_RE = re.compile(r"^(ongoing|completed|complete|dropped)\s*:?$", re.IGNORECASE)
_STATUS_OF = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "dropped": NovelStatus.cancelled.value,
}
_AUTHOR_RE = re.compile(r"^author\s*:\s*(.+)$", re.IGNORECASE)
_NO_VALUE = {"unknown", "n/a", "na", "none", "-"}


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _key(text: str) -> str:
    """Comparable novel name: lowercase words, no parenthetical suffix."""
    text = re.sub(r"\([^()]*\)\s*$", "", text or "")
    return " ".join(re.findall(r"\w+", text.lower()))


class PeonyNovelTlCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://peonynoveltl.blogspot.com/"]
    language = "en"
    excluded_label_re = _NON_NOVEL_RE
    chapter_page_re = _CHAPTER_PAGE_RE
    page_title_cut_re = re.compile(
        r"\s*[-–—|:~]+\s*(?:table of contents|toc|index|chapter list|list of chapters|chapters)\s*$"
        r"|\s+~\s+.*$",
        re.IGNORECASE,
    )

    def label_title(self, label: str) -> str:
        """The template title without a dangling "(Chapter ..." fragment
        left when a chapter page was mistaken for the novel page."""
        title = re.sub(r"\s*\([^()]*$", "", super().label_title(label)).strip(" -")
        return title or label

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        volumes: dict[int, Volume] = {}
        for ch in novel.chapters:
            cut = re.sub(
                rf"^\s*{re.escape(label)}\s*(?:[-–—:|]\s*)?",
                "",
                ch.title,
                flags=re.IGNORECASE,
            )
            title = _clean(cut).strip("() ").strip()
            title = title.rstrip(")") if "(" not in title else title
            vol_m = _VOL_RE.search(title)
            if vol_m:
                volume = int(vol_m.group(1))
                ch.volume = volume
                volumes.setdefault(volume, Volume(id=volume))
                title = _clean(_VOL_RE.sub("", title, count=1)).strip(" -|:")
            ch.title = title or ch.title
        if volumes:
            novel.volumes = [Volume(id=v, title=f"Volume {v}") for v in sorted(volumes)]
        self._fill_status(novel, label)
        slug = self.label_page_slug(label)
        if not slug:
            logger.warning("No novel page for label %s", label)
            return
        body = self.raw_soup(f"{self.home_url}p/{slug}").select_one("div.post-body")
        if body is None:
            logger.warning("No novel page text for %s", label)
            return
        self._fill_author_synopsis(novel, label, body)
        img = body.select_one("img")
        if img is not None:
            src = self.image_url(img)
            if src and "noimage" not in src.lower() and "placeholder" not in src.lower():
                novel.cover_url = src
        tags: list[str] = []
        for e in self.label_posts(label):
            for c in e.get("category", []):
                term = c.get("term", "")
                if (
                    term
                    and term != label
                    and not _NON_NOVEL_RE.search(term)
                    and term not in tags
                    and term.lower() not in self.excluded_labels
                ):
                    tags.append(term)
        if tags:
            novel.tags = tags

    def _fill_author_synopsis(self, novel: Novel, label: str, body: Tag) -> None:
        """Author ("Author: X" line) and the synopsis lines that precede the
        chapter list. Lines pointing at the synopsis on the translator's
        other blog carry no synopsis here."""
        lines = [_clean(x) for x in body.get_text("\n", strip=True).split("\n") if _clean(x)]
        kept: list[str] = []
        for i, line in enumerate(lines):
            m = _AUTHOR_RE.match(line)
            if m:
                name = m.group(1).strip(" :|")
                if name and len(name) <= 120 and name.lower() not in _NO_VALUE:
                    novel.author = name
                continue
            if i <= 1 and not kept:
                # the page's title line (with the original title in brackets)
                continue
            if "synopsis and character info" in line.lower():
                continue
            if (
                _CHAPTER_HEAD_RE.match(line)
                or _CHAPTER_LINE_RE.match(line)
                or re.match(r"^chapter\s*1(?:\s|:|\||$)", line, re.IGNORECASE)
            ):
                break
            if not re.search(r"[0-9A-Za-z]", line):
                continue
            kept.append(line)
        # leading tag lines ("BL/Danmei", "Quick transmigration") are not prose
        dropped = 0
        while kept and dropped < 3:
            first = kept[0]
            if len(first.split()) <= 3 and not re.search(r"[.!?]", first):
                kept.pop(0)
                dropped += 1
            else:
                break
        synopsis = "\n".join(kept).strip()
        # A kept block with no prose line is a chapter list or a pointer to
        # the synopsis on another blog, not a synopsis: leave it empty.
        has_prose = any(len(line) >= 40 and re.search(r"[.!?]", line) for line in kept)
        if synopsis and len(synopsis) > 20 and has_prose:
            novel.synopsis = synopsis

    def _fill_status(self, novel: Novel, label: str) -> None:
        """Status from the translation index page (looked up in the pages
        feed by its title), which lists each novel under Ongoing, Completed
        or Dropped."""
        statuses = self._index_statuses()
        status = statuses.get(_key(label)) or statuses.get(_key(novel.title))
        if status is not None:
            novel.status = status

    def _index_statuses(self) -> dict[str, str]:
        cache = self._cache().setdefault("index_status", {})
        cached: dict[str, str] = cast(dict[str, str], cache)
        if cached:
            return cached
        slug = next(
            (s for s, t in self.pages().items() if _clean(t).lower() == "translation"),
            None,
        )
        if not slug:
            return cached
        body = self.raw_soup(f"{self.home_url}p/{slug}").select_one("div.post-body")
        if body is None:
            return cached
        current: str | None = None
        for node in body.find_all(string=True):
            text = str(node).strip()
            m = _STATUS_HEAD_RE.match(text)
            if m and m.group(1):
                current = _STATUS_OF[m.group(1).lower()]
                continue
            parent = node.parent
            if current is not None and parent is not None and parent.name == "a":
                name = _key(parent.get_text(" ", strip=True))
                if name:
                    cached[name] = current
        if len(cached) < 3:
            logger.warning(
                "Translation index page lists only %d novel(s); keeping the "
                "partial status map instead of discarding it",
                len(cached),
            )
        return cached

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        for el in body.select("script, style, iframe, ins, .googlepublisherads"):
            el.decompose()
        # the PREV | NEXT nav is separate links: drop the links, then the
        # separator fragments and any site credit line
        for a in body.find_all("a"):
            word = re.sub(r"[^a-z]", "", a.get_text(" ", strip=True).lower())
            if word in _NAV_WORDS:
                a.decompose()
        for s in body.find_all(string=True):
            t = _clean(str(s))
            if (
                _CREDIT_RE.match(t)
                or (t and _NAV_FRAG_RE.match(t))
                or (len(t) <= 30 and _NAV_LINE_RE.fullmatch(t))
            ):
                s.extract()
        self._strip_lead_boilerplate(body)
        if not body.get_text(strip=True):
            raise LNException(f"No chapter text left at {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
        return

    @staticmethod
    def _is_boilerplate(t: str) -> bool:
        caps_light = t == t.upper() and sum(c.isalpha() for c in t) >= 4
        return bool(
            caps_light
            or not re.search(r"[0-9A-Za-z]", t)
            or _LEAD_BOILER_RE.search(t)
            or any(pat.match(t) for pat in _LEAD_RES)
        )

    @staticmethod
    def _strip_lead_boilerplate(body: Tag) -> None:
        """Remove the leading header block some posts carry (novel title
        line, a "CHAPTER N" line, an NSFW / synopsis pointer, Genre/Gong/
        Shou lines). Structural rule: the block ends at the first separator
        node (═{5,} or ---) or the first long paragraph (>200 chars),
        whichever comes first. On the separator path every lead node up to
        and including the separator is dropped (the block is a header, not
        story), but only when the separator is early and at least one lead
        node is plainly boilerplate; nothing past the terminator is ever
        extracted. Without a separator, only leading boilerplate nodes are
        dropped, and only when at least two precede the first prose
        paragraph, so a lone chapter subtitle or story opening survives."""
        nodes: list[tuple[Any, str]] = []
        for s in body.find_all(string=True):
            t = _clean(str(s))
            if t:
                nodes.append((s, t))
        sep_idx = next(
            (i for i, (_s, t) in enumerate(nodes) if _SEPARATOR_RE.match(t)),
            None,
        )
        long_idx = next((i for i, (_s, t) in enumerate(nodes) if len(t) > 200), None)
        if (
            sep_idx is not None
            and sep_idx <= 25
            and (long_idx is None or sep_idx < long_idx)
            and all(len(t) <= 200 for _s, t in nodes[:sep_idx])
            and any(PeonyNovelTlCrawler._is_boilerplate(t) for _s, t in nodes[:sep_idx])
        ):
            for s, _t in nodes[: sep_idx + 1]:
                s.extract()
            return
        lead: list[tuple[Any, str]] = []
        boilerplate = False
        for s, t in nodes:
            if _SEPARATOR_RE.match(t):
                break
            is_boiler = PeonyNovelTlCrawler._is_boilerplate(t)
            if len(t) > 200 or (re.search(r"[.!?]", t) and not is_boiler):
                break
            if len(t) > 80 and not is_boiler:
                break
            lead.append((s, t))
            boilerplate = boilerplate or is_boiler
        if boilerplate and len(lead) >= 2:
            for s, _t in lead:
                s.extract()
