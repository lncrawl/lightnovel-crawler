"""miraisaesang.blogspot.com (Mirai's Saesang): English fan translations of
Chinese web novels, Blogger, one label per novel.

Catalog route: the Blogger label list (template), minus comic labels
(manhua/manga/...) and labels with no novel page. The QTV Manhua label is
dropped on both grounds: its posts are image-only (28 tall page images and
~90 words of nav/note text; feed summaries of 2-11 words against 56+ for
every novel label), while the novel posts are plain text.

Feeds carry summaries only here (no post content), so a label's novel page
is matched by title: the static page whose normalized title contains the
normalized label, shortest first ("Villain" -> "Quick Transmigration: The
Great Villain Is Not To Be Trifled With", "Whats Your Gender" -> "What's
Your Gender, Princess?"). Every chapter post title carries a number;
unnumbered posts (the Villain character list) are front matter and skipped.

Novel pages give the cover, the synopsis (the prose before the chapter
links / review / story-credit block) and the credits (original author,
translators, editor, each named in the page's credit block); status comes
from the Completed / Ongoing groups in the home menu. Chapters are free
text -- no locked titles in the 760 enumerated posts, Ko-fi/Patreon links
are donation asks on novel pages only -- and sampled chapters close with a
named staff member's note. A chapter whose body is image-only is refused
as locked instead of stored.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any
import unicodedata
from urllib.parse import unquote

from bs4 import Tag

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import _CHAPTER_PAGE_RE, BloggerLabelTemplate

logger = logging.getLogger(__name__)

_STATUS_CACHE_TTL = 12 * 3600  # seconds, mirrors the template cache TTL
_STATUS_CACHE: dict[str, tuple[float, dict[str, str]]] = {}

#: a novel-page line that ends the synopsis prose (chapter links, review,
#: credit block, chapter list)
_SYNOPSIS_STOP_RE = re.compile(
    r"^(?:→|Chapter\s+\d+\b|REVIEW\b|STORY\s+CREDITS?\b|Author'?s\s+Note\b"
    r"|Character\s+List\b|CLICK\s+HERE\b|Manhua\s+Chapter\s+List\b"
    r"|Novel\s+Chapter\s+List\b|Chapter\s+List\s*$)",
    re.IGNORECASE,
)
_TERMINAL_PUNCT = (".", "!", "?", "…", '"', "”", "’", ")")
_ORIGINAL_AUTHOR_LINE_RE = re.compile(r"^(?:The\s+)?Original\s+Authors?\s*:\s*(.+)$", re.IGNORECASE)
_ORIGINAL_AUTHOR_SENTENCE_RE = re.compile(
    r"original\s+(?:wonderful\s+)?author,\s*([^\n.…]+)", re.IGNORECASE
)
_TRANSLATOR_LINE_RE = re.compile(r"^Translator\s*:\s*(.+)$", re.IGNORECASE)
_EDITOR_LINE_RE = re.compile(r"^Editor\s*:\s*(.+)$", re.IGNORECASE)
_TRANSLATED_BY_RE = re.compile(r"[Tt]ranslated by\s+([^~]+?)~")
_TRANSLATION_BY_ME_RE = re.compile(r"translation is by me,\s*([^\n.!]+)", re.IGNORECASE)
_TRANSLATORS_LIST_RE = re.compile(r"\btranslators?\s+(.+?)\.\.\.", re.IGNORECASE)
_AND_ME_RE = re.compile(r"and me,\s*([^\n.!]+)", re.IGNORECASE)
#: a per-novel MTL declaration in the credit block (donation links and a
#: "raw provider" person are not MTL)
_MTL_RE = re.compile(r"\bmtl\b|machine[\s-]translat\w*|ai[\s-]translat\w*", re.IGNORECASE)
#: site chrome served where a cover would sit (the blog-choice badge)
_PLACEHOLDER_IMG_RE = re.compile(
    r"blogchoice|logo|header|banner|default|avatar|placeholder", re.IGNORECASE
)
#: a leaf element holding nothing but chapter navigation
_NAV_RE = re.compile(
    r"(?:Previous Chapter|Next Chapter)"
    r"(?:\s*(?:Previous Chapter|Next Chapter|Share:?))*\s*|Share\s*:?",
    re.IGNORECASE,
)
_THANKS_RE = re.compile(r"~?\s*Thank You for Reading, Please Comment Below\s*~?", re.IGNORECASE)
#: a parenthesised "(Extra)"/"(Epilogue)" suffix marks the chapter's kind
_KIND_SUFFIX_RE = re.compile(r"\(\s*(Extra|Epilogue)\s*\)\s*$", re.IGNORECASE)

_PAGE_SLUG_RE = re.compile(r"/p/([^\"'#?<>\s/]+\.html)")


def _norm(text: str) -> str:
    """Lowercase alphanumeric-only form ("What's" -> "whats")."""
    folded = unicodedata.normalize("NFKD", (text or "").lower())
    folded = "".join(c for c in folded if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]", "", folded)


def _clean_person(name: str) -> str:
    """One credit name: drop a trailing parenthetical ("YukkiMuch (Me!!)")."""
    name = re.sub(r"\s*\([^)]*\)\s*$", "", name or "").strip()
    return name.strip(" ~.!\"'")


def _synopsis_from_lines(lines: list[str]) -> str:
    """Synopsis prose at the top of a novel page: after an optional all-caps
    heading line ("NOVEL & MANHUA"), up to the first chapter-link / review /
    credit / list line. Fragment lines (a sentence split across source
    lines) are rejoined; "***" separators stand alone."""
    paras: list[str] = []
    cur = ""
    started = False
    for line in lines:
        if not started:
            if (
                len(line) <= 40
                and any(c.isalpha() for c in line)
                and not any(c.islower() for c in line)
            ):
                continue
            started = True
        if _SYNOPSIS_STOP_RE.match(line):
            break
        if set(line) == {"*"}:
            if cur:
                paras.append(cur)
                cur = ""
            paras.append(line)
            continue
        if cur and not cur.rstrip().endswith(_TERMINAL_PUNCT):
            cur = f"{cur} {line}"
        else:
            if cur:
                paras.append(cur)
            cur = line
    if cur:
        paras.append(cur)
    return "\n".join(paras)


def _credit_region(flat: str) -> str:
    """The part of the page text from the story-credit block onward."""
    m = re.search(r"STORY\s+CREDITS?\b", flat, re.IGNORECASE)
    return flat[m.start() :] if m else flat


def _author_from(lines: list[str], credit: str) -> str:
    """Original author: an "Original Author(s):" credit line, else the
    "original wonderful author, X..." sentence of the credit block."""
    for line in lines:
        m = _ORIGINAL_AUTHOR_LINE_RE.match(line)
        if m:
            value = _clean_person(m.group(1).rstrip("."))
            parts = [p.strip() for p in re.split(r"\s+and\s+", value) if p.strip()]
            return ", ".join(parts)
    m = _ORIGINAL_AUTHOR_SENTENCE_RE.search(credit)
    return _clean_person(m.group(1)) if m else ""


def _translators_from(lines: list[str], flat: str, credit: str) -> list[str]:
    """Named translators: a "Translator:" line, "~Translated by X~", or the
    credit sentence ("translators A, B...and me, X" / "translation is by
    me, X")."""
    names: list[str] = []

    def add(raw: str) -> None:
        name = _clean_person(raw)
        if name and name not in names:
            names.append(name)

    for line in lines:
        m = _TRANSLATOR_LINE_RE.match(line)
        if m:
            add(m.group(1))
    m = _TRANSLATED_BY_RE.search(flat)
    if m:
        add(m.group(1))
    m = _TRANSLATION_BY_ME_RE.search(credit)
    if m:
        add(m.group(1))
    m = _TRANSLATORS_LIST_RE.search(credit)
    if m:
        for part in m.group(1).split(","):
            add(part)
    m = _AND_ME_RE.search(credit)
    if m:
        add(m.group(1))
    return names


def _editors_from(lines: list[str]) -> list[str]:
    editors: list[str] = []
    for line in lines:
        m = _EDITOR_LINE_RE.match(line)
        if m:
            name = _clean_person(m.group(1))
            if name and name not in editors:
                editors.append(name)
    return editors


def _status_by_slug(soup: Tag) -> dict[str, str]:
    """Novel-page slug -> status, from the Completed/Ongoing groups of the
    home menu (each group's child links are novel pages)."""
    status: dict[str, str] = {}
    for a in soup.select("a[href]"):
        href = str(a["href"])
        text = a.get_text(" ", strip=True).lower()
        if "completed" in text or "completed" in href:
            kind = NovelStatus.completed.value
        elif "ongoing" in text or "ongoing" in href:
            kind = NovelStatus.ongoing.value
        else:
            continue
        own = _PAGE_SLUG_RE.search(href)
        scope = a.find_parent("li") or a.parent
        if scope is None:
            continue
        for sub in scope.select("a[href]"):
            m = _PAGE_SLUG_RE.search(str(sub["href"]))
            if m and not (own and m.group(1) == own.group(1)):
                status[m.group(1)] = kind
    return status


def _is_placeholder_img(url: str) -> bool:
    return bool(_PLACEHOLDER_IMG_RE.search(unquote(url.rsplit("/", 1)[-1])))


def _title_number(title: str) -> tuple[int, ...] | None:
    """The first number in a chapter title as an int tuple, so decimal
    chapters order between integers ("17.1" < "17..2" < "18"); the site's
    "17..2" typo splits into (17, 2)."""
    m = re.search(r"\d[\d.]*\d|\d", title or "")
    if not m:
        return None
    return tuple(int(p) for p in m.group().split(".") if p)


class MiraiSaesangCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://miraisaesang.blogspot.com/"]
    language = "en"
    # labels with no novel page are not novels (the manhwa label has none)
    require_novel_page = True
    chapter_page_re = _CHAPTER_PAGE_RE
    #: comic labels are not novels: their chapters are page images
    excluded_label_re = re.compile(r"\b(?:manhua|manhwa|manga|webtoon|comics?)\b", re.IGNORECASE)
    #: every chapter post title carries its number; an unnumbered post
    #: (announcement, character list) is front matter, not a chapter
    skip_title_re = re.compile(
        r"^\s*(?:announcement|notice|index|table of contents)\b|^\s*(?![^\d]*\d)",
        re.IGNORECASE,
    )
    locked_re = re.compile(
        r"Get instant access to all chapters|This chapter is locked"
        r"|login to buy access|buy access to this (?:chapter|content)"
        r"|unlock (?:this|the) chapter|insufficient coins?",
        re.IGNORECASE,
    )

    # -- catalog ------------------------------------------------------- #

    def novel_page_slug(
        self, label: str, entries: list[dict[str, Any]] | None = None
    ) -> str | None:
        """The static page whose title contains the label: feeds here carry
        no post content to link from, so title containment (shortest title
        wins, "Circumventing Fate" over its mini-rant page) is the evidence.
        Results, misses included, are cached in the template slug cache."""
        slugs = self._cache()["slugs"]
        if label in slugs:
            cached_slug: str | None = slugs[label]
            return cached_slug
        want = _norm(label)
        best: tuple[int, str] | None = None
        for slug, title in self.pages().items():
            norm = _norm(title)
            if want and norm and want in norm:
                cand = (len(norm), slug)
                if best is None or cand < best:
                    best = cand
        result = best[1] if best else None
        slugs[label] = result
        return result

    def _menu_status(self) -> dict[str, str]:
        """Slug -> status from the home menu, cached 12 h per host; a menu
        missing either group is used once but never cached (no partial)."""
        cached = _STATUS_CACHE.get(self.home_url)
        if cached is not None and time.time() - cached[0] <= _STATUS_CACHE_TTL:
            return cached[1]
        try:
            soup = self.raw_soup(self.home_url)
        except Exception as e:  # noqa: BLE001 -- status is optional metadata: a failed menu fetch must not fail the novel
            logger.warning("Home menu unavailable for status: %s", e)
            return {}
        status = _status_by_slug(soup)
        kinds = set(status.values())
        if NovelStatus.completed.value in kinds and NovelStatus.ongoing.value in kinds:
            _STATUS_CACHE[self.home_url] = (time.time(), status)
        return status

    # -- novel --------------------------------------------------------- #

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        # A bulk-uploaded batch can publish out of chapter order (Meow
        # Meow's chapter 176 went up after its finale): when every chapter
        # title carries its number, reading order is number order.
        keyed: list[tuple[tuple[int, ...], int]] = []
        for i, c in enumerate(novel.chapters):
            num = _title_number(c.title)
            if num is None:
                break
            keyed.append((num, i))
        else:
            chapters = [novel.chapters[i] for _, i in sorted(keyed)]
            novel.chapters = chapters
            for i, c in enumerate(chapters, 1):
                c.id = i

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        # "Oriental Odyssey 49 - ..." -> "49 - ...": drop a leading
        # label/title prefix (abbreviated prefixes like "AMMIH"/"QTV" stay).
        prefix = re.compile(
            rf"^\s*(?:{re.escape(label)}|{re.escape(novel.title)})\s*"
            r"(?:[-–—:|]\s*)?(?=\d)",
            re.IGNORECASE,
        )
        for c in novel.chapters:
            c.title = prefix.sub("", c.title or "").strip(" -–—:|")
            m = _KIND_SUFFIX_RE.search(c.title)
            if m:
                c.update(kind="side" if m.group(1).lower() == "extra" else "epilogue")
        slug = self.novel_page_slug(label)
        if not slug:
            logger.warning("No novel page for label %s", label)
            return
        try:
            soup = self.raw_soup(f"{self.home_url}p/{slug}")
        except Exception as e:  # noqa: BLE001 -- novel page is optional metadata: credits come from it when reachable, chapters stand without it
            logger.warning("Novel page unavailable for %s: %s", label, e)
            return
        body = soup.select_one(self.body_selector)
        if body is None:
            logger.warning("No novel page body for %s", label)
            return

        cover = ""
        for img in body.find_all("img"):
            candidate = self.image_url(img)
            if candidate and not _is_placeholder_img(candidate):
                cover = candidate
                break
        if not cover:
            og = soup.find("meta", property="og:image")
            content = str(og["content"] or "") if og else ""
            if content and not _is_placeholder_img(content):
                cover = self.absolute_url(content)
        if cover:
            novel.cover_url = cover

        lines = [x.strip() for x in body.get_text("\n").split("\n") if x.strip()]
        synopsis = _synopsis_from_lines(lines)
        if synopsis:
            novel.synopsis = synopsis

        flat = re.sub(r"\s+", " ", body.get_text(" ", strip=True))
        credit = _credit_region(flat)
        author = _author_from(lines, credit)
        if author:
            novel.author = author
        translators = _translators_from(lines, flat, credit)
        if translators:
            novel.translators = translators
        editors = _editors_from(lines)
        if editors:
            novel.editors = editors
        if _MTL_RE.search(credit):
            novel.is_mtl = True

        status = self._menu_status().get(slug)
        novel.status = status if status is not None else NovelStatus.unknown.value

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        # Site chrome after the text: the cover-slider banner (linked
        # novel-page images) and the prev/next pager.
        for sel in ("div.flexsliderwrapbox", "div.blog-pager"):
            for el in body.select(sel):
                el.decompose()
        text = body.get_text(" ", strip=True)
        if self.locked_re and self.locked_re.search(text):
            raise LNException(f"Locked chapter: {chapter.url}")
        # An image-only body is a comic chapter, not a novel chapter.
        if len(text.split()) < 150 and len(body.find_all("img")) >= 10:
            raise LNException(f"Image-only chapter (manhwa): {chapter.url}")
        for el in list(body.find_all(["p", "div", "span"])):
            if getattr(el, "decomposed", False) or el.find(["p", "div", "span"]):
                continue
            leaf_text = el.get_text(" ", strip=True)
            if len(leaf_text) <= 80 and (
                _NAV_RE.fullmatch(leaf_text) or _THANKS_RE.fullmatch(leaf_text)
            ):
                el.decompose()
        chapter.body = self.cleaner.extract_contents(body)
        return
