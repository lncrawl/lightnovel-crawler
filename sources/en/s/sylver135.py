"""sylver135.wordpress.com (Sylver Translations) — a WordPress.com blog of fan translations
of Chinese web novels, read through the public WordPress.com API.

Each novel is a category of the blog; browse lists the categories that hold posts, minus
the Uncategorized and Teaser buckets, at their ``category/<slug>/`` URLs. A few early
chapters were posted under Uncategorized instead of their category: a post there whose
title carries the acronym prefix ("HN1F Chapter 47: ...") is read as a chapter of the
novel whose categorized posts taught us that prefix. Posts the site files only as
teasers, and the dropped Shura's Wrath chapters (never categorized, so their prefix
maps to no category), are not read. Neither are announcement and discussion posts.
"Absolute Choice" and "The Strongest System" are not read either: they are
uncategorized announcement posts with no chapter posts under an acronym prefix,
so no prefix is ever taught for them and they map to no category. The front-end
answers a JavaScript browser check, so nothing is fetched from it: chapter text
is the post ``content`` of the API.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, urlparse

from lncrawl.core.models import Chapter, Novel
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_MAX_PAGES = 50
_FIELDS = "ID,title,URL,content,categories,tags,date"
# Buckets that are not novels: unfiled posts and one-off teasers of dropped works.
_NON_NOVEL_RE = re.compile(r"^(?:uncategorized|teaser|no-category)$")
# Acronym at the head of a chapter title: "HN1F Chapter 47: ...".
_PREFIX_RE = re.compile(r"^([A-Z][A-Z0-9]{1,})\s+(?:Chapter|Prologue)\b")
# Announcement and discussion posts, even when filed under a novel. Anchored so a
# chapter whose subtitle merely contains the word ("Chapter 12: The Announcement")
# survives; the trailing "... Update/Discussion Post" form of the site's link-list
# roundup posts (chapters 18-24 held off-site) is excluded separately below.
_NON_CHAPTER_RE = re.compile(r"^(?:update|discussion|announcement)\b", re.IGNORECASE)
_NON_CHAPTER_POST_RE = re.compile(r"\b(?:update|discussion|announcement)\s+post\s*$", re.IGNORECASE)
# A single chapter or prologue marker in a title.
_CHAPTER_MARKER_RE = re.compile(r"\b(?:chapter|prologue)\s*\d+", re.IGNORECASE)
# Site navigation left at the foot of a chapter ("Previous Chapter | Project Page | Next Chapter").
_NAV_WORDS_RE = re.compile(
    r"\b(?:previous|next|chapter|toc|table|of|contents|project|page)\b", re.IGNORECASE
)


def _is_nav_only(text: str) -> bool:
    """A short paragraph that is nothing but previous/next/contents navigation."""
    if len(text) > 200:
        return False
    rest = re.sub(r"[^a-z0-9]", "", _NAV_WORDS_RE.sub(" ", text.lower()))
    return not rest


class Sylver135Crawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://sylver135.wordpress.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL_RE
    # The front-end is behind a JavaScript browser check; the novel list is the
    # categories themselves, reached at their category URLs.
    category_fallback = True
    adult_re = re.compile(r"lolicon|loli|\bero\b", re.IGNORECASE)

    def initialize(self) -> None:
        super().initialize()
        self._posts_cache: list[dict[str, Any]] | None = None
        self._prefix_map: dict[str, str] = {}

    # ---- posts ---------------------------------------------------------

    def _all_posts(self) -> list[dict[str, Any]]:
        """Every post, oldest first. Raises rather than return part of them: a chapter
        list built on part of the blog would silently miss chapters."""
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
            if not batch or handle in seen:
                raise LNException(f"Post list of {host} ends early after {len(posts)} posts")
            seen.add(handle)
        raise LNException(f"More than {_MAX_PAGES} pages of posts on {host}: not read in full")

    def _posts(self) -> list[dict[str, Any]]:
        if self._posts_cache is None:
            self._posts_cache = self._all_posts()
            # Learn each novel's title acronym from its categorized posts, so its
            # uncategorized chapters (filed under the default bucket) join it too.
            for post in self._posts_cache:
                name = self._category_name(post)
                m = _PREFIX_RE.match(unescape(str(post.get("title") or "")))
                if name and m:
                    self._prefix_map.setdefault(m.group(1), name)
        return self._posts_cache

    def _category_name(self, post: dict[str, Any]) -> str | None:
        """The novel category of a post, or None when it sits in a non-novel bucket."""
        for c in (post.get("categories") or {}).values():
            if not self.non_novel_re.match(str(c.get("slug") or "")):
                return unescape(str(c.get("name") or "")).strip()
        return None

    # ---- template hooks ------------------------------------------------

    def _menu_pages(self) -> dict[str, str]:
        """No series pages are read from the front-end (it answers a browser check);
        every novel is listed at its category URL."""
        return {}

    def novel_key(self, post: dict[str, Any]) -> str | None:
        title = unescape(str(post.get("title") or ""))
        if _NON_CHAPTER_POST_RE.search(title):
            return None
        has_marker = bool(_PREFIX_RE.match(title) or _CHAPTER_MARKER_RE.search(title))
        if not has_marker and _NON_CHAPTER_RE.match(title):
            return None
        name = self._category_name(post)
        if name:
            return name
        m = _PREFIX_RE.match(title)
        return self._prefix_map.get(m.group(1)) if m else None

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        # The template matches a novel URL by slug, which an uncategorized chapter
        # cannot pass (it carries no category slug to match against): fold those
        # prefix-mapped posts back in, in posting order.
        matched = [p for p in self._posts() if self.novel_key(p) == self.novel_title]
        locked_count = sum(1 for p in matched if self._is_locked(p))
        posts = [p for p in matched if not self._is_locked(p)]
        if len(posts) > len(self.chapters):
            if locked_count:
                logger.info(
                    "Skipped %d locked chapter(s) of %s",
                    locked_count,
                    self.novel_url,
                )
            seen: set[str] = set()
            self.chapters = []
            self._bodies = {}
            for p in posts:
                url = str(p["URL"])
                if url in seen:
                    continue
                seen.add(url)
                self._bodies[url] = (p.get("content") or "").strip()
                self.chapters.append(
                    Chapter(
                        id=len(self.chapters) + 1,
                        url=url,
                        title=unescape(str(p.get("title") or "")).strip(),
                        volume=1,
                    )
                )
        # The site posts no author or synopsis per novel, and the front-end cannot be
        # read for one: switch off the og:description fallback entirely.
        self.last_soup = None

    def _download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.make_soup(super()._download_chapter_body(chapter) or "")
        for el in list(soup.find_all(["p", "div"])):
            if not el.find("img") and _is_nav_only(" ".join(el.get_text(" ", strip=True).split())):
                el.decompose()
        return self.cleaner.extract_contents(soup.body or soup)
