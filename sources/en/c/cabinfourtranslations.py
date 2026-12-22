"""cabin four translations (cabinfourtranslations.wordpress.com) - WordPress.com blog.

Each novel is a category (``/category/<slug>/``) whose archive lists its
chapter posts, 5 per page. Chapter titles read "<Novel> — Chapter N"; the
novel name is dropped. Pages are paged through ``/page/N/`` until one is
missing. No synopsis, author or cover is published, so none is set.
"""

from __future__ import annotations

from html import unescape
import logging
import re
from typing import Any, cast
from urllib.parse import urlparse

from bs4 import Tag

from lncrawl.core import PageSoup
from lncrawl.core.models import Chapter, Novel
from lncrawl.templates.wpcom_html import (
    WPComHTMLTemplate,
    page_base as archive_page1,
    page_url as archive_page,
)
from lncrawl.utils.source_tools import tag_text

logger = logging.getLogger(__name__)
_SKIP_CATS = ("announcements", "uncategorised", "uncategorized")
_P_RE = re.compile(r"<p(?:\s[^>]*)?>.*?</p>", re.DOTALL | re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
# Credit line: a short <p> whose text matches is dropped.
_CREDIT_RE = re.compile(r"translated by cabinfourtranslations", re.IGNORECASE)
# Tip-jar paragraph: a short <p> with one of these phrases AND a link to a tip jar
# is dropped. Checked on the raw HTML, because the cleaner drops hrefs.
_TIP_TEXT_RE = re.compile(
    r"buy\s*me\s*a\s*coffee|buymeacoffee\.com|treat me to a cup of coffee"
    r"|picked this up,\s*you can read the next chapter here",
    re.IGNORECASE,
)
_TIP_HREF_RE = re.compile(r"buymeacoffee\.com|ko-fi\.com", re.IGNORECASE)
# A bare theme link left as its own paragraph: "next", "NEXT", "previous".
_NAV_ONLY_RE = re.compile(r"next|previous", re.IGNORECASE)
_BLURB_MAX_LEN = 200
# A chapter title ends with its number ("Chapter 12", "Side Story 3 [END]"), so
# "Chapter 1 of the Notice" is not a chapter. Only a bracketed suffix may follow.
_CHAPTER_RE = re.compile(
    r"^(?:(?:chapter|(?:special )?side story|extra)\s+\d+(?:\.\d+)?|(?:prologue|epilogue)(?:\s+\d+)?)"
    r"(?:\s*\[[^\]]*\])?$",
    re.IGNORECASE,
)
_TITLE_RE = re.compile(
    r"\b(chapter|prologue|epilogue|(special )?side story|extra)\b.*", re.IGNORECASE
)
_CH1_RE = re.compile(r"chapter\s+1(?![\d.])", re.IGNORECASE)
_PROLOGUE_RE = re.compile(r"prologue\b", re.IGNORECASE)
_POST_DATE_RE = re.compile(r"/(\d{4})/(\d{2})/(\d{2})/")


def _drop_blurbs(body: str) -> str:
    """Remove the credit line and bare next/previous paragraphs; keep everything else."""

    def keep(m: re.Match[str]) -> str:
        text = " ".join(unescape(_TAG_RE.sub("", m.group(0))).split())
        if len(text) < _BLURB_MAX_LEN and (_CREDIT_RE.search(text) or _NAV_ONLY_RE.fullmatch(text)):
            return ""
        return m.group(0)

    return _P_RE.sub(keep, body)


def _post_date(url: str) -> tuple[Any, ...]:
    m = _POST_DATE_RE.search(url)
    return m.groups() if m else ()


class CabinFourTranslationsCrawler(WPComHTMLTemplate):
    base_url = ["https://cabinfourtranslations.wordpress.com/"]
    language = "en"
    novel_index = ["https://cabinfourtranslations.wordpress.com/"]
    novel_link_selector = ".widget_categories a[href]"
    body_selector = "div.entry-content"
    title_selectors = ("h1.page-title", "h1.archive-title", "h1.entry-title", "h1")
    max_pages = 120  # 5 posts a page: the longest novel (~430 chapters) needs ~90

    def _strip_chrome(self, body: PageSoup) -> None:
        super()._strip_chrome(body)
        for p in body.find_all("p"):
            text = tag_text(p)
            if (
                len(text) < _BLURB_MAX_LEN
                and _TIP_TEXT_RE.search(text)
                and any(
                    _TIP_HREF_RE.search(str(a.get("href") or ""))
                    for a in p.find_all("a", href=True)
                )
            ):
                p.decompose()

    def _download_chapter_body(self, chapter: Chapter) -> str:
        return _drop_blurbs(super()._download_chapter_body(chapter))

    def _novel_links(self, soup: PageSoup, page_url: str) -> Any:
        out: list[Any] = []
        for a in soup.select(self.novel_link_selector):
            url = self.absolute_url(a.get("href", ""), page_url).rstrip("/")
            if (
                urlparse(url).netloc != self._host
                or "/category/" not in url
                or url.endswith(_SKIP_CATS)
            ):
                continue
            if cast(Tag, a.tag).find_next_sibling("ul", class_="children"):
                logger.warning(
                    "Parent category %s lists sub-categories; they are not crawled separately",
                    url,
                )
            out.append((url, tag_text(a)))
        return out

    def _post_key(self, href: str, page_url: str) -> str:
        return self.absolute_url(href, page_url).split("#")[0].split("?")[0].rstrip("/")

    def _chapter_links(self, soup: PageSoup, page_url: str) -> Any:
        out: list[Any] = []
        for a in soup.select("article h2 a[href]"):
            # Titles read "<Novel> — <chapter title>": only the part after the last dash is searched,
            # so a novel name that contains "Chapter" or "Extra" does not hide its chapters.
            full = tag_text(a)
            m = _TITLE_RE.search(full.split("—")[-1])
            title = m.group(0) if m else ""
            url = self._chapter_href(a["href"], page_url)
            if url and _CHAPTER_RE.search(title):
                out.append((url, title))
            else:
                logger.warning("Skipped post, not a chapter: %r", full)
        return out

    def _paged(self, first_url: Any, extract: Any, first_soup: Any = None) -> Any:
        if extract != self._chapter_links:
            return super()._paged(first_url, extract, first_soup)
        # Paging stops on raw posts, not chapters: a page of announcements is still a page.
        first_url = archive_page1(first_url)
        out: list[Any] = []
        seen: set[str] = set()
        posts_seen: set[str] = set()
        for page in range(1, self.max_pages + 1):
            url = first_url if page == 1 else archive_page(first_url, page)
            try:
                soup = first_soup if page == 1 and first_soup is not None else self.get_soup(url)
            except Exception as e:
                if page == 1 or getattr(getattr(e, "response", None), "status_code", None) not in (
                    404,
                    410,
                ):
                    raise
                break
            posts = {self._post_key(str(a["href"]), url) for a in soup.select("article h2 a[href]")}
            if not posts or posts <= posts_seen:
                break
            posts_seen |= posts
            new = [x for x in extract(soup, url) if x[0] not in seen]
            seen.update(u for u, _ in new)
            out += new
        else:
            logger.warning(
                "Stopped after %d pages of %s: later posts not read",
                self.max_pages,
                first_url,
            )
        return out

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        self._prologue_first()
        self.novel_title = re.sub(r"^Category:\s*", "", self.novel_title)
        self.novel_cover = None  # og:image is the blog's 2019 site icon
        self.novel_synopsis = ""  # meta description is "Posts about ... written by <blogger>"
        # core/novel_info.py __synopsis_fallback reads the meta description from last_soup
        # when the synopsis is empty; None stops it from taking the archive's text.
        self.last_soup = None
        self.translators = ["cabinfourtranslations"]

    def _prologue_first(self) -> None:
        """The base sorts by post date. A Prologue posted the same day as
        Chapter 1, after it, moves to the front and the chapters are renumbered.
        Only when Chapter 1 is first and exactly one title is a Prologue."""
        chs = self.chapters
        prologues = [i for i, c in enumerate(chs) if _PROLOGUE_RE.match(c.title or "")]
        if len(prologues) != 1 or not chs or not _CH1_RE.match(chs[0].title or ""):
            return
        ip = prologues[0]
        day = _post_date(chs[0].url)
        if ip == 0 or not day or day != _post_date(chs[ip].url):
            return
        logger.info("Moved %r before %r (same post day)", chs[ip].title, chs[0].title)
        chs.insert(0, chs.pop(ip))
        for i, c in enumerate(chs, 1):
            c.id = i
