from __future__ import annotations

import html
import logging
import re
from typing import Any, cast
from urllib.parse import quote

from bs4 import BeautifulSoup, Tag

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_HOME = "https://www.novlay.com/"

# Per-novel labels are opaque 28-char alphanumeric ids (e.g.
# ``jqy07iCIDoUrhonGILi4d5kHpkm2``); genre/status labels are Arabic words.
LABEL_ID_RE = re.compile(r"^[A-Za-z0-9]{20,}$")
GENERIC_LABELS = {"روايات عربية", "روايات أجنبية", "روايات إنجليزية", "روايات اجنبية"}
# Post label on chapters that must be bought with coins (their body is empty).
PAID_LABEL = "مدفوعة"

STATUS_MAP = {
    "مكتملة": "Completed",
    "مكتمل": "Completed",
    "مستمرة": "Ongoing",
    "مستمر": "Ongoing",
    "متوقفة": "Hiatus",
    "متوقف": "Hiatus",
}


class NovlayCrawler(CrawlerTemplate):
    base_url = [
        "https://www.novlay.com/",
        "https://novlay.com/",
    ]
    language = "ar"
    can_search = True

    def _soup(self, url: str, **kwargs: object) -> BeautifulSoup:
        return BeautifulSoup(self.scraper.get(url, **kwargs).content, "lxml")

    # -- helpers ------------------------------------------------------- #

    @staticmethod
    def _meta(soup: BeautifulSoup, name: str) -> str:
        tag = soup.select_one(f'meta[property="{name}"]')
        return (str(tag.get("content") or "")).strip() if tag else ""

    @staticmethod
    def _labels(soup: BeautifulSoup) -> list[str]:
        return [
            a.get_text(" ", strip=True)
            for a in soup.select('a[rel="tag"]')
            if a.get_text(strip=True)
        ]

    @staticmethod
    def _doc_id(soup: BeautifulSoup) -> str:
        el = soup.select_one("#novel-doc-id")
        return el.get_text(strip=True) if isinstance(el, Tag) else ""

    def _feed_entries(self, label: str) -> list[dict[str, Any]]:
        """All posts for a label, following Atom pagination."""
        entries: list[dict[str, Any]] = []
        start = 1
        while True:
            url = (
                f"{_HOME.rstrip('/')}/feeds/posts/default/-/{quote(label)}"
                f"?alt=json&max-results=500&start-index={start}"
            )
            data = self.scraper.get_json(url) or {}
            feed = data.get("feed") or {}
            batch = feed.get("entry") or []
            entries.extend(batch)
            total = int((feed.get("openSearch$totalResults") or {}).get("$t") or 0)
            if len(batch) < 500 or len(entries) >= total:
                break
            start += len(batch)
        return entries

    def _load_chapters(
        self, label_id: str, doc_id: str, novel_title: str, novel_url: str
    ) -> list[tuple[str, str]]:
        entries: list[dict[str, Any]] = self._feed_entries(label_id) if label_id else []
        # A label can group several novels by the same author, so keep only the
        # posts that carry this novel's Firebase doc id.
        if doc_id:
            matched = [e for e in entries if doc_id in ((e.get("content") or {}).get("$t") or "")]
            if matched:
                entries = matched
            else:
                url = (
                    f"{_HOME.rstrip('/')}/feeds/posts/default"
                    f"?alt=json&q={quote(novel_title)}&max-results=500"
                )
                data = self.scraper.get_json(url) or {}
                entries = [
                    e
                    for e in (data.get("feed") or {}).get("entry") or []
                    if doc_id in ((e.get("content") or {}).get("$t") or "")
                ]

        chapters: list[tuple[str, str, str]] = []
        novel_url = novel_url.rstrip("/")
        paid = 0
        for entry in entries:
            content = (entry.get("content") or {}).get("$t") or ""
            # Skip the novel landing post itself (metadata, no chapter body).
            if "novel-text" not in content:
                continue
            if any(cat.get("term") == PAID_LABEL for cat in entry.get("category") or []):
                paid += 1
                continue
            alt = next(
                (
                    link["href"]
                    for link in entry.get("link") or []
                    if link.get("rel") == "alternate"
                ),
                None,
            )
            if not alt or alt.rstrip("/") == novel_url:
                continue
            title = ((entry.get("title") or {}).get("$t") or "").strip()
            published = (entry.get("published") or {}).get("$t") or ""
            chapters.append((published, title, alt))

        if paid:
            logger.info("Skipped %d paid chapters", paid)
        chapters.sort(key=lambda x: x[0])
        return [(title, url) for _, title, url in chapters]

    # -- Crawler API --------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        novel.edition = "Web Novel"
        novel.language = self.language
        soup = self._soup(novel.url)

        novel.title = self._meta(soup, "og:title")
        if not novel.title:
            heading = soup.select_one(".post-title") or soup.select_one("h1")
            if isinstance(heading, Tag):
                novel.title = heading.get_text(" ", strip=True)
        logger.info("Novel title: %s", novel.title)

        novel.cover_url = self._meta(soup, "og:image")

        description = soup.select_one(".info-block h3") or soup.select_one(
            '[itemprop="description"]'
        )
        if isinstance(description, Tag):
            novel.synopsis = self.cleaner.extract_contents(description)
        if not novel.synopsis:
            novel.synopsis = self._meta(soup, "og:description")

        for item in soup.select(".detail-item"):
            label = item.select_one(".label")
            value = item.select_one(".value")
            if not isinstance(label, Tag) or not isinstance(value, Tag):
                continue
            name = label.get_text(" ", strip=True)
            val = value.get_text(" ", strip=True)
            if ("الكاتب" in name or "المؤلف" in name) and val:
                novel.author = val
            elif "الحالة" in name:
                novel.status = STATUS_MAP.get(val, "Unknown")
        logger.info("Novel author: %s", novel.author)

        labels = self._labels(soup)
        status_label = next((label for label in labels if label in STATUS_MAP), "")
        if status_label:
            novel.status = STATUS_MAP[status_label]
        genres = [
            label
            for label in labels
            if label not in GENERIC_LABELS
            and label not in STATUS_MAP
            and not LABEL_ID_RE.match(label)
        ]
        novel.genres = genres
        novel.tags = list(genres)

        label_id = next((label for label in labels if LABEL_ID_RE.match(label)), "")
        if not label_id:
            label_id = next(
                (
                    label
                    for label in labels
                    if label.isascii() and label not in GENERIC_LABELS and label != "End"
                ),
                "",
            )

        chapters = self._load_chapters(label_id, self._doc_id(soup), novel.title, novel.url)
        for index, (title, url) in enumerate(chapters, start=1):
            novel.chapters.append(Chapter(id=index, title=title or f"الفصل {index}", url=url))
        logger.info("Found %d chapters", len(novel.chapters))

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self._soup(chapter.url)
        node = (
            soup.select_one("#novel-text pre")
            or soup.select_one('pre[itemprop="text"]')
            or soup.select_one("#novel-text")
        )
        if not isinstance(node, Tag):
            chapter.body = ""
            return
        # The body is plain text inside <pre>: its newlines are the paragraph
        # breaks, which the cleaner would otherwise merge into one <p>.
        lines = [html.escape(line.strip()) for line in node.get_text().splitlines() if line.strip()]
        chapter.body = "".join(f"<p>{line}</p>" for line in lines)

    def search(self, query: str) -> list[SearchResult]:
        url = f"{_HOME.rstrip('/')}/feeds/posts/default?alt=json&q={quote(query)}&max-results=25"
        data = self.scraper.get_json(url) or {}
        entries = (data.get("feed") or {}).get("entry") or []
        results: list[SearchResult] = []
        seen = set()
        for entry in entries:
            content = (entry.get("content") or {}).get("$t") or ""
            # Only novel landing posts (chapter posts carry #novel-text).
            if "novel-text" in content or "detail-item" not in content:
                continue
            alt = next(
                (
                    link["href"]
                    for link in entry.get("link") or []
                    if link.get("rel") == "alternate"
                ),
                None,
            )
            title = ((entry.get("title") or {}).get("$t") or "").strip()
            if not alt or alt in seen:
                continue
            seen.add(alt)
            img = BeautifulSoup(content, "html.parser").select_one('img[itemprop="image"]')
            cover = image_url(self, cast(Any, img))
            results.append(SearchResult(title=title, url=alt, cover=cover))
            if len(results) >= 10:
                break
        return results
