"""itoshiikoto.wordpress.com — いとしいこと, fan translations of Japanese BL novels (WordPress.com API).

Novel = the base title of its posts ("Parasitic Soul: Vol 1 – Ch 1" -> "Parasitic Soul";
"The King of Light and Shadow, Vol. 1: ..." -> "The King of Light and Shadow"; "LOVE (30): ..."
-> "LOVE 30", as "KISS 30: ..." -> "KISS 30"). The blog files novels under per-author categories,
so titles are read from the posts. Posts titled "Story N" are short stories, not chapters, and
are dropped. A title with fewer than 3 posts is not a novel.

Volume: the "Vol N" of a chapter's title, else the "Volume N" entry of a table of contents that
links to it, else volume 1. Author and synopsis come from the "Author:" / "Synopsis:" block of the
novel's post. The "Table of Content(s)" links of the site's navigation are removed from bodies.
"""

from __future__ import annotations

from collections import Counter
from html import unescape
import logging
import re
from typing import Any, cast
from urllib.parse import quote, unquote, urlparse

from bs4 import Tag
from slugify import slugify

from lncrawl.core.models import Novel, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate

logger = logging.getLogger(__name__)
_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_MAX_PAGES = 50
_FIELDS = "ID,title,URL,content,categories,tags,date"
# Part of the catalog cache key: bump it when the catalog rules change, so old rows are not reused.
_CATALOG_VERSION = 2
_MIN_CHAPTERS = 3
# Series suffixes: "[Illustrated]", ": Chapter 1", " – Prologue", ", Vol. 1: ...".
_SUFFIX = re.compile(r"\s*(?:\[[^\]]*\]|,\s*Vol\.?\s*\d+.*|:\s.*|\s[–—-]\s.*)$", re.IGNORECASE)
_PAREN_NUMBER = re.compile(r"\s*\((\d+)\)$")
_SHORT_STORY = re.compile(r"\bStory \d+\b", re.IGNORECASE)
_VOLUME = re.compile(r"\bVol(?:ume)?\.?\s*(\d+)\b", re.IGNORECASE)
_VOLUME_LABEL = re.compile(r"volume\s*(\d+)", re.IGNORECASE)
_TOC_HEADING = re.compile(r"\W*table of contents\W*", re.IGNORECASE)
# Navigation link under each chapter: "Table of Content", to the series page.
_NAV_LINK = re.compile(r"\W*table of contents?\W*", re.IGNORECASE)


def _novel_base(title: str) -> str | None:
    title = unescape(title or "").replace("’", "'")
    if _SHORT_STORY.search(title):
        return None
    base = _SUFFIX.sub("", title).strip()
    # A number in parentheses is part of the name: "LOVE (30)" is "LOVE 30", like "KISS 30".
    base = _PAREN_NUMBER.sub(r" \1", base).strip()
    return base or None


def _slug_of(url: str) -> str:
    """Permalink slug of a post URL: the last path segment, without the date that a re-publish changes."""
    segs = [s for s in unquote(urlparse(url).path).split("/") if s]
    return segs[-1].lower() if segs else ""


def _title_volume(title: str) -> int | None:
    m = _VOLUME.search(unescape(title or ""))
    return int(m.group(1)) if m else None


