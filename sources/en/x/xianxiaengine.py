"""XianxiaEngine (xianxiaengine.com) — English translations of Chinese web novels.

WordPress site with the custom "novelpress" theme (``np-`` class prefixes),
the same theme family as ``goldennovel.py``. Some imported titles retain a
``gravitytales.com`` canonical; the catalog itself is served from this host.

* Search: ``/?s=<query>`` -> ``.np-novel-card`` cards.
* Novel: ``/index.php/category/<genre>/<slug>/``; the chapter list is the
  ``.np-toc`` on the novel page, paginated 50 at a time with ``?chpage=<n>``
  (the RSS feed only carries the latest 10 chapters).
* Chapter: ``div.np-chapter__content.np-reader-content``.
"""

from __future__ import annotations

import logging
import re
from typing import Any, cast
from urllib.parse import quote_plus, urlparse

from bs4 import BeautifulSoup

from lncrawl.core import (
    Chapter,
    Novel,
    SearchResult,
    SoupTemplate,
    parse_status,
)
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_HOME = "https://xianxiaengine.com/"
_CATEGORY_RE = re.compile(r"^/index\.php/(?:category/)?([^/]+)/([^/]+)/?")
_PLACEHOLDER_VALUES = {"unknown", "n/a", "na", "-"}
_MAX_TOC_PAGES = 200


class XianxiaEngineCrawler(SoupTemplate):
    base_url = ["https://xianxiaengine.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    # -- helpers ----------------------------------------------------------

    def _soup(self, url: str, **kwargs: object) -> BeautifulSoup:
        return BeautifulSoup(self.scraper.get(url, **kwargs).content, "lxml")

    def _novel_url_from(self, url: str) -> str:
        """Normalise any novel/chapter URL to the category-form novel URL."""
        parsed = urlparse(self.absolute_url(url))
        path = parsed.path
        m = _CATEGORY_RE.match(path) or re.match(r"^/(?:category/)?([^/]+)/([^/]+)/?", path)
        if not m or m.group(1) in ("category", "page", "feed") or m.group(2) in ("page", "feed"):
            path = re.sub(r"/(?:feed|page/\d+)/?$", "/", path)
            return self.absolute_url(parsed._replace(path=path, query="").geturl())
        genre, slug = m.group(1), m.group(2)
        return self.absolute_url(f"/index.php/category/{genre}/{slug}/")

    def _cards_to_results(self, soup: BeautifulSoup) -> list[SearchResult]:
        results: list[SearchResult] = []
        seen: set[str] = set()
        for card in soup.select(".np-novel-card"):
            a = card.select_one(".np-novel-card__title a[href]")
            if not a:
                continue
            if "/index.php/category/" not in a["href"]:
                continue
            url = self.absolute_url(a["href"])
            if url in seen:
                continue
            seen.add(url)
            author_el = card.select_one(".np-novel-card__author")
            genre_el = card.select_one(".np-novel-card__genre")
            author = author_el.get_text(" ", strip=True) if author_el else ""
            genre = genre_el.get_text(" ", strip=True) if genre_el else ""
            info_parts: list[str] = []
            if author and author.lower() not in _PLACEHOLDER_VALUES:
                info_parts.append(author)
            if genre and genre.lower() not in _PLACEHOLDER_VALUES:
                info_parts.append(genre)
            results.append(
                SearchResult(
                    title=a.get_text(" ", strip=True),
                    url=url,
                    info=" | ".join(info_parts),
                    cover=image_url(self, cast(Any, card.select_one("img.np-cover-img"))),
                )
            )
        return results

    # -- search ----------------------------------------------------------

    def search(self, query: str) -> list[SearchResult]:
        soup = self._soup(f"{_HOME}?s={quote_plus(query)}")
        return self._cards_to_results(soup)

    # -- novel info -------------------------------------------------------

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = self._novel_url_from(novel.url)
        novel.edition = "Web Novel"
        novel.language = self.language
        soup = self._soup(self.novel_url)

        title = soup.select_one("h1.np-novel__title")
        if title:
            novel.title = title.get_text(" ", strip=True)

        cover = soup.select_one(".np-novel__cover img.np-cover-img")
        if cover is not None:
            novel.cover_url = image_url(self, cast(Any, cover))

        genres: list[str] = []
        for li in soup.select(".np-novel__facts li"):
            label = li.select_one(".np-fact-label")
            if not label:
                continue
            key = label.get_text(strip=True).lower()
            label_text = label.get_text(" ", strip=True)
            text = li.get_text(" ", strip=True)
            value = text[len(label_text) :].strip() if text.startswith(label_text) else text
            links = [a.get_text(" ", strip=True) for a in li.select("a")]
            if key == "author":
                author = ", ".join(x for x in (links or [value]) if x)
                if author.lower() not in _PLACEHOLDER_VALUES:
                    novel.author = author
            elif key == "genres":
                genres = links
            elif key == "status":
                novel.status = parse_status(value.lower()) or "Unknown"
        novel.tags = [g for g in genres if g and g.lower() not in _PLACEHOLDER_VALUES]

        synopsis = soup.select_one("section.np-novel__synopsis .np-prose")
        if synopsis:
            lines: list[str] = []
            for node in synopsis.children:
                line = (
                    node.get_text(" ", strip=True)
                    if hasattr(node, "get_text")
                    else str(node).strip()
                )
                if line:
                    lines.append(line)
            novel.synopsis = "\n".join(lines)

        self._read_chapters_from_toc(novel)

    def _read_chapters_from_toc(self, novel: Novel) -> None:
        locked = 0
        seen: set[str] = set()
        base = self.novel_url.rstrip("/")
        for page in range(1, _MAX_TOC_PAGES + 1):
            url = base + "/" if page == 1 else f"{base}/?chpage={page}"
            soup = self._soup(url)
            fresh = 0
            for a in soup.select(".np-toc a[href]"):
                chapter_url = self.absolute_url(a["href"])
                if chapter_url in seen:
                    continue
                if a.select_one("[class*=lock]") or "lock" in " ".join(a.get("class") or []):
                    locked += 1
                    seen.add(chapter_url)
                    continue
                seen.add(chapter_url)
                fresh += 1
                chapter_title = a.get_text(" ", strip=True).replace("\xa0", " ")
                title_norm = (novel.title or "").replace("\xa0", " ").strip()
                rest = chapter_title[len(title_norm) :]
                if (
                    title_norm
                    and chapter_title.startswith(title_norm)
                    and (not rest or rest[0] in " \t–—-:")
                ):
                    chapter_title = rest.lstrip(" \t–—-:")
                elif title_norm:
                    prefix = re.escape(title_norm).replace(r"\ ", r"\s*")
                    m = re.match(
                        rf"^{prefix}\s*[–—-]\s+(?=(?:Chapter|Volume)\b)",
                        chapter_title,
                        re.IGNORECASE,
                    )
                    if m:
                        chapter_title = chapter_title[m.end() :]
                novel.chapters.append(
                    Chapter(
                        id=len(novel.chapters) + 1,
                        url=chapter_url,
                        title=chapter_title,
                    )
                )
            if not fresh:
                break
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)

    # -- chapter ----------------------------------------------------------

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self._soup(chapter.url)
        body = soup.select_one("div.np-chapter__content.np-reader-content")
        if body is None:
            chapter.body = ""
            return
        for bad in body.select(
            ".np-ad, script, .np-chapter__nav, .np-chapter__comments, "
            ".np-comments, .np-reader-bar, .np-copyright, .adsbygoogle"
        ):
            bad.extract()
        chapter.body = self.cleaner.extract_contents(body)
