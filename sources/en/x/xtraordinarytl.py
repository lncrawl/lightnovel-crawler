"""Xtraordinary Translations (xtraordinarytl.com) — translated web novels.

Custom WordPress theme ("xtraordinary-v2") with its own post types:
novels at ``/novels/<slug>/`` (catalog at ``/novels/``), chapters at
``/novel/<slug>/chapter-<n>/``. The apex host answers a WordPress.com
hashcash challenge (``Checking your browser...``) to the scraper, while
the ``www.`` host serves the pages normally; every request therefore
goes to the ``www.`` host (linked apex URLs are rewritten on the way
out only, never in results). The newest few chapters of a novel are
coin-locked early access (``data-chapter-lock`` rows); those rows are
skipped and counted. Search is the theme REST endpoint
``/wp-json/xtraordinary/v1/search/novels?q=``.
"""

from __future__ import annotations

from collections.abc import Sequence
import copy
import logging
import re
from typing import Any, cast
from urllib.parse import quote_plus, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag
from bs4.element import NavigableString

from lncrawl.core import (
    Chapter,
    Novel,
    SearchResult,
    SoupTemplate,
    Volume,
)
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_HOME = "https://www.xtraordinarytl.com/"
_APEX_HOST = "xtraordinarytl.com"
_WWW_HOST = "www.xtraordinarytl.com"
_MAX_CHAPTER_PAGES = 50
_STATUS = {
    "ongoing": "Ongoing",
    "completed": "Completed",
    "complete": "Completed",
    "hiatus": "Hiatus",
    "on hiatus": "Hiatus",
    "dropped": "Cancelled",
    "cancelled": "Cancelled",
    "canceled": "Cancelled",
    "upcoming": "Unknown",
}
_ADULT_LABELS = {"18+", "adult", "mature", "r18"}
_DONATE_LINE = re.compile(r"(ko-fi|patreon|buymeacoffee)", re.IGNORECASE)
_APPEAL_PREFIX = re.compile(
    r"^(?:please support|support us|if you enjoy|please consider)", re.IGNORECASE
)
_LOCK_VALUES = {"1", "true", ""}


def _via_www_one(url: str) -> str:
    parts = urlsplit(url)
    if (parts.hostname or "").lower() != _APEX_HOST:
        return url
    netloc = _WWW_HOST
    try:
        port = parts.port
    except ValueError:
        port = None
    if port:
        netloc = f"{netloc}:{port}"
    return urlunsplit(parts._replace(netloc=netloc))


def _via_www(url: str | Sequence[str] | None) -> str | Sequence[str] | None:
    if isinstance(url, str):
        return _via_www_one(url)
    if url:
        return [_via_www_one(u) for u in url if isinstance(u, str)]
    return url


def _is_locked(li: Tag, a: Tag) -> bool:
    for el in (a, li):
        value = el.get("data-chapter-lock")
        if value is not None and str(value) in _LOCK_VALUES:
            return True
    return False


def _strip_appeal_sentences(p: Tag) -> None:
    """Drop donate-appeal sentences from a paragraph's text nodes."""
    for node in list(p.find_all(string=True)):
        if not isinstance(node, NavigableString):
            continue
        raw = str(node)
        kept_parts: list[str] = []
        for sentence in re.findall(r"[^.!?]+(?:[.!?]+|$)", raw):
            if _APPEAL_PREFIX.match(sentence.strip()) and _DONATE_LINE.search(sentence):
                continue
            kept_parts.append(sentence)
        new_text = "".join(kept_parts)
        if new_text != raw:
            node.replace_with(new_text)


