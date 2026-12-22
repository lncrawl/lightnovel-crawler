"""fluffytranslations.home.blog (Fluffy Translations) — English translations of web novels.

WordPress blog without a usable public catalog: the novels are listed on the static page
``/novels/``. Each novel has its own page; its chapters are static pages on this blog, linked from
the novel page's ``div.entry-content`` (``<novel>-ch-<N>/``, or ``?page_id=`` pages for some).
Chapter text is that page's ``div.entry-content``.

Only chapters on this blog are read. A chapter link that points to the home page, Google Drive,
jjwxc or any other off-site host is not followed: it is counted and logged. A novel with no
on-site chapter link has nothing to read and is left out of the catalog.

Locked chapters (password-protected pages) are skipped and reported by the template.

Machine-translated novels are excluded as whole novels. A novel is an MTL novel when its own
page (the text the blog publishes about it, not reader comments) says it is machine-translated:
"is/was [an] [edited] MTL", "will be ... MTL" or "edited MTL". Reading such a novel raises
"machine-translated novel". Other novels are kept. Nothing is matched by novel name.

Credits ("Translator:", "Editor:") are recorded as translators and editors, from the novel page or,
when it has none, from the first chapter. They are removed from the chapter text. Watermarks
("Read and Enjoy", the blog name), disclaimers, navigation lines (TOC, Next) and share/comment
blocks are removed. Translator notes stay.

Search: the novels listed on ``/novels/`` that have an on-site chapter.
"""

from __future__ import annotations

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
)

logger = logging.getLogger(__name__)

# The author's list of other works at a chapter's tail: "《Title》 (description) about ..." and
# "《Title》 <jjwxc link>", plus the line that introduces them.
_PROMO_TITLE_RE = re.compile(r"^《[^》]+》")
_PROMO_LEAD_RE = re.compile(r"^If you are interested, please check out\b", re.IGNORECASE)
_WATERMARK_RE = re.compile(r"^\W*(read and enjoy|fluffy translations)\W*$", re.IGNORECASE)
_DISCLAIMER_RE = re.compile(r"\bI DO NOT OWN\b|if you.re seeing this", re.IGNORECASE)
# The page's meta description runs on after the blurb with the page's other labels and chrome
# ("Author: ... Status: Completed Dark Mode: <link>") and the fan-translation disclaimer.
_SYNOPSIS_END_RE = re.compile(
    r"\s*(?:\b(?:Authors?|Status|Dark Mode|Translators?|Editors?|Genres?|Tags?|"
    r"Alternative (?:names?|titles?))\s*:|https?://|I DO NOT OWN)",
    re.IGNORECASE,
)


def _strip_promos(body: PageSoup) -> None:
    """Remove the author's recommendation lines and the line that introduces them."""
    for el in body.find_all("p"):
        if el.decomposed:
            continue
        text = el.get_text(" ", strip=True)
        links = " ".join(str(a.get("href", "") or "") for a in el.find_all("a"))
        is_rec = _PROMO_TITLE_RE.match(text) and (" about " in text or "jjwxc.net" in text + links)
        if is_rec or _PROMO_LEAD_RE.match(text):
            el.decompose()


def _clean_body(body: PageSoup) -> None:
    """Cut the comment thread and remove watermark, disclaimer and nav-only blocks."""
    _cut_comments(body)
    for el in body.find_all(["p", "div", "h1", "h2", "h3", "h4"]):
        if el.decomposed:
            continue
        text = el.get_text(" ", strip=True)
        if (
            _WATERMARK_RE.match(text)
            or _NAV_ONLY_RE.match(text)
            or _DISCLAIMER_RE.search(text)
            and len(text) < 300
        ):
            el.decompose()


class FluffyTranslationsCrawler(WPComHTMLTemplate):
    base_url = ["https://fluffytranslations.home.blog/"]
    language = "en"
    novel_index = ["https://fluffytranslations.home.blog/novels/"]
    novel_link_selector = "div.entry-content a[href]"
    # Chapter pages are named "<novel>-ch-<N>/" on this blog.
    chapter_link_re = r"-ch(?:apter)?-?\d+/?$"
    body_selector = "div.entry-content"

    def _crawl_novels(self) -> list[dict[str, Any]]:
        # A novel with no on-site chapter link has nothing to read: it is left out of the catalog.
        # Its title is the novel page's h1: the index link text is often empty or a heading.
        kept: list[Any] = []
        for row in super()._crawl_novels():
            soup = self.get_soup(row["url"])
            if self._paged(row["url"], self._chapter_links, first_soup=soup):
                h1 = soup.select_one("h1")
                title = " ".join(h1.get_text(" ", strip=True).split()) if h1 else ""
                kept.append({"title": title or row["title"], "url": row["url"]})
            else:
                logger.info("Skipped %s: no chapter on this blog", row["url"])
        if not kept:
            raise LNException(f"No novels with readable chapters on {self.home_url}")
        return kept

    def _chapter_links(self, soup: PageSoup, page_url: str) -> list[tuple[str, str]]:
        found = super()._chapter_links(soup, page_url)
        area = soup.select_one(self.body_selector)
        if not area:
            return found
        skipped = 0
        for a in area.select("a[href]"):
            text = " ".join(a.get_text(" ").split())
            if not re.search(r"\bch(apter)?\b", text, re.IGNORECASE):
                continue
            url = self.absolute_url(a["href"], page_url)
            p = urlparse(url)
            if (
                p.netloc == self._host
                and not p.path.strip("/")
                and re.fullmatch(r"page_id=\d+", p.query)
            ):
                # A "?page_id=" chapter page: the template drops query strings from chapter links.
                found.append((urlunparse((p.scheme, p.netloc, p.path, "", p.query, "")), text))
            elif not self._chapter_href(a["href"], page_url):
                skipped += 1
        if skipped:
            logger.warning(
                "%d chapter link(s) on %s point off-site or to the home page: not read",
                skipped,
                page_url,
            )
        return found

    def _read_novel(self, novel: Novel) -> None:
        soup = self.get_soup(self.novel_url)
        area = soup.select_one(self.body_selector)
        text = area.get_text("\n", strip=True) if area else ""
        if _MTL_DISCLOSURE_RE.search(text):
            raise LNException("machine-translated novel")

        super()._read_novel(novel)

        # The meta description repeats the page's own labels and chrome after the blurb.
        cut = _SYNOPSIS_END_RE.search(self.novel_synopsis or "")
        if cut:
            self.novel_synopsis = self.novel_synopsis[: cut.start()].strip() or ""

        # Metadata from the novel page's own labels. Labels sometimes sit on their own line,
        # so "Author\n: name" is joined first.
        flat = re.sub(r"\n\s*:", ":", text)
        authors = _field(flat, "Author")
        if authors:
            self.novel_author = ", ".join(_names(authors))
        self.translators = _names(_field(flat, "Translator"))
        self.editors = _names(_field(flat, "Editor"))
        m = re.search(r"Status\s*:?\s*(ongoing|completed|hiatus)\b", text, re.IGNORECASE)
        if m:
            self.status = _STATUS[m.group(1).lower()]
        self.novel_tags = [
            a.get_text(" ", strip=True)
            for a in soup.select("a[rel~=tag]")
            if a.get_text(strip=True)
        ]
        if not (self.translators or self.editors):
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
        _strip_promos(body)
        return self.cleaner.extract_contents(body)
