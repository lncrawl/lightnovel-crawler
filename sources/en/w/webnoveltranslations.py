# -*- coding: utf-8 -*-
"""wntl.net (WNTL | Web Novel Translations) — English translations of Korean novels.

The queue domain ``webnoveltranslations.com`` redirects to the canonical host
``wntl.net`` (its ``og:url``), a Vite single-page app. Everything readable comes
from its public JSON/text API: the catalog at ``/api/novels``, the chapter list
at ``/api/chapters/<id>`` and chapter bodies as plain text at
``/api/chapter-content/<id>/<n>.md``.

The site sells coin/premium early-access chapters, but no probed chapter list
carried a premium row (erk 575/575 published, tged 408/408, icors 375/375, plus
traigs and ml also all published). Premium rows are nevertheless skipped at
listing level and counted, and a body that is only the site's
``premium-access-note`` block raises ``LNException`` instead of being stored.
"""

import html
import logging
import re
from typing import Any, Iterable
from urllib.parse import unquote, urlparse

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    SearchResult,
    parse_status,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_PREMIUM_NOTE_RE = re.compile(
    r"<!-- premium-access-note:start -->.*?<!-- premium-access-note:end -->\s*",
    re.DOTALL,
)
_PARAGRAPHS_RE = re.compile(r"\n\s*\n")


def _as_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [part.strip() for part in str(value or "").split(",") if part.strip()]


def _author(value: Any) -> str:
    # The API repeats some Korean names with a non-breaking space
    # ("소울풍 소울풍"); collapse consecutive duplicate tokens.
    parts: list[str] = []
    for part in str(value or "").replace("\xa0", " ").split(","):
        tokens: list[str] = []
        for token in part.split():
            if not tokens or tokens[-1] != token:
                tokens.append(token)
        cleaned = " ".join(tokens)
        if cleaned and cleaned not in parts:
            parts.append(cleaned)
    return ", ".join(parts)


def _status_of(rec: dict[str, Any]) -> str:
    for word in _as_list(rec.get("status")):
        status = parse_status(word)
        if status is not None:
            return status
    return NovelStatus.unknown.value


class WebNovelTranslationsCrawler(CrawlerTemplate):
    base_url = [
        "https://wntl.net/",
        "https://webnoveltranslations.com/",
    ]
    language = "en"
    can_search = True
    request_rate_limit = 1

    # -- catalog ------------------------------------------------------- #

    def _catalog(self) -> list[dict[str, Any]]:
        data = self.scraper.get_json(f"{self.base_url[0]}api/novels")
        novels = data.get("novels") if isinstance(data, dict) else None
        if not isinstance(novels, list):
            raise LNException("WNTL catalog has no novels list")
        return [rec for rec in novels if isinstance(rec, dict) and rec.get("id")]

    def _to_result(self, rec: dict[str, Any]) -> SearchResult:
        count = rec.get("chapterCount")
        info = f"{count} chapters" if isinstance(count, int) and count else ""
        cover = rec.get("cover")
        return SearchResult(
            title=str(rec.get("title") or "").strip(),
            url=self.absolute_url(f"series/{rec['id']}", page_url=self.base_url[0]),
            info=info,
            cover=self.absolute_url(str(cover), page_url=self.base_url[0]) if cover else None,
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        terms = [term for term in query.lower().split() if term]
        if not terms:
            return []
        results: list[SearchResult] = []
        for rec in self._catalog():
            haystack = " ".join(
                [
                    str(rec.get("title") or ""),
                    _author(rec.get("author")),
                    *_as_list(rec.get("alternate-title")),
                ]
            ).lower()
            if all(term in haystack for term in terms):
                results.append(self._to_result(rec))
            if len(results) >= 50:
                break
        return results

    # -- novel --------------------------------------------------------- #

    def read_novel(self, novel: Novel) -> None:
        slug = unquote(urlparse(novel.url).path.rstrip("/").split("/")[-1])
        rec = next((r for r in self._catalog() if str(r.get("id")) == slug), None)
        if rec is None:
            raise LNException(f"No WNTL novel found for id '{slug}'")

        novel.title = str(rec.get("title") or "").strip()
        novel.author = _author(rec.get("author"))
        cover = rec.get("cover")
        novel.cover_url = self.absolute_url(str(cover), page_url=novel.url) if cover else ""
        novel.alternative_titles = _as_list(rec.get("alternate-title"))
        novel.genres = _as_list(rec.get("genre"))
        novel.status = _status_of(rec)

        description = rec.get("description")
        if isinstance(description, list):
            text = "\n\n".join(str(p).strip() for p in description if str(p).strip())
        else:
            text = str(description or "").strip()
        if text:
            novel.synopsis = "".join(
                f"<p>{html.escape(part.strip().replace(chr(10), ' '))}</p>"
                for part in re.split(r"\n\s*\n", text)
                if part.strip()
            )

        data = self.scraper.get_json(f"{self.base_url[0]}api/chapters/{slug}")
        rows = data.get("chapters") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise LNException(f"No WNTL chapter list for id '{slug}'")

        locked = 0
        numbered: list[tuple[int, dict[str, Any]]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            if str(row.get("status") or "").strip().lower() != "published":
                locked += 1
                continue
            try:
                number = int(str(row.get("number")))
            except (TypeError, ValueError):
                continue
            numbered.append((number, row))
        if locked:
            logger.info("Skipped %d premium/locked chapters of %s", locked, slug)
        numbered.sort(key=lambda item: item[0])

        seen: set[str] = set()
        for number, row in numbered:
            chapter_id = str(row.get("id") or number)
            url = self.absolute_url(f"read/{slug}/{chapter_id}", page_url=self.base_url[0])
            if url in seen:
                continue
            seen.add(url)
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=str(row.get("title") or "").strip(),
                    url=url,
                )
            )

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        parts = [p for p in urlparse(chapter.url).path.split("/") if p]
        if len(parts) < 2:
            raise LNException(f"Locked chapter (no novel/chapter id): {chapter.url}")
        slug, chapter_id = unquote(parts[-2]), unquote(parts[-1])
        response = self.scraper.get(
            f"{self.base_url[0]}api/chapter-content/{slug}/{chapter_id}.md",
            headers={"Accept": "text/plain, text/markdown, */*"},
        )
        text = _PREMIUM_NOTE_RE.sub("", response.text or "")
        if not text.strip() or len(text.strip()) < 50:
            raise LNException(f"Locked chapter: {chapter.url}")
        chapter.body = "".join(
            f"<p>{html.escape(part.strip().replace(chr(10), ' '))}</p>"
            for part in _PARAGRAPHS_RE.split(text)
            if part.strip()
        )
