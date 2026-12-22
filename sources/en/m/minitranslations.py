"""minitranslations.blogspot.com (mini translations): English fan translations
of Chinese web novels, Blogger, one label per novel.

Catalog route: the Blogger label list (template). A label is catalogued
only when at least one of its posts is a chapter -- a label whose posts
are all front matter (announcements and the like) is dropped. The site
holds 40 posts over 8 labels, every one a complete free chapter (650+
words, inline ``[tn: ...]`` notes, no lock of any kind): three novels run
to 11-12 chapters, "The Epic Revenge" has chapters 8-9, and the other
four labels carry a single complete chapter each (where earlier chapters
exist, the posts point off-site and those are not read). No MTL markers
anywhere in the posts; the "[tn: ...]" asides, "tw:" warnings and
"translators' notes" footers are the human translator's own.

There are no novel pages (the static-pages feed holds only the masterlist
script page), no covers (no post carries an image) and no synopsis,
author, status or tags stated anywhere, so those stay empty (status
unknown). The one credit is the Blogger byline on every post, read from
the feed author. Novel titles come from the post-title prefix (the label
itself for single-post novels; see the template).

Chapter posts are titled "<Novel> [chapter N]"; the bracketed marker is
the chapter title. Bodies end with dot/dash separator lines around a
repeated footer -- previous/next chapter navigation, "buy us a boba !!",
"join our discord !!" -- stripped below, together with separator lines
that stand next to it. The translator's own notes before that footer are
content and kept, as are "[tn: ...]" notes inside the story. An
image-only body is refused as locked instead of stored.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import quote

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

#: the bracketed chapter marker at the end of a post title ("[chapter 11]",
#: "[ch0 - prologue]") -- the chapter title once the novel name is dropped
_BRACKET_CHAPTER_RE = re.compile(
    r"\[\s*((?:chapter|chap\.?|ch\.?|episode|ep\.?|part|prologue|epilogue"
    r"|extra|bonus|special)(?:\b|\d)[^\]]*)\]\s*$",
    re.IGNORECASE,
)
_PROLOGUE_RE = re.compile(r"\bprologue\b", re.IGNORECASE)
#: one footer component of the repeated end-of-post chrome
_COMPONENT_RE = re.compile(
    r"previous chapters?\b[^.!?]*"
    r"|next chapter\b[^.!?]*"
    r"|buy us a boba\b[^.!?]*"
    r"|join our discord\b[^.!?]*",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://\S+")
#: a standalone separator line: a long run of dots/dashes (a "..." scene
#: break in the story is shorter and survives)
_SEP_ONLY_RE = re.compile(r"^[\s.\-~]{9,}$")
#: at least nine dot/dash characters, spaces allowed between them
_SEP_RUN_RE = re.compile(r"(?:[\s.\-~]*[-.]){9,}[\s.\-~]*")
#: the translator's own footer note ("translators' notes : ...", a bare
#: "tn: ..." heading), kept; texts tested here are _cleaned block texts,
#: so the ^tn anchor cannot fire mid-story ("[tn: ...]" stays story)
_TN_RE = re.compile(r"\btranslator(?:s|'s|s')?\s+notes?\s*:|^\s*tn\s*:", re.IGNORECASE)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _is_chrome_text(text: str) -> bool:
    """True when a short element's whole text is nothing but footer chrome:
    navigation / boba / discord phrases and separator runs, with nothing
    left over once those and any URLs are removed."""
    if not text or len(text) > 300:
        return False
    rest = _URL_RE.sub(" ", text)
    if not _COMPONENT_RE.search(rest):
        return False
    rest = _COMPONENT_RE.sub(" ", rest)
    rest = re.sub(r"[^\w]+", " ", rest)
    return not re.search(r"[a-z]{2,}", rest, re.IGNORECASE)


def _title_number(title: str) -> tuple[int, ...] | None:
    """The first number in a chapter title as an int tuple, so decimal
    chapters order between integers."""
    m = re.search(r"\d[\d.]*\d|\d", title or "")
    if not m:
        return None
    return tuple(int(p) for p in m.group().split(".") if p)


def _chapter_title(title: str, label: str, novel_title: str) -> str:
    """The chapter title only: the bracketed marker when the post title
    carries one ("<Novel> [chapter 11]" -> "chapter 11"), else the post
    title with the novel's own name dropped from either end."""
    m = _BRACKET_CHAPTER_RE.search(title or "")
    if m:
        return _clean(m.group(1)).strip(" -–—:|")
    names = [re.escape(n) for n in {label, novel_title} if n]
    if not names:
        return title
    alt = "|".join(names)
    out = re.sub(rf"^(?:{alt})\s*[-–—:|~]?\s*", "", title, flags=re.IGNORECASE)
    out = re.sub(rf"\s*[-–—:|~]?\s*(?:{alt})\s*[-–—:|~]?\s*$", "", out, flags=re.IGNORECASE)
    out = _clean(out).strip(" -–—:|~[]")
    return out or title


def _trim_separator_edges(el: Any) -> None:
    """Drop separator runs framing a translator's note that shares one
    element with them ("........ translators' notes : ... ........")."""
    strings = list(el.find_all(string=True))
    if not strings:
        return
    first = strings[0]
    m = _SEP_RUN_RE.match(str(first))
    if m and len(m.group()) >= 9:
        first.replace_with(str(first)[m.end() :])
    last = strings[-1]
    s = str(last)
    m = _SEP_RUN_RE.search(s)
    if m and len(m.group()) >= 9 and _SEP_RUN_RE.fullmatch(s[m.start() :]):
        last.replace_with(s[: m.start()])


class MiniTranslationsCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://minitranslations.blogspot.com/"]
    language = "en"
    locked_re = re.compile(
        r"Get instant access to all chapters|This chapter is locked"
        r"|chapter is locked|locked chapter"
        r"|login to buy access|buy access to this (?:chapter|content)"
        r"|unlock (?:this|the) chapter|insufficient coins?",
        re.IGNORECASE,
    )

    # -- catalog ------------------------------------------------------- #

    def list_labels(self) -> list[str]:
        """Template labels, minus labels with no chapter post at all
        (front-matter-only labels are not novels)."""
        return [t for t in super().list_labels() if self._label_has_chapter(t)]

    def _has_chapter_title(self, entries: list[dict[str, Any]]) -> bool:
        return any(not self.skip_title_re.search(e.get("title", {}).get("$t", "")) for e in entries)

    def _label_has_chapter(self, label: str) -> bool:
        if self._has_chapter_title(self.label_posts(label)):
            return True
        # The newest posts are all front matter: check the whole label
        # through the summary feed before dropping it.
        try:
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/summary/-/{quote(label, safe='')}"
                "?alt=json&max-results=150"
            )
        except Exception as e:  # noqa: BLE001 -- fail open: a transient feed error must not drop a real novel from the catalog
            logger.warning("Label check failed for %s: %s", label, e)
            return True
        entries = (data.get("feed", {}) or {}).get("entry") or []
        if self._has_chapter_title(entries):
            return True
        logger.info("Label %r has no chapter posts; not catalogued", label)
        return False

    # -- novel --------------------------------------------------------- #

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        # The template's post-title prefix stops at the chapter marker and
        # can leave its bracket behind ("<Title> ["); drop it.
        novel.title = re.sub(r"\s*[\[\(]\s*$", "", novel.title or "").strip(" -–—:|~")
        for c in novel.chapters:
            is_prologue = bool(_PROLOGUE_RE.search(c.title or ""))
            c.title = _chapter_title(c.title or "", label, novel.title)
            if is_prologue:
                c.update(kind="prologue")
        # A bulk-uploaded batch can publish out of chapter order: when
        # every chapter title carries its number, reading order is
        # number order.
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

        # The only credit the site shows: the Blogger byline on each post.
        translators: list[str] = []
        for e in self.label_posts(label):
            authors = e.get("author") or []
            name = ""
            if authors and isinstance(authors[0], dict):
                name = _clean((authors[0].get("name") or {}).get("$t", ""))
            if name and name not in translators:
                translators.append(name)
        if translators:
            novel.translators = translators

        novel.status = NovelStatus.unknown.value

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        for tag in body.find_all(["script", "style", "iframe", "form", "ins"]):
            tag.decompose()
        for tag in body.find_all(id="gtx-trans"):
            tag.decompose()
        text = body.get_text(" ", strip=True)
        if self.locked_re and self.locked_re.search(text):
            raise LNException(f"Locked chapter: {chapter.url}")
        # An image-only body is a comic chapter, not a novel chapter.
        if len(text.split()) < 150 and len(body.find_all("img")) >= 10:
            raise LNException(f"Image-only chapter: {chapter.url}")

        # Block-level pass over the innermost blocks (no nested)
        # blocks inside them, so an anchor inside a chrome block cannot
        # pose as story text. Chrome blocks go wherever they stand;
        # separator blocks go only after the last story block (inside
        # the story they are scene breaks and stay).
        blocks = [el for el in body.find_all(["p", "div", "li"]) if not el.find(["p", "div", "li"])]
        block_texts = [_clean(el.get_text(" ", strip=True)) for el in blocks]

        def is_story(text: str) -> bool:
            # story text: not chrome, not a bare separator, and not a
            # translator's note (a note in the tail must not protect the
            # separators around it from removal)
            if not text or _SEP_ONLY_RE.match(text) or _is_chrome_text(text):
                return False
            return not (len(text) <= 400 and _TN_RE.search(text))

        last_story = max((i for i, t in enumerate(block_texts) if is_story(t)), default=-1)
        for idx, (el, el_text) in enumerate(zip(blocks, block_texts)):
            if getattr(el, "decomposed", False):
                continue
            if (0 < len(el_text) <= 300 and _is_chrome_text(el_text)) or (
                _SEP_ONLY_RE.match(el_text) and idx > last_story
            ):
                el.decompose()

        # Inline pass: a chrome phrase standing alone inside a block
        # that also carries story text (a lone boba/discord anchor).
        for el in body.find_all(["p", "div", "span", "li", "center", "b", "i", "u", "a"]):
            if getattr(el, "decomposed", False):
                continue
            el_text = _clean(el.get_text(" ", strip=True))
            if 0 < len(el_text) <= 300 and _is_chrome_text(el_text):
                el.decompose()

        # A translator's note sharing a short element with its separator
        # lines: keep the note, drop the framing dots/dashes.
        for el in body.find_all(["p", "div", "span", "li"]):
            if getattr(el, "decomposed", False):
                continue
            el_text = _clean(el.get_text(" ", strip=True))
            if 0 < len(el_text) <= 400 and _TN_RE.search(el_text):
                _trim_separator_edges(el)

        chapter.body = self.cleaner.extract_contents(body)
        return
