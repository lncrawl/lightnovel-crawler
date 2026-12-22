"""zzznovels.wixsite.com/library (zzz novels) — English translations of Korean romance novels, Wix.

The blog's posts are chapters. The site gives each post one novel through its footer: the post
page links its novel's category under ``/recent-updates/categories/<slug>`` inside the
``[data-hook='post-footer']`` block, and the same footer lists the post's tags. Nothing is
matched by slug or by title: a post belongs to the novel whose category its footer links.

Catalog: the novel categories that posts link in their footer. A novel is a category with posts;
its name is the text of that footer link.

Chapters: every post of the blog (``blog-posts-sitemap.xml``) is read once per run, grouped by its
footer category and ordered by its publish date. Chapter text is the post's
``[data-hook='post-description']`` block, without the "Previous / TOC / Next" line.

Metadata: the novel's static page under ``/library/<slug>`` is the page whose linked posts sit in the
novel's category. Its labelled fields ("Korean Title:", "Author:", "Translator:", "Status:",
"Total Volumes:") and the blurb after them fill the novel's metadata. A static page that links no
post cannot be joined to a category, so that novel has no metadata.

Adult: set only when a post of the novel carries an explicit adult tag (R18 / 18+) in its footer.
Paywall: the site has no locked posts and no paywall markers; none are handled.
"""

from __future__ import annotations

from collections import Counter
import json
import logging
import re
from typing import Any

from bs4 import BeautifulSoup

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    SearchResult,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import tag_text

logger = logging.getLogger(__name__)

_SITE = "https://zzznovels.wixsite.com/library"
_CATEGORY_PREFIX = f"{_SITE}/recent-updates/categories/"
_TAG_PREFIX = f"{_SITE}/recent-updates/tags/"
_POSTS_SITEMAP = f"{_SITE}/blog-posts-sitemap.xml"
_LIBRARY_PAGE = f"{_SITE}"

# Explicit adult label on a post's footer tag (the site's R18 tag).
_ADULT_TAG_RE = re.compile(r"^\s*(?:r-?18|18\+)\s*$", re.IGNORECASE)
# Labels on a static novel page, in page order; a value ends at the next label.
_LABELS = ["Korean Title", "Author", "Translator", "Status", "Total Volumes"]
_LABEL_ALT = "|".join(re.escape(x) for x in _LABELS)
_FIELD_RE = {
    lab: re.compile(
        rf"{re.escape(lab)}:\s*(.*?)\s*(?=(?:⋆\s*)?(?:{_LABEL_ALT})\s*:|Support the author|Table of Contents|$)",
        re.IGNORECASE,
    )
    for lab in _LABELS
}
_STATUS = {
    # The site's wording for a finished translation, and the model's status for it.
    "completely translated": "Completed",
    "completed": "Completed",
    "ongoing": "Ongoing",
    "hiatus": "Hiatus",
    "dropped": "Cancelled",
}
# Words of a post's nav line ("Previous / TOC / Next").
_NAV_WORDS = {"previous", "next", "toc", "|", "/"}
# The volume count, e.g. "3 (1 Main Volume + 2 Side Story Volumes)", before the blurb.
_VOLUME_PREFIX_RE = re.compile(r"^[^()]*(?:\([^)]*\))?\s*")


