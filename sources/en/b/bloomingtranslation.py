"""Blooming Translation (bloomingtranslation.home.blog) - WordPress.com-hosted, human TL.

Catalog: /category/toc/ lists one TOC post per novel (cover, synopsis, dated links
to each chapter post). Bodies are plain ``.entry-content``. All free.
Non-novel posts (glossaries, etc.) are excluded by title.
"""

from difflib import SequenceMatcher
import logging
import re
from typing import Dict, List, Optional
from urllib.parse import urljoin

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    SearchResult,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)
_NAV = re.compile(r"^\W*(Previous|Prev)\b.*\bNext\b", re.IGNORECASE)
_DATED = re.compile(r"/\d{4}/\d{2}/\d{2}/[^/]+/?$")
# Non-novel posts: a glossary, index, about or contact page, or a title that is only 'Characters' / 'Character List'.
_NOT_NOVEL = re.compile(
    r"\b(?:glossary|index|about|contact)\b|^\W*characters?(?:\s+(?:list|guide|profiles?|introductions?))?\W*$",
    re.IGNORECASE,
)
# Labelled credit in a paragraph: 'Author: X Raws: Y', 'Translator: A Editor: B'. A value ends at the next 'Label:'.
_FIELD = re.compile(r"(Author|Translator|Editor)\s*:\s*(.+?)(?=\s+[A-Z][\w /]*:|$)")
# Chapter table pasted into a synopsis: "Chapter 21: ... Part 1 Part 2".
_TOC_ROW = re.compile(r"Chapter\s*\d+\s*:.*\bPart\s*\d", re.DOTALL | re.IGNORECASE)
# Hidden (white-text) site watermark at the end of a story paragraph.
_WATERMARK = re.compile(r"Won.t you please come read at our site\?.*", re.DOTALL)


def _key(text: str) -> str:
    """Letters and digits only, lower case: 'Who Moved My\xa0Mountain!' -> 'whomovedmymountain'."""
    return re.sub(r"[\W_]+", "", text or "").lower()


def _is_title(text: str, title: str) -> bool:
    """A heading or paragraph that is the novel's title: same letters, or a near-identical wording (one word off)."""
    a, b = _key(text), _key(title)
    return bool(a and b) and len(a) <= len(b) * 1.5 and SequenceMatcher(None, a, b).ratio() >= 0.9


class BloomingTranslationCrawler(CrawlerTemplate):
    base_url = ["https://bloomingtranslation.home.blog/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    @property
    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    def initialize(self) -> None:
        self._catalog_data: Optional[List[SearchResult]] = None
        self._novel_title: str = ""

    # -- listing ------------------------------------------------------- #

    def _catalog(self) -> List[SearchResult]:
        if self._catalog_data is None:
            soup = self.scraper.get_soup(f"{self._home}category/toc/")
            seen: Dict[str, SearchResult] = {}
            for a in soup.select("a[href]"):
                url = urljoin(self._home, str(a["href"])).split("?")[0].split("#")[0]
                if not url.startswith(self._home) or not _DATED.search(url):
                    continue
                title = a.get_text(" ", strip=True)
                if not title:
                    title = (
                        re.sub(r"^\d{4}/\d{2}/\d{2}/", "", url.split(self._home, 1)[1])
                        .strip("/")
                        .replace("-", " ")
                        .title()
                    )
                if _NOT_NOVEL.search(title) or _NOT_NOVEL.search(url):
                    continue
                seen.setdefault(url, SearchResult(title=title, url=url))
            self._catalog_data = list(seen.values())
        return self._catalog_data

    def search(self, query: str) -> List[SearchResult]:
        q = query.lower()
        return [r for r in self._catalog() if q in r.title.lower()][:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        title = soup.select_one("h1.entry-title, h1")
        if not title:
            raise LNException(f"Novel title not found: {novel.url}")
        novel.title = title.get_text(" ", strip=True)

        body = soup.select_one(".entry-content")
        if not body:
            raise LNException(f"Novel content not found: {novel.url}")

        cover = body.select_one("img")
        if cover and (cover.get("data-orig-file") or cover.get("src")):
            # src is a resized copy (?w=159&h=223); data-orig-file is the upload itself.
            novel.cover_url = self.absolute_url(
                str(cover.get("data-orig-file") or cover["src"]),
                page_url=novel.url,
            )

        author, translators, editors = "", [], []
        paras: List[str] = []
        for p in body.select("p"):
            t = p.get_text(" ", strip=True)
            if len(t) <= 200:
                for role, name in _FIELD.findall(t):
                    name = name.strip()
                    if role == "Author" and not author:
                        author = name
                    elif role == "Translator" and name not in translators:
                        translators.append(name)
                    elif role == "Editor" and name not in editors:
                        editors.append(name)
            if (
                len(t) < 60
                or p.select_one('a[href*="/20"]')
                or _TOC_ROW.search(t)
                or re.match(r"(Translator|Original|Author|Illustrator)", t, re.IGNORECASE)
            ):
                continue
            paras.append(t)
        novel.synopsis = "\n".join(paras[:6])
        if author:
            novel.author = author
        novel.translators = translators
        novel.editors = editors
        self._novel_title = novel.title

        novel.add_volume(id=1)
        seen = set()
        for a in body.select("a[href]"):
            url = urljoin(self._home, str(a["href"])).split("#")[0]
            link_title = a.get_text(" ", strip=True)
            if (
                url in seen
                or not _DATED.search(url)
                or not url.startswith(self._home)
                or _NOT_NOVEL.search(link_title)
            ):
                continue
            seen.add(url)
            novel.add_chapter(
                id=len(novel.chapters) + 1,
                title=link_title or url,
                url=url,
                volume=1,
                novel_title=novel.title,
            )

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        content = soup.select_one(".entry-content")
        if not content:
            raise LNException(f"Chapter content not found: {chapter.url}")
        for el in content.find_all(["p", "div"]):
            t = el.get_text(" ", strip=True)
            if len(t) < 120 and _NAV.search(t):
                el.decompose()
        # The running book title is an <h1> repeating the novel's title (the chapter <h2> is left alone).
        title = str(chapter.get("novel_title") or getattr(self, "_novel_title", ""))
        for el in content.find_all(["h1", "p"]):
            if _is_title(el.get_text(" ", strip=True), title):
                el.decompose()
        if content.tag:
            for node in content.tag.find_all(string=_WATERMARK):
                node.replace_with(_WATERMARK.sub("", str(node)))
        chapter.body = self.cleaner.extract_contents(content)
