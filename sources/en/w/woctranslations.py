"""woctranslations.wordpress.com (Wo Cao Translations): English translations of Chinese web novels.

WordPress.com blog without a public catalog API. The novels are listed on the static page
``/projects/``; each novel has its own static page on this blog, and its chapters are static pages
on this blog too, linked from the novel page's ``div.entry-content``. Chapter text is that
page's ``div.entry-content``.

Only chapter links whose text starts with "Chapter" are read. Afterwords, glossaries, Q&A and
extras are not chapters and are dropped.

Password-locked chapters (the blog's "password request form" arcs) are listed on their novel
page but are not public: the chapter page carries a post-password form, raises "locked chapter"
and is skipped and counted by the downloader.

A novel whose page links no chapter (a single-page short story) is not listed in browse or
search: its page is read at browse time and a novel without chapter links is dropped.

Machine-translated novels are excluded as whole novels. A novel is an MTL novel when its own
page says it is machine-translated (same disclosure test as fluffytranslations). Nothing is
matched by novel name.

Search: the novels listed on ``/projects/`` that have an on-site chapter.
"""

from __future__ import annotations

import logging
import re
from typing import Any, cast

from lncrawl.core import PageSoup
from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import DISCLOSURE_RE
from lncrawl.templates.wpcom_html import WPComHTMLTemplate

logger = logging.getLogger(__name__)

# A disclosure in the novel page's text: the merged regex from `mtl_flags`, shared with
# the WordPress template and drunkentls. A comparison or a negation does not match.
_MTL_DISCLOSURE_RE = DISCLOSURE_RE
_CHAPTER_TEXT_RE = re.compile(r"^\s*chapter\b", re.IGNORECASE)
_CHAPTER_NUM_RE = re.compile(r"^\s*chapter\s+(\d+)\b", re.IGNORECASE)
# A chapter-page line made only of navigation words ("Table of Contents | Next").
_NAV_WORDS = {"previous", "next", "table", "of", "contents", "toc", "index", "|"}
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}
_STATUS_RE = re.compile(r"Translation Status:\s*(\w+)", re.IGNORECASE)
_AUTHOR_RE = re.compile(
    r"\bAuthor:\s*(.+?)\s*(?=\bOriginal Published\b|\bChapters:|\bTranslation Status:|\bSynopsis\b|$)",
    re.IGNORECASE,
)
_BRACKETS_RE = re.compile(r"\s*[\[(（].*?[\])）]")
# The novel page's blurb: the paragraphs after its "Synopsis" label, up to a field line ("Tags:",
# "Main Characters:"), a separator or a bracketed note.
_SYNOPSIS_LABEL_RE = re.compile(r"^synopsis\b", re.IGNORECASE)
_SYNOPSIS_END_RE = re.compile(
    r"^(?:\[|_{3,}|-{3,}|table of contents|(?:content\s+)?tags\s*:|main characters\s*:)",
    re.IGNORECASE,
)


def _synopsis(soup: PageSoup) -> str | None:
    """The blurb under the "Synopsis" label, one line per paragraph; None when the page has no label."""
    body = soup.select_one("div.entry-content")
    if not body:
        return None
    lines = [" ".join(p.get_text(" ", strip=True).split()) for p in body.select("p")]
    labels = [i for i, t in enumerate(lines) if _SYNOPSIS_LABEL_RE.match(t)]
    if not labels:
        return None
    out: list[Any] = []
    for t in lines[labels[0] + 1 :]:
        if _SYNOPSIS_END_RE.match(t):
            break
        if t:
            out.append(t)
    return "\n".join(out) or None


class WoCTranslationsCrawler(WPComHTMLTemplate):
    base_url = ["https://woctranslations.wordpress.com/"]
    language = "en"

    novel_index = ["https://woctranslations.wordpress.com/projects/"]
    novel_link_selector = "div.entry-content a[href]"
    chapter_link_re = r"/[^/]+/?$"
    body_selector = "div.entry-content"
    title_selectors = ("h1.entry-title", "h1")

    def is_chapter(self, url: str, title: str) -> bool:
        return bool(_CHAPTER_TEXT_RE.match(title or ""))

    def _has_chapters(self, url: str) -> bool:
        """True when the novel's page links at least one chapter. Memoised per instance; a page that
        cannot be read is not listed this time and is not memoised."""
        listable = getattr(self, "_listable", None)
        if listable is None:
            listable = self._listable = {}
        if url not in listable:
            try:
                items = self._paged(url, self._chapter_links)
            except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.warning("Not listed, novel page unreadable: %s (%s)", url, e)
                return False
            listable[url] = any(self.is_chapter(u, t) for u, t in items)
        return cast(bool, listable[url])

    def search(self, query: str) -> list[SearchResult]:
        q = query.lower()
        out: list[Any] = []
        for r in self._catalog():
            if q in r.title.lower() and self._has_chapters(r.url):
                out.append(r)
                if len(out) >= 50:
                    break
        return out

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        page = self.get_soup(self.novel_url)
        text = " ".join(page.get_text(" ", strip=True).split())
        if _MTL_DISCLOSURE_RE.search(text):
            raise LNException("machine-translated novel")
        m = _AUTHOR_RE.search(text)
        if m:
            # "Yi Shan Gou Yue / 一山钩月": the romanised name is first.
            self.novel_author = _BRACKETS_RE.sub("", m.group(1).split("/")[0]).strip()
        # Links are not always in reading order on the novel page: sort by the chapter number.
        nums = [_CHAPTER_NUM_RE.match(c.title or "") for c in self.chapters]
        if all(nums) and len({int(n.group(1)) for n in nums if n}) == len(nums):
            self.chapters.sort(
                key=lambda c: int(cast("re.Match[str]", _CHAPTER_NUM_RE.match(c.title)).group(1))
            )
            for i, c in enumerate(self.chapters, 1):
                c.id = i
        # The page's own blurb; the meta description the base class reads is the header block.
        synopsis = _synopsis(page)
        if synopsis:
            self.novel_synopsis = synopsis
        m = _STATUS_RE.search(text)
        if m and m.group(1).lower() in _STATUS:
            self.status = _STATUS[m.group(1).lower()]

    def _download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Locked chapter (password): {chapter.url}")
        body = soup.select_one(self.body_selector) or soup.select_one("article .entry-content")
        if not body:
            raise LNException(f"No post body at {chapter.url}")
        self._strip_chrome(body)
        for p in body.select("p"):
            words = set(p.get_text(" ", strip=True).replace("|", " ").lower().split())
            if (
                words
                and words <= _NAV_WORDS | {" "}
                and words & {"table", "contents", "next", "previous"}
            ):
                p.decompose()
        return self.cleaner.extract_contents(body)
