"""zeustranslations.blogspot.com (Zeus Translations): English translations, Blogger.

One numeric label ("00001", "00002", ...) per novel. Each novel has a ``Series``
landing post that carries its label, title, synopsis, author and cover.

- Catalog: the label list minus status, genre and access labels (``Series``,
  ``Completed``, ``NTR``, ``Non-NTR``, ``VIP``), via ``excluded_label_re``. ``VIP``
  novels are listed like the others; no novel is excluded by name.
- Status: ``completed`` when the novel carries the ``Completed`` label, else
  ``ongoing``. The landing post's Year field is not used.
- Title: the ``Series`` landing post title, without the translator credit and
  the chapter range. Every landing title ends with the author's romanized name in
  parentheses (site convention); it is cut from the title and joined to the
  landing post's Author field, e.g. "Baneya (バネ屋)".
- Chapters: the label feed, "Chapter N" posts only. The landing post is not a chapter.
  Locked posts are not skipped at read time: they fail at body time.
- Body: ``article.chapter-body``; hidden filler paragraphs (``nowrap`` style) removed.
"""

from __future__ import annotations

import re
from typing import Any, cast

from bs4 import BeautifulSoup

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

# Labels of the landing post's block that follow the synopsis.
_SERIES_STOP = {
    "Associated Names",
    "Author",
    "Year",
    "Raw Source",
    "Novel Updates",
    "List Chapters",
}
# Landing titles read "<Title> (by <translator>) Chapter 5 - 32 End ❤️".
_SERIES_BY = re.compile(r"\s*\(by\s[^)]*\)")
_SERIES_END = re.compile(r"\s+Chapter\s+[\d\s-]+End\b.*$", re.IGNORECASE)
_CHAPTER = re.compile(r"^\s*Chapter\s+\d", re.IGNORECASE)
_TRAILING_PAREN = re.compile(r"\s*\(([^()]+)\)\s*$")


def _series_title(raw: str) -> tuple[str, str]:
    """(title, romanized author) from a landing post title, without translator and range."""
    title = re.sub(r"\s+", " ", _SERIES_END.sub("", _SERIES_BY.sub("", raw))).strip()
    m = _TRAILING_PAREN.search(title)
    if not m:
        return title, ""
    return title[: m.start()].strip(), m.group(1).strip()


def _landing_info(soup: BeautifulSoup, title: str) -> tuple[list[str], str, str] | None:
    """(synopsis lines, author, cover) from a Series landing post, or None."""
    body = soup.select_one("div.post-series-body")
    if body is None:
        return None
    lines = [x.strip() for x in body.get_text("\n", strip=True).split("\n") if x.strip()]
    stop = next((i for i, x in enumerate(lines) if x in _SERIES_STOP), len(lines))
    syn = [x for x in lines[:stop] if not x.startswith(title)]

    def value(label: str) -> str:
        i = next((i for i, x in enumerate(lines) if x == label), None)
        return lines[i + 1] if i is not None and i + 1 < len(lines) else ""

    img = soup.select_one("div.post-series-cover img")
    cover = str(img.get("src", "") or "") if img else ""
    return syn, value("Author"), cover


class ZeusTranslationsCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://zeustranslations.blogspot.com/"]
    language = "en"
    body_selector = "article.chapter-body"
    # Status, genre and access labels are not novels.
    excluded_label_re = re.compile(r"^(?:series|completed|ntr|non-ntr|vip)$", re.IGNORECASE)

    def _series(self) -> dict[str, str]:
        """Label -> novel title, from the ``Series`` landing posts (one per novel)."""
        cache = self._cache()
        if "series" not in cache:
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/summary/-/Series?alt=json&max-results=500"
            )
            titles: dict[str, str] = {}
            authors: dict[str, str] = {}
            completed = set()
            for e in data.get("feed", {}).get("entry") or []:
                terms = [c.get("term", "") for c in e.get("category", [])]
                code = next((t for t in terms if re.fullmatch(r"\d+", t)), None)
                if code:
                    titles[code], authors[code] = _series_title(e.get("title", {}).get("$t", ""))
                    if any(t.casefold() == "completed" for t in terms):
                        completed.add(code)
            cache["series"] = titles
            cache["completed"] = completed
            cache["authors"] = authors
        return cast(dict[str, str], cache["series"])

    def _is_completed(self, label: str) -> bool:
        self._series()
        return label in self._cache().get("completed", set())

    def label_title(self, label: str) -> str:
        return self._series().get(label) or super().label_title(label)

    def parse_toc(self, soup: Any, novel: Novel) -> None:
        super().parse_toc(soup, novel)
        # Drop the landing post (and any other non-chapter post) from the chapter list.
        novel.chapters = [c for c in novel.chapters if _CHAPTER.match(c.title)]
        for n, ch in enumerate(novel.chapters, 1):
            ch.id = n

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        """Status from the Series label; synopsis, author and cover from the landing post."""
        novel.status = (
            NovelStatus.completed.value if self._is_completed(label) else NovelStatus.ongoing.value
        )
        cands = [c for c in novel.chapters if not _CHAPTER.match(c.title)]
        info = None
        for c in cands[:3]:
            info = _landing_info(self.raw_soup(c.url), c.title)
            if info:
                break
        romanized = self._cache().get("authors", {}).get(label, "")
        if romanized:
            novel.author = romanized
        if not info:
            return
        syn, author, cover = info
        if syn:
            novel.synopsis = "\n".join(syn)
        if author:
            same = author.casefold() == romanized.casefold()
            novel.author = f"{romanized} ({author})" if romanized and not same else author
        if cover:
            novel.cover_url = cover

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            if soup.select_one("div.post-series-body"):
                raise LNException(f"Series landing post, not a chapter: {chapter.url}")
            raise LNException(f"No chapter body at {chapter.url}")
        for node in body.select("p[style*='nowrap']"):
            node.decompose()
        chapter.body = self.cleaner.extract_contents(body)
        return
