"""dominantprogrammer.wordpress.com: WordPress.com blog of a human translator (Dominant Programmer).

Route: WordPress.com public API (wordpress_com). Each novel is a category: browse
lists the categories with at least _MIN_POSTS posts, minus _NON_NOVEL (one-shots,
uncategorized). The novel's title is its category name. Bodies are the post content;
the Prev / ToC / Next nav lines at the start and end are dropped. Every novel on
the blog is 18+, so is_adult is set for all of them.

Metadata comes from the novel's project page (a WordPress.com page whose title, or
whose URL slug, matches the category). Its "Novel Information" table holds Author,
Series Status, Translator and Genre (Fetish/Tags); its "Summary" row is the synopsis.
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any, cast
from urllib.parse import unquote, urlparse

from bs4 import Tag

from lncrawl.core import PageSoup
from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate

logger = logging.getLogger(__name__)

_SITE = "dominantprogrammer.wordpress.com"
_MIN_POSTS = 1
# Categories that are not novels.
_NON_NOVEL = re.compile(r"^(one[- ]?shots?|uncategorized)$", re.IGNORECASE)
# Nav line at the very start or end of a chapter body.
_NAV_START = re.compile(r"^\s*(?:Prev\s+)?ToC(?:\s+Next)?\s*", re.IGNORECASE)
_NAV_END = re.compile(r"\s*(?:Prev\s+)?ToC(?:\s+Next)?\s*$", re.IGNORECASE)
# A paragraph that holds only nav words ("ToC", "Next", "Prev ToC"): dropped at either end of a body.
_NAV_ONLY = re.compile(r"^(?:(?:Prev|ToC|Next)\s*)+$", re.IGNORECASE)
# Summary paragraph that is a posting-schedule note, not the blurb.
_SCHEDULE_NOTE = re.compile(r"\bscheduled\b|\bschedule\b", re.IGNORECASE)


def _key(text: str) -> str:
    """Comparison key: entities and apostrophes removed, other punctuation as separators."""
    text = html.unescape(text or "").replace("\xa0", " ")
    text = re.sub(r"['’`]", "", text).lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def _cell_text(el: Any) -> str:
    return " ".join((el.get_text("", strip=True) if el else "").split())


class DominantProgrammerCrawler(WordPressComBlogTemplate):
    base_url = ["https://dominantprogrammer.wordpress.com/"]
    language = "en"

    def _categories(self) -> Any:
        url = f"https://public-api.wordpress.com/rest/v1.1/sites/{_SITE}/categories?number=100"
        return self.get_json(url).get("categories") or []

    @staticmethod
    def _is_novel(cat: dict[str, Any]) -> bool:
        name = (cat.get("name") or "").strip()
        return bool(name) and not _NON_NOVEL.match(name)

    def _url_slug(self) -> str | None:
        """Category slug of the novel URL (category/<slug>/), decoded; None for other URLs."""
        segs = [s for s in urlparse(getattr(self, "novel_url", "") or "").path.split("/") if s]
        return unquote(segs[-1]) if len(segs) >= 2 and segs[-2] == "category" else None

    def novel_key(self, post: dict[str, Any]) -> str | None:
        # The category slug: the base class matches it against the novel URL.
        cats = [c for c in (post.get("categories") or {}).values() if self._is_novel(c)]
        if not cats:
            return None
        want = self._url_slug()
        for c in cats:
            if want and unquote(c["slug"]) == want:
                return unquote(c["slug"])
        return unquote(cats[0]["slug"])

    def _download_chapter_body(self, chapter: Chapter) -> str:
        body = super()._download_chapter_body(chapter)
        root = self.make_soup(body).body if body else None
        if not root:
            return body
        els = root.find_all(recursive=False)
        for el in els:
            text = " ".join(el.get_text(" ", strip=True).split())
            if text and not _NAV_ONLY.match(text):
                break
            el.decompose()
        for el in reversed(root.find_all(recursive=False)):
            text = " ".join(el.get_text(" ", strip=True).split())
            if text and not _NAV_ONLY.match(text):
                break
            el.decompose()
        strings = [s for s in cast(Tag, root.tag).find_all(string=True) if s.strip()]
        if strings:
            strings[0].replace_with(_NAV_START.sub("", strings[0], count=1))
            strings[-1].replace_with(_NAV_END.sub("", strings[-1], count=1))
        return "".join(str(el) for el in root.contents)

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        want = self._url_slug()
        title_key = _key(self.novel_title)
        for c in self._categories():
            if want and unquote(c["slug"]) == want:
                self.novel_title = c["name"].strip()
                title_key = _key(c["name"])
                break
        novel.is_adult = True
        page = self._project_page(title_key, want)
        if page is None:
            logger.warning("No project page for %s", self.novel_title)
            return
        self._read_project_page(page)

    def _project_page(self, title_key: str, slug: str | None) -> PageSoup | None:
        """Content of the project page whose title or URL slug is the novel's."""
        url = f"https://public-api.wordpress.com/rest/v1.1/sites/{_SITE}/posts/?type=page&number=100&fields=ID,title,URL,content"
        for post in self.get_json(url).get("posts") or []:
            page_slug = unquote(urlparse(post.get("URL") or "").path.rstrip("/").split("/")[-1])
            if _key(post.get("title")) == title_key or (slug and page_slug == slug):
                return self.make_soup(post.get("content") or "").body
        return None

    def _read_project_page(self, root: PageSoup) -> None:
        # "Novel Information" table: the label is the row's first cell (<th> or <td>), the value the second.
        rows: dict[str, Any] = {}
        for tr in root.find_all("tr"):
            cells = tr.find_all(["th", "td"])
            if len(cells) >= 2:
                rows.setdefault(_cell_text(cells[0]).lower(), cells[1])

        author = rows.get("author")
        if author:
            self.novel_author = " ".join(author.get_text("", strip=True).split())

        status = _cell_text(rows.get("series status")).lower()
        if "complete" in status:
            self.status = NovelStatus.completed
        elif "going" in status or "ongoing" in status:
            self.status = NovelStatus.ongoing
        elif "hiatus" in status:
            self.status = NovelStatus.hiatus

        translator = _cell_text(rows.get("translator"))
        if translator:
            self.translators = [translator]

        # Tags: a "Genre" cell holding a "Fetish/Tags" bullet with nested bullets, or a
        # "Fetish/Tags" row whose value is one tag per line (<br>).
        tags: list[str] = []
        genre = rows.get("genre")
        if genre:
            for li in genre.select("li"):
                if re.match(r"fetish\s*/\s*tags", _cell_text(li), re.IGNORECASE):
                    tags += [_cell_text(t) for t in li.select("li") if _cell_text(t)]
        for label, cell in rows.items():
            if re.match(r"fetish\s*/\s*tags", label, re.IGNORECASE):
                tags += [
                    s for s in (" ".join(x.split()) for x in cell.get_text("\n").split("\n")) if s
                ]
        if tags:
            self.novel_tags = list(dict.fromkeys(tags))

        self.novel_synopsis = self._summary(root)

    def _summary(self, root: PageSoup) -> str:
        """Blurb under the "Summary" label: the next row's cell, or the paragraphs after a heading."""
        for el in root.find_all(True):
            if _cell_text(el).lower() != "summary" or el.find(True):
                continue
            tr = el.closest("tr")
            if tr:
                nxt = cast(Tag, tr.tag).find_next_sibling("tr")
                td = nxt.find("td") if nxt else None
                lines = td.get_text("\n").split("\n") if td else []
            else:
                lines = []
                for sib in cast(Tag, el.tag).find_next_siblings():
                    if sib.name in ("h1", "h2", "h3", "h4", "table", "hr", "figure"):
                        break
                    lines += sib.get_text("\n").split("\n")
            paras = [" ".join(s.split()) for s in lines]
            return "\n".join(s for s in paras if s and not _SCHEDULE_NOTE.search(s))
        return ""
