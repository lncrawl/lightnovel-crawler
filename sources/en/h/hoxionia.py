"""Hoxionia (hoxionia.com). WordPress "series" CPT, theme cn-/cr- Same theme as razure.org.

Catalog: REST /wp-json/wp/v2/series. Chapter rows on the series page
(a.cn-chapter-row) with data-premium="1" are timer/coin locked: skipped and
counted. Bodies are in article .cr-full-prose of each chapter page.
"""

from html import unescape
import logging
import re
from typing import Any, Dict, Iterable, List

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate, Volume
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)


class HoxioniaCrawler(SoupTemplate):
    base_url = ["https://hoxionia.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def _series(self, query: str = "") -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for page in range(1, 11):
            data = self.scraper.get_json(
                f"{self.scraper.origin}wp-json/wp/v2/series?per_page=100&page={page}"
                f"&_fields=slug,link,title{query}"
            )
            if not isinstance(data, list) or not data:
                break
            out += data
            if len(data) < 100:
                break
        return out

    @staticmethod
    def _result(series: Dict[str, Any]) -> SearchResult:
        return SearchResult(title=unescape(series["title"]["rendered"]).strip(), url=series["link"])

    def search(self, query: str) -> Iterable[SearchResult]:
        return [self._result(s) for s in self._series(f"&search={query}")][:50]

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

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)
        h1 = soup.select_one("h1.cn-novel-title")
        if not h1:
            raise LNException(f"No title on {novel.url}")
        for badge in h1.select(".cn-format-badge"):
            badge.extract()
        novel.title = h1.get_text(separator=" ", strip=True)

        raw = soup.select_one(".cn-novel-raw-title")
        if raw:
            novel.alternative_titles = [raw.get_text(separator=" ", strip=True)]
        cover = soup.select_one(".cn-series-cover-img")
        novel.cover_url = image_url(self, cover) if cover else ""

        for item in soup.select(".cn-meta-item"):
            label = item.select_one(".cn-meta-label")
            if not label:
                continue
            key = re.sub(r"[^A-Za-z ]", "", label.text).strip().lower()
            value = item.text[len(label.text) :].strip()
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
            novel.synopsis = "\n".join(p.text for p in syn.select("p") if p.text) or syn.text

        novel.tags = [a.text for a in soup.select(".cn-genres-pills a") if a.text]

        locked = 0
        seen = set()
        for row in soup.select("a.cn-chapter-row"):
            url = str(row.get("href") or "")
            if row.get("data-premium") == "1":
                locked += 1
                continue
            if not url or url in seen:
                continue
            seen.add(url)
            title = row.select_one(".cn-chapter-title")
            if not title:
                continue
            for extra in title.select(".cn-row-lock, .cn-unlock-date-pill"):
                extra.extract()
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    volume=1,
                    url=self.absolute_url(url),
                    title=title.get_text(separator=" ", strip=True),
                )
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, novel.url)
        novel.volumes = [Volume(id=1)]

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        body = soup.select_one("article .cr-full-prose")
        if not body or soup.select_one(".cr-premium-card"):
            raise LNException(f"Locked chapter: {chapter.url}")
        chapter.body = self.cleaner.extract_contents(body)
