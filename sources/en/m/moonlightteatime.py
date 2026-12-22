"""moonlightteatime.com — Next.js App Router, human translations from Chinese.

Routes:

* ``GET {API}/novels?page=N&limit=20``          catalog (``novels``, ``total``)
* ``GET {API}/novels/suggestions?q=<text>``     search (``suggestions``)
* ``GET {API}/novels/<slug>``                   novel metadata (``novel``)
* ``GET /novel/<slug>``                         chapter list, in the RSC payload
* ``GET /novel/<slug>/chapter-<n>``             chapter body, in one RSC text block

``API`` is the public backend the site's own front end calls
(``moonlight-teatime-production.up.railway.app/api``); no login or key is needed.

Chapters are sold for coins. A chapter with ``coin_price > 0`` (and not an
event-free or purchased one) has no body in the page, only a "Login to Unlock"
wall, so it is left out of the chapter list and counted in the log. Measured on
the catalog: 544 of 3,196 chapters across the nine novels are priced (17%); one
novel, the 111-chapter "Personal Makeup Artist For A Top Celebrity", is 60%
priced and keeps only its first 44 chapters.

The chapter body is the HTML of one RSC text block (``<id>:T<hex-bytes>,``):
``<span>`` runs separated by ``<br />`` pairs, one run per paragraph.
"""

from __future__ import annotations

import html as html_lib
import json
import logging
import re
from typing import Any
from urllib.parse import quote

from lncrawl.core import (
    Chapter,
    CrawlerTemplate,
    Novel,
    NovelStatus,
    PageSoup,
    SearchResult,
    parse_status,
)
from lncrawl.exceptions import LNException

logger = logging.getLogger(__name__)

API = "https://moonlight-teatime-production.up.railway.app/api"
_PAGE_SIZE = 20
_MAX_CATALOG_PAGES = 20
_CHAPTER_START = re.compile(r'\{"id":"[0-9a-f-]{36}","chapter_number":\d+,')
_BR_RUN = re.compile(r"(?:<br\s*/?>\s*)+", re.IGNORECASE)

_RSC_PUSH = re.compile(r'self\.__next_f\.push\(\[\d+,"((?:\\.|[^"\\])*)"\]\)')
_RSC_ROW_ID = re.compile(rb"([0-9a-fA-F]+):")  # row ids are hex


def _balanced_end(text: str, start: int) -> int:
    """Index just past the brace/bracket that closes the one at ``start``."""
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


def _rsc_rows(raw: bytes | str) -> dict[str, str | bytes]:
    """Rows of a server-action response (``text/x-component``), keyed by row id."""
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


# -- helpers --------------------------------------------------------------- #


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


_SYNOPSIS_TAIL = re.compile(
    r"\s*(?:Update Schedule For Free Chapter|Translator\s*:|Please read my translation)",
    re.IGNORECASE,
)


def _strip_summary(synopsis: str, title: str) -> str:
    """Blurb only: drop the 'Summary of <title> :' label and the translator tail."""
    text = (synopsis or "").strip()
    for label in (f"Summary of {title} :", f"Summary of {title}:"):
        if text.startswith(label):
            text = text[len(label) :].strip()
            break
    else:
        text = re.sub(r"^Summary of .+? : ", "", text, count=1).strip()
    tail = _SYNOPSIS_TAIL.search(text)
    if tail:
        text = text[: tail.start()].strip()
    return text


def _body_html(block: str) -> str:
    """Chapter HTML block to one ``<p>`` per ``<br />`` run."""
    paragraphs: list[str] = []
    for piece in _BR_RUN.split(block):
        text = _clean(PageSoup.create(piece, parser="html.parser").get_text(" ", strip=True))
        if text:
            paragraphs.append(f"<p>{html_lib.escape(text)}</p>")
    return "\n".join(paragraphs)


def _is_locked(chapter: dict[str, Any]) -> bool:
    price = chapter.get("coin_price") or 0
    return price > 0 and not chapter.get("is_event_free") and not chapter.get("is_purchased")


