"""cetranslation.blogspot.com — English translations (from Chinese and Japanese
sources), Blogger.

One label = one novel. Catalog, titles and chapter fetching come from
``lncrawl.templates.blogger.BloggerLabelTemplate``; this module adds:

- Non-novel labels (generic words: translations, general, fan art, news...)
  are excluded by site-level regex.
- Posts that are not prose chapters are skipped by content: no text, or images
  with under ``_MIN_PROSE_WORDS`` words (fan art, image-only manga pages).
  Announcements, summaries, reviews and progress reports are skipped by title.
- A part whose text is contained in a later compiled "(completed)" post is
  dropped, so the same text is not read twice.
- Site chrome (previous/next, "Thank you for reading", version and separator
  lines) is stripped. Translator and editor credit lines are removed from the
  body and recorded in ``translators`` / ``editors``. Translator's notes stay.
"""

from __future__ import annotations

import logging
import re
from typing import Any, NamedTuple, cast
from urllib.parse import quote

from bs4 import BeautifulSoup

from lncrawl.core.models import Chapter, Novel, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import (
    _CHAPTER_PAGE_RE,
    BloggerLabelTemplate,
    _alt_link,
    _publish_order,
)

logger = logging.getLogger(__name__)

_MAX_PAGES = 40
# A post with images and fewer words than this is not a prose chapter.
_MIN_PROSE_WORDS = 120
# Duplicate check: text of a part compared against a longer compiled post.
_DUP_SKIP = 300
_DUP_LEN = 200

_EXCLUDED_LABEL_RE = re.compile(
    r"^(?:translations?|general|content|contents|news|blog|announcements?|"
    r"fan ?art|fan ?fic(?:tion)?|art|manga|misc|miscellaneous|other|projects?|"
    r"reviews?)$",
    re.IGNORECASE,
)
_TITLE_TAG_RE = re.compile(r"^\s*\[[^\]]{1,40}\]\s*")

# Site chrome, inside text nodes: separator runs, version and nav lines.
_CHROME_INLINE_RE = re.compile(
    r"\*{10,}|-{10,}|―{5,}|─{5,}|=\s*=\s*=\s*=+"
    r"|thank you for reading~*|feel free to leave comments[^.~!?]*[.~!?]*"
    r"|version\s*[:：]\s*[\d.]+|<\s*previous\s+next\s*>|\bprevious\s+next\b"
    r"|^[\s<>\xa0]+$|^\s*next\s*>\s*$",
    re.IGNORECASE,
)

# Credit spans: "Translated : Name", "Edited : A, B", "Last reviewed: Name".
# The name ends before the next credit, the version line, or a separator.
_CREDIT_INLINE_RE = re.compile(
    r"(?P<role>translat(?:ed|or)|edited|editor|proofread(?:er|ing)?|(?:last\s+)?reviewed)"
    r"(?:\s+by)?\s*[:：]\s*(?P<name>[^:*\n]{1,60}?)"
    r"(?=\s*(?:translated|edited|editor|proofread|last\s+reviewed|version|\*{3,}|$|\n))",
    re.IGNORECASE,
)
_SUFFIX_CREDIT_RE = re.compile(
    r"(?P<name>[^\n().:*]{1,40}?)\s*\((?P<role>translator|editor|proofreader)\)",
    re.IGNORECASE,
)


_EDITION_RE = re.compile(r"\bv\d+\b", re.IGNORECASE)
# "Chapter 2.01" (arc 2, part 01) or "Chapter 2" (arc 2, no part number).
_ARC_RE = re.compile(r"\bchapter\s*(\d+)(?:\.(\d+))?\b", re.IGNORECASE)


class _Part(NamedTuple):
    arc: int
    number: str
    name: str
    edition: str


def _part_of(title: str) -> _Part | None:
    """Identify a chapter title as (arc, part number, part name, edition tag).
    The edition is the "v2" style tag of a bracketed series tag. Titles with no
    chapter number return None and are never merged with another post."""
    tag = _TITLE_TAG_RE.match(title)
    ed = _EDITION_RE.search(tag.group(0)) if tag else None
    rest = _TITLE_TAG_RE.sub("", title)
    m = _ARC_RE.search(rest)
    if not m:
        return None
    name = re.sub(r"\W+", "", (rest[: m.start()] + " " + rest[m.end() :]).lower())
    if not name:
        return None
    return _Part(int(m.group(1)), m.group(2) or "", name, ed.group(0).lower() if ed else "")


def _edition_of(title: str) -> str:
    """The "v3" tag of a bracketed series tag ("[Mushi Uta v3 ]"), or ""."""
    tag = _TITLE_TAG_RE.match(title)
    ed = _EDITION_RE.search(tag.group(0)) if tag else None
    return ed.group(0).lower() if ed else ""


