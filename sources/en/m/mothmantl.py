"""mothmantl.wordpress.com: WordPress.com blog of a BL translation group (human English).

Route: WordPress.com public API (wordpress_com) for the posts; the novel list is the
blog's /project-archive/ page, read from its Ongoing / Completed / Dropped headings.
Dropped novels are listed with status cancelled.

Chapter posts are titled "<Prefix> – Chapter N" or "<Full title> [Chapter N]". The
prefix is the novel's own label and no table maps it to a novel. A novel's page
links to its chapter posts; the prefixes of those posts name the novel, and every
post with one of those prefixes is read, linked or not. Posts whose title is not a
chapter (site news, musings) are not read.

Start chapter: the novel page sets it. Posts numbered below the lowest chapter the
page links are not read. Unnumbered posts (Prologue, Extra, Family Tree) are read.

Each novel's page gives the author and synopsis.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import unquote, urlparse

from lncrawl.core.models import Chapter, Novel, NovelStatus, Volume
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate
from lncrawl.utils.source_tools import require

logger = logging.getLogger(__name__)
_SITE = "mothmantl.wordpress.com"
_ARCHIVE = f"https://{_SITE}/project-archive/"
# "<prefix> – Chapter N", "<prefix> – Extra 2", "<full title> [Chapter N]".
_CHAPTER = re.compile(
    r"^(?P<prefix>.+?)\s*(?:[–—-]|\[)\s*"
    r"(?P<rest>(?:Chapter|Prologue|Extra|Epilogue|Family Tree)\b[^\]]*?)\s*\]?$",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"^Chapter\s+(\d+)\b", re.IGNORECASE)
_DATED = re.compile(r"/\d{4}/\d{2}/\d{2}/")
_HEADINGS = ("h1", "h2", "h3", "h4")
# Nav paragraphs at the foot of each body ("<< Previous Chapter", "Table of Contents", "Next Chapter >>").
_NAV_P = re.compile(
    r"<p>\s*(?:(?:&lt;&lt;|<<)\s*Previous(?: Chapter)?|Table of Contents|Next(?: Chapter)?\s*(?:&gt;&gt;|>>))\s*</p>"
)
# Archive headings ("Ongoing:", "Completed:", "Dropped:") -> status of the links below them.
_STATUS_WORDS = (
    ("ongoing", NovelStatus.ongoing),
    ("completed", NovelStatus.completed),
    ("dropped", NovelStatus.cancelled),
)
_AUTHOR = re.compile(r"Author:\s*([^()]+?)\s*\([^)]*\)\s*")
# The site's Ko-fi footer line, the last paragraph of most bodies.
_KOFI_TAIL = re.compile(r"<p[^>]*>\s*Buy me a coffee\??\s*</p>\s*$", re.IGNORECASE)


def _slug_of_page(url: str) -> str:
    return url.rstrip("/").split("/")[-1]


def _norm(url: str) -> str:
    return unquote(url).rstrip("/")


def _parse(title: str) -> tuple[str, str] | None:
    """(prefix, rest) of a chapter post title, or None if the title is not a chapter."""
    m = _CHAPTER.match(unescape(title).strip())
    if not m:
        return None
    return m.group("prefix").strip(), m.group("rest").strip()


def _number(rest: str) -> int | None:
    m = _NUMBER.match(rest)
    return int(m.group(1)) if m else None


class MothmantlCrawler(WordPressComBlogTemplate):
    base_url = ["https://mothmantl.wordpress.com/"]
    language = "en"
    _archive_cache = None

    def _archive(self) -> list[tuple[str, str, NovelStatus]]:
        """(slug, title, status) of the novels on the archive page, Dropped ones included."""
        if self._archive_cache is None:
            self._archive_cache = self._read_archive()
        return self._archive_cache

    def _read_archive(self) -> list[tuple[str, str, NovelStatus]]:
        soup = self.get_soup(_ARCHIVE)
        main = soup.select_one("div.entry-content") or soup.body
        main = require(main, "archive list", _ARCHIVE)
        out, seen = [], set()
        status = NovelStatus.unknown
        for el in main.find_all(["h1", "h2", "h3", "h4", "a"]):
            if el.name != "a":
                text = " ".join(el.get_text(" ", strip=True).split()).lower()
                for word, st in _STATUS_WORDS:
                    if text.startswith(word):
                        status = st
                continue
            if el.closest(", ".join(_HEADINGS)):
                continue
            href = str(el.get("href", "") or "").split("?")[0]
            path = [s for s in urlparse(href).path.split("/") if s]
            if _SITE not in href or len(path) != 1:
                continue
            slug = path[0]
            title = " ".join(el.get_text(" ", strip=True).split())
            if not slug or slug in seen or not title:
                continue
            seen.add(slug)
            out.append((slug, title, status))
        return out

    def _read_novel(self, novel: Novel) -> None:
        slug = _slug_of_page(self.novel_url)
        entry = next((e for e in self._archive() if e[0] == slug), None)
        if entry is None:
            raise LNException(f"Not a listed novel on {_SITE}: {self.novel_url}")
        self.novel_title = entry[1]
        self.status = entry[2]

        soup = self.get_soup(self.novel_url)
        main = require(
            soup.select_one("div.entry-content") or soup.body,
            "novel page content",
            self.novel_url,
        )
        text = " ".join(main.get_text(" ", strip=True).split())
        m = _AUTHOR.search(text)
        if m:
            self.novel_author = m.group(1).strip()
            rest = text[m.end() :]
            self.novel_synopsis = rest.split("Chapter List:")[0].strip()
        og = soup.select_one("meta[property='og:image']")
        if og and og.get("content"):
            self.novel_cover = str(og["content"] or "")

        # The chapter posts this page links; their prefixes name the novel's posts.
        linked = {
            _norm(str(a["href"]))
            for a in main.select("a[href]")
            if _DATED.search(str(a.get("href", "") or ""))
        }
        parsed: list[Any] = []
        for post in self._posts():
            parts = _parse(post.get("title") or "")
            if parts is None:
                continue
            url = _norm(post["URL"])
            parsed.append((post, url, parts[0], parts[1], url in linked))
        prefixes = {prefix for _, _, prefix, _, is_linked in parsed if is_linked}
        if not prefixes:
            raise LNException(f"No chapter posts linked from {self.novel_url}")
        numbers = [_number(rest) for _, _, _, rest, is_linked in parsed if is_linked]
        start = min((n for n in numbers if n is not None), default=1)

        self._bodies = {}
        seen, locked = set(), 0
        for post, url, prefix, rest, _ in parsed:
            if prefix not in prefixes or url in seen:
                continue
            n = _number(rest)
            if n is not None and n < start:
                continue
            seen.add(url)
            if self._is_locked(post):
                locked += 1
                continue
            body = (post.get("content") or "").strip()
            if not body:
                raise LNException(f"Empty body in the API for {post['URL']}")
            self._bodies[post["URL"]] = body
            self.chapters.append(
                Chapter(id=len(self.chapters) + 1, url=post["URL"], title=rest, volume=1)
            )
        if locked:
            logger.info("Skipped %d locked post(s) of %s", locked, self.novel_url)
        if not self.chapters:
            raise LNException(f"No unlocked chapters for {self.novel_url}")
        self.volumes = [Volume(id=1)]

    def _download_chapter_body(self, chapter: Chapter) -> str:
        body = _NAV_P.sub("", super()._download_chapter_body(chapter))
        return _KOFI_TAIL.sub("", body)
