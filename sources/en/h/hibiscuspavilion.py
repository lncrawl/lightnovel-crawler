"""hibiscuspavilion.wordpress.com (The Hibiscus Pavilion) — English translations of Chinese web novels.

WordPress.com blog. The library page ``/2024/12/08/all-titles/`` links one post per novel. Each
novel post (its "landing" post) carries the novel's metadata (original title, author, translator,
status, tags, synopsis) and links its chapter posts, dated ``/YYYY/MM/DD/<slug>/``. Chapter text is
the chapter post's ``div.entry-content``. Novels are the library's landing posts; the library
page's own links, tag and status links are not novels.

Chapters are the landing post's links whose text or slug is a chapter ("Chapter 12", "Prologue",
"Epilogue", "Extra", "Interlude"). Other posts linked from a landing post (glossaries, notices)
are not chapters, and the landing post's own links (dates, likes) are not chapters either.

Machine-translated novels are excluded as whole novels. A novel is an MTL novel when its landing
post (the text the blog publishes about it, not reader comments) says it is machine-translated
("is/was [an] [edited] MTL", "will be edited MTL"), or when one of its chapter posts is such a
disclosure. The chapter posts are found by one search of the blog for "MTL". Reading an MTL
novel raises "machine-translated novel". Other novels are kept. Nothing is matched by novel name.

Translator notes are kept; navigation, share buttons and credit blocks are not part of the body.
Locked (password) chapters are skipped by the template. Off-site chapters are not read.

Catalog: the landing posts linked from the library page (search reads it live).
"""

from __future__ import annotations

from collections.abc import Sequence
import logging
import re
from typing import Any
from urllib.parse import urlparse, urlunparse

from lncrawl.core import PageSoup
from lncrawl.core.models import Chapter, Novel
from lncrawl.exceptions import LNException
from lncrawl.templates.wpcom_html import (
    _MTL_DISCLOSURE_RE,
    _NAV_ONLY_RE,
    _STATUS,
    WPComHTMLTemplate,
    _credit_lines,
    _cut_comments,
    _field,
    _names,
    _slug_title,
)

logger = logging.getLogger(__name__)

_API = "https://public-api.wordpress.com/rest/v1.1/sites/"
_DATED_RE = re.compile(r"/\d{4}/\d{2}/\d{2}/[^/]+/?$")
_CHAPTER_RE = re.compile(
    r"\b(chapter|prologue|epilogue|extra|interlude|side[- ]story)\b|\bch\.?\s*\d",
    re.IGNORECASE,
)
_STATUS_TEXT_RE = re.compile(r"^\W*(ongoing|completed|hiatus|dropped)\W*$", re.IGNORECASE)
# The blog's default image, shared by five novels: a placeholder, not a cover.
_PLACEHOLDER_COVER_RE = re.compile(r"/1fab7\.png(?:\?|$)")
# The landing post's tag block follows the blurb, one label per line ("Content Tags:",
# "Characters:", "Elements:"): the synopsis ends where it starts.
_TAG_BLOCK_RE = re.compile(
    r"\n\s*(?:Content Tags?|Search Keywords?|Tags|Characters|Elements|Protagonists?)\s*:",
    re.IGNORECASE,
)


def _clean_body(body: PageSoup) -> None:
    """Cut the comment thread (it follows the chapter) and remove nav-only blocks."""
    _cut_comments(body)
    for el in body.find_all(["p", "div", "h1", "h2", "h3", "h4"]):
        if not el.decomposed and _NAV_ONLY_RE.match(el.get_text(" ", strip=True)):
            el.decompose()


