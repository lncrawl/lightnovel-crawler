"""orchidtalestranslations.wordpress.com: WordPress.com blog of an English Chinese-novel translation team.

Route: WordPress.com public API (wordpress_com). One category = one novel: its posts are the
novel's chapters, oldest first. The novel's URL is its category page
(``<home>category/<slug>/``), so a category slug and its novel name slugify the same way.
The site's own buckets (Uncategorized, Author), author folders (a category that parents
novel categories) and empty categories are not novels. A post filed only under a bucket is
that bucket's prologue: it goes to its child novel (the one its title starts with, when
the bucket has several).

Catalog: the blog's categories with posts (WordPress.com API), listed by the mixin.
Metadata: the novel's series page from the home menu gives the author and the synopsis.
Its "Author:" line and "Synopsis:" block are read; the custom tags are read but drop the
author's name and "X by Y" entries. Translator is not shown on these pages, so none is
recorded. Chapters are the posts themselves: password-protected or paywalled posts are
skipped and counted, and translator notes stay in the body.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, Optional, cast
from urllib.parse import quote, unquote, urlparse

from bs4 import Tag
from bs4.element import NavigableString
from slugify import slugify

from lncrawl.core import PageSoup
from lncrawl.core.models import Chapter, Novel
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)

logger = logging.getLogger(__name__)

# WordPress buckets that are not novels.
_NON_NOVEL = re.compile(r"^(no-category|uncategorized|author)$")
# Adult-content category or tag names.
_ADULT = re.compile(r"^(18\+|r-?18|adult|nsfw|mature)$", re.IGNORECASE)
# Paywall text on a post (early access, Patreon-only).
_LOCKED = re.compile(r"\b(?:early access|available on patreon|patreon exclusive)\b", re.IGNORECASE)
# Labels on a series page: "Author:" (value on the same or next line), "Synopsis:" block,
# and the end of the synopsis block.
_AUTHOR = re.compile(r"^Author:\s*(.*)$")
_SYN_HEAD = re.compile(r"^Synopsis:\s*(.*)$")
_SYN_END = re.compile(r"^(Custom Tags:|Table of Contents:|Translator)", re.IGNORECASE)
_TAGS = re.compile(r"^Custom Tags:\s*(.*)$")


# Watermark sentences the site adds to each chapter; the blog's own name is never written here.
_WATERMARK = [
    re.compile(
        r"If you are not reading this on\s+\S+,?\s+(?:then\s+)?this has been posted without (?:the )?translator[’']s consent\.?",
        re.IGNORECASE,
    ),
    re.compile(r"This translation is the property of [^.]*\.?", re.IGNORECASE),
    re.compile(r"^\s*©[^.\n]{0,80}$"),
]


def _lines(soup: PageSoup) -> list[Any]:
    root = soup.select_one("div.entry-content") or soup.select_one("article") or soup.body
    if not root:
        return []
    return [line.strip() for line in root.get_text("\n", strip=True).split("\n") if line.strip()]


class OrchidTalesTranslationsCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://orchidtalestranslations.wordpress.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL
    adult_re = _ADULT
    locked_re = _LOCKED
    # A novel's URL is always its category page (read by category slug), never a series page.
    category_fallback = True
    catalog_info = None

    def _categories(self) -> list[Any]:
        cats = super()._categories()
        # A category that is the parent of another novel's category is an author bucket, not a novel.
        parents = {c.get("parent") for c in cats if c.get("parent")}
        return [c for c in cats if c.get("ID") not in parents]

    def _raw_categories(self) -> list[Any]:
        """Every category with posts, buckets included (cached)."""
        if getattr(self, "_raw_cache", None) is None:
            self._raw_cache = super()._categories()
        return self._raw_cache

    def _bucket_children(self) -> dict[int, list[Any]]:
        """Child novel names of each bucket category, keyed by the bucket's category ID."""
        if getattr(self, "_children_cache", None) is None:
            self._children_cache: dict[Any, list[str]] = {}
            for c in self._raw_categories():
                if c.get("parent"):
                    name = unescape(c.get("name") or "").strip()
                    self._children_cache.setdefault(c["parent"], []).append(name)
        return self._children_cache

    def _novel_term(self) -> str | None:
        """A child novel is read through its bucket: the API returns a bucket's posts with its
        children's, and the bucket-only prologue is among them. read_novel keeps the
        posts whose novel_key is this novel."""
        term = super()._novel_term()
        if not term:
            return term
        slug = unquote(term.split("=", 1)[1])
        cats = self._raw_categories()
        cat = next((c for c in cats if c.get("slug") == slug), None)
        bucket = next(
            (c for c in cats if cat and cat.get("parent") and c.get("ID") == cat["parent"]),
            None,
        )
        if bucket and bucket.get("slug"):
            return f"category={quote(bucket['slug'], safe='')}"
        return term

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = getattr(self, "_bodies", {}).pop(chapter.url, "")
        if not html:
            return super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        root = soup.body or soup
        # The navigation table ("<chapter> | TOC | <chapter>") at the top goes; its figure goes with it.
        for tb in root.find_all("table"):
            t = " ".join(tb.get_text(" ", strip=True).split())
            if len(t) < 300 and re.search(r"\b(TOC|Table of Contents)\b", t, re.IGNORECASE):
                parent = tb.parent
                tb.decompose()
                if parent and parent.name in ("figure", "p") and not parent.get_text(strip=True):
                    parent.decompose()
        want = " ".join((chapter.title or "").lower().split())
        first = next(iter(root.find_all("p", recursive=False)[:2]), None)
        if (
            want
            and first
            and " ".join(first.get_text(" ", strip=True).lower().split()).startswith(want)
        ):
            first.decompose()  # the downloader adds the chapter title itself
        for node in list(cast(Tag, root.tag).find_all(string=True)):
            if not isinstance(node, NavigableString):
                continue
            text = str(node)
            new = text
            for pat in _WATERMARK:
                new = pat.sub("", new)
            if new != text:
                node.replace_with(NavigableString(new))
        for p in root.find_all("p"):
            if not p.get_text(strip=True):
                p.decompose()
        return self.cleaner.extract_contents(root)

    def _page_for(self, cat: dict[str, Any], pages: dict[str, str]) -> str | None:
        return f"{self.home_url}category/{cat['slug']}/" if cat.get("slug") else None

    def novel_key(self, post: dict[str, Any]) -> str | None:
        cats = [
            c
            for c in (post.get("categories") or {}).values()
            if unescape(c.get("name") or "").strip()
            and not self.non_novel_re.match(c.get("slug", ""))
        ]
        children = self._bucket_children()
        novel = [c for c in cats if c.get("ID") not in children]
        if novel:
            return unescape(novel[0]["name"]).strip()
        # Filed only under bucket(s): a prologue of one of the buckets' child novels.
        kids = [n for c in cats for n in children.get(c.get("ID"), [])]
        if len(kids) == 1:
            return cast(Optional[str], kids[0])
        title = unescape(post.get("title") or "").strip().lower()
        for kid in kids:
            if title.startswith(kid.lower()):
                return cast(Optional[str], kid)
        return None

    def _series_page(self, slug: str, name: str) -> str | None:
        if getattr(self, "_pages_cache", None) is None:
            self._pages_cache = self._menu_pages()
        return self._pages_cache.get(slug) or self._pages_cache.get(slugify(name))

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        slug = urlparse(self.novel_url).path.rstrip("/").split("/")[-1]
        page = self._series_page(slug, self.novel_title)
        if not page:
            return
        try:
            soup = self.get_soup(page)
        except Exception as e:  # metadata is optional  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            logger.warning("No series page for %s: %s", self.novel_url, e)
            return
        lines = _lines(soup)
        author, syn_on = "", False
        synopsis: list[str] = []
        tags: list[Any] = []
        for i, line in enumerate(lines):
            m = _AUTHOR.match(line)
            if m and not author:
                author = (m.group(1) or (lines[i + 1] if i + 1 < len(lines) else "")).strip()
                continue
            m = _SYN_HEAD.match(line)
            if m and not synopsis:
                syn_on = True
                if m.group(1).strip():
                    synopsis.append(m.group(1).strip())
                continue
            if syn_on:
                if _SYN_END.match(line):
                    syn_on = False
                else:
                    synopsis.append(line)
            m = _TAGS.match(line)
            if m and not tags:
                for t in m.group(1).split(","):
                    t = t.strip()
                    if (
                        t
                        and not t.lower().startswith(("by ", "custom"))
                        and " by " not in t.lower()
                    ) and t.lower() != author.lower():
                        tags.append(t)
        if author:
            self.novel_author = author
        if synopsis:
            self.novel_synopsis = "\n".join(synopsis)
        self.novel_tags = tags
