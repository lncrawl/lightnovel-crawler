"""choconovel.blogspot.com (ChocoNovel) — English BL web-novel translations,
Blogger, one series code label per novel.

- Catalog: the ``Series`` posts, one landing post per novel, each carrying the
  novel's code label. Their titles are the novel titles. Labels that are not
  novels (genres, status, ratings) are dropped by ``excluded_label_re`` and by
  the Series index.
- Chapters: the code label feed (``CODE - 32`` etc.).
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any, ClassVar, cast

from bs4 import BeautifulSoup

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.exceptions import LNException
from lncrawl.templates.blogger import BloggerLabelTemplate

logger = logging.getLogger(__name__)

_STATUS = {"ongoing": NovelStatus.ongoing.value, "completed": NovelStatus.completed.value}
# Landing-post tags that mark a novel as adult (R18 novels carry R18 / R-18 / Mature).
_ADULT_TAGS = {"r18", "r-18", "mature"}
# Lines of the landing post's text block that follow the synopsis (the info
# table's labels, and the first chapter-list links).
_LEAD_STOP = {
    "Author",
    "Language",
    "Country",
    "Total Chapters",
    "Published",
    "Tags",
    "Box",
    "Previous",
    "Next",
    "Chapter",
    "List",
    "Comments",
    "Reading History",
}


# A native-script title line (CJK only) at the end of the synopsis.
_CJK_ONLY = re.compile(r"^[　-〿぀-ヿ㐀-鿿豈-﫿＀-￯\s]+$")


def _landing_info(soup: BeautifulSoup, title: str) -> Any:
    """(synopsis lines, meta, status, cover, alternative titles) from a Series landing post, or None."""
    lead = soup.select_one("div.leading-8")
    info = soup.select_one("#extra-info")
    if lead is None or info is None:
        return None
    meta = {
        dt.get_text(" ", strip=True).lower(): dd.get_text(" ", strip=True)
        for dt, dd in zip(info.select("dt"), info.select("dd"))
    }
    lines = [x.strip() for x in lead.get_text("\n", strip=True).split("\n") if x.strip()]
    stop = next((i for i, x in enumerate(lines) if x in _LEAD_STOP), len(lines))
    syn = [
        x for x in lines[:stop] if not (title and " ".join(x.split()) == " ".join(title.split()))
    ]  # drops only the title line; text that starts with the title is kept
    alt: list[Any] = []
    if len(syn) > 1 and len(syn[-1]) <= 60 and _CJK_ONLY.match(syn[-1]):
        alt = [syn.pop()]
    art = soup.select_one("article") or soup
    head = [x.strip().lower() for x in art.get_text("\n", strip=True).split("\n")[:12]]
    # The info table ("138 Chapters (Completed)") is the site's status; the header chip is the fallback.
    m = re.search(r"\((ongoing|completed)\)", meta.get("total chapters", ""), re.IGNORECASE)
    status = (
        _STATUS[m.group(1).lower()] if m else next((_STATUS[w] for w in head if w in _STATUS), None)
    )
    img = art.select_one("img[src*='/img/b/']")
    cover = (
        re.sub(r"/[sw]\d+(-h\d+)?/", "/s0/", str(img["src"]), count=1)
        if img and img.get("src")
        else ""
    )
    return syn, meta, status, cover, alt


class ChocoNovelCrawler(BloggerLabelTemplate):
    extended_features = True
    can_search = True
    base_url = ["https://choconovel.blogspot.com/"]
    language = "en"
    body_selector = "article.prose"
    # Site-level: labels that are genres, status words, ratings or type words.
    excluded_label_re = re.compile(
        r"^(?:chapters?|projects?|series|ongoing|completed|dropped|romance|lock"
        r"|web ?novel|wn|bl|cn|kr|\d+(?:\.\d+)?)$",
        re.IGNORECASE,
    )
    # Site-level: language and type codes that look like novel codes.
    _NOT_CODES: ClassVar[set[str]] = {"BL", "CN", "KR", "WN"}
    _CODE_RE = re.compile(r"^[A-Z][A-Z0-9]{1,5}$")

    def _series(self) -> dict[str, str]:
        """The site's novel index: code label -> novel title, from the Series posts."""
        cache = self._cache()
        if "series" not in cache:
            data = self.scraper.get_json(
                f"{self.home_url}feeds/posts/summary/-/Series?alt=json&max-results=150"
            )
            feed = data.get("feed", {})
            index: dict[str, str] = {}
            for e in feed.get("entry") or []:
                codes = [
                    c.get("term", "")
                    for c in e.get("category", [])
                    if self._CODE_RE.match(c.get("term", ""))
                    and c.get("term") not in self._NOT_CODES
                ]
                if len(codes) == 1:
                    index.setdefault(codes[0], e.get("title", {}).get("$t", "").strip())
            total = int(feed.get("openSearch$totalResults", {}).get("$t", 0) or 0)
            if total > len(feed.get("entry") or []):
                logger.warning("Series index has %d posts; only the first 150 are read", total)
            cache["series"] = index
        return cast(dict[str, str], cache["series"])

    def list_labels(self) -> list[str]:
        index = self._series()
        return [t for t in super().list_labels() if t in index]

    def label_title(self, label: str) -> str:
        return self._series().get(label) or super().label_title(label)

    def parse_novel_extras(self, novel: Novel, label: str) -> None:
        """Synopsis, author, tags, status and cover from the Series landing post.

        The landing post is the entry whose title is not a ``CODE - n`` label and
        whose page has a "Total Chapters" row. Only that post supplies the metadata,
        and it is removed from the chapter list. Without one, nothing is taken.
        """
        cands = [
            c
            for c in novel.chapters
            if not re.match(rf"^\s*{re.escape(label)}\b", c.title, re.IGNORECASE)
        ]
        info = None
        landing = None
        for c in cands[:3]:
            found = _landing_info(self.raw_soup(c.url), c.title)
            if found and "total chapters" in found[1]:
                info = found
                landing = c
                break
        if info is None:
            return
        syn, meta, status, cover, alt = info
        novel.alternative_titles = alt
        novel.chapters = [c for c in novel.chapters if c is not landing]
        for n, ch in enumerate(novel.chapters, 1):
            ch.id = n
        if syn:
            novel.synopsis = "".join(f"<p>{html.escape(p)}</p>" for p in syn)
        if meta.get("author"):
            novel.author = meta["author"]
        if meta.get("tags"):
            novel.tags = [t.strip() for t in meta["tags"].split(",") if t.strip()]
            novel.is_adult = any(t.lower() in _ADULT_TAGS for t in novel.tags)
        if status:
            novel.status = status
        if cover:
            novel.cover_url = cover

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.raw_soup(chapter.url)
        body = soup.select_one(self.body_selector)
        if body is None:
            if "Total Chapters" in soup.get_text(" "):
                raise LNException(f"Series landing post, not a chapter: {chapter.url}")
            raise LNException(f"No chapter body at {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
        return
