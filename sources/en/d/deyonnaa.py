"""deyonnaa.blogspot.com (Deyonna): English web novel translations, Blogger.

One label per novel. The site's own novel index (the Translations page) lists
each novel with its landing page (``/p/<slug>.html``); a novel's label is the
initials of its title ("These Tentacles Are Eager to Stick Close!" -> TTAETSC)
or the title itself ("Encounters"). Each landing page has author, translator,
status, cover and synopsis.

Blogger lists posts by publish date, which is not reading order: several
chapters share one timestamp and some later chapters were published before
earlier ones. Chapters are therefore ordered by the chapter number in the title.

Known source gap: TTAETSC's landing page says "135 Chapters + 11 Extras", but
its label feed has 94 posts, numbered 1 to 41 (with ".1-.5" parts). A blog-wide
search finds no "Chapter 42"+ posts, so the rest is not on this blog.
"""

from __future__ import annotations

import logging
import re
from typing import Any, ClassVar, cast
from urllib.parse import urljoin

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

_CHAPTER_NO = re.compile(r"Chapter\s+(\d+(?:\.\d+)*)", re.IGNORECASE)
_MAX_SYNOPSIS_LINES = 40
# Translator's credit line (Weibo, reader group, entry password): not part of the blurb.
_CREDIT = re.compile(r"Weibo|Reader Group|Entry password", re.IGNORECASE)
# A whole element that is the translator credit ("Translator: Deyonna Tip me") or the blog's table-of-contents nav mark.
_CREDIT_PARA = re.compile(
    r"^\s*(?:Translator:\s*Deyonna(?:\s+Tip me)?|Tip me|☰)\s*$", re.IGNORECASE
)
# Glossary markup "[term|gloss]" rendered as "term (gloss)".
_GLOSSARY = re.compile(r"\[([^\[\]|\n]+)\|([^\[\]\n]+)\]")
# Index status words (Translations page) -> str; "Licensed" is not a NovelStatus.
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "complete": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
    "on hiatus": NovelStatus.hiatus.value,
    "dropped": NovelStatus.cancelled.value,
}


def _glossary(text: str) -> str:
    return _GLOSSARY.sub(r"\1 (\2)", text)


def _chapter_key(title: str) -> tuple[Any, ...] | None:
    m = _CHAPTER_NO.search(title)
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def _norm(text: str) -> str:
    return re.sub(r"\W+", "", text).lower()


class DeyonnaaCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://deyonnaa.blogspot.com/"]
    language = "en"
    _INDEX_STATUS: ClassVar[set[str]] = {
        "completed",
        "ongoing",
        "licensed",
        "dropped",
        "hiatus",
        "on hiatus",
    }

    def _index(self) -> dict[str, tuple[str, str, str]]:
        """The site's novel index: label -> (novel title, landing page URL, index status word).

        Read from the Translations page: each novel link has a status word and
        the title. The label is matched by the title's initials, or the title
        itself, against the blog's labels; a novel with no label is not listed.
        """
        cache = self._cache()
        if "index" not in cache:
            soup = self.raw_soup(f"{self.home_url}p/translations.html")
            novels: dict[str, tuple[str, str]] = {}
            for a in soup.select("a[href*='/p/']"):
                lines = [x.strip() for x in a.get_text("\n", strip=True).split("\n") if x.strip()]
                if len(lines) < 2 or lines[0].lower() not in self._INDEX_STATUS:
                    continue
                novels.setdefault(
                    lines[-1],
                    (urljoin(self.home_url, str(a["href"])), lines[0].lower()),
                )
            labels = super().list_labels()
            mapped: dict[str, tuple[str, str, str]] = {}
            for title, (url, status_word) in novels.items():
                short = re.sub(r"\(.*?\)", " ", title)
                initials = "".join(
                    w[0] for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9']*", short)
                ).upper()
                hits = [x for x in labels if x.upper() == initials or _norm(x) == _norm(short)]
                if len(hits) != 1:
                    logger.warning("No single label for novel %r (%d hits)", title, len(hits))
                    continue
                mapped[hits[0]] = (title, url, status_word)
            cache["index"] = mapped
        return cast(dict[str, tuple[str, str, str]], cache["index"])

    def list_labels(self) -> list[str]:
        return list(self._index())

    def label_title(self, label: str) -> str:
        hit = self._index().get(label)
        return hit[0] if hit else super().label_title(label)

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        keys = [_chapter_key(c.title) for c in novel.chapters]
        # Numbered chapters are sorted by number. An unnumbered chapter follows the nearest
        # numbered chapter before it in feed order (publish order); with none before it, it goes first.
        numbered = sorted(
            (i for i, k in enumerate(keys) if k is not None),
            key=lambda i: cast(tuple[Any, ...], keys[i]),
        )
        front: list[int] = []
        after: dict[int, list[int]] = {}
        anchor = None
        for i, k in enumerate(keys):
            if k is not None:
                anchor = i
            elif anchor is None:
                front.append(i)
            else:
                after.setdefault(anchor, []).append(i)
        order = front + [j for i in numbered for j in [i] + after.get(i, [])]
        novel.chapters = [novel.chapters[i] for i in order]
        unnumbered = len(keys) - len(numbered)
        if unnumbered:
            logger.warning(
                "%s: %d of %d chapter titles lack 'Chapter N'; each follows the nearest numbered chapter before it in feed order (first if none)",
                novel.title,
                unnumbered,
                len(keys),
            )
        for n, ch in enumerate(novel.chapters, 1):
            ch.id = n
        # Titles may start with the label code ("TTAETSC Chapter 1"), the novel title
        # ("Every Meal - Chapter 1") or nothing ("- Chapter 1"); the separator is dropped.
        label = self.novel_label()
        for ch in novel.chapters:
            t = re.sub(rf"^\s*{re.escape(label)}\s+", "", ch.title)
            t = re.sub(
                rf"^\s*{re.escape(novel.title)}\s*[-–—:|]\s*",
                "",
                t,
                flags=re.IGNORECASE,
            )
            ch.title = re.sub(r"^[\s\-–—:|]+", "", t).strip()

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        """Author, translator, status, synopsis and cover from the landing page."""
        hit = self._index().get(label)
        if not hit:
            return
        novel.status = _STATUS.get(hit[2], NovelStatus.unknown.value)
        soup = self.raw_soup(hit[1])
        body = soup.select_one("div.post-body.entry-content, div.post-body")
        if body is None:
            logger.warning("No landing page body for %s", label)
            return
        lines = [x.strip() for x in body.get_text("\n", strip=True).split("\n") if x.strip()]
        if not lines or _norm(lines[0]) != _norm(novel.title):
            logger.warning("Landing page title mismatch for %s: %r", label, lines[:1])
            return

        def field(name: str) -> str:
            """Value of a "Name:" field, whether it sits on the same line or the next one."""
            for k, x in enumerate(lines):
                if x.lower() == name.lower():
                    return lines[k + 1] if k + 1 < len(lines) else ""
                if x.lower().startswith(name.lower() + " "):
                    return x[len(name) + 1 :].strip()
            return ""

        author = field("Author:")
        if author:
            novel.author = author
        translator = field("Translator:")
        if translator:
            novel.translators = [translator]

        if "Synopsis" in lines:
            start = lines.index("Synopsis") + 1
            end = next(
                (
                    k
                    for k in range(start, len(lines))
                    if lines[k] in ("Table of Contents", "Loading chapters...")
                ),
                None,
            )
            if end is None:
                end = min(len(lines), start + _MAX_SYNOPSIS_LINES)
                logger.warning(
                    "%s: no end marker after Synopsis; capped at %d lines",
                    label,
                    _MAX_SYNOPSIS_LINES,
                )
            text = _glossary(
                "\n".join(x for x in lines[start:end] if not _CREDIT.search(x)).strip()
            )
            if text:
                novel.synopsis = text

        img = body.select_one("img")
        if img is not None:
            url = self.image_url(img) or ""
            novel.cover_url = url.split("?")[0]

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        if self.locked_re and self.locked_re.search(body.get_text(" ", strip=True)):
            raise LNException(f"Locked chapter (early access): {chapter.url}")
        # Credit block ("Translator: Deyonna Tip me") and the nav's table-of-contents mark: elements whose whole text is that.
        for el in body.find_all(True):
            if _CREDIT_PARA.match(el.get_text(" ", strip=True)):
                el.decompose()
        chapter.body = _glossary(self.cleaner.extract_contents(body))
        return
