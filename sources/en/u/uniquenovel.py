"""UniqueNovel (uniquenovel.com) — English translations of Korean/Japanese/Chinese novels.

Next.js App Router site; the pages server-render their data into the RSC
flight payload, and the catalog also sits behind a JSON API:

* ``GET /api/novels?search=&genres=&status=&sortBy=&sortOrder=&page=&limit=``
  catalog pages (``novels`` array with ``total``/``pages``); the search page
  calls it
* ``GET /novel/<slug>``  novel metadata and the chapter list live in the
  flight payload as rendered UI rows: the title is an ``h1`` child, the
  synopsis a ``summary`` prop, genres are ``#`` chips, tags are primary
  chips, and each chapter row carries its ``#order``, title and badge
* ``GET /novel/<slug>/chapter/<chapter-slug>``  the ``chapter`` object in
  the payload; its ``content`` is either inline HTML or a ``$<row>``
  reference to a flight text row holding the HTML

Paywall: each novel has a leading free window of its own length; the
rows after it carry a ``lucide-coins`` badge and are locked. Tallied
by those badge rows (free/total): Archmage on the Bed 45/82 (55%) and
The Carnivorous Young Lady Decides to Marry for Meat 45/87 (52%),
both locked from chapter 46, The Witch Who Was Chosen Too Late
36/50 (72%) from chapter 37, but The Bad Wife Has Left 30/34 (88%),
The Problematic Prince 38/40 (95%) and Life in Another World as a
Maid Mage 10/10 (100%) reach at least 80% free. Three novels at or
above 80% free, so the site stays live with the coin tail skipped and
counted; a locked chapter body raises ``LNException``.

The page byline ("by Unique Novels") is the site brand on every novel, not
the original author — no original author is shown anywhere — so it is
credited as the translator and ``novel.author`` stays empty.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any
from urllib.parse import quote, urlparse

from bs4 import BeautifulSoup

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    SearchResult,
    parse_status,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

_HOME = "https://uniquenovel.com/"
_ADULT_TERMS = {"adult", "smut", "hentai", "erotica", "r18", "r-18", "r19", "18+"}
_STATUS_WORDS = ("ONGOING", "COMPLETED", "HIATUS", "DROPPED")
_TITLE_RE = re.compile(r'"h1",null,\{[^}]*font-bold[^}]*"children":"(?P<title>(?:\\.|[^"\\])*)"')
_COVER_RE = re.compile(r'"src":"(?P<src>https?://[^"]+)","alt":"(?:\\.|[^"\\])*cover"')
_BYLINE_RE = re.compile(
    r'"by:?\s?",\["\$","span",(?:null,)?\{"className":"text-primary",'
    r'"children":"(?P<name>(?:\\.|[^"\\])*)"\}\]'
)
_GENRE_RE = re.compile(r'"children":\["#","(?P<name>(?:\\.|[^"\\])*)"\]')
_TAG_RE = re.compile(
    r'bg-primary text-primary-foreground hover:bg-primary/80",'
    r'"children":"(?P<name>(?:\\.|[^"\\])*)"'
)
_SUMMARY_MARK = '"summary":'
_NOVEL_START = re.compile(r'\{"id":"[^"]+","title":')

_RSC_PUSH = re.compile(r'self\.__next_f\.push\(\[\d+,"((?:\\.|[^"\\])*)"\]\)')
_RSC_ROW_ID = re.compile(rb"([0-9a-fA-F]+):")


def _unquote(raw: str) -> str:
    """Decode a captured JSON string body from the flight payload."""
    try:
        value = json.loads(f'"{raw}"')
    except ValueError:
        return raw
    return value if isinstance(value, str) else raw


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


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


def _rsc_objects(payload: str, start: re.Pattern[str]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for match in start.finditer(payload):
        end = _balanced_end(payload, match.start())
        if end < 0:
            continue
        try:
            obj = json.loads(payload[match.start() : end])
        except ValueError:
            continue
        if isinstance(obj, dict):
            found.append(obj)
    return found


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


def _rsc_rows(raw: bytes | str) -> dict[str, str | bytes]:
    data = raw.encode("utf-8") if isinstance(raw, str) else raw
    rows: dict[str, str | bytes] = {}
    pos = 0
    while pos < len(data):
        if data[pos : pos + 1] == b"\n":
            pos += 1
            continue
        if data[pos : pos + 1] == b":":
            end = data.find(b"\n", pos)
            pos = len(data) if end < 0 else end + 1
            continue
        match = _RSC_ROW_ID.match(data, pos)
        if not match:
            break
        row_id = match.group(1).decode("ascii")
        start = match.end()
        if data[start : start + 1] == b"T":
            comma = data.find(b",", start + 1)
            if comma < 0:
                break
            try:
                size = int(data[start + 1 : comma], 16)
            except ValueError:
                break
            start = comma + 1
            rows[row_id] = data[start : start + size].decode("utf-8", "replace")
            pos = start + size
            continue
        end = data.find(b"\n", start)
        if end < 0:
            end = len(data)
        rows[row_id] = data[start:end]
        pos = end + 1
    return rows


def _make_soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html or "", "lxml")


class UniqueNovelCrawler(CrawlerTemplate):
    base_url = ["https://uniquenovel.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    # -- catalog (JSON API) -------------------------------------------- #

    def _catalog_page(self, page: int, limit: int, search: str = "") -> list[dict[str, Any]]:
        url = f"{_HOME}api/novels?sortBy=createdAt&sortOrder=desc&page={page}&limit={limit}"
        if search:
            url += f"&search={quote(search)}"
        data = self.scraper.get_json(url)
        novels = data.get("novels") if isinstance(data, dict) else None
        if not isinstance(novels, list):
            raise LNException("Catalog payload not found on UniqueNovel")
        return [n for n in novels if isinstance(n, dict) and n.get("slug")]

    def _result(self, novel: dict[str, Any]) -> SearchResult:
        latest = novel.get("latestChapter")
        info = ""
        if isinstance(latest, dict) and latest.get("title"):
            info = str(latest["title"]).strip()
        elif novel.get("status"):
            info = str(novel["status"]).title()
        return SearchResult(
            title=_clean(novel.get("title")),
            url=self.absolute_url(f"/novel/{novel['slug']}"),
            info=info,
            cover=novel.get("cover") or "",
        )

    def search(self, query: str) -> list[SearchResult]:
        query = query.strip()
        if not query:
            return []
        return [self._result(n) for n in self._catalog_page(1, 50, query)][:50]

    # -- novel page (RSC payload) -------------------------------------- #

    def _payload(self, url: str) -> str:
        return _rsc_payload(self.scraper.get(url).text)

    def _slug(self, url: str) -> str:
        parts = [p for p in urlparse(url).path.split("/") if p]
        if "novel" in parts and parts.index("novel") + 1 < len(parts):
            return parts[parts.index("novel") + 1]
        raise LNException(f"No novel slug in URL: {url}")

    def read_novel(self, novel: Novel) -> None:
        self.novel_url = novel.url
        slug = self._slug(novel.url)
        payload = self._payload(novel.url)

        title = ""
        for match in _TITLE_RE.finditer(payload):
            candidate = _clean(_unquote(match.group("title")))
            if candidate and candidate != "404":
                title = candidate
                break
        if not title:
            raise LNException(f"No novel title in payload of {novel.url}")
        novel.title = title
        novel.language = self.language

        cover_match = _COVER_RE.search(payload)
        novel.cover_url = cover_match.group("src") if cover_match else ""

        status_match = re.search(r'"children":"(' + "|".join(_STATUS_WORDS) + r')"', payload)
        if status_match:
            word = status_match.group(1)
            novel.status = (
                "Cancelled" if word == "DROPPED" else parse_status(word.lower()) or "Unknown"
            )

        byline_match = _BYLINE_RE.search(payload)
        if byline_match:
            byline = _clean(_unquote(byline_match.group("name")))
            if byline:
                novel.translators = [byline]

        summary_at = payload.find(_SUMMARY_MARK)
        if summary_at >= 0:
            try:
                summary, _ = json.JSONDecoder().raw_decode(
                    payload[summary_at + len(_SUMMARY_MARK) :]
                )
            except ValueError:
                summary = ""
            if isinstance(summary, str):
                novel.synopsis = summary.strip()

        genres = list(
            dict.fromkeys(_clean(_unquote(m.group("name"))) for m in _GENRE_RE.finditer(payload))
        )
        tags = [
            name
            for name in dict.fromkeys(
                _clean(_unquote(m.group("name"))) for m in _TAG_RE.finditer(payload)
            )
            if name and name != "Start Reading"
        ]
        novel.genres = genres
        novel.tags = [t for t in tags if t not in genres]
        if any(t.lower() in _ADULT_TERMS for t in [*novel.genres, *novel.tags]):
            novel.is_adult = True

        link_re = re.compile(
            r'\["\$","\$L\d+","(?P<cslug>[^"]+)",\{"href":"'
            rf"(?P<href>/novel/{re.escape(slug)}/chapter/[^\" ]+)\"[^}}]*"
            r'\[\"#\",(?P<num>\d+)\].*?"children":"(?P<title>(?:\\.|[^"\\])*)"',
            re.DOTALL,
        )
        matches = list(link_re.finditer(payload))
        locked = 0
        seen: set[str] = set()
        for index, match in enumerate(matches):
            url = self.absolute_url(match.group("href"))
            if url in seen:
                continue
            seen.add(url)
            end = matches[index + 1].start() if index + 1 < len(matches) else match.start() + 1500
            segment = payload[match.start() : end]
            if "lucide-coins" in segment:
                locked += 1
                continue
            novel.chapters.append(
                Chapter(
                    id=len(novel.chapters) + 1,
                    title=_clean(_unquote(match.group("title"))),
                    url=url,
                )
            )
        if locked:
            logger.info("Skipped %d coin-locked chapter(s) of %s", locked, novel.url)

    # -- chapter body --------------------------------------------------- #

    def download_chapter(self, chapter: Chapter) -> None:
        payload = self._payload(chapter.url)
        chapter_slug = chapter.url.rstrip("/").rsplit("/", 1)[-1]
        row = _rsc_value(payload, '"chapter":{')
        if not (isinstance(row, dict) and isinstance(row.get("content"), str)):
            row = None
            for obj in _rsc_objects(payload, _NOVEL_START):
                if obj.get("slug") == chapter_slug and isinstance(obj.get("content"), str):
                    row = obj
                    break
        if row is None:
            raise LNException(f"No chapter data at {chapter.url}")
        if row.get("isLocked") is True:
            raise LNException(f"Locked chapter: {chapter.url}")
        html = row["content"]
        if html.startswith("$"):
            resolved = _rsc_rows(payload).get(html[1:])
            html = (
                resolved.decode("utf-8", "replace")
                if isinstance(resolved, bytes)
                else str(resolved or "")
            )
        if not html.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")
        soup = _make_soup(html)
        body = self.cleaner.extract_contents(soup.body or soup)
        if not body.strip():
            raise LNException(f"Empty chapter body: {chapter.url}")
        chapter.body = body
