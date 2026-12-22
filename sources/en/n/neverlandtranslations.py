"""neverlandtranslations.wordpress.com: WordPress.com blog of an English fan-translation group.

Route: WordPress.com public API (wordpress_com). Each novel is a category; a post is a chapter
when it has a text body (image-only pages, videos, notices and hand-offs to other sites are
not read). The catalog lists the categories that hold chapters and links to each category.
Series pages linked from the site's Projects / Dropped listings give the cover and adult flag.
Translator and proofreader credit lines are recorded and removed from the chapter text.
"""

from __future__ import annotations

from html import unescape
import re
from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from slugify import slugify

from lncrawl.core.models import Chapter, Novel, SearchResult
from lncrawl.templates.wordpress_com import (
    WordPressComBlogTemplate,
    WordPressComCatalogMixin,
)
from lncrawl.utils.source_tools import drop_matching, tag_text

# WordPress buckets and site notices, not novels.
_NON_NOVEL = re.compile(r"^(?:announcements?|uncategorized|updates?|news|donate|no-category)$")
# Home-menu pages that list series pages (e.g. Projects, Dropped).
_LISTING = re.compile(r"project|dropped|series|novel|works?")
_SOCIAL = ("wordpress.com", "wp.me", "gravatar.com")
_TEXT_MIN = 300  # a chapter body has at least this much text
_IMAGE_TEXT = 80  # fewer text characters per image than this: an image page (manga / manhua)
_OFFSITE_MAX = 1000  # a body this short with an outside link is a hand-off to another site

_ROLES = r"TLC?|PR|Translators?|Editors?|Proofreaders?|Cleaners?"
# A credit paragraph: 'TL: Liz PR: May'. 'TL/N:' (a translator's note) does not match.
_CREDIT = re.compile(rf"^\s*(?:{_ROLES})\s*:.{{0,250}}$", re.IGNORECASE)
_CREDIT_PAIR = re.compile(rf"\b({_ROLES})\s*:\s*(.*?)(?=\s+(?:{_ROLES})\s*:|$)", re.IGNORECASE)
_NAV_TOKEN = re.compile(
    r"(?:previous|next)\s+(?:chapter|post)\b.{0,30}|toc|table of contents|project page|index",
    re.IGNORECASE,
)
_CHAPTER_TITLE = re.compile(
    r"chapter|episode|part|prologue|epilogue|side story|volume|\d", re.IGNORECASE
)


def _is_nav(text: str) -> bool:
    """A navigation line: only links such as 'Previous Chapter | Next Chapter | TOC'."""
    parts = [x.strip(" []\u2192\u2190\u00bb\u00ab>") for x in text.split("|")]
    parts = [x for x in parts if x]
    return bool(parts) and all(_NAV_TOKEN.fullmatch(x) for x in parts)


# A paragraph that is only the 'support the author' line of a reposting site, or a bare link.
_WATERMARK = re.compile(
    r"^\s*(?:Please support the author\b.{0,250}|https?://\S+)\s*$", re.IGNORECASE
)
_ADULT = re.compile(r"\bR-?(?:18|19)\b|\bNSFW\b|\badult\b", re.IGNORECASE)
# Chapter titles: a '(CODE) ' tag, a novel-name prefix, and an abbreviation before 'Chapter N'.
_CODE_TAG = re.compile(r"^\(\s*[^)]{1,20}\)\s*")
_ABBREV = re.compile(
    r"^(?!Chapter\b)[A-Z][\w']{1,11}\s*(?:[—–-]\s*)?(?=(?:Chapter|Part|Episode|Prologue|Epilogue|Volume|Side Story)\b)"
    r"|^[^\s—–-]{1,12}\s*[—–-]\s*(?=(?:Chapter|Part|Episode|Prologue|Epilogue|Volume|Side Story)\b)",
    re.IGNORECASE,
)


def _chapter_title(title: str, novel: str) -> str:
    t = _CODE_TAG.sub("", unescape(title)).strip()
    if novel:
        t = re.sub(
            rf"^{re.escape(novel)}\s*(?:[—–:|-]\s*|(?=Chapter\b))",
            "",
            t,
            flags=re.IGNORECASE,
        ).strip()
    return _ABBREV.sub("", t).strip() or title.strip()


def _credits(posts: Any) -> tuple[list[str], list[str]]:
    """Translators (TL / Translator) and editors (TLC, PR, Editor, ...) named in credit lines."""
    found: dict[str, dict[str, None]] = {"translator": {}, "editor": {}}
    for p in posts:
        for el in BeautifulSoup(p.get("content") or "", "lxml").find_all("p"):
            t = tag_text(el)
            if not _CREDIT.match(t):
                continue
            for label, value in _CREDIT_PAIR.findall(t):
                role = (
                    "translator"
                    if label.upper() == "TL" or label.lower().startswith("translat")
                    else "editor"
                )
                for name in re.split(r"\s*(?:&|/|,|\band\b)\s*", value):
                    name = name.strip(" .")
                    if name and len(name.split()) <= 3 and not re.search(r"\d", name):
                        found[role][name] = None
    return list(found["translator"]), list(found["editor"])


