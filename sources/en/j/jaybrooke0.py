"""jaybrooke0.wordpress.com (Jaybrooke Translations) - human translations of Japanese novels.

WordPress.com blog read through the public API (``WordPressComBlogTemplate``);
the blog host answers browsers with a checking challenge. There are no novel
categories (the categories are short codes and one novel is split between a code
and Uncategorized), so a novel is the title prefix of its posts ("<Title>: Chapter
N", or "<Title> (Oneshot)" for one-shot works).

Where a series page exists ("instant-messiah", "yandere-idol", ...) it carries
labelled lines: Raw Title, Author, Translator, Status and a Description followed
by the table of contents. Chapter bodies end with a site credit line, a
translator's note with a Patreon appeal and a Previous/Next nav line, which are
dropped. Listed chapters whose post holds only that footer (no story text) are
skipped and logged.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, cast
from urllib.parse import quote, quote_plus

from slugify import slugify

from lncrawl.core.models import Chapter, Novel, NovelStatus, SearchResult
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/jaybrooke0.wordpress.com/"
_API_V2 = "https://public-api.wordpress.com/wp/v2/sites/jaybrooke0.wordpress.com/"
_MAX_PAGES = 20
_CHAPTER_PREFIX_RE = re.compile(r"^(.+?)\s*:\s*Chapter\b", re.IGNORECASE)
_ONESHOT_RE = re.compile(r"^(.+?)\s*\(Oneshot\)\s*$", re.IGNORECASE)
_LABEL_RE = re.compile(
    r"^(Raw Titles?|Author|Translator|Status|Description)\s*:\s*(.*)$", re.IGNORECASE
)
_NAV_RE = re.compile(
    r"^(?:(?:Previous|Next|Last) Chapter|Table of Contents)(?:\s*\|\s*(?:Previous|Next|Last) Chapter|(?:\s*\|\s*Table of Contents))*\s*$",
    re.IGNORECASE,
)
_TN_HEAD_RE = re.compile(r"^Translator['\u2019]s Note\s*:?$", re.IGNORECASE)
_CREDIT_RE = re.compile(r"^Translated by\b.{0,80}$", re.IGNORECASE)
_PATREON_RE = re.compile(r"patreon", re.IGNORECASE)


def _status(value: str) -> NovelStatus | None:
    low = value.lower()
    if "drop" in low:
        return NovelStatus.cancelled
    if "complet" in low:
        return NovelStatus.completed
    if "hiatus" in low:
        return NovelStatus.hiatus
    if "translat" in low or "ongoing" in low:
        return NovelStatus.ongoing
    return None


def _novel_key(title: str) -> str | None:
    m = _CHAPTER_PREFIX_RE.match(title) or _ONESHOT_RE.match(title)
    return m.group(1).strip() if m else None


class Jaybrooke0Crawler(WordPressComBlogTemplate):
    base_url = ["https://jaybrooke0.wordpress.com/"]
    language = "en"

    def novel_key(self, post: dict[str, Any]) -> str | None:
        return _novel_key(unescape(str(post.get("title") or "")).strip())

    # -- search / browse (titles only; the blog holds few posts) -------- #

    def _catalog(self) -> list[SearchResult]:
        cached = getattr(self, "_catalog_cache", None)
        if cached is not None:
            return cast(list[SearchResult], cached)
        counts: dict[str, int] = {}
        handle: str | None = None
        seen_handles: set[str] = set()
        for _ in range(_MAX_PAGES):
            url = f"{_API}posts/?number=100&fields=ID,title,URL,date&order=ASC"
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url) or {}
            batch = data.get("posts") or []
            for post in batch:
                key = self.novel_key(post)
                if key:
                    counts[key] = counts.get(key, 0) + 1
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch or handle in seen_handles:
                break
            seen_handles.add(handle)
        catalog = [
            SearchResult(
                title=title,
                url=f"{self.home_url}{slugify(title)}/",
                info=f"{count} chapters",
            )
            for title, count in sorted(counts.items(), key=lambda kv: -kv[1])
        ]
        self._catalog_cache = catalog
        return catalog

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][:50]

    # -- novel ---------------------------------------------------------- #

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        prefix = re.compile(rf"^{re.escape(self.novel_title)}\s*:\s*", re.IGNORECASE)
        oneshot = re.compile(rf"^{re.escape(self.novel_title)}\s*\(Oneshot\)$", re.IGNORECASE)
        for ch in self.chapters:
            ch.title = prefix.sub("", ch.title).strip()
            if oneshot.match(ch.title) or ch.title.lower() == "(oneshot)":
                ch.title = "Oneshot"
        # Some listed chapters are empty stubs on the site: only the footer lines
        # (site credit / nav) are posted, with no story text. Skip and log them.
        kept = [ch for ch in self.chapters if self._story_words(ch.url) > 0]
        if len(kept) != len(self.chapters):
            logger.info(
                "Skipped %d empty chapter(s) of %s",
                len(self.chapters) - len(kept),
                self.novel_url,
            )
            self.chapters = kept
            for n, ch in enumerate(self.chapters, 1):
                ch.id = n
        self._parse_series_page()

    def _story_words(self, url: str) -> int:
        soup = self.make_soup(self._bodies.get(url, ""))
        words = 0
        for p in soup.find_all("p"):
            text = " ".join(p.get_text(" ", strip=True).split())
            if text and not (
                _NAV_RE.match(text) or _CREDIT_RE.match(text) or _PATREON_RE.search(text)
            ):
                words += len(text.split())
        return words

    def _parse_series_page(self) -> None:
        slug = quote_plus(self.novel_url.rstrip("/").split("/")[-1])
        data = self.get_json(f"{_API_V2}pages?slug={slug}&_fields=content.rendered")
        if not isinstance(data, list) or not data:
            return
        soup = self.make_soup(str((data[0].get("content") or {}).get("rendered") or ""))
        img = soup.select_one("img")
        if img:
            url = self.image_url(img)
            if url:
                self.novel_cover = url.split("?")[0]
        synopsis: list[str] = []
        in_desc = False
        for p in soup.find_all("p"):
            lines = [" ".join(x.split()) for x in p.get_text("\n").split("\n")]
            lines = [x for x in lines if x]
            if not lines:
                continue
            text = " ".join(lines)
            m = _LABEL_RE.match(lines[0])
            if m:
                label, value = m.group(1).lower(), m.group(2).strip()
                in_desc = label == "description"
                if value and label == "description":
                    synopsis.append(value)
                elif value and label == "author":
                    self.novel_author = value
                elif value and label == "translator":
                    self.translators = [value]
                elif value and label == "status":
                    status = _status(value)
                    if status:
                        self.status = status
                elif label.startswith("raw title"):
                    # One title per line (<br>-separated, or a <strong> of its own):
                    # English, Japanese, romaji.
                    titles = ([value] if value else []) + lines[1:]
                    titles = [t for t in titles if t.lower() != self.novel_title.lower()]
                    if titles:
                        self.alternative_titles = titles
                continue
            if in_desc:
                if text.lower() == "table of contents":
                    break
                synopsis.append(text)
        if synopsis:
            self.novel_synopsis = "\n\n".join(synopsis)

    # -- chapter -------------------------------------------------------- #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        if not soup.body:
            return html
        for el in list(soup.body.find_all(["p", "div"])):
            if not el.parent:
                continue
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text or len(text) >= 300:
                continue
            if (
                _NAV_RE.match(text)
                or _CREDIT_RE.match(text)
                or _TN_HEAD_RE.match(text)
                or _PATREON_RE.search(text)
            ):
                el.extract()
        return self.cleaner.extract_contents(soup.body)
