"""phoenixwalktranslations.com (Phoenix Walk) — English translations, WordPress.

Plain WordPress (ColorMag theme + Elementor), no novel engine template fits:
novel pages (``/<slug>/`` or ``/novels/<slug>/``) carry the cover, a
"SYNOPSIS" text block and a Table of Contents grid (``.eael-grid-post-link``)
of chapter posts; chapter bodies are the Elementor text widget with the most
paragraphs in the post. The novel pages show no author, status or
genre/tag fields, so none are invented.

The site's own search (``?s=``) returns chapter posts, not novels, so it is
unusable for search: search runs over the ``/novels/`` gallery catalog
(35 novels on one page).
"""

import logging
import re
from typing import Any, Dict, List, Optional

from scraper import PageSoup

from lncrawl.core import Chapter, Novel, SearchResult, SoupTemplate
from lncrawl.exceptions import LNException
from lncrawl.utils.source_tools import image_url

logger = logging.getLogger(__name__)

_WHITESPACE = re.compile(r"\s+")


def _text(tag: Any) -> str:
    return _WHITESPACE.sub(" ", tag.get_text(" ", strip=True)).strip()


class PhoenixWalkTranslationsCrawler(SoupTemplate):
    base_url = ["https://phoenixwalktranslations.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    _catalog_cache: Optional[List[Dict[str, Any]]] = None

    def initialize(self) -> None:
        self._catalog_cache = None

    # -- catalog (search) ------------------------------------------------ #

    def _build_catalog(self) -> List[Dict[str, Any]]:
        soup = self.scraper.get_soup(f"{self.scraper.origin}novels/")
        rows: List[Dict[str, Any]] = []
        seen = set()
        for title in soup.select("h2.fg-item-title"):
            link = title.closest("a")
            if not link or not link.get("href"):
                continue
            url = self.absolute_url(link["href"])
            name = _text(title)
            if not name or (url, name) in seen:
                continue
            seen.add((url, name))
            wrap = title.closest("[data-search-categories]")
            img = wrap.find("img") if wrap else None
            rows.append(
                {
                    "title": name,
                    "url": url,
                    "cover": image_url(self, img) if img else None,
                }
            )
        if not rows:
            raise LNException("No novels found in the /novels/ gallery")
        return rows

    def _rows(self, build: bool = False) -> List[Dict[str, Any]]:
        if build or self._catalog_cache is None:
            self._catalog_cache = self._build_catalog()
        return self._catalog_cache

    def _result(self, row: Dict[str, Any]) -> SearchResult:
        return SearchResult(title=row["title"], url=row["url"], cover=row.get("cover") or None)

    def search(self, query: str) -> List[SearchResult]:
        words = query.lower().split()
        return [
            self._result(r) for r in self._rows() if all(w in r["title"].lower() for w in words)
        ][:50]

    # -- novel ---------------------------------------------------------- #

    def _synopsis(self, soup: PageSoup) -> str:
        # The blurb is the paragraphs after the "SYNOPSIS" label inside one
        # Elementor text widget (which also holds the cover figure).
        if soup.tag is None:
            return ""
        label = None
        for node in soup.tag.find_all(string=lambda s: s is not None and s.strip() == "SYNOPSIS"):
            label = node.parent
            break
        if label is None:
            return ""
        widget = label.find_parent(class_="elementor-widget-container")
        if widget is None:
            return ""
        paragraphs: List[str] = []
        started = False
        for p in widget.find_all("p"):
            text = _text(p)
            if not started:
                started = text == "SYNOPSIS"
                continue
            if text:
                paragraphs.append(text)
        return "\n\n".join(paragraphs)

    def read_novel(self, novel: Novel) -> None:
        novel.volumes = []
        novel.chapters = []
        soup = self.scraper.get_soup(self.absolute_url(novel.url))
        title = soup.select_one("h1.cm-entry-title")
        if not title:
            raise LNException(f"No novel title at {novel.url}")
        novel.title = _text(title)

        figure = soup.select_one("figure img")
        if figure:
            novel.cover_url = image_url(self, figure)

        novel.synopsis = self._synopsis(soup)

        seen = set()
        for link in soup.select("a.eael-grid-post-link"):
            url = self.absolute_url(link["href"]) if link.get("href") else ""
            if not url or url in seen:
                continue
            seen.add(url)
            novel.add_chapter(title=_text(link), url=url)
        if not novel.chapters:
            raise LNException(f"No chapters found for {novel.url}")

    # -- chapter body ---------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        # The story is the Elementor text widget holding the most paragraphs
        # (the surrounding post chrome carries the title/date/prev links).
        candidates = [
            widget
            for widget in soup.select(".elementor-widget-container")
            if len(widget.find_all("p")) >= 5
        ]
        if not candidates:
            raise LNException(f"No chapter body at {chapter.url}")
        body = max(candidates, key=lambda w: len(w.find_all("p")))
        chapter.body = self.cleaner.extract_contents(body)
