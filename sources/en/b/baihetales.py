"""baihetales.wordpress.com (Baihe Tales): WordPress.com blog of human translations of Chinese GL novels.

Route: WordPress.com public API (wordpress_com). Each novel is a category and its
chapters are the posts of that category, oldest first. The aggregate buckets
"Novel", "Ongoing" and "Updated Editions" are not novels: the "Novel" bucket
holds one info post per novel (original title, author, status, synopsis,
cover), matched to its novel by the chapter links in its table of contents.
Chapter titles drop their "<ACRONYM> – " prefix. Bodies end with a repeated
fan-translation disclaimer, Patreon/Ko-fi blocks and a ToC row; those are
stripped.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any
from urllib.parse import quote, urlparse

from slugify import slugify

from lncrawl.core.models import Chapter, Novel, NovelStatus
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)
from lncrawl.utils.source_tools import html_to_lines

logger = logging.getLogger(__name__)

_NON_NOVEL = re.compile(r"^(?:uncategorized|no-category|novel|ongoing|updated-editions)$")
# "<ACRONYM> – Chapter 35 — …": the segment before the dash is the novel code.
_PREFIX = re.compile(
    r"^.{1,60}?\s+[–—-]\s+"
    r"(?=(?:Chapter|Episode|Prologue|Epilogue|Interlude|Extra|Side\s+Story|Final)\b)"
    r"(.*)$"
)
_DATE_PATH = re.compile(r"/\d{4}/\d{2}/\d{2}/")
_ORIGINAL = re.compile(r"^Original\s+Title\s*:\s*(.+)$", re.IGNORECASE)
_AUTHOR = re.compile(r"^Author\s*:\s*(.+)$", re.IGNORECASE)
_TOTAL = re.compile(r"^Total\s+Chapters\s*:.*\((Completed|Ongoing|Hiatus)\)", re.IGNORECASE)
_TL_STATUS = re.compile(r"^TL\s+Status\s*:\s*(.+)$", re.IGNORECASE)
_SYN_HEAD = re.compile(r"^Synopsis(?:\s*\d+)?\s*:?$", re.IGNORECASE)
_TOC_HEAD = re.compile(r"^(?:table of contents|found here)\b", re.IGNORECASE)
_PAREN_TAIL = re.compile(r"\s*\([^)]*\)\s*$")
_LINK_BOILER = re.compile(r"patreon\.com|buymeacoffee\.com|ko-fi\.com", re.IGNORECASE)
_BOILER = re.compile(
    r"this is a fan translation|support the author by donating|donate to me if you appreciate"
    r"|support me on patreon|chapters in advance|buy me a coffee",
    re.IGNORECASE,
)
_NAV = re.compile(
    r"^(?:[←→«»\s|]|previous|prev|next|chapter|toc|table of contents|home|back)+$",
    re.IGNORECASE,
)
_STATUS = (
    (re.compile(r"complet", re.IGNORECASE), NovelStatus.completed),
    (re.compile(r"ongoing|in progress", re.IGNORECASE), NovelStatus.ongoing),
    (re.compile(r"hiatus|paused", re.IGNORECASE), NovelStatus.hiatus),
)
_INFO_FIELDS = "ID,title,URL,content,categories,tags,date,featured_image"


def _path(url: str) -> str:
    return urlparse(url).path.rstrip("/")


def _status_of(text: str) -> NovelStatus | None:
    for rx, status in _STATUS:
        if rx.search(text or ""):
            return status
    return None


class BaiheTalesCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://baihetales.wordpress.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL

    def _menu_pages(self) -> dict[str, str]:
        """No menu pages are used: novels are listed at their category URLs."""
        return {}

    def _page_for(self, cat: dict[str, Any], pages: dict[str, str]) -> str:
        """Novels are listed at their category URL, which is what chapters are read by."""
        return f"{self.home_url}category/{cat['slug']}/"

    def _posts(self) -> list[dict[str, Any]]:
        cached: list[dict[str, Any]] | None = getattr(self, "_post_cache", None)
        if cached is None:
            cached = super()._posts()
            self._post_cache = cached
        return cached

    def novel_key(self, post: dict[str, Any]) -> str | None:
        cats = list((post.get("categories") or {}).values())
        # Info posts sit in the aggregate buckets and carry no novel category.
        if any(_NON_NOVEL.match(c.get("slug", "")) for c in cats):
            return None
        return unescape(cats[0]["name"]).strip() if cats else None

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        for ch in self.chapters:
            title = " ".join(ch.title.split())
            m = _PREFIX.match(title)
            ch.title = m.group(1).strip() if m else title
        self._read_info_post()

    # -- info post metadata ---------------------------------------------- #

    def _info_posts(self) -> list[dict[str, Any]]:
        cached: list[dict[str, Any]] | None = getattr(self, "_info_cache", None)
        if cached is not None:
            return cached
        host = urlparse(self.home_url).netloc or "baihetales.wordpress.com"
        posts: list[dict[str, Any]] = []
        handle: str | None = None
        seen: set[str] = set()
        for _ in range(5):
            url = (
                f"https://public-api.wordpress.com/rest/v1.1/sites/{host}/posts/"
                f"?category=novel&number=100&fields={_INFO_FIELDS}&order=ASC"
            )
            if handle:
                url += "&page_handle=" + quote(handle, safe="")
            data = self.get_json(url)
            batch = data.get("posts") or []
            posts += batch
            handle = (data.get("meta") or {}).get("next_page")
            if not handle or not batch or handle in seen:
                break
            seen.add(handle)
        self._info_cache = posts
        return posts

    def _match_info(self, infos: list[dict[str, Any]]) -> dict[str, Any] | None:
        """The info post whose table of contents links this novel's chapters."""
        mine = {_path(c.url) for c in self.chapters}
        best: dict[str, Any] | None = None
        best_votes = 0
        for post in infos:
            links = {
                _path(h)
                for h in re.findall(r'href="([^"]+)"', post.get("content") or "")
                if _DATE_PATH.search(h)
            }
            votes = len(links & mine)
            if votes > best_votes:
                best, best_votes = post, votes
        if best is not None:
            return best
        want = slugify(self.novel_title)
        return next(
            (p for p in infos if slugify(unescape(p.get("title") or "")) == want),
            None,
        )

    def _read_info_post(self) -> None:
        info = self._match_info(self._info_posts())
        if info is None:
            logger.info("No info post found for %s", self.novel_title)
            self._fallback_tags()
            return
        lines = html_to_lines(
            info.get("content") or "", block_tags=r"p|h\d|li|div|figure|figcaption"
        )
        for ln in lines:
            m = _ORIGINAL.match(ln)
            if m:
                orig = m.group(1).strip()
                if orig and orig.lower() != self.novel_title.lower():
                    self.alternative_titles = [orig]
                break
        for ln in lines:
            m = _AUTHOR.match(ln)
            if m:
                self.novel_author = _PAREN_TAIL.sub("", m.group(1)).strip()
                break
        status_text = ""
        for ln in lines:
            m = _TL_STATUS.match(ln) or _TOTAL.match(ln)
            if m:
                status_text = m.group(1)
                break
        status = _status_of(status_text)
        if status is not None:
            self.status = status
        # Synopsis: the lines between the "Synopsis" heading(s) and the TOC.
        syn: list[str] = []
        in_syn = False
        for ln in lines:
            if _SYN_HEAD.match(ln):
                in_syn = True
                continue
            if in_syn and _TOC_HEAD.match(ln):
                break
            if in_syn:
                syn.append(ln)
        text = "\n".join(syn).strip()
        if text:
            self.novel_synopsis = text
        cover = (info.get("featured_image") or "").split("?")[0]
        if cover:
            self.novel_cover = cover
        tags = [
            unescape(t.get("name") or "").strip()
            for t in (info.get("tags") or {}).values()
            if t.get("name")
        ]
        if tags:
            self.tags = tags
        else:
            self._fallback_tags()
        # An acronym category ("MALP", "TISAG") takes its title from the info post.
        if re.fullmatch(r"[A-Z]{2,}", self.novel_title or ""):
            title = " ".join(unescape(info.get("title") or "").split())
            title = re.sub(r"\s*\[[^\]]*\]\s*$", "", title).strip()
            if title and title.lower() != self.novel_title.lower():
                self.alternative_titles = [
                    *self.alternative_titles,
                    self.novel_title,
                ]
                self.novel_title = title

    def _fallback_tags(self) -> None:
        """Tags of the novel's first chapter post, when the info post carries none."""
        urls = {c.url for c in self.chapters}
        for post in self._posts():
            if post.get("URL") in urls:
                tags = [
                    unescape(t.get("name") or "").strip()
                    for t in (post.get("tags") or {}).values()
                    if t.get("name")
                ]
                if tags:
                    self.tags = tags
                return

    # -- chapter body ------------------------------------------------------ #

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        soup = self.make_soup(html)
        if not soup.body:
            return html
        for a in soup.body.find_all("a", href=_LINK_BOILER):
            node = a.closest("div, li, p") or a
            node.decompose()
        for el in list(soup.body.find_all(["p", "div", "li", "h2", "h3", "h4"])):
            if not el.parent:
                continue
            text = " ".join(el.get_text(" ", strip=True).split())
            if not text or len(text) > 350:
                continue
            if _NAV.match(text) or _BOILER.search(text):
                el.decompose()
        return "".join(str(c) for c in soup.body.contents)