class MoonlightTeatimeCrawler(CrawlerTemplate):
    base_url = ["https://moonlightteatime.com/"]
    language = "en"
    can_search = True
    request_rate_limit = 1

    def _novel_slug(self, url: str = "") -> str:
        match = re.search(r"/novel/([^/?#]+)", url or self.novel_url)
        return match.group(1) if match else ""

    def _novel_url(self, slug: str) -> str:
        return f"{self.scraper.origin}novel/{quote(slug)}"

    def _result(self, item: dict[str, Any]) -> SearchResult | None:
        slug = str(item.get("slug") or "").strip()
        if not slug:
            return None
        info_parts = [_clean(item.get("author")), _clean(item.get("status"))]
        cover = item.get("cover_url") or None
        return SearchResult(
            title=_clean(item.get("title")),
            url=self._novel_url(slug),
            info=" | ".join(part for part in info_parts if part),
            cover=str(cover) if cover else None,
        )

    # -- Crawler API --------------------------------------------------- #

    def search(self, query: str) -> list[SearchResult]:
        query = (query or "").strip()
        if not query:
            return []
        data = self.scraper.get_json(f"{API}/novels/suggestions?q={quote(query)}")
        results: list[SearchResult] = []
        for item in (data or {}).get("suggestions") or []:
            result = self._result(item)
            if result is not None:
                results.append(result)
        return results

    def read_novel(self, novel: Novel) -> None:
        slug = self._novel_slug(novel.url)
        if not slug:
            raise LNException(f"Cannot determine novel slug from {novel.url!r}")
        url = self._novel_url(slug)
        novel.url = url

        detail = (self.scraper.get_json(f"{API}/novels/{quote(slug)}") or {}).get("novel") or {}
        if not detail:
            raise LNException(f"No novel data for {url}")

        novel.title = _clean(detail.get("title"))
        novel.author = _clean(detail.get("author"))
        novel.synopsis = _strip_summary(detail.get("synopsis") or "", novel.title)
        novel.cover_url = detail.get("cover_url") or ""
        novel.tags = [_clean(g) for g in detail.get("genres") or [] if _clean(g)]
        translator = _clean(detail.get("translator_username"))
        if translator:
            novel.translators = [translator]
        alt = _clean(detail.get("alt_name"))
        if alt:
            novel.alternative_titles = [a.strip() for a in alt.split(",") if a.strip()]
        novel.status = (
            parse_status(_clean(detail.get("status")).lower()) or NovelStatus.unknown.value
        )

        html = self.scraper.get(url).text
        chapters: dict[int, Any] = {}
        for obj in _rsc_objects(_rsc_payload(html), _CHAPTER_START):
            number = obj.get("chapter_number")
            if not isinstance(number, int):
                continue
            chapters.setdefault(number, obj)

        locked = 0
        novel.add_volume(id=1, title="Volume 1")
        for number in sorted(chapters):
            row = chapters[number]
            if row.get("status") not in (None, "published"):
                continue
            if _is_locked(row):
                locked += 1
                continue
            novel.add_chapter(
                id=len(novel.chapters) + 1,
                url=f"{url}/chapter-{number}",
                title=_clean(row.get("title")),
                volume=1,
            )
        logger.info(
            "%s: %d free chapters, %d priced chapters skipped",
            novel.title,
            len(novel.chapters),
            locked,
        )
        if not novel.chapters:
            logger.warning("No free chapters found for %s", url)

    def download_chapter(self, chapter: Chapter) -> None:
        html = self.scraper.get(chapter.url).text
        blocks = [
            b
            for b in _rsc_rows(_rsc_payload(html)).values()
            if isinstance(b, str) and ("<span" in b or "<br" in b)
        ]
        if not blocks:
            raise LNException(f"No chapter body in {chapter.url}")
        chapter.body = _body_html(max(blocks, key=len))
