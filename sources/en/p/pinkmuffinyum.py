"""pinkmuffinyum.wordpress.com: WordPress.com blog of an English translation group (romance web novels).

Route: WordPress.com public API (wordpress_com). Each novel is a category: browse
lists the categories with posts, minus _NON_NOVEL. Posts filed only under "All"
take the novel whose title their post title names (unmatched ones are ignored).
Image-only chapters are kept. The repost reminder, the Ko-fi shop note, the
"pls read only" watermark, the swipe marker and the nav line are cut.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote, unquote, urlparse

from lncrawl.core.models import Chapter, Novel
from lncrawl.templates.wordpress_com import WordPressComBlogTemplate

_SITE = "pinkmuffinyum.wordpress.com"
# Categories that are not novels.
_NON_NOVEL = re.compile(r"^(announcements?\W*|all|random|uncategorized)$", re.IGNORECASE)
# Posts that are not chapters (translator notes, announcements).
_NON_CHAPTER = re.compile(r"\b(tl notes?|reference|announcements?)\b", re.IGNORECASE)
# Chapter body is cut at the first of these (the repost reminder, the Ko-fi shop note, the credits and the nav line).
# Paragraphs dropped from a body: the repost and translator watermarks, the swipe marker and the nav line.
_DROP = re.compile(
    r"^please do not repost\b|^((Previous|Last)\s*\|\s*)?TOC\s*\|\s*Next$"
    r"|^~?\s*(pls read only at pink muffin tl|swipe to read)\.?\s*~?$",
    re.IGNORECASE,
)
# Title of a post filed under "All" only: "<novel title> Chapter N" (or "Episode N").
_LABEL = re.compile(r"^(.*?)\s+(?:chapter|episode|ch\.?)\s*\d+.*$", re.IGNORECASE)
_BODY_END = re.compile(
    r"reminder:\s*pls do not repost|kofi shop|\bLast\s*\|\s*TOC\s*\|\s*Next\b|\bCreds?:",
    re.IGNORECASE,
)


def _cut(html: str) -> str:
    m = _BODY_END.search(html or "")
    return html[: m.start()] if m else (html or "")


def _words(s: str) -> list[Any]:
    return re.findall(r"[a-z0-9]+", s.lower())


def _label_in_title(label: str, title: str) -> bool:
    """True when the label's words start a run of the title's words, or are its initials (TBCWTLQ)."""
    lw, tw = _words(label), _words(title)
    if not lw or not tw:
        return False
    if len(lw) == 1 and len(tw) > 1 and lw[0] == "".join(w[0] for w in tw):
        return True
    return any(
        all(tw[i + k].startswith(w) for k, w in enumerate(lw)) for i in range(len(tw) - len(lw) + 1)
    )


class PinkMuffinYumCrawler(WordPressComBlogTemplate):
    base_url = ["https://pinkmuffinyum.wordpress.com/"]
    language = "en"
    _novel_cache = None
    _term: str | None = None

    def _categories(self) -> Any:
        url = f"https://public-api.wordpress.com/rest/v1.1/sites/{_SITE}/categories?number=100"
        return self.get_json(url).get("categories") or []

    def _novel_term(self) -> str | None:
        # Query part set by _posts() -> Any -> Any for the query it is running.
        return self._term

    def _all_slug(self) -> str | None:
        for c in self._categories():
            if (c.get("name") or "").strip().lower() == "all":
                return unquote(c["slug"])
        return None

    def _posts(self) -> Any:
        """Posts of the novel's category and of "All", oldest first (one term query each).

        Posts filed only under "All" are attached by title in novel_key, so "All" is read too.
        A URL without a category term reads the whole blog.
        """
        own = WordPressComBlogTemplate._novel_term(self)
        terms = [own]
        if own and (all_slug := self._all_slug()):
            terms.append(f"category={quote(all_slug, safe='')}")
        seen, posts = set(), []
        for term in terms:
            self._term = term
            try:
                batch = super()._posts()
            finally:
                self._term = None
            for p in batch:
                if p.get("URL") not in seen:
                    seen.add(p.get("URL"))
                    posts.append(p)
        posts.sort(key=lambda p: (p.get("date") or "", p.get("ID") or 0))
        return posts

    @staticmethod
    def _is_novel(cat: dict[str, Any]) -> bool:
        name = (cat.get("name") or "").strip()
        return bool(name) and not _NON_NOVEL.match(name)

    def _url_slug(self) -> str | None:
        """Category slug of the novel URL (category/<slug>/), decoded; None for other URLs."""
        segs = [s for s in urlparse(getattr(self, "novel_url", "") or "").path.split("/") if s]
        return unquote(segs[-1]) if len(segs) >= 2 and segs[-2] == "category" else None

    def novel_key(self, post: dict[str, Any]) -> str | None:
        if _NON_CHAPTER.search((post.get("title") or "").strip()):
            return None
        # The category slug: the base class matches it against the novel URL.
        cats = [c for c in (post.get("categories") or {}).values() if self._is_novel(c)]
        if not cats:
            return self._title_match(post) if self._only_all(post) else None
        want = self._url_slug()
        for c in cats:
            if want and unquote(c["slug"]) == want:
                return unquote(c["slug"])
        return unquote(cats[0]["slug"])

    @staticmethod
    def _only_all(post: dict[str, Any]) -> bool:
        names = {
            (c.get("name") or "").strip().lower() for c in (post.get("categories") or {}).values()
        }
        return names == {"all"}

    def _novels(self) -> list[Any]:
        """(slug, title) of each novel category that has posts."""
        if self._novel_cache is None:
            self._novel_cache = [
                (unquote(c["slug"]), c["name"].strip())
                for c in self._categories()
                if self._is_novel(c) and (c.get("post_count") or 0) > 0
            ]
        return self._novel_cache

    def _title_match(self, post: dict[str, Any]) -> str | None:
        m = _LABEL.match((post.get("title") or "").strip())
        if not m:
            return None
        hits = [slug for slug, title in self._novels() if _label_in_title(m.group(1), title)]
        return hits[0] if len(hits) == 1 else None

    def _download_chapter_body(self, chapter: Chapter) -> str:
        body = super()._download_chapter_body(chapter)
        root = self.make_soup(_cut(body)).body if body else None
        if not root:
            return body
        for el in root.find_all(recursive=False):
            text = " ".join(el.get_text(" ", strip=True).split())
            if _DROP.match(text) or (not text and not el.find("img")):
                el.decompose()
        return "".join(str(el) for el in root.contents)

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        want = self._url_slug()
        for c in self._categories():
            if want and unquote(c["slug"]) == want:
                self.novel_title = c["name"].strip()
                if c.get("description"):
                    self.novel_synopsis = self.make_soup(c["description"]).get_text(" ", strip=True)
                break
