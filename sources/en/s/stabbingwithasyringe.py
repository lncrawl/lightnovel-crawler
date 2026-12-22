"""stabbingwithasyringe.home.blog: WordPress.com blog of a translator (human English).

Route: HTML pages (wpcom_html). The novels are the links of the
/stabbingwithasyringe-translated-works/ index; each novel page lists its
chapters, one page per chapter holds the body. Some novels and chapters are
served under /translations/<novel>/ instead; both prefixes are the same pages,
so every novel and chapter URL is read under /stabbingwithasyringe-translated-works/.

is_adult is set for a novel only when its page carries the site's adult-content
warning ("Warning. This novel has adult content...").

Reading order: chapters are grouped by volume ("volume-N" in the URL). Unnumbered
introduction and prologue pages come first; other unnumbered pages (epilogue,
afterstories) come last. "Full Text" pages repeat a whole volume and are dropped.
Translator credit lines are removed from each body.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse, urlunparse

from lncrawl.core import Chapter, Novel, PageSoup, SearchResult, Volume
from lncrawl.templates.wpcom_html import WPComHTMLTemplate

_SECTION = "stabbingwithasyringe-translated-works"
_PREFIXES = (_SECTION, "translations")
_VOLUME = re.compile(r"volume-(\d+)", re.IGNORECASE)
_FRONT = re.compile(r"introduction|prologue", re.IGNORECASE)
_FULL_TEXT = re.compile(r"full-text/?$", re.IGNORECASE)
# The site's own adult marking on a novel page: its warning paragraph.
_ADULT = re.compile(
    r"\bwarning\.?\s*this novel has adult\b|\bnot safe for work\b|\b18\+|\bR-?18\b|\bsmut\b",
    re.IGNORECASE,
)
# A section link with no number ("...afterstories-chapter-") serves Chapter 1 again.
_NO_NUMBER = re.compile(r"-chapter-?/?$", re.IGNORECASE)
_EPILOGUE = re.compile(r"epilogue", re.IGNORECASE)
_AFTER = re.compile(r"afterstor|afterword", re.IGNORECASE)
# Author line of a novel page: a paragraph "Author: <name>" (also "Author：" or "Author :").
_AUTHOR_P = re.compile(r"^Author\s*[:：]\s*(.+)$", re.IGNORECASE)
# The blurb ends at the adult warning or the book list.
_BLURB_END = re.compile(r"^(?:warning\.|book \d+ published)", re.IGNORECASE)
# "Last Chapter" / "Next Chapter" paragraphs (their links are stripped by the cleaner).
_NAV_P = re.compile(r"<p>\s*(?:last|next|previous|prev)\s+chapter\s*</p>", re.IGNORECASE)
# Credit and navigation paragraphs (short ones are dropped whole).
_CREDIT_P = re.compile(
    r"<p>(?:(?!</p>).){0,300}?(?:stabbingwithasyringe|stabbing with a syringe|support the translator"
    r"|read it at our|please read at|this chapter came from|table of contents)(?:(?!</p>).){0,300}?</p>",
    re.IGNORECASE | re.DOTALL,
)
# A credit sentence inside a longer paragraph.
_CREDIT_SENTENCE = re.compile(
    r"[^.!?<>]*(?:support the translator|stabbingwithasyringe|stabbing with a syringe)[^.!?<>]*[.!?]?",
    re.IGNORECASE,
)


def _canonical(url: str) -> str:
    """Rewrite a /translations/ path to the /stabbingwithasyringe-translated-works/ one."""
    p = urlparse(url)
    segs = [s for s in p.path.split("/") if s]
    if segs and segs[0] == "translations":
        segs[0] = _SECTION
    path = "/" + "/".join(segs) + ("/" if p.path.endswith("/") else "")
    return urlunparse((p.scheme, p.netloc, path, "", "", ""))


def _rank(ch: Chapter) -> int:
    text = f"{ch.url} {ch.title}"
    if _AFTER.search(text):
        return 2
    if _EPILOGUE.search(text):
        return 1
    return 0


class StabbingWithASyringeCrawler(WPComHTMLTemplate):
    base_url = ["https://stabbingwithasyringe.home.blog/"]
    language = "en"
    can_search = True

    novel_index = ["https://stabbingwithasyringe.home.blog/stabbingwithasyringe-translated-works/"]
    novel_link_selector = "div.entry-content a[href]"
    # A chapter is a page two levels below the section: <section>/<novel>/<chapter>/
    chapter_link_re = r"/(?:stabbingwithasyringe-translated-works|translations)/[^/]+/[^/]+/?$"
    body_selector = "div.entry-content"

    def _own_novel_href(self, href: Any, page_url: str) -> str | None:
        """A novel page: <section>/<novel>/ on this blog, canonical form. Not the index or a query link."""
        url = self.absolute_url(href or "", page_url)
        p = urlparse(url)
        segs = [s for s in p.path.split("/") if s]
        if p.netloc != self._host or p.query or p.fragment:
            return None
        if len(segs) != 2 or segs[0] not in _PREFIXES:
            return None
        return _canonical(url).rstrip("/")

    def _chapter_href(self, href: Any, page_url: str) -> str | None:
        url = super()._chapter_href(href, page_url)
        return _canonical(url) if url else None

    def is_chapter(self, url: str, title: str) -> bool:
        return not _FULL_TEXT.search(urlparse(url).path) and title.strip().lower() != "full text"

    def _novel_links(self, soup: PageSoup, page_url: str) -> list[tuple[str, str]]:
        """Index links with titles from their link text. Image-only anchors have none, so the
        text is taken from all anchors of a novel; a novel with no text takes its own heading."""
        texts: dict[str, str] = {}
        order: list[str] = []
        for a in soup.select(self.novel_link_selector):
            url = self._own_novel_href(a.get("href", ""), page_url)
            if not url:
                continue
            if url not in order:
                order.append(url)
            text = " ".join(a.get_text(" ", strip=True).split())
            if text:
                texts.setdefault(url, text)
        found: list[tuple[str, str]] = []
        for url in order:
            title = texts.get(url)
            if not title:
                h1 = self.get_soup(url).select_one("h1")
                title = (
                    " ".join(h1.get_text(" ", strip=True).split())
                    if h1
                    else url.rstrip("/").split("/")[-1]
                )
            found.append((url, title))
        return found

    def _catalog(self) -> list[SearchResult]:
        """The index is one page, read live (no catalog cache). Read once per instance."""
        novels = getattr(self, "_novels", None)
        if novels is None:
            novels = super()._catalog()
            self._novels = novels
        return novels

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        novel.chapters = [
            ch
            for ch in novel.chapters
            if not _FULL_TEXT.search(ch.url) and not _NO_NUMBER.search(ch.url)
        ]
        keyed: list[tuple[int | None, int, Chapter]] = []
        for i, ch in enumerate(novel.chapters):
            m = _VOLUME.search(ch.url)
            vol: int | None
            if m:
                vol = int(m.group(1))
            elif _FRONT.search(ch.url):
                vol = 0
            else:
                vol = None  # epilogue, afterstories: after the last numbered volume
            keyed.append((vol, i, ch))
        top = max((v for v, _, _ in keyed if v is not None), default=0)
        ranked = [(top + 1 if v is None else v, i, ch) for v, i, ch in keyed]
        # volume, then the story's epilogue, then afterstories, then listing order
        ranked.sort(key=lambda k: (k[0], _rank(k[2]), k[1]))
        novel.chapters = []
        volume_ids: set[int] = set()
        for vol_id, _, ch in ranked:
            ch.volume = vol_id
            ch.id = len(novel.chapters) + 1
            novel.chapters.append(ch)
            volume_ids.add(vol_id)
        novel.volumes = [Volume(id=v) for v in sorted(volume_ids)]

        page = self.get_soup(self.novel_url).select_one("div.entry-content")
        if not page:
            return
        if _ADULT.search(" ".join(page.get_text(" ", strip=True).split())):
            novel.is_adult = True
        # The author is a paragraph; the blurb is the paragraphs that follow it.
        paras = [" ".join(p.get_text(" ", strip=True).split()) for p in page.find_all("p")]
        paras = [t for t in paras if t]
        for i, text in enumerate(paras):
            m = _AUTHOR_P.match(text)
            if not m:
                continue
            novel.author = m.group(1).strip()
            blurb: list[str] = []
            for para in paras[i + 1 :]:
                if _BLURB_END.match(para):
                    break
                blurb.append(para)
            novel.synopsis = "\n".join(blurb)
            break

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        html = _NAV_P.sub("", _CREDIT_P.sub("", html))
        return _CREDIT_SENTENCE.sub("", html)