class NeverlandTranslationsCrawler(WordPressComCatalogMixin, WordPressComBlogTemplate):
    base_url = ["https://neverlandtranslations.wordpress.com/"]
    language = "en"
    non_novel_re = _NON_NOVEL
    # A Patreon early-access / locked-chapter notice in the body.
    locked_re = re.compile(
        r"\bpatreon\b[^.]{0,80}\b(?:early access|exclusive|unlock\w*)\b|\bthis chapter is locked\b",
        re.IGNORECASE,
    )
    adult_re = _ADULT

    def initialize(self) -> None:
        super().initialize()
        self._post_cache: list[dict[str, Any]] | None = None
        self._pages_cache: dict[str, str] | None = None
        # Own name: the mixin declares _catalog_cache as a non-optional list.
        self._live_catalog_cache: list[SearchResult] | None = None

    def _download_chapter_body(self, chapter: Chapter) -> str:
        html = super()._download_chapter_body(chapter)
        html = drop_matching(html, _CREDIT)
        soup = self.make_soup(html)
        for p in soup.find_all("p"):
            t = tag_text(p)
            if _WATERMARK.match(t) or _is_nav(t):
                p.decompose()
        body_el = soup.body
        if not body_el:
            return ""
        return "".join(str(el) for el in body_el.contents)

    def _novel_term(self) -> str | None:
        """Read the whole blog: the novel is found by its category, not by the URL."""
        return None

    def _posts(self) -> list[dict[str, Any]]:
        if self._post_cache is None:
            self._post_cache = super()._posts()
        return self._post_cache

    def _is_chapter(self, post: dict[str, Any]) -> bool:
        """A post with a text body; not an image page, video, notice or hand-off."""
        soup = self.make_soup(post.get("content") or "")
        text = tag_text(soup)
        imgs = len(soup.find_all("img"))
        if imgs >= 5 and len(text) < _IMAGE_TEXT * imgs:
            return False
        if len(text) < _TEXT_MIN:
            return False
        if len(text) < _OFFSITE_MAX:
            host = self.home_url.split("/")[2]
            for a in soup.select("a[href]"):
                h = urlparse(str(a["href"])).netloc.lower()
                if h and host not in h and not any(h == s or h.endswith("." + s) for s in _SOCIAL):
                    return False
        return True

    def novel_key(self, post: dict[str, Any]) -> str | None:
        if not self._is_chapter(post):
            return None
        cats = list((post.get("categories") or {}).values())
        # A post filed under a site bucket (Announcements, Teasers ...) is a chapter only when titled as one.
        bucket = any(self.non_novel_re.match(c.get("slug", "")) for c in cats)
        if bucket and not _CHAPTER_TITLE.search(post.get("title") or ""):
            return None
        for c in cats:
            if not self.non_novel_re.match(c.get("slug", "")):
                return str(c["name"])
        return None

    def _catalog(self) -> list[SearchResult]:
        if self._live_catalog_cache is None:
            live = {self.novel_key(p) for p in self._posts()}
            self._live_catalog_cache = [
                SearchResult(
                    title=unescape(str(c.get("name") or "")).strip(),
                    url=f"{self.home_url}category/{c['slug']}/",
                    info=f"{c.get('post_count', 0)} posts",
                )
                for c in self._categories()
                if c["name"] in live
            ]
        return self._live_catalog_cache

    def _pages(self) -> dict[str, str]:
        """Series pages: the home menu's own pages, plus the pages linked from its listing pages."""
        if self._pages_cache is None:
            base = self.home_url.rstrip("/")
            pages = dict(self._menu_pages())
            for key, url in list(pages.items()):
                if not _LISTING.search(key):
                    continue
                for a in self.get_soup(url).select("a[href]"):
                    h = str(a["href"]).split("?")[0].split("#")[0].rstrip("/")
                    segs = [s for s in urlparse(h).path.split("/") if s]
                    if h.startswith(base + "/") and len(segs) == 1:
                        pages.setdefault(segs[0], h + "/")
                        text = slugify(a.get_text(" ", strip=True))
                        if text:
                            pages.setdefault(text, h + "/")
            self._pages_cache = pages
        return self._pages_cache

    def _series_page(self, slug: str, name: str) -> str | None:
        """The series page whose slug or name is the category's, or extends it (a suffix code)."""
        pages = self._pages()
        for key in (slug, slugify(name)):
            if pages.get(key):
                return pages[key]
        for key, url in pages.items():
            if key.startswith(slug + "-") or slug.startswith(key + "-"):
                return url
        return None

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        slug = self.novel_url.rstrip("/").split("/")[-1]
        for ch in self.chapters:
            ch.title = _chapter_title(ch.title, self.novel_title)
        posts = [p for p in self._posts() if self.novel_key(p) == self.novel_title]
        self.translators, self.editors = _credits(posts)
        page = self._series_page(slug, self.novel_title)
        if page:
            og = self.get_soup(page).select_one("meta[property='og:image']")
            if og and "wp-content/uploads" in (og.get("content") or ""):
                self.novel_cover = str(og["content"] or "")