class HibiscusPavilionCrawler(WPComHTMLTemplate):
    base_url = ["https://hibiscuspavilion.wordpress.com/"]
    language = "en"
    novel_index = ["https://hibiscuspavilion.wordpress.com/2024/12/08/all-titles/"]
    novel_link_selector = "div.entry-content a[href]"
    chapter_link_re = r"/\d{4}/\d{2}/\d{2}/[^/]+/?$"
    body_selector = "div.entry-content"
    # The landing post's h1 is the site name on every novel: the title is og:title instead.
    title_selectors = ()
    adult_re = re.compile(r"^r-?18$", re.IGNORECASE)
    _mtl_urls_cache: set[str] | None = None

    # -- catalog ------------------------------------------------------- #

    def _own_novel_href(self, href: str | Sequence[str] | None, page_url: str) -> str | None:
        # Landing posts are dated paths, unlike the template's single-segment novel pages.
        url = self.absolute_url(href or "", page_url)
        p = urlparse(url)
        if p.netloc != self._host or p.query or p.fragment or not _DATED_RE.search(p.path):
            return None
        url = urlunparse((p.scheme, p.netloc, p.path.rstrip("/") + "/", "", "", ""))
        if any(url == idx.rstrip("/") + "/" for idx in self._index_urls()):
            return None
        return url.rstrip("/")

    def _crawl_novels(self) -> list[dict[str, Any]]:
        # A landing post that discloses machine translation is left out of the catalog.
        kept: list[Any] = []
        for row in super()._crawl_novels():
            if self._landing_is_mtl(row["url"]):
                logger.info("Skipped %s: machine-translated", row["url"])
            else:
                kept.append(row)
        if not kept:
            raise LNException(f"No novels left after the MTL check on {self.home_url}")
        return kept

    def _landing_is_mtl(self, url: str) -> bool:
        area = self.get_soup(url).select_one(self.body_selector)
        return bool(area and _MTL_DISCLOSURE_RE.search(area.get_text("\n", strip=True)))

    def _novel_links(self, soup: PageSoup, page_url: str) -> Any:
        out: list[Any] = []
        for url, title in super()._novel_links(soup, page_url):
            # "Ongoing" / "Completed" links are status labels, not titles: use the URL.
            if _STATUS_TEXT_RE.match(title):
                title = _slug_title(url)
            out.append((url, title))
        return out

    # -- chapters ------------------------------------------------------ #

    def is_chapter(self, url: str, title: str) -> bool:
        if url.rstrip("/") == self.novel_url.rstrip("/"):
            return False
        slug = urlparse(url).path.rstrip("/").split("/")[-1].replace("-", " ")
        return bool(_CHAPTER_RE.search(title) or _CHAPTER_RE.search(slug))

    # -- MTL ----------------------------------------------------------- #

    def _mtl_chapter_urls(self) -> set[str]:
        """URLs of the posts whose text discloses machine translation. One search, memoized."""
        if self._mtl_urls_cache is not None:
            return self._mtl_urls_cache
        host = urlparse(self.home_url).netloc
        data = self.get_json(f"{_API}{host}/posts/?search=MTL&number=100&fields=ID,URL,content")
        urls: set[str] = set()
        for post in data.get("posts") or []:
            text = self.make_soup(post.get("content") or "").get_text(" ", strip=True)
            if _MTL_DISCLOSURE_RE.search(text):
                urls.add(post["URL"].split("?")[0].rstrip("/"))
        if (data.get("meta") or {}).get("next_page"):
            logger.warning(
                "MTL search on %s has more than one page; later MTL posts not read",
                host,
            )
        self._mtl_urls_cache = urls
        return urls

    # -- novel --------------------------------------------------------- #

    def _read_novel(self, novel: Novel) -> None:
        soup = self.get_soup(self.novel_url)
        area = soup.select_one(self.body_selector)
        text = area.get_text("\n", strip=True) if area else ""
        if _MTL_DISCLOSURE_RE.search(text):
            raise LNException("machine-translated novel")

        super()._read_novel(novel)
        self.novel_title = " ".join(self.novel_title.split())
        if self.novel_cover and _PLACEHOLDER_COVER_RE.search(self.novel_cover):
            self.novel_cover = None
        if any(c.url.rstrip("/") in self._mtl_chapter_urls() for c in self.chapters):
            self.chapters = []
            raise LNException("machine-translated novel")

        # Metadata from the landing post's own labels.
        authors = _field(text, "Author")
        if authors:
            self.novel_author = ", ".join(_names(authors))
        self.translators = _names(_field(text, "Translator"))
        self.editors = []
        original = _field(text, "Original title")
        if original:
            self.alternative_titles = [original]
        m = re.search(r"\b(ongoing|completed|hiatus)\b", text, re.IGNORECASE)
        if m:
            self.status = _STATUS[m.group(1).lower()]
        self.novel_tags = [
            a.get_text(" ", strip=True)
            for a in soup.select("a[rel~=tag]")
            if a.get_text(strip=True) and not _STATUS_TEXT_RE.match(a.get_text(strip=True))
        ]
        # The synopsis runs to the chapter list (a line that is only "Chapter N").
        syn = re.search(r"Synopsis\s*\n(.+?)(?=\n\s*Chapter\s+\d+\s*(?:\n|$)|\Z)", text, re.DOTALL)
        if syn:
            blurb = _TAG_BLOCK_RE.split(syn.group(1), 1)[0]
            self.novel_synopsis = blurb.strip() or ""
        if not self.translators:
            first = self.get_soup(self.chapters[0].url).select_one(self.body_selector)
            if first:
                self.translators, self.editors = _credit_lines(first)

    def _download_chapter_body(self, chapter: Chapter) -> str:
        soup = self.get_soup(chapter.url)
        if soup.select_one("form.post-password-form"):
            raise LNException(f"Locked chapter (password): {chapter.url}")
        body = soup.select_one(self.body_selector) or soup.select_one("article .entry-content")
        if not body:
            raise LNException(f"No post body at {chapter.url}")
        self._strip_chrome(body)
        _credit_lines(body)
        _clean_body(body)
        return self.cleaner.extract_contents(body)