def _collapse_editions(parts: list[tuple[str, str]]) -> list[tuple[str, str, str]]:
    """One entry per part, at its first position, with the latest edition's link and tag."

    A part is (arc, name): the same chapter is re-posted for each edition, and
    its number can change between editions. A name that one edition uses for
    two numbered chapters of one arc ('The Others') is a generic name, so the
    number joins the key and such chapters stay apart.
    """
    infos = [_part_of(title) for title, _ in parts]
    numbers: dict[tuple[Any, ...], set[Any]] = {}
    for p in infos:
        if p:
            numbers.setdefault((p.arc, p.name, p.edition), set()).add(p.number)
    generic = {(a, n) for (a, n, _), nums in numbers.items() if len(nums) > 1}

    keys: list[tuple[Any, ...]] = []
    for i, p in enumerate(infos):
        if p is None:
            keys.append(("unnumbered", i))
        elif (p.arc, p.name) in generic:
            keys.append((p.arc, p.name, p.number))
        else:
            keys.append((p.arc, p.name))

    first: dict[tuple[Any, ...], int] = {}
    title_of: dict[tuple[Any, ...], str] = {}
    last: dict[tuple[Any, ...], tuple[str, str]] = {}
    for i, ((title, link), k) in enumerate(zip(parts, keys)):
        first.setdefault(k, i)
        title_of.setdefault(k, title)
        last[k] = (title, link)
    return [
        (title_of[k], last[k][1], _edition_of(last[k][0]))
        for k in sorted(first, key=lambda k: first[k])
    ]


def _add(items: list[str], names: str) -> None:
    """Add each name of a credit ("Akios, Skat", "A & B") once."""
    for name in re.split(r",|&|\band\b", names):
        name = re.sub(r"\s+", " ", name).strip(" .,;")
        if name and name not in items:
            items.append(name)


class CeTranslationCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://cetranslation.blogspot.com/"]
    language = "en"
    chapter_page_re = _CHAPTER_PAGE_RE

    excluded_label_re = _EXCLUDED_LABEL_RE
    # Index pages ("Main/Content Page"), commentary and site notices are not chapters.
    skip_title_re = re.compile(
        r"^\s*(announcement|notice|index|table of contents|summary|review|news|"
        r"progress report|content|intro(?:duction)?|about|faq|more details|chit-?chat|"
        r"thoughts|proofs?|random|picked up)\b"
        r"|\b(?:main|content) (?:page|/ ?content)\b|\bmain/content\b|\bpicked up\b"
        r"|\b(?:summary|teaser|snippet|impression|rework)\b",
        re.IGNORECASE,
    )

    # -- catalog ------------------------------------------------------- #

    def list_labels(self) -> list[str]:
        """Labels with at least one prose post among their first 25 (a label of
        only commentary or index posts is not a novel)."""
        labels = super().list_labels()
        probes = {x: self._probe(x) for x in labels}
        ok = sorted((x for x in labels if probes[x][0]), key=lambda x: -len(probes[x][1]))
        # The same posts under two labels ("Oreimo" / "OreImo", a Japanese alias):
        # keep the label with more posts, drop one that mostly repeats it.
        kept: list[str] = []
        seen: set[Any] = set()
        for x in ok:
            urls = probes[x][1]
            if urls and len(urls & seen) * 2 >= len(urls):
                continue
            kept.append(x)
            seen |= urls
        return kept

    def _probe(self, label: str) -> tuple[Any, ...]:
        """(has at least three chapter posts, post links of the first 25 posts)."""
        cache = self._cache().setdefault("probe", {})
        if label not in cache:
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/default/-/{quote(label, safe='')}"
                "?alt=json&max-results=25"
            )
            hits = 0
            urls = set()
            for e in (data.get("feed", {}) or {}).get("entry") or []:
                link = _alt_link(e)
                if link:
                    urls.add(link)
                if self._is_chapter(e.get("title", {}).get("$t", ""), e):
                    hits += 1
            cache[label] = (hits >= 3, urls)
        return cast(tuple[Any, ...], cache[label])

    def _is_chapter(self, title: str, entry: dict[str, Any]) -> bool:
        """A chapter has a chapter marker in its title (chapter, part, episode,
        prologue, volume...) and prose in its body. Commentary has neither.
        """
        if self.skip_title_re.search(title.strip()):
            return False
        if not self.post_title_chapter_re.search(title):
            return False
        return self._is_prose(self.raw_make_soup(entry.get("content", {}).get("$t", "")))

    def label_title(self, label: str) -> str:
        """The base title without bracket tags and a trailing version ("[Series v4 ]")."""
        title = super().label_title(label)
        title = _TITLE_TAG_RE.sub(" ", title)
        title = re.sub(r"\s+\[[^\]]*\]\s*$", "", title)
        title = re.sub(r"\s+v\d+\s*$", "", title, flags=re.IGNORECASE)
        # A cut post title can leave a volume token ("V. 1,") or an open bracket.
        title = re.sub(r"\s*\bV\.?\s*\d+\b[,\s]*$", "", title, flags=re.IGNORECASE)
        title = re.sub(r"[\s,(\[\-–—:]+$", "", re.sub(r"\s+", " ", title)).strip()
        unbalanced = (
            title.count('"') % 2
            or title.count("(") != title.count(")")
            or title.count("[") != title.count("]")
        )
        return label if (not title or unbalanced) else title

    def _full_entries(self, label: str) -> list[dict[str, Any]]:
        """Full-content label feed (50 per request), with the post bodies."""
        entries: list[dict[str, Any]] = []
        seen = set()
        total: int | None = None
        start = 1
        for _ in range(_MAX_PAGES):
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/default/-/{quote(label, safe='')}"
                f"?alt=json&max-results=50&start-index={start}"
            )
            feed = data.get("feed", {})
            if total is None:
                total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            batch = feed.get("entry") or []
            new = 0
            for e in batch:
                link = _alt_link(e)
                if link and link not in seen:
                    seen.add(link)
                    entries.append(e)
                    new += 1
            if not batch or new == 0 or (total and len(seen) >= total):
                break
            start += len(batch)
        else:
            logger.warning("Stopped after %d pages of label %s", _MAX_PAGES, label)
        return entries

    @staticmethod
    def _is_prose(soup: BeautifulSoup) -> bool:
        words = len(soup.get_text(" ", strip=True).split())
        if words == 0:
            return False
        return not (soup.find("img") and words < _MIN_PROSE_WORDS)

    @staticmethod
    def _norm(text: str) -> str:
        return re.sub(r"\W+", " ", text.lower()).strip()

    # -- novel --------------------------------------------------------- #

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        label = self.novel_label()
        novel.title = self.label_title(label)
        novel.translators = []
        novel.editors = []

        entries = self._full_entries(label)
        entries.sort(key=_publish_order)

        candidates: list[Any] = []  # (title, link, norm text)
        seen = set()
        skipped = {"title": 0, "not prose": 0}
        for e in entries:
            title = e.get("title", {}).get("$t", "").strip()
            link = _alt_link(e)
            if not link or link in seen:
                continue
            seen.add(link)
            if self.skip_title_re.search(title):
                skipped["title"] += 1
                continue
            soup = self.raw_make_soup(e.get("content", {}).get("$t", ""))
            if not self.post_title_chapter_re.search(title) or not self._is_prose(soup):
                skipped["not prose"] += 1
                continue
            text = self._norm(soup.get_text(" ", strip=True))
            candidates.append((title, link, text))

        # A part whose text sits inside a longer compiled post is a duplicate.
        kept: list[Any] = []
        dup = 0
        for i, (title, link, text) in enumerate(candidates):
            probe = text[_DUP_SKIP : _DUP_SKIP + _DUP_LEN]
            if len(probe) == _DUP_LEN and any(
                probe in other and len(other) > len(text)
                for j, (_, _, other) in enumerate(candidates)
                if j != i
            ):
                dup += 1
                continue
            kept.append((title, link))

        # The same chapter re-posted for each edition (v2, v3, v4): one entry, latest link.
        before = len(kept)
        kept = _collapse_editions(kept)
        dup += before - len(kept)

        # The edition tag is the volume ("[Mushi Uta v3 ]"); an untagged post takes the previous one's.
        # Chapters are grouped by volume, keeping publish order within each.
        rows: list[Any] = []
        cur = 1
        for title, link, ed in kept:
            cur = int(ed[1:]) if ed else cur
            rows.append((cur, _TITLE_TAG_RE.sub("", title).strip() or title, link))
        rows.sort(key=lambda r: r[0])
        numbers = sorted({r[0] for r in rows})
        ids = {n: i for i, n in enumerate(numbers, 1)}
        novel.volumes = [Volume(id=ids[n], title=f"Volume {n}") for n in numbers]
        for n, title, link in rows:
            novel.chapters.append(
                Chapter(id=len(novel.chapters) + 1, title=title, url=link, volume=ids[n])
            )
        logger.info(
            "%s: %d chapter(s); skipped %d by title, %d not prose, %d duplicate part(s)",
            label,
            len(novel.chapters),
            skipped["title"],
            skipped["not prose"],
            dup,
        )
        if not novel.chapters:
            raise LNException(f"No prose posts under label {label}")

    # -- chapter ------------------------------------------------------- #

    def _clean_text(self, text: str) -> str:
        """Record credits found in a text node and return it without them.

        Credits often share a paragraph with story text ("Translated : Wing
        Edited : Akios"), so this works on spans, not whole nodes.
        """
        text = _CREDIT_INLINE_RE.sub(" ", text)
        text = _SUFFIX_CREDIT_RE.sub(" ", text)
        return _CHROME_INLINE_RE.sub(" ", text)

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")

        text = body.get_text(" ", strip=True)
        if self.locked_re and self.locked_re.search(text):
            raise LNException(f"Locked chapter: {chapter.url}")

        # Previous/next links to neighbouring posts are navigation, not text.
        for a in body.find_all("a"):
            if a.get_text(strip=True).lower() in ("previous", "next"):
                a.decompose()
        for string in list(body.find_all(string=True)):
            cleaned = self._clean_text(str(string))
            if cleaned != str(string):
                string.replace_with(cleaned)
        chapter.body = self.cleaner.extract_contents(body)
        return
