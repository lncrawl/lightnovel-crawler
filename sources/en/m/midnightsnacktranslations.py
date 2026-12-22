"""midnightsnacktranslations.wordpress.com (Midnight Snack Translations) - human translations.

WordPress.com blog read through the public API (``WordPressComBlogTemplate``);
the blog host answers browsers with a checking challenge. Every post is in the
default Uncategorized category, so a novel is the title prefix of its posts
("<Title> – Chapter N – <subtitle>"). A handful of early posts are titled only
"Chapter 1".."Chapter 6" with no novel name anywhere in the title; they belong
to no discoverable novel and are not listed.

Chapter bodies open with a "<strong>Chapter N: <subtitle></strong>" line, which
is dropped (the downloader adds the chapter title as a heading). The site has no
per-novel pages, so author, cover, synopsis and status are not published.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, cast
from urllib.parse import quote

from slugify import slugify

from lncrawl.core.models import Chapter, Novel, SearchResult
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/midnightsnacktranslations.wordpress.com/"
_MAX_PAGES = 50
_TITLE_RE = re.compile(r"^(.+?)\s*[–—-]\s*(?:Chapter|Prologue|Epilogue)\b", re.IGNORECASE)
_HEAD_RE = re.compile(r"^Chapter\s+[\d.]+(?:\s*[:–—-]|$)", re.IGNORECASE)


def _novel_key(title: str) -> str | None:
    m = _TITLE_RE.match(title)
    return m.group(1).strip() if m else None


class MidnightSnackTranslationsCrawler(WordPressComBlogTemplate):
    base_url = ["https://midnightsnacktranslations.wordpress.com/"]
    language = "en"

    def novel_key(self, post: dict[str, Any]) -> str | None:
        return _novel_key(unescape(str(post.get("title") or "")).strip())

    # -- search / browse (titles only, grouped by novel prefix) --------- #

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

    # -- novel / chapter -------------------------------------------------- #

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        name = r"\s+".join(re.escape(w) for w in self.novel_title.split())
        prefix = re.compile(rf"^{name}\s*[–—-]\s*", re.IGNORECASE)
        for ch in self.chapters:
            ch.title = prefix.sub("", ch.title).strip()

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        if not soup.body:
            return html
        for p in list(soup.body.find_all("p"))[:3]:
            text = " ".join(p.get_text(" ", strip=True).split())
            if text and len(text) < 140 and _HEAD_RE.match(text):
                p.extract()
            else:
                break
        return self.cleaner.extract_contents(soup.body)
