"""Razure (razure.org). WordPress "series" CPT, theme cn-/cr-. Same theme as hoxionia.com.

Catalog: the series listing filtered to Type=Novel (?format=novel), which
excludes manga adaptations and avoids duplicate REST entries. Chapter rows on the series page
(a.cn-chapter-row) with data-premium="1" are timer/coin locked: skipped and
counted. Bodies are in article .cr-full-prose of each chapter page.
"""

import logging
import re
from typing import List
from urllib.parse import quote_plus

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)


class RazureCrawler(SoupTemplate):
    base_url = ["https://razure.org/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def _listing(self, query: str = "") -> List[SearchResult]:
        """Novel-type series from the site's own Type filter. Pages end at the first empty page."""
        out: List[SearchResult] = []
        seen = set()
        extra = f"&search={quote_plus(query)}" if query else ""
        for page in range(1, 51):
            path = "series/" if page == 1 else f"series/page/{page}/"
            soup = self.scraper.get_soup(f"{self.scraper.origin}{path}?format=novel{extra}")
            cards = soup.select("article.wtr-arc-card")
            if not cards:
                break
            for card in cards:
                link = card.select_one("a.wtr-arc-card__hit[href]")
                if not link:
                    continue
                href = self.absolute_url(str(link["href"]))
                if href in seen:
                    continue
                seen.add(href)
                title = card.select_one(".wtr-arc-card__over-title")
                img = card.select_one("img")
                out.append(
                    SearchResult(
                        title=title.get_text(" ", strip=True)
                        if title
                        else str(img.get("alt", "") if img else ""),
                        url=href,
                        cover=image_url(self, img) if img else None,
                    )
                )
        return out

    def search(self, query: str) -> List[SearchResult]:
        return self._listing(query)[:50]

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(self.absolute_url(novel.url))
        h1 = soup.select_one("h1.cn-novel-title")
        if not h1:
            raise LNException(f"No novel title (h1.cn-novel-title) at {novel.url}")
        for badge in h1.select(".cn-format-badge"):
            badge.extract()
        novel.title = h1.get_text(" ", strip=True)

        raw = soup.select_one(".cn-novel-raw-title")
        if raw:
            novel.alternative_titles = [raw.get_text(" ", strip=True)]
        cover = soup.select_one(".cn-series-cover-img")
        novel.cover_url = image_url(self, cover) if cover else ""

        for item in soup.select(".cn-meta-item"):
            label = item.select_one(".cn-meta-label")
            if not label:
                continue
            key = re.sub(r"[^A-Za-z ]", "", label.get_text(" ", strip=True)).strip().lower()
            value = item.get_text(" ", strip=True)[len(label.get_text(" ", strip=True)) :].strip()
            if not value:
                continue
            if key == "author":
                novel.author = value
            elif key == "serialization":
                novel.original_publisher = value
            elif key == "status":
                novel.status = self._status(value)

        syn = soup.select_one(".cn-synopsis-content")
        if syn:
            novel.synopsis = "\n".join(
                p.get_text(" ", strip=True) for p in syn.select("p") if p.get_text(strip=True)
            ) or syn.get_text(" ", strip=True)
        novel.tags = [a.get_text(strip=True) for a in soup.select(".cn-genres-pills a")]

        locked = 0
        seen = set()
        novel.volumes = []
        novel.chapters = []
        novel.add_volume(id=1)
        for row in soup.select("a.cn-chapter-row"):
            url = str(row.get("href") or "")
            if row.get("data-premium") == "1":
                locked += 1
                continue
            if not url or url in seen:
                continue
            seen.add(url)
            # Fall back to the row itself so a row without a title node is kept.
            title = row.select_one(".cn-chapter-title") or row
            for extra in title.select(".cn-row-lock, .cn-unlock-date-pill"):
                extra.extract()
            novel.add_chapter(
                volume=1,
                url=self.absolute_url(url),
                title=" ".join(title.get_text(" ", strip=True).split()),
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)

    @staticmethod
    def _status(text: str) -> str:
        t = text.lower()
        if "complet" in t:
            return "Completed"
        if "ongoing" in t:
            return "Ongoing"
        if "hiatus" in t:
            return "Hiatus"
        return "Unknown"

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        body = soup.select_one("article .cr-full-prose")
        if not body or soup.select_one(".cr-premium-card"):
            raise LNException(f"Locked chapter: {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
