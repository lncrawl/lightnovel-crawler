"""wntranslationsforfun.blogspot.com (JP Translations for fun): English
translations of Japanese web/light novels, Blogger.

One label = one novel, chapters from the label feed (``BloggerLabelTemplate``).
The site's labels mix novel titles with short tag labels ("LN", "Sakura",
"Strongest"), so the catalog keeps a label that is a static novel page's
exact title or a word-prefix of it (the longest such label per page), and
then rescues a page still unclaimed when the label's posts link to it
(the template's ``novel_page_slug`` evidence, host-cached with the
template's label/page caches; one label per page and per edition-
normalised title, so cross-novel tags whose posts link no single novel
page stay out). Some rescued novels' chapters live off-site and aren't
read (e.g. Jack-of-all-trades chapters on jptranslation5.wordpress.com);
posts that only point at an off-site Doc — a short "link for …" stub
with Drive and novel-page links — are skipped at list time instead.
Novel pages (``/p/<slug>.html``) give the cover, author, status and
synopsis. Post titles carry "Volume N Chapter M part P": volumes and
reading order come from them, and the novel-name prefix is stripped.
Illustrations/EPUB posts are not chapters. Bodies live in the custom
theme's ``#reader-content``; its leading chapter heading is dropped.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import quote

from lncrawl.core.models import Chapter, Novel, NovelStatus, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

_VOLUME_RE = re.compile(r"\bVolume\s+(\d+)\b", re.IGNORECASE)
_SYNOPSIS_HEAD_RE = re.compile(r"^Synopsis\s*[:;]?\s*$", re.IGNORECASE)
_META_LABEL_RE = re.compile(
    r"^(?:Author|Illustrator|Publisher|Status|Translator)\s*:", re.IGNORECASE
)
_SYNOPSIS_END_RE = re.compile(
    r"^(?:Volume\s+\d+\s*$|Index\s*$|Illustrations?\s*$|Table of Contents\s*$"
    r"|Contents\s*$|Chapter\s+\d+\b|Prologue\s*$|Epilogue\s*$)|" + _META_LABEL_RE.pattern,
    re.IGNORECASE,
)
_TITLE_TOKEN_RE = re.compile(r"[A-Za-z0-9']+")
# An off-site pointer stub: a few words pointing at a Google Doc, with
# Drive and novel-page (Toc) links and no prose of its own.
_DOC_LINK_RE = re.compile(r"\bhere\s+is\s+the\s+(?:doc\s+)?link\s+for\b", re.IGNORECASE)
_DRIVE_HREF_RE = re.compile(r"(?:drive|docs)\.google\.com", re.IGNORECASE)
_NOVEL_PAGE_HREF_RE = re.compile(r"(?:^|/)p/[^\"'#?<>\s/]+\.html", re.IGNORECASE)
_VOLUME_LEAD_RE = re.compile(r"^\s*Volume\s+\d+\s*[-–—:]?\s*", re.IGNORECASE)
_CHAPTER_NUM_RE = re.compile(
    r"\bChapter\s+(\d+)(?:\s*[-–—]?\s*Part\s*(\d+|One|Two|Three|Four|Five"
    r"|Six|Seven|Eight|Nine|Ten))?",
    re.IGNORECASE,
)
_EDITION_SUFFIX_RE = re.compile(r"\s*(?:\((?:LN|WN)\)|(?:LN|WN))\s*$", re.IGNORECASE)
_PART_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
# Site-marked extras and the record kind they map to.
_KIND_WORDS = (
    (re.compile(r"^prologue\b", re.IGNORECASE), "prologue"),
    (re.compile(r"^epilogue\b", re.IGNORECASE), "epilogue"),
    (
        re.compile(
            r"^(?:afterword|short story|interlude|ss|extra|bonus|side story)\b",
            re.IGNORECASE,
        ),
        "side",
    ),
)


def _words(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[a-z0-9]+", (text or "").lower()))


def _norm_title(text: str) -> tuple[str, ...]:
    """Title words without a trailing edition token ("(LN)"/"WN")."""
    words = list(_words(text))
    while words and words[-1] in ("ln", "wn"):
        words.pop()
    return tuple(words)


def _norm_token(token: str) -> str:
    """Lowercase alphanumerics only (apostrophes dropped), trailing "s" cut."""
    word = re.sub(r"[^a-z0-9]", "", token.lower())
    return word[:-1] if len(word) > 1 and word.endswith("s") else word


def _token_prefix_end(title: str, prefix: str) -> int | None:
    """Char index in `title` just past `prefix`'s tokens, or None.

    Tokens compare normalised, so "Assassins Pride", "Assassin Pride"
    and "Assassin's Pride" all match a novel titled "Assassin Pride".
    """
    want = [w for w in (_norm_token(t) for t in _TITLE_TOKEN_RE.findall(prefix)) if w]
    spans = list(_TITLE_TOKEN_RE.finditer(title))
    if not want or len(spans) < len(want):
        return None
    if [_norm_token(m.group()) for m in spans[: len(want)]] != want:
        return None
    return spans[len(want) - 1].end()


def _order_key(title: str) -> tuple[float, float] | None:
    """(chapter, part) sort key of a cleaned title, or None when unnumbered.

    Prologues sort before chapter 1 and epilogue-like extras after the last
    numbered chapter, by position among themselves.
    """
    low = title.lower()
    if low.startswith("prologue"):
        return (0.0, 0.0)
    m = _CHAPTER_NUM_RE.search(title)
    if m:
        part = m.group(2)
        pv = int(part) if part and part.isdigit() else _PART_WORDS.get((part or "").lower(), 0)
        return (float(m.group(1)), float(pv))
    if re.match(r"(?:epilogue|afterword|short story|interlude|ss|extra|bonus)\b", low):
        return (999999.0, 0.0)
    return None


class WNTranslationsForFunCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://wntranslationsforfun.blogspot.com/"]
    language = "en"
    excluded_labels = BloggerLabelTemplate.excluded_labels | {
        "ln",
        "wn",
        "fantasy",
    }
    skip_title_re = re.compile(
        r"^\s*(announcement|notice|index|table of contents)\b"
        r"|(?:\bEPUB|\bIllustrations?)\s*$",
        re.IGNORECASE,
    )
    body_selector = (
        "#reader-content, div.post-body.entry-content, div.post-body, .entry-content, .prose"
    )
    # Full-content feed at list time, so Doc-link pointer stubs are
    # skipped there instead of surfacing as near-empty bodies later.
    skip_locked_in_feed = True

    # -- catalog ------------------------------------------------------- #

    def _label_pages(self) -> dict[str, tuple[str, str]]:
        """Label -> (page slug, page title) for labels naming a novel page.

        Tier 1: a label names a page when its words equal the page title's
        words or are a prefix of them (2+ words); the longest such label
        wins per page. Tier 2 rescues each page still unclaimed when the
        label's posts link to that page (``novel_page_slug`` evidence):
        shorthand labels ("Wise Man", "[WN] Exiled Alchemist…") whose
        posts carry the novel-page link. One label per page and per
        edition-normalised title in both tiers, so a cross-novel tag whose
        posts link no page ("Strongest") and an edition duplicate of an
        already-claimed page stay out. The mapping lives in the template's
        per-host cache (with its label-posts/slug caches), so browse does
        not refetch the label feeds on every call.
        """
        cache = self._cache()
        cached: dict[str, tuple[str, str]] | None = cache.get("label_pages")
        if cached is not None:
            return cached
        labels = BloggerLabelTemplate.list_labels(self)
        pages = self.pages()
        chosen: dict[str, tuple[str, str]] = {}
        claimed_slugs: set[str] = set()
        claimed_norms: set[tuple[str, ...]] = set()
        for slug, title in pages.items():
            if self.excluded_page_re.search(slug.removesuffix(".html")):
                continue
            page_words = _norm_title(title)
            best: tuple[int, int, str] | None = None
            for label in labels:
                label_words = _norm_title(label)
                if not label_words:
                    continue
                if label_words == page_words:
                    cand = (2, len(label_words), label)
                elif len(label_words) >= 2 and page_words[: len(label_words)] == (label_words):
                    cand = (1, len(label_words), label)
                else:
                    continue
                if best is None or cand[:2] > best[:2]:
                    best = cand
            if best is not None and best[2] not in chosen:
                chosen[best[2]] = (slug, title)
                claimed_slugs.add(slug)
                claimed_norms.add(page_words)
        for label in labels:
            if label in chosen:
                continue
            page_slug = super().novel_page_slug(label)
            if not page_slug or page_slug in claimed_slugs:
                continue
            page_title = pages.get(page_slug)
            if not page_title or self.excluded_page_re.search(page_slug.removesuffix(".html")):
                continue
            if _norm_title(page_title) in claimed_norms:
                continue
            chosen[label] = (page_slug, page_title)
            claimed_slugs.add(page_slug)
            claimed_norms.add(_norm_title(page_title))
        cache["label_pages"] = chosen
        return chosen

    def list_labels(self) -> list[str]:
        return list(self._label_pages())

    def label_title(self, label: str) -> str:
        hit = self._label_pages().get(label)
        if hit:
            title = _EDITION_SUFFIX_RE.sub("", self._clean_page_title(hit[1]))
            return title.strip()
        return super().label_title(label)

    # -- novel --------------------------------------------------------- #

    def _is_locked_entry(self, entry: dict[str, Any]) -> bool:
        """Locked posts, plus off-site Doc-link pointer stubs.

        A stub is under 50 words of text ("Here is the Doc link for …" /
        "Here is the link for …") carrying both a Drive/Docs href and a
        novel-page (Toc) href: the chapter text itself lives off-site.
        """
        content = entry.get("content", {}).get("$t", "")
        if not content:
            return False
        soup = self.raw_make_soup(content)
        text = soup.get_text(" ", strip=True)
        if self.locked_re and self.locked_re.search(text):
            return True
        if len(text.split()) >= 50 or not _DOC_LINK_RE.search(text):
            return False
        hrefs = [str(a.get("href") or "") for a in soup.find_all("a", href=True)]
        if not any(_DRIVE_HREF_RE.search(h) for h in hrefs):
            return False
        if not any(_NOVEL_PAGE_HREF_RE.search(h) for h in hrefs):
            return False
        logger.info(
            "Skipped off-site Doc-link pointer stub %r",
            entry.get("title", {}).get("$t", ""),
        )
        return True

    def _cleanup_chapters(self, novel: Novel, label: str) -> None:
        """Strip the novel prefix, set volumes/kinds, restore reading order."""
        prefixes = [p for p in (novel.title, label) if p]
        current_volume = 1
        volumes: set[int] = set()
        kept: list[Chapter] = []
        for chapter in novel.chapters:
            title = chapter.title.strip()
            for prefix in prefixes:
                end = _token_prefix_end(title, prefix)
                if end is None:
                    continue
                remainder = title[end:].lstrip(" -–—:|~").strip()
                if remainder:
                    title = remainder
                break
            m = _VOLUME_RE.search(title)
            if m:
                current_volume = int(m.group(1))
            title = _VOLUME_LEAD_RE.sub("", title).strip()
            if not title:
                # Bare volume heading ("Volume N" only): no chapter to
                # keep, and keeping it would invent a phantom volume.
                continue
            chapter.volume = current_volume
            volumes.add(current_volume)
            for pattern, kind in _KIND_WORDS:
                if pattern.search(title):
                    chapter.update(kind=kind)
                    break
            chapter.title = title
            kept.append(chapter)
        novel.chapters = kept
        # Numbered chapters go in (volume, chapter, part, publish index)
        # order within the slots they occupy, so volumes stay grouped and
        # prologues/extras stay in their own volume; unnumbered extras keep
        # their publish position.
        slots = [
            (i, c.volume, key)
            for i, c in enumerate(novel.chapters)
            if (key := _order_key(c.title)) is not None
        ]
        if slots:
            ordered = [
                novel.chapters[i]
                for i, _, _ in sorted(slots, key=lambda s: (s[1], s[2][0], s[2][1], s[0]))
            ]
            for (i, _, _), chapter in zip(slots, ordered):
                novel.chapters[i] = chapter
        for i, chapter in enumerate(novel.chapters, 1):
            chapter.id = i
        # A lone non-first volume (e.g. only Volume 2 posts) must not leave
        # the template's default empty Volume 1 behind it.
        if volumes and volumes != {1}:
            novel.volumes = [Volume(id=v, title=f"Volume {v}") for v in sorted(volumes)]

    def _parse_tags(self, novel: Novel, label: str) -> None:
        """Tags from the chapter feed's per-post category labels, minus the
        title label, the site umbrellas (LN/WN/Fantasy) and format labels."""
        try:
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/summary/-/{quote(label, safe='')}"
                f"?alt=json&max-results=150"
            )
        except LNException:
            logger.warning("Tag feed unavailable for label %s", label)
            return
        excluded = {x.lower() for x in self.excluded_labels} | {
            "epub",
            "illustration",
            "illustrations",
            label.lower(),
            novel.title.lower(),
        }
        tags: list[str] = []
        seen: set[str] = set()
        for entry in (data.get("feed", {}) or {}).get("entry") or []:
            for cat in entry.get("category", []) or []:
                term = (cat.get("term", "") or "").strip()
                if term and term.lower() not in excluded and term.lower() not in seen:
                    seen.add(term.lower())
                    tags.append(term)
        if tags:
            novel.tags = tags

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        """Cover, author, status and Synopsis from the novel page; volumes
        from post titles."""
        novel.status = NovelStatus.unknown.value
        self._cleanup_chapters(novel, label)
        self._parse_tags(novel, label)
        hit = self._label_pages().get(label)
        slug = hit[0] if hit else self.label_page_slug(label)
        if not slug:
            return
        soup = self.raw_soup(f"{self.home_url}p/{slug}")
        root = soup.select_one("#reader-content, div.post-body, article.post-content") or soup
        img = root.select_one("img")
        og = soup.select_one('meta[property="og:image"]')
        if img:
            novel.cover_url = self.image_url(img)
        elif og and og.get("content"):
            novel.cover_url = str(og["content"] or "")
        lines = [x.strip() for x in root.get_text("\n", strip=True).split("\n") if x.strip()]
        for i, line in enumerate(lines):
            m = re.match(r"^Author\s*:\s*(.*)$", line, re.IGNORECASE)
            if not m:
                continue
            author = m.group(1).strip()
            if not author and i + 1 < len(lines) and not _META_LABEL_RE.match(lines[i + 1]):
                author = lines[i + 1].strip()
            if author:
                novel.author = author
            break
        for i, line in enumerate(lines):
            m = re.match(r"^Status\s*:\s*(.*)$", line, re.IGNORECASE)
            if not m:
                continue
            value = m.group(1).strip()
            if not value and i + 1 < len(lines) and not _META_LABEL_RE.match(lines[i + 1]):
                value = lines[i + 1].strip()
            low = value.lower()
            if low.startswith("ongoing"):
                novel.status = NovelStatus.ongoing.value
            elif low.startswith(("completed", "complete")):
                novel.status = NovelStatus.completed.value
            elif low.startswith(("hiatus", "on hiatus")):
                novel.status = NovelStatus.hiatus.value
            break
        start = next(
            (i + 1 for i, line in enumerate(lines) if _SYNOPSIS_HEAD_RE.match(line)),
            None,
        )
        if start is not None:
            end = next(
                (i for i in range(start, len(lines)) if _SYNOPSIS_END_RE.match(lines[i])),
                len(lines),
            )
            synopsis = "\n".join(lines[start:end]).strip()
            if synopsis:
                novel.synopsis = synopsis

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter (early access): {chapter.url}")
        # Drop the theme's leading chapter heading ("Chapter 2: Part 1")
        # when it stands before any paragraph of prose.
        for el in body.find_all(True):
            if el.name in ("h1", "h2", "h3"):
                text = el.get_text(" ", strip=True)
                if text and "chapter" in text.lower():
                    el.decompose()
                break
            if el.name == "p" and len(el.get_text(" ", strip=True)) > 80:
                break
        chapter.body = self.cleaner.extract_contents(body)
        return
