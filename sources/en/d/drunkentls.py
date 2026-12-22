"""drunkentls.wordpress.com — fan translations of web novels (Drunken Translations).

WordPress.com blog. Each novel is a WordPress category holding its chapter posts, and the
chapter text is the post body (no per-chapter request). Posts only in the "Uncategorized"
bucket is read for the novel named before its "|" in the title ("Name | Chapter N"), so it joins
that novel's category. Other posts (announcements, titles without "|") are not read.
Novel URLs are ``<home>category/<slug>/``.

Machine-translated novels are excluded as whole novels. A post is an MTL disclosure when its
text (not its comments) says the translation "is/was [an] [edited] MTL" or "edited MTL". The
site is searched for "MTL" (one request, the search returns the posts' full text). The
categories of the disclosing posts are the MTL novels: they are left out of the catalog, and
reading one of them raises "machine-translated novel". A novel with some MTL chapters is an MTL
novel. Every other novel is kept. Nothing is matched by novel name.

Translator notes are kept; credit lines, watermarks and navigation are stripped by the cleaner.
Locked posts (password, or text saying the chapter is early access or on Patreon) are skipped
and counted. Off-site chapters (Patreon, Google Docs, other domains) are not read.

Catalog: WordPress.com categories with posts, minus MTL novels (search, read live).
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, cast
from urllib.parse import unquote, urlparse

from slugify import slugify

from lncrawl.core.models import Chapter, Novel, SearchResult
from lncrawl.exceptions import LNException
from lncrawl.templates.wordpress_com import (
    DISCLOSURE_RE,
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)

logger = logging.getLogger(__name__)

# Disclosures only: the merged regex from `mtl_flags`, shared with the WordPress
# templates. "Better than MTL" and "no MTL" still do not match.
_MTL_DISCLOSURE_RE = DISCLOSURE_RE
# The footer of a chapter: "(End of chapter……… Thank you for reading……)".
_FOOTER_RE = re.compile(r"\bend of chapter\b.*\bthank you for reading\b", re.IGNORECASE)
_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
# Names of a site's own non-novel posts, matched in a "Name | ..." title with no category.
_ORPHAN_SKIP_RE = re.compile(r"announcement|notice|hiatus|update", re.IGNORECASE)
# Navigation and support links at the foot of a chapter: "Previous Chapter", "Index", and
# the Ko-fi / NovelUpdates buttons. Matched by link text or by the link's host.
_NAV_LINK_RE = re.compile(
    r"^\W*((previous|next|prev)\s+chapter|index|table of contents|support on|review on)\b",
    re.IGNORECASE,
)
_SUPPORT_HOST_RE = re.compile(r"(^|\.)(ko-fi\.com|novelupdates\.com|patreon\.com)$", re.IGNORECASE)
# A short block made only of nav phrases and "|||" separators ("Previous Chapter ||| Index |||").
_NAV_PHRASE_RE = re.compile(
    r"(previous|next|prev)\s+chapter|\bindex\b|table of contents|(support|review) on\s+\S+",
    re.IGNORECASE,
)


class DrunkenTranslationsCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://drunkentls.wordpress.com/"]
    language = "en"
    category_fallback = True
    locked_re = re.compile(r"\b(?:early access|available on patreon)\b", re.IGNORECASE)
    _mtl_slugs_cache = None
    _posts_cache: list[dict[str, Any]] | None = None
    _groups_cache: dict[str, dict[str, Any]] | None = None

    def novel_key(self, post: dict[str, Any]) -> str | None:
        # The post's first category that is a novel (the template's default bucket is skipped) -> str | None -> str | None.
        for term in (post.get("categories") or {}).values():
            if term.get("name") and not self.non_novel_re.match(term.get("slug", "")):
                return cast(str, term["name"])
        # Filed under Uncategorized: "Name | Chapter N" belongs to the novel "Name".
        head = unescape(post.get("title") or "").split("|", 1)
        return head[0].strip() if len(head) == 2 and head[0].strip() else None

    def _novel_term(self) -> None:
        # No category filter: Uncategorized chapters are matched by their title, so all posts are read.
        return None

    def _posts(self) -> list[dict[str, Any]]:
        # Read once per crawler: the catalog and a novel's info both need every post.
        if self._posts_cache is None:
            self._posts_cache = super()._posts()
        return self._posts_cache

    def _novel_groups(self) -> dict[str, dict[str, Any]]:
        """Novels read from all posts, keyed by slug: {"name", "titles"}. MTL novels are left out."""
        if self._groups_cache is not None:
            return self._groups_cache
        mtl = self._mtl_slugs()
        groups: dict[str, dict[str, Any]] = {}
        for post in self._posts():
            name = self.novel_key(post)
            key = slugify(name) if name else ""
            if not key or key in mtl:
                continue
            group = groups.setdefault(key, {"name": name, "titles": []})
            group["titles"].append(unescape(post.get("title") or ""))
        self._groups_cache = groups
        return groups

    def _catalog(self) -> list[SearchResult]:
        cached = getattr(self, "_catalog_cache", None)
        if cached is not None:
            return cast(list[SearchResult], cached)
        pages = self._menu_pages()
        cats = {slugify(c["name"]): c for c in self._categories()}
        out: list[SearchResult] = []
        for key, group in self._novel_groups().items():
            cat = cats.get(key)
            if cat is not None:
                url: str | None = self._page_for(cat, pages)
            elif any("|" in t for t in group["titles"]) and not _ORPHAN_SKIP_RE.search(
                group["name"]
            ):
                # Only in Uncategorized: the novel's URL is its name's slug, read by title.
                url = f"{self.home_url}{key}/"
            else:
                url = None
            if url:
                out.append(SearchResult(title=group["name"], url=url, info=self.catalog_info or ""))
        out.sort(key=lambda r: r.title.lower())
        self._catalog_cache = out
        return out

    def _mtl_slugs(self) -> set[str]:
        """Slugs of the categories that have a post disclosing MTL. Memoized per crawler."""
        if self._mtl_slugs_cache is not None:
            return self._mtl_slugs_cache
        host = urlparse(self.home_url).netloc
        data = self.get_json(
            f"{_API}{host}/posts/?search=MTL&number=100&fields=ID,title,categories,content"
        )
        slugs: set[str] = set()
        for post in data.get("posts") or []:
            text = self.make_soup(post.get("content") or "").get_text(" ", strip=True)
            if _MTL_DISCLOSURE_RE.search(text):
                slugs.update(post.get("categories") or {})
                mtl_key = self.novel_key(post)
                if mtl_key:
                    slugs.add(mtl_key)
        if (data.get("meta") or {}).get("next_page"):
            logger.warning(
                "MTL search on %s has more than one page; later MTL posts not read",
                host,
            )
        self._mtl_slugs_cache = {slugify(unquote(s)) for s in slugs}
        if self._mtl_slugs_cache:
            logger.info("MTL novels left out: %s", sorted(self._mtl_slugs_cache))
        return self._mtl_slugs_cache

    def _categories(self) -> list[Any]:
        mtl = self._mtl_slugs()
        return [c for c in super()._categories() if slugify(unquote(c.get("slug", ""))) not in mtl]

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = getattr(self, "_bodies", {}).get(chapter.url)
        if html:
            soup = self.make_soup(html)
            for a in soup.select("a[href]"):
                host = urlparse(str(a["href"])).netloc
                if _NAV_LINK_RE.match(a.get_text(" ", strip=True)) or _SUPPORT_HOST_RE.search(host):
                    parent = a.parent
                    a.decompose()
                    if parent and parent.name in ("p", "div") and not parent.get_text(strip=True):
                        parent.decompose()
            for block in soup.select("p, div"):
                text = block.get_text(" ", strip=True)
                if (
                    text
                    and len(text) <= 160
                    and (
                        _FOOTER_RE.search(text)
                        or not re.sub(r"[|\s]+", "", _NAV_PHRASE_RE.sub("", text))
                    )
                ):
                    block.decompose()
            self._bodies[chapter.url] = str(soup)
        return super()._download_chapter_body(chapter)

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        want = slugify(unquote(self.novel_url.rstrip("/").split("/")[-1]))
        if want in self._mtl_slugs():
            raise LNException("machine-translated novel")