class XtraordinarytlCrawler(SoupTemplate):
    base_url = ["https://www.xtraordinarytl.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def _soup(self, url: str, **kwargs: object) -> BeautifulSoup:
        return BeautifulSoup(self.scraper.get(_via_www_one(url), **kwargs).content, "lxml")

    def _get_json(self, url: str) -> Any:
        return self.scraper.get_json(_via_www_one(url))

    # -- listings ------------------------------------------------------ #

    def search(self, query: str) -> list[SearchResult]:
        url = f"{_HOME}wp-json/xtraordinary/v1/search/novels?q={quote_plus(query)}"
        payload = self._get_json(url)
        items = payload.get("items") if isinstance(payload, dict) else None
        results: list[SearchResult] = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            novel_url = item.get("url")
            title = item.get("title")
            if not novel_url or not title:
                continue
            cover = item.get("cover")
            results.append(
                SearchResult(
                    title=str(title).strip(),
                    url=self.absolute_url(str(novel_url)),
                    cover=self.absolute_url(str(cover)) if cover else "",
                )
            )
        return results[:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        soup = self._soup(novel.url)
        title_tag = soup.select_one("h1")
        if not title_tag:
            raise LNException(f"Not an Xtraordinary novel page: {novel.url}")
        novel.title = title_tag.get_text(" ", strip=True)
        novel.language = self.language

        badges = [b.get_text(" ", strip=True) for b in soup.select(".status-badge")]
        mapped = False
        for badge in badges:
            status = _STATUS.get(badge.lower())
            if status is not None:
                novel.status = status
                mapped = True
                break
        if badges and not mapped:
            novel.status = "Unknown"

        chips = [
            a.get_text(" ", strip=True)
            for a in soup.select("a.genre-chip")
            if a.get_text(" ", strip=True)
        ]
        if any(c.lower() in _ADULT_LABELS for c in chips):
            novel.is_adult = True
        if soup.select_one(".xtl-mature-cover, .xtl-mature-cover__label"):
            novel.is_adult = True
        novel.genres = [c for c in dict.fromkeys(chips) if c.lower() not in _ADULT_LABELS]

        facts = soup.select_one("dl.novel-facts")
        if facts is not None:
            for row in facts.select("div"):
                dt = row.select_one("dt")
                dd = row.select_one("dd")
                if dt is None or dd is None:
                    continue
                label = dt.get_text(" ", strip=True).lower()
                value = dd.get_text(" ", strip=True)
                if not value:
                    continue
                if label == "author":
                    novel.author = value
                elif label == "translation":
                    novel.translators = [value]
                elif "alternative" in label:
                    for t in re.split(r"[,;]", value):
                        title = t.strip()
                        if title and title not in novel.alternative_titles:
                            novel.alternative_titles.append(title)

        alt_el = soup.select_one(".novel-hero__alternative")
        if alt_el is not None:
            alt_title = alt_el.get_text(" ", strip=True)
            if alt_title and alt_title not in novel.alternative_titles:
                novel.alternative_titles.append(alt_title)

        cover_img: Tag | None = None
        for img in soup.select("img"):
            if str(img.get("alt") or "").lower().endswith(" cover"):
                cover_img = img
                break
        if cover_img is not None:
            novel.cover_url = image_url(self, cast(Any, cover_img))
        if not novel.cover_url:
            og = soup.select_one('meta[property="og:image"]')
            if og and og.get("content"):
                novel.cover_url = self.absolute_url(str(og["content"]))

        summary = soup.select_one(".novel-summary__body")
        if summary is not None:
            novel.synopsis = self.cleaner.extract_contents(copy.copy(summary))

        self._parse_chapters(soup, novel)
        novel.volumes = [Volume(id=1, title="")]

    def _chapter_page_url(self, page: int) -> str:
        if page <= 1:
            return self.novel_url
        sep = "&" if "?" in self.novel_url else "?"
        return f"{self.novel_url}{sep}chapter-page={page}"

    def _parse_chapters(self, first_soup: BeautifulSoup, novel: Novel) -> None:
        found: list[tuple[str, str]] = []
        seen: set[str] = set()
        locked = 0
        for page in range(1, _MAX_CHAPTER_PAGES + 1):
            if page == 1:
                soup = first_soup
            else:
                try:
                    soup = self._soup(self._chapter_page_url(page))
                except Exception as e:
                    code = getattr(getattr(e, "response", None), "status_code", None)
                    if code in (404, 410):
                        break
                    raise
            page_new = 0
            page_locked = 0
            for li in soup.select("li.chapter-row"):
                a = li.select_one("a.chapter-row__link")
                if a is None:
                    continue
                href = a.get("href") or a.get("data-chapter-url")
                if not href:
                    continue
                url = self.absolute_url(str(href))
                if url in seen:
                    continue
                seen.add(url)
                page_new += 1
                if _is_locked(li, a):
                    page_locked += 1
                    continue
                title_tag = a.select_one(".chapter-row__titles strong") or a.select_one("strong")
                title = (
                    title_tag.get_text(" ", strip=True)
                    if title_tag is not None
                    else str(a.get("data-chapter-label") or "").strip()
                )
                found.append((url, title))
            locked += page_locked
            if page > 1 and page_new == 0:
                break
        for url, title in reversed(found):
            novel.chapters.append(
                Chapter(id=len(novel.chapters) + 1, title=title, url=url, volume=1)
            )
        if locked:
            logger.info("Skipped %d coin-locked chapter(s) of %s", locked, novel.url)

    # -- chapter ------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self._soup(chapter.url)
        if "Unlock this chapter" in soup.get_text(" ", strip=True):
            raise LNException(f"Coin-locked chapter: {chapter.url}")
        body = soup.select_one(".chapter-prose") or soup.select_one("article.chapter-page .prose")
        if body is None:
            raise LNException(f"No chapter body at {chapter.url}")
        for p in list(body.find_all("p")):
            text = p.get_text(" ", strip=True)
            if not text or len(text) >= 400 or not _DONATE_LINE.search(text):
                continue
            _strip_appeal_sentences(p)
            if not p.get_text(" ", strip=True):
                p.decompose()
        for div in body.select("div.wp-block-group"):
            if div.get_text(" ", strip=True) in {"ToC", "Table of Contents"}:
                div.decompose()
        chapter.body = self.cleaner.extract_contents(body)
