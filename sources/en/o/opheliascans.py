"""Ophelia Scans (opheliascans.com): Next.js App Router (RSC), English translations.

- Catalog: /novels, one page with every novel as an RSC card object (id, title,
  cover, status, slug, genres). Search filters this catalog by title.
- Novel page: /novel/<slug>. Its RSC payload carries a schema.org ``ComicSeries``
  block (name, alternateName, description, image, author) and the chapter array
  ``chapters`` (number, title, isLocked, coinAmount). Chapters are numbered 1..N.
- Chapter page: /novel/<slug>/<number>. Body is ``article.novel-reader-article``
  with ``p.novel-paragraph`` paragraphs.
- Paywall: coin-locked chapters (``isLocked``) are skipped and counted in the log.
  Their page renders "Loading chapter…" and no article.
"""

import json
import logging
import re
from typing import Any, Dict, List, Optional

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_SITE = "https://opheliascans.com"
_STATUS = {
    "ongoing": "Ongoing",
    "completed": "Completed",
    "complete": "Completed",
    "hiatus": "Hiatus",
}
_CARD = re.compile(r'\{"id":"([a-z0-9\-]+)","title":"')
_LD_SERIES = '{"@type":"ComicSeries"'
_STATUS_VALUE = re.compile(r'"status":"([A-Za-z ]+)"')

_RSC_PUSH = re.compile(r'self\.__next_f\.push\(\[\d+,"((?:\\.|[^"\\])*)"\]\)')


def _rsc_payload(html: str) -> str:
    parts: List[str] = []
    for raw in _RSC_PUSH.findall(html):
        try:
            parts.append(json.loads(f'"{raw}"'))
        except ValueError:
            continue
    return "".join(parts)


def _balanced_end(text: str, start: int) -> int:
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0:
                return index + 1
    return -1


def _rsc_value(payload: str, marker: str) -> Any:
    index = payload.find(marker)
    if index < 0:
        return None
    start = index + len(marker) - 1
    end = _balanced_end(payload, start)
    if end < 0:
        return None
    try:
        return json.loads(payload[start:end])
    except ValueError:
        return None


def _cover(path: Optional[str]) -> Optional[str]:
    if not path:
        return None
    return path if path.startswith("http") else f"{_SITE}{path}"


def _cards(payload: str) -> List[Dict[str, Any]]:
    decoder = json.JSONDecoder()
    out: List[Dict[str, Any]] = []
    seen = set()
    for m in _CARD.finditer(payload):
        try:
            obj, _ = decoder.raw_decode(payload, m.start())
        except ValueError:
            continue
        slug = obj.get("slug")
        if not isinstance(obj, dict) or not slug or slug in seen:
            continue
        if str(obj.get("type", "novel")).lower() != "novel":
            continue
        seen.add(slug)
        out.append(obj)
    return out


class OpheliaScansCrawler(CrawlerTemplate):
    base_url = ["https://opheliascans.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    # ---- catalog -----------------------------------------------------

    def _catalog(self) -> List[Dict[str, Any]]:
        payload = _rsc_payload(self.scraper.get(f"{_SITE}/novels").text)
        cards = _cards(payload)
        if not cards:
            raise LNException("Novel cards not found on /novels")
        return cards

    def _result(self, card: Dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=(card.get("title") or "").strip(),
            url=f"{_SITE}/novel/{card['slug']}",
            info=card.get("status") or "",
            cover=_cover(card.get("cover")),
        )

    def search(self, query: str) -> List[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        hits = [c for c in self._catalog() if q in (c.get("title") or "").lower()]
        return [self._result(c) for c in hits[:50]]

    # ---- novel page --------------------------------------------------

    def read_novel(self, novel: Novel) -> None:
        novel.volumes = []
        novel.chapters = []
        slug = novel.url.rstrip("/").rsplit("/", 1)[-1]
        payload = _rsc_payload(self.scraper.get(f"{_SITE}/novel/{slug}").text)

        series = self._series_ld(payload)
        novel.title = (series.get("name") or "").strip()
        if not novel.title:
            raise LNException(f"Novel metadata not found: {slug}")
        alt = (series.get("alternateName") or "").strip()
        if alt:
            novel.alternative_titles = [alt]
        novel.synopsis = (series.get("description") or "").strip()
        novel.cover_url = _cover(series.get("image")) or ""
        author = series.get("author")
        if isinstance(author, dict) and author.get("name"):
            novel.author = author["name"].strip()

        status = _STATUS_VALUE.search(payload)
        novel.status = (
            _STATUS.get(status.group(1).strip().lower(), "Unknown") if status else "Unknown"
        )
        genres = _rsc_value(payload, '"genres":[')
        if isinstance(genres, list):
            novel.tags = [g.strip() for g in genres if isinstance(g, str) and g.strip()]

        rows = _rsc_value(payload, '"chapters":[')
        if not isinstance(rows, list) or not rows:
            raise LNException(f"Chapter list not found: {slug}")
        locked = [r for r in rows if r.get("isLocked")]
        if locked:
            logger.info(
                "%s: skipped %d coin-locked chapters of %d",
                slug,
                len(locked),
                len(rows),
            )
        for row in sorted(rows, key=lambda r: r.get("number") or 0):
            if row.get("isLocked") or not row.get("number"):
                continue
            num = int(row["number"])
            novel.add_chapter(
                url=f"{_SITE}/novel/{slug}/{num}",
                title=(row.get("title") or f"Chapter {num}").strip(),
            )

    def _series_ld(self, payload: str) -> Dict[str, Any]:
        index = payload.find(_LD_SERIES)
        if index < 0:
            return {}
        try:
            obj, _ = json.JSONDecoder().raw_decode(payload, index)
        except ValueError:
            return {}
        return obj if isinstance(obj, dict) else {}

    # ---- chapter body ------------------------------------------------

    def download_chapter(self, chapter: Chapter) -> None:
        soup = self.scraper.get_soup(self.absolute_url(chapter.url))
        article = soup.select_one("article.novel-reader-article")
        if not article:
            raise LNException(f"No chapter body (locked or moved): {chapter.url}")
        body = self.cleaner.extract_contents(article)
        if not body.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")
        chapter.body = body