class ItoshiikotoCrawler(WordPressComBlogTemplate):
    base_url = ["https://itoshiikoto.wordpress.com/"]
    language = "en"

    def initialize(self) -> None:
        super().initialize()
        self._rows_cache: list[dict[str, Any]] | None = None
        self._posts_cache: list[dict[str, Any]] | None = None
        self._toc_cache: dict[str, int] | None = None

    # ---- posts ---------------------------------------------------------

    def _all_posts(self) -> list[dict[str, Any]]:
        """Every post, oldest first. Raises rather than return part of them: a catalog built on
        part of the list would be cached as complete."""
        host = urlparse(self.home_url).netloc
        posts: list[dict[str, Any]] = []
        handle = None
        seen: set[str] = set()
        for _ in range(_MAX_PAGES):
            url = f"{_API}{host}/posts/?number=100&order=ASC&fields={_FIELDS}"
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url)
            batch = data.get("posts") or []
            posts += batch
            handle = (data.get("meta") or {}).get("next_page")
            if not handle:
                return posts
            # An empty page or a repeated handle means the list ended early.
            if not batch or handle in seen:
                raise LNException(f"Post list of {host} ends early after {len(posts)} posts")
            seen.add(handle)
        raise LNException(f"More than {_MAX_PAGES} pages of posts on {host}: not read in full")

    def _posts(self) -> list[dict[str, Any]]:
        if self._posts_cache is None:
            self._posts_cache = self._all_posts()
        return self._posts_cache

    # ---- catalog -------------------------------------------------------

    def _build_rows(self) -> list[dict[str, Any]]:
        counts: Counter[Any] = Counter()
        shown: dict[str, str] = {}
        for post in self._posts():
            base = _novel_base(str(post.get("title") or ""))
            if not base:
                continue
            counts[base.lower()] += 1
            shown.setdefault(base.lower(), base)
        rows = [
            {"title": shown[k], "count": n} for k, n in counts.most_common() if n >= _MIN_CHAPTERS
        ]
        if len(rows) < 5:
            raise LNException(f"Only {len(rows)} novels on {self.home_url}")
        return rows

    def _rows(self, build: bool = False) -> list[dict[str, Any]]:
        if self._rows_cache is None:
            self._rows_cache = self._build_rows()
        return self._rows_cache

    # ---- template hooks ------------------------------------------------

    def novel_key(self, post: dict[str, Any]) -> str | None:
        return _novel_base(str(post.get("title") or ""))

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        want = slugify(unquote_last(self.novel_url))
        title = next(
            (r["title"] for r in self._rows(build=True) if slugify(r["title"]) == want),
            None,
        )
        if title is None:
            raise LNException(f"Not a novel of this site: {self.novel_url}")
        self.novel_title = title
        info = self._info_text(title)
        self.novel_author = _field(info, "Author")
        self.novel_synopsis = _field(info, "Synopsis")

        toc = self._toc_volumes()
        for chapter in self.chapters:
            chapter.volume = _title_volume(chapter.title) or toc.get(_slug_of(chapter.url)) or 1
        self.volumes = [
            Volume(id=v) for v in sorted({c.volume for c in self.chapters if c.volume is not None})
        ]

        for url, html in list(self._bodies.items()):
            self._bodies[url] = self._strip_nav(html)

    def _info_text(self, title: str) -> str:
        """Plain text of the first post of the novel that carries an "Author:" block."""
        for post in self._posts():
            if _novel_base(str(post.get("title") or "")) != title:
                continue
            text = " ".join(re.sub(r"<[^>]+>", " ", unescape(post.get("content") or "")).split())
            if "Author:" in text and "Synopsis:" in text:
                return text
        return ""

    def _toc_volumes(self) -> dict[str, int]:
        """Chapter permalink slug -> volume, from each "Volume N" entry of a table of contents."""
        if self._toc_cache is None:
            out: dict[str, int] = {}
            for post in self._posts():
                content = post.get("content") or ""
                if "Table of Contents" not in content:
                    continue
                soup = self.make_soup(content)
                for head in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p"]):
                    if not _TOC_HEADING.fullmatch(" ".join(head.get_text(" ").split())):
                        continue
                    lst = cast(Tag, head.tag).find_next_sibling(["ul", "ol"])
                    if lst is None:
                        continue
                    for li in lst.find_all("li", recursive=False):
                        label = " ".join(
                            s for s in cast(Tag, li.tag).find_all(string=True, recursive=False)
                        )
                        m = _VOLUME_LABEL.match(" ".join(label.split()))
                        if not m:
                            continue
                        for a in li.find_all("a", href=True):
                            out[_slug_of(str(a["href"]))] = int(m.group(1))
                    break
            self._toc_cache = out
        return self._toc_cache

    def _strip_nav(self, html: str) -> str:
        """Body without the site's navigation: the "Table of Content" link and the table of
        contents (heading and its list of chapter links)."""
        soup = self.make_soup(html)
        for p in soup.find_all("p"):
            if p.find("a", href=True) and _NAV_LINK.fullmatch(" ".join(p.get_text(" ").split())):
                p.decompose()
        for head in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p"]):
            if not _TOC_HEADING.fullmatch(" ".join(head.get_text(" ").split())):
                continue
            lst = cast(Tag, head.tag).find_next_sibling(["ul", "ol"])
            if lst is not None and len(lst.find_all("a", href=True)) >= 3:
                lst.decompose()
                head.decompose()
        return str(soup)


def unquote_last(url: str) -> str:
    return urlparse(url).path.rstrip("/").split("/")[-1]


def _field(text: str, label: str) -> str:
    """Value of a "<label>: ..." field, up to the next known label."""
    m = re.search(
        rf"{label}:\s*(.+?)\s*(?=Original name:|Author:|Synopsis:|Publisher:|Raw Source|Table of Content|$)",
        text,
    )
    return m.group(1).strip() if m else ""
