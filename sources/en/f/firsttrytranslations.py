"""firsttrytranslations.wordpress.com: First Try Translations, WordPress.com blog of Japanese light and web novel translations.

Route: WordPress.com public API (wordpress_com). The blog has no novel categories: a novel is the series
name in its post titles ('Series: Chapter 3', 'Series – C3', 'Series (LN): Prologue'). Browse lists
the series found in the posts; a novel URL is <home>/<series slug>/. A series' table-of-contents page
(home menu, '*-table-of-contents/' or '*-toc/') gives 'Raw Title:', 'Author:' and 'Description:'.
"""

from __future__ import annotations

from html import unescape
import re
from typing import Any
from urllib.parse import unquote

from slugify import slugify

from lncrawl.core.models import Novel, NovelStatus, SearchResult
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate

# Group announcements and illustration posts are not chapters.
_NOT_CHAPTER = re.compile(r"^\[|illustrations?\b", re.IGNORECASE)
# The series name is the title before its '(LN)', colon, or dash-separated chapter part.
_SPLIT = re.compile(r"\s*(?:\(LN\)|:|\s[–-]\s)")
_TOC = re.compile(r"(?:table-of-contents|-toc)$")
_LABEL = re.compile(
    r"(Raw Title|Author|Artist|Illustrations?|Description|Share this)\s*:|(Table of Contents)\s*:?",
    re.IGNORECASE,
)
_PLACEHOLDER = re.compile(r"gravatar|blavatar", re.IGNORECASE)


class FirstTryTranslationsCrawler(WordPressComBlogTemplate):
    base_url = ["https://firsttrytranslations.wordpress.com/"]
    language = "en"

    def novel_key(self, post: dict[str, Any]) -> str | None:
        title = unescape(post.get("title") or "").strip()
        if _NOT_CHAPTER.search(title):
            return None
        return _SPLIT.split(title, 1)[0].strip() or None

    def _novel_term(self) -> None:
        """No category or tag filter: every post is read and matched by series name."""
        return

    def _catalog(self) -> Any:
        if getattr(self, "_cat", None) is None:
            # Titles differ only by case across posts ('Reincarnated after…' / 'Reincarnated After…'): one series.
            names: dict[str, Any] = {}
            for post in self._posts():
                name = self.novel_key(post)
                if name:
                    names.setdefault(name.lower(), name)
            base = self.home_url.rstrip("/")
            self._cat = [SearchResult(title=n, url=f"{base}/{slugify(n)}/") for n in names.values()]
        return self._cat

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][:50]

    def _toc_pages(self) -> Any:
        """Table-of-contents pages from the home menu, keyed by their URL slug."""
        if getattr(self, "_tocs", None) is None:
            base = self.home_url.rstrip("/")
            pages: dict[str, Any] = {}
            for a in self.get_soup(self.home_url).select("a[href]"):
                href = str(a["href"]).split("?")[0].split("#")[0].rstrip("/")
                if href.startswith(base + "/") and _TOC.search(href):
                    pages.setdefault(href.rsplit("/", 1)[-1], href + "/")
            self._tocs = pages
        return self._tocs

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        self.status = NovelStatus.unknown
        slug = slugify(unquote(self.novel_url.rstrip("/").split("/")[-1]))
        url = next((u for s, u in self._toc_pages().items() if slug in s), None)
        if not url:
            # The last page read is the home page, whose meta description is site boilerplate:
            # drop it so the core meta fallback does not take it as the synopsis.
            self.last_soup = None
            return
        soup = self.get_soup(url)
        body = soup.select_one("div.entry-content")
        if not body:
            return
        text = " ".join(body.get_text(" ", strip=True).split())
        labels = list(_LABEL.finditer(text))
        fields: dict[str, Any] = {}
        for i, m in enumerate(labels):
            end = labels[i + 1].start() if i + 1 < len(labels) else len(text)
            fields.setdefault((m.group(1) or m.group(2)).lower(), text[m.end() : end].strip())
        self.novel_author = fields.get("author", "")
        raw = fields.get("raw title", "")
        self.alternative_titles = [raw] if raw else []
        self.novel_synopsis = fields.get("description", "")
        og = soup.select_one("meta[property='og:image']")
        cover = og["content"] if og else None
        self.novel_cover = str(None) if not cover or _PLACEHOLDER.search(str(cover)) else str(cover)
