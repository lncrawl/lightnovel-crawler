"""Bedbounded Potato (bedboundedpotato.com) - WordPress "bn" theme, CPTs ``series`` and ``chapter``.

- Catalog: WP REST ``series`` (about 10 novels, one page). Genres and tags come from the
  record's ``class_list`` (``genre-*``, ``series_tag-*``); title and link from the record.
- Novel page ``/series/<slug>/``: author (``.bn-series-author``), synopsis (paragraphs after
  the "Synopsis" label), publication status (``.bn-series-status-card--publication``),
  genres/tags, cover (og:image). The chapter list is in the page: ``li.bn-chapter-list__item``
  with a title link, and ``data-chapter-volume`` for volumes.
- Chapters: ``/<series-slug>/<n>/``. Body: ``.bn-chapter-line__body`` lines.
- Locked rows (a lock/premium class on the row) are skipped and counted. None were found on
  the 211 chapters sampled across all series.
"""

import logging
import re
from typing import Any, Dict, List
from urllib.parse import unquote

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_LOCK_RE = re.compile(
    r"(^|[-_ ])(lock|locked|padlock|premium|paid|pmpro-(?!has-access))", re.IGNORECASE
)
_STATUS = {
    "ongoing": NovelStatus.ongoing.value,
    "completed": NovelStatus.completed.value,
    "hiatus": NovelStatus.hiatus.value,
}


class BedboundedPotatoCrawler(CrawlerTemplate):
    base_url = ["https://bedboundedpotato.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    @property
    def _home(self) -> str:
        return self.scraper.origin.rstrip("/") + "/"

    @property
    def api(self) -> str:
        return f"{self._home}wp-json/wp/v2/"

    # -- catalog ------------------------------------------------------- #

    def _series(self) -> List[Dict[str, Any]]:
        data = self.scraper.get_json(
            f"{self.api}series?per_page=100&_fields=id,slug,link,title,class_list"
        )
        return data if isinstance(data, list) else []

    @staticmethod
    def _title(rec: Dict[str, Any]) -> str:
        from html import unescape

        return unescape(rec.get("title", {}).get("rendered", "")).strip()

    @staticmethod
    def _result(rec: Dict[str, Any]) -> SearchResult:
        classes = rec.get("class_list", [])
        genres = [
            c[len("genre-") :].replace("-", " ").title() for c in classes if c.startswith("genre-")
        ]
        return SearchResult(
            title=BedboundedPotatoCrawler._title(rec),
            url=rec["link"],
            info=", ".join(genres) or "",
        )

    def search(self, query: str) -> List[SearchResult]:
        q = query.lower()
        return [self._result(s) for s in self._series() if q in self._title(s).lower()][:50]

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        soup = self.scraper.get_soup(novel.url)

        title = soup.select_one("h1.bn-series-title")
        if not title:
            raise LNException(f"No series title on {novel.url}")
        novel.title = title.get_text(" ", strip=True)

        author = soup.select_one(".bn-series-author")
        if author:
            novel.author = re.sub(
                r"^by\s+", "", author.get_text(" ", strip=True), flags=re.IGNORECASE
            )

        cover = soup.select_one('meta[property="og:image"]')
        if cover and cover.get("content"):
            novel.cover_url = self.absolute_url(str(cover["content"] or ""), page_url=novel.url)

        novel.synopsis = self._section_text(soup, "Synopsis")
        novel.tags = self._section_list(soup, "Genre", ".bn-series-genres")
        novel.tags += [
            t.get_text(" ", strip=True)
            for t in soup.select(".bn-series-tag")
            if t.get_text(strip=True)
        ]

        status = soup.select_one(".bn-series-status-card--publication")
        status_text = status.get_text(" ", strip=True).lower() if status else ""
        novel.status = next(
            (v for k, v in _STATUS.items() if k in status_text),
            NovelStatus.unknown.value,
        )

        self._read_chapters(soup, novel)
        if not novel.chapters:
            raise LNException("No free chapters are available for this novel")

    @staticmethod
    def _section_label(soup: PageSoup, name: str) -> PageSoup:
        for span in soup.select(".bn-series-section-label"):
            if span.get_text(strip=True).lower() == name.lower():
                return span.parent
        return PageSoup()

    def _section_text(self, soup: PageSoup, name: str) -> str:
        box = self._section_label(soup, name)
        if not box:
            return ""
        return "\n".join(
            p.get_text(" ", strip=True) for p in box.select("p") if p.get_text(strip=True)
        )

    def _section_list(self, soup: PageSoup, name: str, selector: str) -> List[str]:
        box = self._section_label(soup, name)
        el = box.select_one(selector) if box else None
        if not el:
            return []
        return [x.strip() for x in el.get_text(" / ", strip=True).split("/") if x.strip()]

    def _read_chapters(self, soup: PageSoup, novel: Novel) -> None:
        volumes: Dict[Any, int] = {}
        locked = 0
        for row in soup.select("li.bn-chapter-list__item"):
            a = row.select_one("a.bn-chapter-list__title[href]")
            if not a:
                continue
            if _LOCK_RE.search(row.get("class") or ""):
                locked += 1
                continue
            vol_key = row.get("data-chapter-volume", "0")
            if vol_key not in volumes:
                volumes[vol_key] = len(volumes) + 1
            novel.add_chapter(
                id=len(novel.chapters) + 1,
                url=self.absolute_url(str(a["href"]), page_url=novel.url),
                title=a.get_text(" ", strip=True),
                volume=volumes[vol_key],
            )
        for i in volumes.values():
            novel.add_volume(id=i)
        if not novel.volumes:
            novel.add_volume(id=1)
        if locked:
            logger.info("Skipped %d locked chapters", locked)

    # -- body ---------------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(chapter.url)
        lines = soup.select("article.bn-chapter-page .bn-chapter-line__body")
        paras = [str(line) for line in lines if line.get_text(strip=True)]
        if not paras:
            raise LNException(f"No chapter body at {unquote(chapter.url)}")
        chapter.body = "\n".join(paras)
