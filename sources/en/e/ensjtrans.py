"""ensjtrans.wordpress.com: Ensj Translations, WordPress.com blog of human translations of Korean web novels.

Route: WordPress.com public API (wordpress_com). Each novel is a category. The series' project page
(home menu: /projects/<slug>/ or /projects/dropped/<slug>/) gives 'Written by:', the 'Synopsis:'
blurb and the cover. Non-novel buckets are dropped by name. Every other category with posts is a novel, listed at
<home>category/<slug>/. A project page whose slug names no category takes the category its chapter links point to;
a page with no linked post, or a category of one post, is not used for that category.
"""

from __future__ import annotations

from collections import Counter
import difflib
from html import unescape
import re
from typing import Any, cast
from urllib.parse import urlparse

from slugify import slugify

from lncrawl.core.models import Novel, NovelStatus
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)

_NON_NOVEL = re.compile(
    r"^(?:uncategorized|no-category|announcement|comics|random-stuff|short-stories|short-story|tutorials|teaser)$"
)
# A post that announces a series, not a chapter.
_NOT_CHAPTER = re.compile(r"^(?:new series|announcement|teaser|recruit|ebook)", re.IGNORECASE)
_PROJECT = re.compile(r"/projects/(?:dropped/)?[^/]+$")
_AUTHOR = re.compile(r"(?:Written by|Author)\s*:\s*([^\n]+)", re.IGNORECASE)
_SYN_LABEL = re.compile(r"^(?:Synopsis|Summary)\s*:\s*(.*)", re.IGNORECASE)
_END = re.compile(
    r"^(?:Raws? |TOC|Table of Content|Characters|Chapter\s*\d|Links?:|Credits?:|Share this|[—–\-\s]+$)",
    re.IGNORECASE,
)
_PLACEHOLDER = re.compile(r"gravatar|blavatar", re.IGNORECASE)
_SIMILAR = 0.85
# The date path of a post URL, also on the old ensjtrans.com links: 2018/07/25/rmb-prologue
_DATE_PATH = re.compile(r"/(\d{4}/\d{2}/\d{2}/[^/]+)/?$")


class EnsjTransCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://ensjtrans.wordpress.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL
    category_fallback = True

    def novel_key(self, post: dict[str, Any]) -> str | None:
        if _NOT_CHAPTER.match(unescape(post.get("title") or "").strip()):
            return None
        for c in (post.get("categories") or {}).values():
            if not self.non_novel_re.match(c["slug"]):
                return unescape(c["name"]).strip()
        return None

    def _posts(self) -> Any:
        if getattr(self, "_post_cache", None) is None:
            self._post_cache = super()._posts()
        return self._post_cache

    def _project_cats(self) -> Any:
        """Category slug -> project page URL, for the categories that have a series page."""
        if getattr(self, "_proj_cats", None) is None:
            cats = {c["slug"]: c for c in self._categories()}
            out: dict[str, str] = {}
            unmatched: dict[str, str] = {}
            for slug, url in self._project_pages().items():
                hit = [s for s, c in cats.items() if slug in (s, slugify(c.get("name", "")))]
                if hit:
                    out.setdefault(hit[0], url)
                else:
                    unmatched[slug] = url
            by_path: dict[str, Any] = {}
            for po in self._posts():
                m = _DATE_PATH.search(urlparse(po["URL"]).path)
                if m:
                    by_path[m.group(1)] = po
            for url in unmatched.values():
                body = self.get_soup(url).select_one("div.entry-content")
                if not body:
                    continue
                linked = set()
                for a in body.select("a[href]"):
                    m = _DATE_PATH.search(urlparse(str(a["href"])).path)
                    if m and m.group(1) in by_path:
                        linked.add(m.group(1))
                votes = Counter(
                    c["slug"]
                    for k in linked
                    for c in (by_path[k].get("categories") or {}).values()
                    if c["slug"] in cats
                )
                if not votes:
                    continue
                cat, _ = votes.most_common(1)[0]
                if cats[cat]["post_count"] < 2 or cat in out:
                    continue
                out[cat] = url
            self._proj_cats = out
        return self._proj_cats

    def _page_for(self, cat: dict[str, Any], pages: Any) -> str:
        return f"{self.home_url}category/{cat['slug']}/"

    def _project_pages(self) -> Any:
        """Project pages from the home menu, keyed by slug."""
        if getattr(self, "_projects", None) is None:
            base = self.home_url.rstrip("/")
            pages: dict[str, Any] = {}
            for a in self.get_soup(self.home_url).select("a[href]"):
                href = str(a["href"]).split("?")[0].split("#")[0].rstrip("/")
                if href.startswith(base + "/") and _PROJECT.search(href):
                    pages.setdefault(href.rsplit("/", 1)[-1], href + "/")
            self._projects = pages
        return self._projects

    def _project_url(self, slug: str) -> str | None:
        pages = self._project_pages()
        if slug in pages:
            return cast(str, pages[slug])
        if slug in self._project_cats():
            return cast(str, self._project_cats()[slug])
        best = max(
            pages,
            key=lambda s: difflib.SequenceMatcher(None, slug, s).ratio(),
            default=None,
        )
        if best and difflib.SequenceMatcher(None, slug, best).ratio() >= _SIMILAR:
            return cast(str, pages[best])
        return None

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        self.status = NovelStatus.unknown
        url = self._project_url(self.novel_url.rstrip("/").split("/")[-1])
        if not url:
            return
        soup = self.get_soup(url)
        body = soup.select_one("div.entry-content")
        if not body:
            return
        lines = [ln.strip() for ln in body.get_text("\n", strip=True).split("\n") if ln.strip()]
        text = "\n".join(lines)
        author = _AUTHOR.search(text)
        self.novel_author = author.group(1).strip() if author else ""
        syn: list[Any] = []
        for i, ln in enumerate(lines):
            m = _SYN_LABEL.match(ln)
            if not m:
                continue
            if m.group(1).strip():
                syn.append(m.group(1).strip())
            for nxt in lines[i + 1 :]:
                if _END.match(nxt) or len(syn) >= 8:
                    break
                syn.append(nxt)
            break
        self.novel_synopsis = "\n".join(s for s in syn if s)
        og = soup.select_one("meta[property='og:image']")
        cover = cast(str, og["content"]) if og else None
        self.novel_cover = None if not cover or _PLACEHOLDER.search(cover) else cover
