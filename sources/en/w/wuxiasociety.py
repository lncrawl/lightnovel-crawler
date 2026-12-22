"""wuxiasociety.com (WuxiaSociety) — classic wuxia novels in English translation.

Static HTML site: a translation's index page (``/<slug>-translation/``) carries
the synopsis and the chapter list, and each chapter is split into parts
(``<slug>-chapter-<n>/``, ``<slug>-chapter-<n>-part-<k>/``) whose pages say
"Part k of K" in the header. Bodies join every part of the chapter.

Search runs over the catalog built from the single ``/translations`` page,
unioned with sitemap slugs that have both a ``-translation`` page and chapter
starts: that catches novels missing from ``/translations`` while leaving out
reference ``-translation`` pages (no chapter starts). Only ``-translation``
index pages are novels; plain slugs are wiki/reference pages and
``-afterword`` slugs are single articles listed on a novel's own page.

Index layouts vary: older pages group every chapter link under an
``h2#chapters`` list, newer ones under ``h3`` "Book N \u2014 ..." headings, where
only translated chapters are linked and the rest are plain text. One index
is only a "Coming soon." placeholder with no chapter links although its
chapters are published, so a zero-link index falls back to that slug's
chapter starts in the sitemap, titled "Chapter N"; the parts of each
chapter are still joined by the body code. The pages'
``og:image`` files (``/og-images/*.webp``) return 404, so covers come from
the pages' own images. No locked chapters were found: the Condor Heroes
index lists all 40 chapters plus its afterword (first/middle/last bodies
sampled live, all readable), Demi-Gods links its only published chapter
(the remaining titles are untranslated plain text, not locked), and the
sitemap lists public chapter pages for Return of the Condor Heroes and
The Heavenly Sword and the Dragon Sabre (40 chapter starts each).
"""

from __future__ import annotations

import logging
import re
from typing import Any, cast
from urllib.parse import unquote, urlparse

from bs4 import BeautifulSoup, Tag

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

_HOME = "https://wuxiasociety.com/"
_TRANSLATION_RE = re.compile(r"^/([^/]+)-translation/?$")
_CHAPTER_START_RE = re.compile(r"^/([^/]+)-chapter-(\d+)/$")
_BOOK_RE = re.compile(r"^(?:Book|Volume)\s+\w+", re.IGNORECASE)
_PART_RE = re.compile(r"Part\s+(\d+)\s+of\s+(\d+)", re.IGNORECASE)
_MAX_PARTS = 100


def _make_soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html or "", "lxml")


