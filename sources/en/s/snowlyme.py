"""Snowlyme (snowlyme.com) - WordPress site, read from its HTML pages.

The catalog is the site's own ``ongoing-translations`` page: each novel is a
cover image linking to the novel page. The site has no completed or dropped
list, so the catalog is what that page shows. Chapters are root-level posts
(``chapter-N-<novel>``, ``chapter-N-part-N-<novel>``, ``<novel>-chapter-N`` or
``<novel>-chapter-N-part-N``). A chapter linked as ``?page_id=N`` is followed to
its post. Chapters hosted off-site (other translators' blogs, jjwxc, etc.) are
not read. Locked (password-protected) chapters are skipped.
"""

from __future__ import annotations

from collections.abc import Sequence
import logging
import re
from typing import Any
from urllib.parse import urlparse

from lncrawl.core import PageSoup
from lncrawl.core.models import Novel, NovelStatus
from lncrawl.templates.wpcom_html import WPComHTMLTemplate

logger = logging.getLogger(__name__)

# The breadcrumb at the top of every chapter ("Home / Devil / Chapter 177").
_BREADCRUMB_RE = re.compile(r"^Home\s*/", re.IGNORECASE)
# Previous / Next navigation paragraphs at the bottom (short, so story text is kept).
_NAV_TEXT_P_RE = re.compile(r"^(previous|next)\b", re.IGNORECASE)
# Novel-page labels, with or without a colon: "Author: ...", "Genre ...".
_LABEL_RE = re.compile(r"^(author|genre|translators?|status)\s*:?\s+(.+)$", re.IGNORECASE)
# The synopsis follows the "Support the author..." line; a "Summary – ..." prefix is dropped.
_SUPPORT_RE = re.compile(r"^Support the author\b", re.IGNORECASE)
_SUMMARY_RE = re.compile(r"^Summary\s*[–—\-:]\s*(.*)$", re.IGNORECASE)
# Genre labels that mark an adult novel; they set is_adult and are not tags.
_ADULT_TAGS = {"adult", "mature"}
# A ``?page_id=N`` chapter link: a static page that redirects to the chapter's post.
_PAGE_ID_RE = re.compile(r"page_id=\d+")
# The chapter index that follows the summary ("Table of contents", then ranges).
_TOC_RE = re.compile(r"^Table of contents\b", re.IGNORECASE)
# Comment threads and reply forms that follow the chapter text.
_COMMENT_CSS = "div.wp-block-comments, div.wp-block-post-comments-form, #comments, #respond"


def _split(value: str) -> list[str]:
    return [v.strip() for v in re.split(r",|/|&| and ", value) if v.strip()]


class SnowlymeCrawler(WPComHTMLTemplate):
    base_url = ["https://snowlyme.com/"]
    language = "en"
    novel_index = ["https://snowlyme.com/ongoing-translations/"]
    novel_link_selector = "figure a[href]"
    chapter_link_re = r"/(?:chapter-\d+(?:-part-\d+)?-[^/]+|[^/]+-chapter-\d+(?:-part-\d+)?)/?$"
    body_selector = "div.entry-content"
    # Block theme: the novel name is the post title; the first h1 is the site logo.
    title_selectors = ("h2.wp-block-post-title", "h1.entry-title", "h1")

    def _crawl_novels(self) -> list[dict[str, Any]]:
        # The ongoing list gives covers, authors and latest chapters but no novel
        # names, so each title is read from its novel page (sequential, once per warm).
        rows = super()._crawl_novels()
        for row in rows:
            try:
                soup = self.get_soup(row["url"])
            except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
                logger.warning("Could not read %s for its title: %s", row["url"], e)
                continue
            for sel in self.title_selectors:
                h = soup.select_one(sel)
                if h:
                    row["title"] = " ".join(h.get_text(" ", strip=True).split())
                    break
        return rows

    def _chapter_href(self, href: str | Sequence[str] | None, page_url: str) -> str | None:
        url = self.absolute_url(href or "", page_url)
        p = urlparse(url)
        if (
            p.netloc == self._host
            and not p.path.strip("/")
            and _PAGE_ID_RE.fullmatch(p.query or "")
        ):
            return url  # resolved in _chapter_links
        return super()._chapter_href(href, page_url)

    def _chapter_links(self, soup: PageSoup, page_url: str) -> list[tuple[str, str]]:
        found, seen = [], set()
        for url, title in super()._chapter_links(soup, page_url):
            if urlparse(url).query:
                resolved = self._post_of(url)
                if not resolved:
                    continue
                url = resolved
            if url not in seen:
                seen.add(url)
                found.append((url, title))
        return found

    def _post_of(self, url: str) -> str | None:
        """The chapter post a ``?page_id=N`` page redirects to; one request, None if not a chapter."""
        try:
            resp = self.get_response(url)
        except Exception as e:  # noqa: BLE001 -- source parsing is best-effort: any failure degrades to the documented fallback instead of failing the crawl
            logger.warning("Could not follow %s: %s", url, e)
            return None
        return super()._chapter_href(resp.url, self.home_url)

    def _strip_chrome(self, body: PageSoup) -> None:
        super()._strip_chrome(body)
        # Comment threads and the empty Next button block sit inside the entry content.
        for el in body.select(_COMMENT_CSS):
            el.decompose()
        for div in body.select("div.wp-block-buttons"):
            if not div.get_text(strip=True) and not div.find("img"):
                div.decompose()
        for p in body.find_all("p"):
            text = " ".join(p.get_text(" ", strip=True).split())
            if (
                _BREADCRUMB_RE.match(text)
                or len(text) <= 40
                and _NAV_TEXT_P_RE.match(text)
                or not text
                and not p.find("img")
            ):
                p.decompose()
        for hr in body.find_all("hr"):
            hr.decompose()

    def _read_novel(self, novel: Novel) -> None:
        super()._read_novel(novel)
        soup = self.get_soup(self.novel_url)
        ec = soup.select_one("div.entry-content")
        self.status = NovelStatus.unknown
        if not ec:
            return
        blurb: list[str] = []
        in_blurb = False
        for p in ec.find_all("p"):
            text = " ".join(p.get_text(" ", strip=True).split())
            if _SUPPORT_RE.match(text):
                in_blurb = True
                continue
            sm = _SUMMARY_RE.match(text)
            if sm:
                in_blurb = True
                if sm.group(1).strip():
                    blurb.append(sm.group(1).strip())
                continue
            if in_blurb:
                if text and not _TOC_RE.match(text):
                    blurb.append(text)
                    continue
                in_blurb = False
                continue
            m = _LABEL_RE.match(text)
            if not m:
                continue
            label, value = m.group(1).lower(), m.group(2).strip()
            if label == "author":
                self.novel_author = ", ".join(_split(value))
            elif label == "genre":
                tags = _split(value)
                if any(t.lower() in _ADULT_TAGS for t in tags):
                    novel.is_adult = True
                self.novel_tags = [t for t in tags if t.lower() not in _ADULT_TAGS]
            elif label.startswith("translator"):
                self.translators = _split(value)
            elif label == "status":
                self.status = _status(value)
        if blurb:
            self.novel_synopsis = "\n".join(blurb)


def _status(value: str) -> NovelStatus:
    v = value.lower()
    if re.search(r"complet|finish", v):
        return NovelStatus.completed
    if re.search(r"hiatus|dropped|paus", v):
        return NovelStatus.hiatus
    if re.search(r"ongoing|on going|active", v):
        return NovelStatus.ongoing
    return NovelStatus.unknown
