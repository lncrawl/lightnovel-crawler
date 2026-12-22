from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional

from bs4 import BeautifulSoup

from lncrawl.core import Chapter, CrawlerTemplate, Novel, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_SITE = "https://www.whimsical-stargazers.net"
_EDITIONS = {"Web Novel", "Light Novel", "Raw", "Official translation"}
_STATUS = {
    "ongoing": "Ongoing",
    "completed": "Completed",
    "hiatus": "Hiatus",
}

_RSC_PUSH = re.compile(r'self\.__next_f\.push\(\[\d+,"((?:\\.|[^"\\])*)"\]\)')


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


def _rsc_payload(html: str) -> str:
    parts: list[str] = []
    for raw in _RSC_PUSH.findall(html):
        try:
            parts.append(json.loads(f'"{raw}"'))
        except ValueError:
            continue
    return "".join(parts)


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


def _slug(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[-1]


class WhimsicalStargazersCrawler(CrawlerTemplate):
    base_url = ["https://www.whimsical-stargazers.net/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def initialize(self) -> None:
        self._novels_cache: Optional[list[dict[str, Any]]] = None

    # ---- catalog -----------------------------------------------------

    def _novels(self) -> list[dict[str, Any]]:
        if self._novels_cache is None:
            page = self.scraper.get(f"{_SITE}/novels").text
            novels = _rsc_value(_rsc_payload(page), '"novels":[')
            if not isinstance(novels, list):
                raise LNException("Catalog payload not found on /novels")
            self._novels_cache = [n for n in novels if isinstance(n, dict) and n.get("slug")]
        return self._novels_cache

    def _novel_url(self, slug: str) -> str:
        return f"{_SITE}/novels/{slug}"

    def _cover(self, novel: dict[str, Any]) -> Optional[str]:
        path = novel.get("coverImage")
        return self.absolute_url(path, _SITE + "/") if path else None

    def _search_result(self, novel: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=(novel.get("title") or "").strip(),
            url=self._novel_url(novel["slug"]),
            info=str(novel.get("status") or ""),
            cover=self._cover(novel),
        )

    def search(self, query: str) -> list[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        hits = [
            n
            for n in self._novels()
            if q in (n.get("title") or "").lower() or q in (n.get("author") or "").lower()
        ]
        return [self._search_result(n) for n in hits[:50]]

    # ---- novel page --------------------------------------------------

    def read_novel(self, novel: Novel) -> None:
        slug = _slug(novel.url)
        matches = [n for n in self._novels() if n.get("slug") == slug]
        if not matches:
            raise LNException(f"Novel not in catalog: {slug}")
        data = matches[0]

        novel.title = (data.get("title") or "").strip()
        novel.language = self.language
        novel.author = (data.get("author") or "").strip()
        novel.cover_url = self._cover(data) or ""
        novel.synopsis = "\n".join(
            line.strip() for line in (data.get("description") or "").splitlines() if line.strip()
        )
        novel.status = _STATUS.get((data.get("status") or "").lower(), "Unknown")

        raw_genre = data.get("genre") or []
        if isinstance(raw_genre, str):
            raw_genre = [raw_genre]
        genres = [g.strip() for g in raw_genre if isinstance(g, str) and g.strip()]
        editions = [g for g in genres if g in _EDITIONS]
        if editions:
            novel.edition = editions[0]
        tags = [g for g in genres if g not in _EDITIONS] + list(data.get("tags") or [])
        novel.tags = list(dict.fromkeys(t.strip() for t in tags if t and t.strip()))

        translator = (data.get("translator") or "").strip()
        if translator:
            novel.translators = [translator]

        chapters_raw = _rsc_value(
            _rsc_payload(self.scraper.get(self._novel_url(slug)).text), '"chapters":['
        )
        if not isinstance(chapters_raw, list):
            raise LNException(f"Chapter payload not found: {slug}")

        locked = [c for c in chapters_raw if c.get("earlyAccess")]
        open_chapters = [c for c in chapters_raw if not c.get("earlyAccess")]
        if locked:
            logger.info(
                "%s: skipped %d early-access chapters of %d",
                slug,
                len(locked),
                len(chapters_raw),
            )

        names = {int(k): v for k, v in (data.get("volumes") or {}).items() if str(k).isdigit()}
        used: list[int] = []
        for c in open_chapters:
            vol = c.get("volume")
            if vol is not None and vol not in used:
                used.append(vol)
        for vol in sorted(used):
            title = (names.get(vol) or f"Volume {vol}").strip()
            novel.volumes.append(Volume(id=vol, title=title))

        for c in open_chapters:
            vol = c.get("volume")
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    url=f"{self._novel_url(slug)}/{c['slug']}",
                    title=(c.get("title") or "").strip(),
                    volume=vol,
                )
            )
        logger.info("%s: %d chapters in %d volumes", slug, len(novel.chapters), len(novel.volumes))

    # ---- chapter body ------------------------------------------------

    def download_chapter(self, chapter: Chapter) -> None:
        soup = BeautifulSoup(self.scraper.get(chapter.url).content, "lxml")
        article = soup.find("article")
        if article is None:
            raise LNException(f"No article on chapter page: {chapter.url}")
        body = self.cleaner.extract_contents(article)
        if not body.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")
        chapter.body = body
