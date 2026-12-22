"""Transcendental Translations (transcendentaltls.com) — human English translations.

The site is a Next.js app whose pages are shells: every read goes through
its same-origin JSON API, which the page bundles call directly:

* ``GET /api/general/latestUpdates``        the whole catalog (``novels``,
  newest update first); the site's list page filters and searches it
  client-side, and so do we
* ``GET /api/general/novelDetails?novelTag=<TAG>``  novel metadata plus its
  chapter rows, newest first
* ``GET /api/general/chapter?novelTag=<TAG>&chapterNumber=<N>``
  one chapter: ``chapter.content.html`` carries the body markup

Novel URLs are ``/novelDetails?novelTag=<TAG>`` and chapter URLs
``/novelDetails/chapter?novelTag=<TAG>&chapterNumber=<N>``.

Locked and scheduled chapters (``isLocked``, or a ``SCHEDULED`` status
whose date is still ahead — on novels with schedule lock only the newest
chapters are locked; the sampled novel has none) are skipped and counted,
and a locked chapter body raises ``LNException``. Chapter titles are
often empty on this site; they stay empty.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import re
from typing import Any, Iterable
from urllib.parse import parse_qs, quote, urlparse

from lncrawl.core import Chapter, CrawlerTemplate, Novel, NovelStatus, SearchResult, parse_status
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _flag(value: Any) -> bool:
    """A JSON boolean, or the ``"True"``/``"False"`` strings some endpoints use."""
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() == "true"


def _names(value: Any) -> list[str]:
    """Genre rows as names: ``{"name": ...}`` objects or plain strings."""
    names: list[str] = []
    for item in value or []:
        name = item.get("name") if isinstance(item, dict) else item
        name = str(name or "").strip()
        if name and name not in names:
            names.append(name)
    return names


def _scheduled(text: Any) -> bool:
    """True when an ISO date is set and still in the future."""
    try:
        when = datetime.fromisoformat(str(text))
    except ValueError:
        return False
    if when.tzinfo is None:
        return False
    return when > datetime.now(timezone.utc)


def _locked(row: dict[str, Any]) -> bool:
    if _flag(row.get("isLocked")):
        return True
    status = row.get("status")
    return (
        isinstance(status, dict)
        and status.get("type") == "SCHEDULED"
        and _scheduled(status.get("date"))
    )


class TranscendentalTLCrawler(CrawlerTemplate):
    can_search = True
    base_url = ["https://transcendentaltls.com/"]
    language = "en"

    # -- catalog ------------------------------------------------------- #

    def _catalog(self) -> list[dict[str, Any]]:
        data = self.scraper.get_json(f"{self.base_url[0]}api/general/latestUpdates")
        novels = data.get("novels") if isinstance(data, dict) else None
        if not isinstance(novels, list) or not novels:
            raise LNException("Catalog payload not found on Transcendental TLS")
        return [n for n in novels if isinstance(n, dict) and n.get("novelTag")]

    def _result(self, novel: dict[str, Any]) -> SearchResult:
        return SearchResult(
            title=str(novel.get("name") or "").strip(),
            url=(f"{self.base_url[0]}novelDetails?novelTag={quote(str(novel['novelTag']))}"),
            info=str(novel.get("status") or "").title(),
            cover=novel.get("coverImage") or None,
        )

    def search(self, query: str) -> Iterable[SearchResult]:
        # The site has no search endpoint; its list page filters the catalog
        # client-side, and we do the same.
        q = query.strip().lower()
        if not q:
            return []
        return [self._result(n) for n in self._catalog() if q in str(n.get("name") or "").lower()][
            :50
        ]

    def _novel_tag(self, url: str) -> str:
        tag = parse_qs(urlparse(url).query).get("novelTag", [""])[0].strip()
        if not tag:
            raise LNException(f"No novelTag in URL: {url}")
        return tag

    def read_novel(self, novel: Novel) -> None:
        self._novel = novel
        self._novel_url = novel.url
        tag = self._novel_tag(self._novel_url)
        data = self.scraper.get_json(
            f"{self.base_url[0]}api/general/novelDetails?novelTag={quote(tag)}"
        )
        record = data.get("novel") if isinstance(data, dict) else None
        if not isinstance(record, dict):
            raise LNException(f"No novel data for tag {tag}")

        self._novel.title = str(record.get("name") or "").strip()
        self._novel.author = str(record.get("author") or "").strip()
        self._novel.cover_url = str(record.get("coverImage") or "")
        self._novel.synopsis = str(novel.get("description") or "").strip()
        original = str(record.get("originalName") or "").strip()
        if original and original != self._novel.title:
            self._novel.alternative_titles = [original]
        self._novel.status = (
            parse_status(str(record.get("status") or "").lower()) or NovelStatus.unknown
        )
        # The site keeps genres and sub-genres apart; subGenres are its tags.
        self._novel.genres = _names(record.get("genres"))
        self._novel.tags = _names(record.get("subGenres"))
        self._novel.tags = list(dict.fromkeys([*self._novel.genres, *self._novel.tags]))
        if _flag(record.get("is18Plus")):
            self._novel.is_adult = True
        # ``translatedBy`` is often a contact e-mail; the display name the
        # site itself shows is ``translatorName``.
        translator = str(record.get("translatorName") or "").strip()
        if not translator:
            candidate = str(record.get("translatedBy") or "").strip()
            translator = candidate if candidate and not _EMAIL_RE.match(candidate) else ""
        if translator:
            self._novel.translators = [translator]
        proofreader = str(record.get("proofreadBy") or "").strip()
        if proofreader:
            self._novel.editors = [proofreader]

        rows = [
            r
            for r in (data.get("chapters") or [])
            if isinstance(r, dict) and r.get("chapterNumber") is not None
        ]
        rows.sort(key=lambda r: int(r["chapterNumber"]))
        locked = 0
        for row in rows:
            if _locked(row):
                locked += 1
                continue
            number = int(row["chapterNumber"])
            self._novel.chapters.append(
                Chapter(
                    id=len(self._novel.chapters) + 1,
                    title=str(row.get("title") or "").strip(),
                    url=(
                        f"{self.base_url[0]}novelDetails/chapter"
                        f"?novelTag={quote(tag)}&chapterNumber={number}"
                    ),
                )
            )
        if locked:
            logger.info("Skipped %d locked chapter(s) of %s", locked, self._novel_url)

    # -- chapter body -------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        chapter.body = self._build_chapter_body(chapter)

    def _build_chapter_body(self, chapter: Chapter) -> str:
        tag = self._novel_tag(chapter.url)
        number = parse_qs(urlparse(chapter.url).query).get("chapterNumber", [""])[0]
        if not number:
            raise LNException(f"No chapterNumber in URL: {chapter.url}")
        data = self.scraper.get_json(
            f"{self.base_url[0]}api/general/chapter"
            f"?novelTag={quote(tag)}&chapterNumber={quote(number)}"
        )
        row = data.get("chapter") if isinstance(data, dict) else None
        if not isinstance(row, dict):
            raise LNException(f"No chapter data at {chapter.url}")
        if _locked(row) or _flag(row.get("isLocked")):
            raise LNException(f"Locked chapter: {chapter.url}")
        content = row.get("content")
        html = content.get("html") if isinstance(content, dict) else content
        if not isinstance(html, str) or not html.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")
        soup = self.scraper.make_soup(html)
        body = self.cleaner.extract_contents(soup.body or soup)
        if not body.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")
        return body