class ZzzNovelsCrawler(CrawlerTemplate):
    base_url = ["https://zzznovels.wixsite.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._index_cache: dict[str, Any] | None = None
        self._catalog_cache: list[SearchResult] | None = None

    def _soup(self, url: str, **kwargs: object) -> BeautifulSoup:
        return BeautifulSoup(self.scraper.get(url, **kwargs).content, "lxml")

    # -- index --------------------------------------------------------- #

    @staticmethod
    def _sitemap_urls(soup: BeautifulSoup) -> list[str]:
        return [loc.get_text(strip=True) for loc in soup.select("loc")]

    def _post_info(self, url: str) -> tuple[str, str, dict[str, Any]] | None:
        """(category slug, novel name, post data) for one post, or None when it has no novel category."""
        soup = self._soup(url)
        foot = soup.select_one("[data-hook='post-footer']")
        if foot is None:
            return None
        cat_links: dict[str, Any] = {}
        for a in foot.select("a[href]"):
            if str(a["href"]).startswith(_CATEGORY_PREFIX):
                cat_links.setdefault(
                    str(a["href"]).split(_CATEGORY_PREFIX, 1)[1].split("?")[0].strip("/"),
                    tag_text(a),
                )
        if len(cat_links) != 1:
            logger.warning("Post without a single novel category: %s", url)
            return None
        cat, name = next(iter(cat_links.items()))
        tags = [
            tag_text(a) for a in foot.select("a[href]") if str(a["href"]).startswith(_TAG_PREFIX)
        ]
        ld = None
        for s in soup.select("script[type='application/ld+json']"):
            try:
                ld = json.loads(s.get_text())
                break
            except ValueError:
                continue
        date = (ld or {}).get("datePublished") or ""
        return (
            cat,
            name,
            {
                "url": url,
                "title": tag_text(
                    soup.select_one("[data-hook='post-title']")
                    or soup.select_one("h1")
                    or soup.title
                ),
                "date": date,
                "tags": tags,
            },
        )

    def _index(self) -> dict[str, Any]:
        """Built once per run: novel slug -> posts, plus the catalog names and static pages."""
        cached = self._index_cache
        if cached is not None:
            return cached

        names: dict[str, str] = {}
        posts_by_slug: dict[str, list[dict[str, Any]]] = {}
        post_slug: dict[str, str] = {}
        for url in self._sitemap_urls(self._soup(_POSTS_SITEMAP)):
            if not url.startswith(_SITE + "/"):
                continue
            info = self._post_info(url)
            if info is None:
                continue
            slug, name, post = info
            post_slug[url] = slug
            names.setdefault(slug, name)
            posts_by_slug.setdefault(slug, []).append(post)

        # Static novel pages: the library's single-segment pages. Each is joined to a category by
        # the posts it links: the category most of them belong to.
        page_slug: dict[str, str] = {}
        for a in self._soup(_LIBRARY_PAGE).select("a[href]"):
            href = str(a["href"]).split("#")[0].split("?")[0].rstrip("/")
            if not href.startswith(_SITE + "/") or href == _SITE:
                continue
            seg = href[len(_SITE) + 1 :]
            if "/" in seg or seg in ("recent-updates", "about-me") or seg.endswith(".xml"):
                continue
            if href not in page_slug:
                page_slug[href] = ""
        static: dict[str, tuple[str, str]] = {}
        for page in page_slug:
            soup = self._soup(page)
            votes = Counter(
                post_slug[u]
                for a in soup.select("a[href]")
                for u in [str(a["href"]).split("#")[0]]
                if u in post_slug
            )
            if not votes:
                continue
            slug, _ = votes.most_common(1)[0]
            static[slug] = (page, tag_text(soup))

        for posts in posts_by_slug.values():
            posts.sort(key=lambda p: (p["date"], p["url"]))

        self._index_cache = {"names": names, "posts": posts_by_slug, "static": static}
        return self._index_cache

    # -- catalog ------------------------------------------------------- #

    def _catalog(self) -> list[SearchResult]:
        cached = self._catalog_cache
        if cached is None:
            idx = self._index()
            cached = [
                SearchResult(title=name, url=_CATEGORY_PREFIX + slug)
                for slug, name in idx["names"].items()
                if idx["posts"].get(slug)
            ]
            self._catalog_cache = cached
        return cached

    def search(self, query: str) -> list[SearchResult]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        return [r for r in self._catalog() if all(t in r.title.lower() for t in terms)][:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        if not novel.url.startswith(_CATEGORY_PREFIX):
            raise LNException(f"Not a novel category URL: {novel.url}")
        slug = novel.url[len(_CATEGORY_PREFIX) :].strip("/")
        idx = self._index()
        posts = idx["posts"].get(slug)
        if not posts:
            raise LNException(f"No posts for {novel.url}")

        novel.title = idx["names"].get(slug) or slug
        novel.language = self.language
        novel.is_adult = any(_ADULT_TAG_RE.match(t) for p in posts for t in p["tags"])

        static = idx["static"].get(slug)
        if static:
            page, text = static
            soup = self._soup(page)
            # The novel's cover is the first captioned image of its page; the og:image is the site banner.
            img = next(
                (i for i in soup.select("img[src]") if (str(i.get("alt") or "")).strip()),
                None,
            )
            novel.cover_url = str(img["src"] or "") if img else ""
            fields: dict[str, Any] = {}
            for lab, rx in _FIELD_RE.items():
                m = rx.search(text)
                if m and m.group(1).strip():
                    fields[lab] = m.group(1).strip()
            novel.author = fields.get("Author", "")
            status = fields.get("Status", "").lower()
            if status in _STATUS:
                novel.status = _STATUS[status]
            # The blurb sits after the volume count, before the site's "Support the author" line.
            m = re.search(
                r"Total Volumes:\s*(.*?)(?:Support the author|Table of Contents|$)",
                text,
                re.IGNORECASE,
            )
            if m:
                blurb = _VOLUME_PREFIX_RE.sub("", m.group(1), count=1).strip()
                novel.synopsis = blurb

        for i, post in enumerate(posts, 1):
            novel.chapters.append(Chapter(id=i, url=post["url"], title=post["title"], volume=1))
        if not novel.chapters:
            raise LNException(f"No chapters for {novel.url}")

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self._soup(chapter.url)
        body = soup.select_one("[data-hook='post-description']")
        if body is None:
            raise LNException(f"No post body at {chapter.url}")
        # Drop the nav paragraphs ("Previous TOC Next") that the post puts at its top and bottom.
        for p in body.select("p"):
            words = set(p.get_text(" ", strip=True).lower().split())
            if words and words <= _NAV_WORDS and words & {"toc", "previous", "next"}:
                p.decompose()
        chapter.body = self.cleaner.extract_contents(body)
