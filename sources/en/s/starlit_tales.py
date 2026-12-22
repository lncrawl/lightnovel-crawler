"""Starlit Tales (starlit-tales.com): SPA on a JSON API (api.starlit-tales.com).

- Catalog: /api/novels?page=N&pageSize=200 (``totalPages``). Search filters it locally.
- Novel: /api/novels/<slug>; ``chapters`` lists every chapter with ``isFree``, ``freeAt``,
  ``heartsCost``. Only ``isFree`` chapters are read: hearts-locked chapters and early
  access (``isFree`` false, ``freeAt`` set) are skipped and counted.
- Body: /api/chapters/<slug>/<chapterNumber> returns ``content`` (HTML). Chapter numbers
  may be fractional (36.1), so the number is used as is.
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any, Iterable

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult, Volume
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_API = "https://api.starlit-tales.com/api"
_SITE = "https://starlit-tales.com"
_PAGE_SIZE = 200
_MAX_PAGES = 20
_STATUS = {
    "ongoing": NovelStatus.ongoing,
    "completed": NovelStatus.completed,
    "hiatus": NovelStatus.hiatus,
}


def _num(value: Any) -> str:
    value = float(value)
    return str(int(value)) if value.is_integer() else str(value)


class StarlitTalesCrawler(CrawlerTemplate):
    can_search = True
    base_url = [
        "https://starlit-tales.com/",
        "https://www.starlit-tales.com/",
    ]
    language = "en"

    # ---- catalog -----------------------------------------------------

    def _catalog(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            data = self.scraper.get_json(f"{_API}/novels?page={page}&pageSize={_PAGE_SIZE}")
            batch = data.get("items") or []
            items += [i for i in batch if not i.get("isDraft")]
            if not data.get("hasNext") or not batch:
                break
        return items

    def _result(self, n: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=(n.get("title") or "").strip(),
            url=f"{_SITE}/novel/{n['slug']}",
            info=f"{n.get('chapterCount', 0)} chapters, {n.get('status') or 'unknown'}",
            cover=f"{_API[:-4]}{n['coverImage']}" if n.get("coverImage") else None,
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        q = query.strip().lower()
        if not q:
            return []
        hits = [
            n
            for n in self._catalog()
            if q in (n.get("title") or "").lower() or q in (n.get("rawTitle") or "").lower()
        ]
        return [self._result(n) for n in hits[:50]]

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        self._novel_url = novel.url
        slug = self._novel_url.rstrip("/").rsplit("/", 1)[-1]
        d = self.scraper.get_json(f"{_API}/novels/{slug}")
        if not d or not d.get("id"):
            raise LNException(f"Novel not found: {slug}")

        self._novel.title = (d.get("title") or "").strip()
        self._novel.author = (d.get("author") or "").strip()
        self._novel.translators = [
            n for n in ((t.get("username") or "").strip() for t in d.get("translators") or []) if n
        ]
        self._novel.cover_url = f"{_API[:-4]}{d['coverImage']}" if d.get("coverImage") else ""
        self._novel.synopsis = "\n".join(
            t
            for t in (
                re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", p))).strip()
                for p in re.findall(r"<p>(.*?)</p>", d.get("synopsis") or "", re.DOTALL)
            )
            if t
        )
        self._novel.alternative_titles = [d["rawTitle"].strip()] if d.get("rawTitle") else []
        self._novel.status = _STATUS.get((d.get("status") or "").lower(), NovelStatus.unknown)
        self._novel.tags = [
            t.strip() for t in (d.get("genres") or []) + (d.get("tags") or []) if t and t.strip()
        ]
        self._novel.is_adult = bool(d.get("isAdult"))
        self._novel.volumes = [Volume(id=1)]

        rows = sorted(d.get("chapters") or [], key=lambda c: float(c["chapterNumber"]))
        locked = 0
        for c in rows:
            if not c.get("isFree"):
                locked += 1
                continue
            num = _num(c["chapterNumber"])
            self._novel.chapters.append(
                Chapter(
                    id=len(self._novel.chapters) + 1,
                    url=f"{_SITE}/novel/{slug}/chapter/{num}",
                    title=(c.get("title") or "").strip(),
                    volume=1,
                    extra={"api": f"{_API}/chapters/{slug}/{num}"},
                )
            )
        logger.info(
            "%s: %d free chapters, skipped %d locked", slug, len(self._novel.chapters), locked
        )

    # ---- body --------------------------------------------------------

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        data = self.scraper.get_json((chapter.extra or {})["api"])
        content = data.get("content") or ""
        if not content:
            raise LNException(f"Empty chapter body: {chapter.url}")
        soup = self.scraper.make_soup(content)
        body = soup.body or soup
        return self.cleaner.extract_contents(body)