class WuxiaSocietyCrawler(SoupTemplate):
    base_url = ["https://wuxiasociety.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._catalog_cache: list[dict[str, Any]] | None = None

    def _soup(self, url: str, **kwargs: object) -> BeautifulSoup:
        return BeautifulSoup(self.scraper.get(url, **kwargs).content, "lxml")

    # -- catalog (no site search) -------------------------------------- #

    def _fetch_catalog(self) -> list[dict[str, Any]]:
        if self._catalog_cache is None:
            self._catalog_cache = self._download_catalog()
        return self._catalog_cache

    def _sitemap_paths(self) -> list[str]:
        index = self.scraper.get(f"{_HOME}sitemap-index.xml").text
        sub_sitemaps = re.findall(r"<loc>([^<]+)</loc>", index)
        if not sub_sitemaps:
            raise LNException("WuxiaSociety sitemap index lists no sitemaps")
        paths: list[str] = []
        for sub_sitemap in sub_sitemaps:
            text = self.scraper.get(sub_sitemap).text
            paths.extend(urlparse(loc).path for loc in re.findall(r"<loc>([^<]+)</loc>", text))
        return paths

    @staticmethod
    def _sitemap_novel_slugs(paths: list[str]) -> list[str]:
        translation_slugs = {
            match.group(1) for path in paths if (match := _TRANSLATION_RE.match(path)) is not None
        }
        slugs: list[str] = []
        seen: set[str] = set()
        for path in paths:
            match = _CHAPTER_START_RE.match(path)
            if match is None or match.group(1) not in translation_slugs:
                continue
            slug = match.group(1)
            if slug not in seen:
                seen.add(slug)
                slugs.append(slug)
        return slugs

    def _sitemap_chapter_links(self, novel_base: str) -> list[tuple[str, str, str | None]]:
        if not novel_base:
            return []
        try:
            paths = self._sitemap_paths()
        except Exception:
            logger.warning(
                "WuxiaSociety sitemap unreadable for %s; no chapter fallback",
                self.novel_url,
            )
            return []
        starts: dict[int, str] = {}
        for path in paths:
            match = _CHAPTER_START_RE.match(path)
            if match is None or match.group(1) != novel_base:
                continue
            starts.setdefault(int(match.group(2)), path)
        return [
            (
                self.absolute_url(starts[number], page_url=self.novel_url),
                f"Chapter {number}",
                None,
            )
            for number in sorted(starts)
        ]

    def _download_catalog(self) -> list[dict[str, Any]]:
        soup = self._soup(f"{_HOME}translations/")
        records: list[dict[str, Any]] = []
        by_url: dict[str, dict[str, Any]] = {}
        main = soup.find("main")
        scope: Tag = main if isinstance(main, Tag) else soup
        for anchor in scope.find_all("a", href=True):
            href = str(anchor["href"])
            path = urlparse(href).path
            if not _TRANSLATION_RE.match(path):
                continue
            url = self.absolute_url(href, page_url=f"{_HOME}translations/")
            img = anchor.find("img")
            title = ""
            if isinstance(img, Tag):
                title = str(img.get("alt") or "").strip()
            if not title:
                raw = anchor.get_text(" ", strip=True)
                if "《" in raw:
                    title = raw.split("《")[0].strip()
            cover = image_url(self, cast(Any, img if isinstance(img, Tag) else None))
            existing = by_url.get(url)
            if existing is not None:
                if title and not existing.get("title"):
                    existing["title"] = title
                if cover and not existing.get("cover"):
                    existing["cover"] = cover
                continue
            record = {"title": title, "url": url, "cover": cover}
            by_url[url] = record
            records.append(record)
        for slug in self._sitemap_novel_slugs(self._sitemap_paths()):
            url = self.absolute_url(f"/{slug}-translation/", page_url=f"{_HOME}translations/")
            if url in by_url:
                continue
            page_url = f"{_HOME}{slug}-translation/"
            try:
                page = self._soup(page_url)
            except Exception:
                logger.warning("WuxiaSociety sitemap novel %s unreadable", page_url)
                continue
            heading = page.find("h1")
            title = (
                re.sub(
                    r"\s+translation\s*$",
                    "",
                    heading.get_text(" ", strip=True),
                    flags=re.IGNORECASE,
                )
                if heading is not None
                else ""
            )
            if not title:
                logger.warning("WuxiaSociety sitemap novel %s has no h1", page_url)
                continue
            container = page.find(id="article-content")
            page_scope: Tag = container if isinstance(container, Tag) else page
            cover_img = self._cover_image(page_scope, page)
            record = {
                "title": title,
                "url": url,
                "cover": image_url(self, cast(Any, cover_img), page_url=page_url)
                if cover_img is not None
                else "",
            }
            by_url[url] = record
            records.append(record)
        if len(records) < 5:
            raise LNException(f"WuxiaSociety catalog implausibly small: {len(records)} novels")
        return records

    def _to_result(self, rec: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=str(rec.get("title") or "").strip(),
            url=str(rec.get("url") or ""),
            cover=str(rec.get("cover") or ""),
        )

    def search(self, query: str) -> list[SearchResult]:
        terms = [term for term in query.lower().split() if term]
        if not terms:
            return []
        results: list[SearchResult] = []
        for rec in self._fetch_catalog():
            title = str(rec.get("title") or "").lower()
            if all(term in title for term in terms):
                results.append(self._to_result(rec))
            if len(results) >= 50:
                break
        return results

    # -- novel --------------------------------------------------------- #

    @staticmethod
    def _cover_image(scope: Tag, soup: Any) -> Tag | None:
        main = soup.find("main")
        root: Tag = main if isinstance(main, Tag) else soup
        candidates: list[Tag] = list(root.find_all("img"))
        seen = {id(img) for img in candidates}
        for img in scope.find_all("img"):
            if id(img) not in seen:
                candidates.append(img)
        for img in candidates:
            src = str(img.get("src") or img.get("data-src") or "").lower()
            alt = str(img.get("alt") or "").strip().lower()
            if "logo" not in src and alt != "wuxiasociety":
                return img
        return None

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        soup = self._soup(novel.url)

        heading = soup.find("h1")
        title = heading.get_text(" ", strip=True) if heading else ""
        novel.title = re.sub(r"\s+translation\s*$", "", title, flags=re.IGNORECASE)
        novel.language = self.language
        logger.info("Novel title: %s", novel.title)

        container = soup.find(id="article-content")
        scope: Tag = container if isinstance(container, Tag) else soup
        author_span = scope.find("span")
        if author_span is not None:
            author = author_span.get_text(" ", strip=True).split("·")[0].strip()
            if author:
                novel.author = author

        cover_img = self._cover_image(scope, soup)
        if cover_img is not None:
            novel.cover_url = image_url(self, cast(Any, cover_img), page_url=novel.url)

        prose = scope.find("div", class_="prose")
        synopsis_parts: list[Tag] = []
        chapter_links: list[tuple[str, str, str | None]] = []
        novel_slug = unquote(urlparse(novel.url).path.rstrip("/").rsplit("/", 1)[-1])
        novel_base = novel_slug.removesuffix("-translation")
        if isinstance(prose, Tag):
            seen_heading = False
            volume_title: str | None = None
            linked: set[str] = set()
            for child in prose.find_all(recursive=False):
                if not isinstance(child, Tag):
                    continue
                if child.name == "h2":
                    seen_heading = True
                    volume_title = None
                    continue
                if child.name == "h3" and _BOOK_RE.match(child.get_text(" ", strip=True)):
                    seen_heading = True
                    volume_title = child.get_text(" ", strip=True)
                    continue
                if not seen_heading:
                    if child.name == "p":
                        text = child.get_text(" ", strip=True)
                        if text and not text.lower().startswith(
                            ("start reading", "looking for progress updates")
                        ):
                            synopsis_parts.append(child)
                    continue
                if child.name != "ul":
                    continue
                for anchor in child.find_all("a", href=True):
                    text = anchor.get_text(" ", strip=True)
                    item = anchor.parent
                    item_text = (
                        item.get_text(" ", strip=True)
                        if isinstance(item, Tag) and item.name == "li"
                        else text
                    )
                    path = urlparse(str(anchor["href"])).path
                    is_chapter = bool(_CHAPTER_START_RE.match(path))
                    lowered = item_text.lower()
                    in_family = bool(novel_base) and (
                        path == f"/{novel_base}"
                        or path.startswith((f"/{novel_base}-", f"/{novel_base}/"))
                    )
                    is_extra = in_family and (
                        lowered == "afterword" or lowered.startswith("preface")
                    )
                    if is_extra:
                        text = item_text
                    if not text or not (is_chapter or is_extra):
                        continue
                    url = self.absolute_url(str(anchor["href"]), page_url=novel.url)
                    if url in linked:
                        continue
                    linked.add(url)
                    chapter_links.append((url, text, volume_title if is_chapter else None))
            if synopsis_parts:
                joined = "".join(str(part) for part in synopsis_parts)
                body = _make_soup(joined).body
                if body is not None:
                    novel.synopsis = self.cleaner.extract_contents(body)

        if not chapter_links:
            chapter_links = self._sitemap_chapter_links(novel_base)

        full_text = prose.get_text(" ", strip=True) if isinstance(prose, Tag) else ""
        if re.search(r"all\s+\d+\s+chapters[^.]*translated", full_text, re.IGNORECASE):
            novel.status = "Completed"
        elif re.search(r"\d+\s+of\s+\d+\s+chapters", full_text, re.IGNORECASE) or re.search(
            r"\bon-?going\b", full_text, re.IGNORECASE
        ):
            novel.status = "Ongoing"
        else:
            novel.status = "Unknown"

        volumes: dict[str, int] = {}
        for url, text, volume_title in chapter_links:
            volume = volumes.setdefault(volume_title, len(volumes) + 1) if volume_title else None
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=text,
                    url=url,
                    volume=volume,
                )
            )
        if volumes:
            novel.volumes = [
                Volume(id=volume_id, title=title) for title, volume_id in volumes.items()
            ]
        logger.info("Novel: %s, %d chapters", novel.title, len(novel.chapters))

    # -- chapter body -------------------------------------------------- #

    @staticmethod
    def _part_body(soup: Any) -> Tag | None:
        article = soup.find("article")
        scope: Tag = article if isinstance(article, Tag) else soup
        prose = scope.find("div", class_="prose")
        if not isinstance(prose, Tag):
            return None
        for notes in prose.find_all("section", class_="footnotes"):
            notes.extract()
        return prose

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self._soup(chapter.url)
        text = soup.get_text(" ", strip=True)
        match = _PART_RE.search(text)
        total = int(match.group(2)) if match else 1

        bodies: list[str] = []
        prose = self._part_body(soup)
        if prose is not None:
            bodies.append(self.cleaner.extract_contents(prose))

        slug = unquote(urlparse(chapter.url).path.rstrip("/").split("/")[-1])
        for part in range(2, min(total, _MAX_PARTS) + 1):
            wanted = f"{slug}-part-{part}"
            anchor = soup.find("a", href=re.compile(re.escape(wanted)))
            if anchor is None:
                logger.warning("Part %d of %s not linked from the previous part", part, chapter.url)
                break
            soup = self._soup(self.absolute_url(str(anchor["href"])))
            prose = self._part_body(soup)
            if prose is None:
                logger.warning("No prose body on %s part %d", chapter.url, part)
                break
            bodies.append(self.cleaner.extract_contents(prose))
        body = "".join(bodies)
        if not body.strip():
            raise LNException(f"Locked or empty chapter: {chapter.url}")
        chapter.body = body
